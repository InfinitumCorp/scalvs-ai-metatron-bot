"""Loader for v2ray GeoIPList and GeoSiteList payloads.

The published v2fly ``.dat`` files are a single protobuf message:

* ``geoip.dat`` is a GeoIPList (country code, CIDR, optional inverse_match).
* ``geosite.dat`` is a GeoSiteList (category code plus domain rules).

Lookups use the standard library only. Geo routing calls this module only
after the operator turns the feature on.
"""

from __future__ import annotations

import ipaddress
import itertools
import re
import unicodedata
from pathlib import Path

from scalvs_metatron.paths import retry_while_locked

# Same ceiling geo_fetch applies to downloads; a dataset on disk larger than
# this was not produced by fetch and is refused before it is read into memory.
MAX_DATASET_BYTES = 64 * 1024 * 1024

_MAX_REGEX_LENGTH = 256
# DNS caps a name at 253 characters. Suffix matching is quadratic in the
# number of labels, so one oversized value could stall a whole batch.
_MAX_DOMAIN_LENGTH = 253
# Checked before IDNA conversion, which can shorten a name but is itself slow
# on very large input.
_MAX_RAW_DOMAIN_LENGTH = 1024
_V4_MAPPED_PREFIX = b"\x00" * 10 + b"\xff\xff"
# IDNA treats these like ".". Left alone, a trailing one survives conversion as
# a trailing dot and the name no longer matches its full or root-domain rules.
_IDNA_DOTS = str.maketrans("\u3002\uff0e\uff61", "...")
# No hostname contains whitespace, or ASCII other than letters, digits, ".",
# "-" and "_". A URL, host:port, e-mail address, or a name still wearing quotes,
# brackets, or a trailing comma would match nothing, which reads the same as a
# clean domain.
_NOT_IN_HOSTNAME = re.compile(r"\s|(?![A-Za-z0-9._-])[\x00-\x7f]")
# The same holds outside ASCII for quotes, brackets, dashes, and other
# punctuation, for C1 controls, and for the directional marks that come along
# with pasted text. IDNA conversion would fold them into a name no rule lists.
_BIDI_CONTROLS = frozenset(
    map(chr, (0x061C, 0x200E, 0x200F, *range(0x202A, 0x202F), *range(0x2066, 0x206A)))
)
# The punctuation IDNA 2008 does allow in a label, outright or in context.
_IDNA_PUNCTUATION = frozenset("\u00b7\u05f3\u05f4\u0f0b\u30fb")
_HOSTNAME_PUNCTUATION = re.compile(r"[A-Za-z0-9_-]")
# IDNA 2003 (Python's "idna" codec) maps these away: "fa\u00df.de" becomes
# "fass.de", a different registered name. Browsers follow IDNA 2008 / UTS 46
# non-transitional processing and keep them, giving "xn--fa-hia.de".
_IDNA_DEVIATIONS = frozenset("\u00df\u03c2\u200c\u200d")
_DEVIATION_SPLIT = re.compile("([\u00df\u03c2\u200c\u200d])")
# The codec runs on Unicode 3.2, so it leaves later compatibility characters
# (squared CJK, modifier letters) unmapped, and its nameprep lowercases
# Cherokee where UTS 46 folds it to uppercase. Labels are therefore mapped
# first with the current Unicode database. UTS 46 also drops these, which
# neither NFKC nor case folding removes. Soft hyphens, variation selectors and
# the like are listed too: not every label goes through the codec, which would
# otherwise remove them.
_IDNA_IGNORED = dict.fromkeys(
    [
        0x00AD, 0x034F, 0x1806, *range(0x180B, 0x180E), 0x200B, 0x2060,
        *range(0xFE00, 0xFE10), 0xFEFF, *range(0xE0100, 0xE01F0),
        0x115F, 0x1160, 0x17B4, 0x17B5, 0x180E, 0x180F, 0x3164, 0xFFA0,
        *range(0x2061, 0x2065), *range(0x206A, 0x2070),
        *range(0x1BCA0, 0x1BCA4), *range(0x1D173, 0x1D17B),
    ]
)
_MAX_LABEL_LENGTH = 63


class GeoDataError(ValueError):
    """A geo dataset could not be parsed or queried."""


def _read_varint(buf: memoryview, index: int) -> tuple[int, int]:
    result = 0
    shift = 0
    size = len(buf)
    while True:
        if index >= size:
            raise GeoDataError("truncated protobuf varint")
        byte = buf[index]
        index += 1
        result |= (byte & 0x7F) << shift
        if (byte & 0x80) == 0:
            return result, index
        shift += 7
        if shift > 63:
            raise GeoDataError("protobuf varint is too long")


def _skip(buf: memoryview, index: int, wire_type: int) -> int:
    if wire_type == 0:
        _, index = _read_varint(buf, index)
        return index
    if wire_type == 1:
        index += 8
    elif wire_type == 5:
        index += 4
    elif wire_type == 2:
        length, index = _read_varint(buf, index)
        index += length
    else:
        raise GeoDataError(f"unsupported protobuf wire type {wire_type}")
    if index > len(buf):
        raise GeoDataError("truncated protobuf field")
    return index


def _take_bytes(buf: memoryview, index: int) -> tuple[bytes, int]:
    length, index = _read_varint(buf, index)
    end = index + length
    if length < 0 or end > len(buf):
        raise GeoDataError("truncated protobuf length")
    return bytes(buf[index:end]), end


def _decode_text(raw: bytes, what: str) -> str:
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise GeoDataError(f"{what} is not valid UTF-8") from exc


def _parse_cidr(payload: bytes) -> tuple[bytes, int]:
    buf = memoryview(payload)
    index = 0
    ip: bytes | None = None
    prefix = 0
    size = len(buf)
    while index < size:
        key, index = _read_varint(buf, index)
        field_number = key >> 3
        wire_type = key & 7
        if field_number == 0:
            raise GeoDataError("invalid protobuf field number")
        if field_number == 1 and wire_type == 2:
            ip, index = _take_bytes(buf, index)
            continue
        if field_number == 2 and wire_type == 0:
            prefix, index = _read_varint(buf, index)
            continue
        index = _skip(buf, index, wire_type)
    if not ip:
        raise GeoDataError("CIDR is missing an address")
    return ip, prefix


def _canonical_cidr(
    payload: bytes, index: int
) -> tuple[tuple[bytes, int], int] | None:
    """Decode the usual CIDR record without the generic field loop.

    A published geoip.dat holds over a million of these, each laid out as
    ``12 <len> 0a <4|16> <address> 10 <one-byte prefix>``. Anything else
    returns None and goes through the generic decoder.
    """
    if index + 2 > len(payload):
        return None
    length = payload[index + 1]
    if length != 8 and length != 20:
        return None
    start = index + 2
    end = start + length
    if (
        end > len(payload)
        or payload[start] != 0x0A
        or payload[start + 1] != length - 4
        or payload[end - 2] != 0x10
        or payload[end - 1] >= 0x80
    ):
        return None
    return (payload[start + 2 : end - 2], payload[end - 1]), end


def _parse_geoip(payload: bytes) -> tuple[str, bool, list[tuple[bytes, int]]]:
    buf = memoryview(payload)
    index = 0
    code = ""
    inverse = False
    cidrs: list[tuple[bytes, int]] = []
    size = len(buf)
    while index < size:
        if payload[index] == 0x12:
            fast = _canonical_cidr(payload, index)
            if fast is not None:
                cidr, index = fast
                cidrs.append(cidr)
                continue
        key, index = _read_varint(buf, index)
        field_number = key >> 3
        wire_type = key & 7
        if field_number == 0:
            raise GeoDataError("invalid protobuf field number")
        if field_number == 1 and wire_type == 2:
            raw, index = _take_bytes(buf, index)
            code = _decode_text(raw, "country code")
            continue
        if field_number == 2 and wire_type == 2:
            raw, index = _take_bytes(buf, index)
            cidrs.append(_parse_cidr(raw))
            continue
        if field_number == 3 and wire_type == 0:
            value, index = _read_varint(buf, index)
            inverse = bool(value)
            continue
        index = _skip(buf, index, wire_type)
    return code, inverse, cidrs


def _parse_domain(payload: bytes) -> tuple[int, str]:
    buf = memoryview(payload)
    index = 0
    domain_type = 0
    value = ""
    size = len(buf)
    while index < size:
        key, index = _read_varint(buf, index)
        field_number = key >> 3
        wire_type = key & 7
        if field_number == 0:
            raise GeoDataError("invalid protobuf field number")
        if field_number == 1 and wire_type == 0:
            domain_type, index = _read_varint(buf, index)
            continue
        if field_number == 2 and wire_type == 2:
            raw, index = _take_bytes(buf, index)
            value = _decode_text(raw, "domain value")
            continue
        index = _skip(buf, index, wire_type)
    return domain_type, value


def _parse_geosite(payload: bytes) -> tuple[str, list[tuple[int, str]]]:
    buf = memoryview(payload)
    index = 0
    code = ""
    domains: list[tuple[int, str]] = []
    size = len(buf)
    while index < size:
        key, index = _read_varint(buf, index)
        field_number = key >> 3
        wire_type = key & 7
        if field_number == 0:
            raise GeoDataError("invalid protobuf field number")
        if field_number == 1 and wire_type == 2:
            raw, index = _take_bytes(buf, index)
            code = _decode_text(raw, "category code")
            continue
        if field_number == 2 and wire_type == 2:
            raw, index = _take_bytes(buf, index)
            domains.append(_parse_domain(raw))
            continue
        index = _skip(buf, index, wire_type)
    return code, domains


def parse_geoip_list(payload: bytes) -> list[tuple[str, bool, list[tuple[bytes, int]]]]:
    """Decode a GeoIPList message into (country, inverse_match, cidrs)."""
    buf = memoryview(payload)
    index = 0
    entries = []
    size = len(buf)
    while index < size:
        key, index = _read_varint(buf, index)
        field_number = key >> 3
        wire_type = key & 7
        if field_number == 0:
            raise GeoDataError("invalid protobuf field number")
        if field_number == 1 and wire_type == 2:
            raw, index = _take_bytes(buf, index)
            entries.append(_parse_geoip(raw))
            continue
        index = _skip(buf, index, wire_type)
    return entries


def parse_geosite_list(payload: bytes) -> list[tuple[str, list[tuple[int, str]]]]:
    """Decode a GeoSiteList message into (category, domain rules)."""
    buf = memoryview(payload)
    index = 0
    entries = []
    size = len(buf)
    while index < size:
        key, index = _read_varint(buf, index)
        field_number = key >> 3
        wire_type = key & 7
        if field_number == 0:
            raise GeoDataError("invalid protobuf field number")
        if field_number == 1 and wire_type == 2:
            raw, index = _take_bytes(buf, index)
            entries.append(_parse_geosite(raw))
            continue
        index = _skip(buf, index, wire_type)
    return entries


def _as_v4(raw: bytes, prefix: int) -> tuple[bytes, int] | None:
    """Return an IPv4 CIDR when the address is 4 bytes or a v4-mapped CIDR."""
    if len(raw) == 4:
        return raw, prefix
    if len(raw) == 16 and raw[:12] == _V4_MAPPED_PREFIX and prefix >= 96:
        return raw[12:], prefix - 96
    return None


# One table per prefix length: {shift: {address >> shift: entry}}. The entry is
# an int for the common single owner and a tuple when several codes share a CIDR.
_PrefixTables = dict[int, dict[int, "int | tuple[int, ...]"]]


def _insert(tables: _PrefixTables, shift: int, address: int, index: int) -> None:
    table = tables.get(shift)
    if table is None:
        table = tables[shift] = {}
    # Shifting drops any host bits, so an unmasked network address is fine.
    key = address >> shift
    owners = table.setdefault(key, index)
    if owners == index:
        return
    if isinstance(owners, int):
        table[key] = (owners, index)
    elif index not in owners:
        table[key] = (*owners, index)


def _match(tables: _PrefixTables, address: int, matched: set[int]) -> None:
    for shift, table in tables.items():
        owners = table.get(address >> shift)
        if owners is None:
            continue
        if isinstance(owners, int):
            matched.add(owners)
        else:
            matched.update(owners)


class _IpIndex:
    """CIDR index with a hash probe per prefix length. Results keep file order."""

    def __init__(self) -> None:
        self.codes: list[str] = []
        self._v4: _PrefixTables = {}
        self._v6: _PrefixTables = {}
        self._inverse: list[tuple[int, _PrefixTables, _PrefixTables]] = []

    def add(self, code: str, inverse: bool, cidrs: list[tuple[bytes, int]]) -> None:
        index = len(self.codes)
        self.codes.append(code)
        if inverse:
            # An inverse entry matches what its own CIDRs do not cover.
            v4: _PrefixTables = {}
            v6: _PrefixTables = {}
            self._inverse.append((index, v4, v6))
        else:
            v4, v6 = self._v4, self._v6
        for raw, prefix in cidrs:
            mapped = _as_v4(raw, prefix)
            if mapped is not None:
                address, bits = mapped
                if not 0 <= bits <= 32:
                    raise GeoDataError("invalid IPv4 CIDR")
                _insert(v4, 32 - bits, int.from_bytes(address, "big"), index)
                continue
            if len(raw) != 16 or not 0 <= prefix <= 128:
                raise GeoDataError("invalid IPv6 CIDR")
            _insert(v6, 128 - prefix, int.from_bytes(raw, "big"), index)

    def lookup(self, ip_text: str) -> list[str]:
        try:
            address = ipaddress.ip_address(ip_text.strip())
        except ValueError:
            # The value is not echoed, as for domains: a URL given by mistake
            # can carry a password or token. ipaddress's own message repeats
            # it too, so it is not chained.
            raise GeoDataError(
                "invalid IP address: give a bare address without a scheme, "
                "port, brackets, or prefix length"
            ) from None
        # An IPv4-mapped IPv6 address is looked up as both families.
        if isinstance(address, ipaddress.IPv4Address):
            v4_value, v6_value = int(address), None
        else:
            mapped = address.ipv4_mapped
            v4_value = None if mapped is None else int(mapped)
            v6_value = int(address)
        matched: set[int] = set()
        if v4_value is not None:
            _match(self._v4, v4_value, matched)
        if v6_value is not None:
            _match(self._v6, v6_value, matched)
        for index, v4, v6 in self._inverse:
            covered: set[int] = set()
            if v4_value is not None:
                _match(v4, v4_value, covered)
            if v6_value is not None:
                _match(v6, v6_value, covered)
            if not covered:
                matched.add(index)
        return [self.codes[index] for index in sorted(matched)]


def _lower(value: str) -> str:
    # str.lower() turns a word-final capital sigma into final sigma (U+03C2),
    # a deviation character kept as is. UTS 46 always maps it to U+03C3.
    return value.replace("\u03a3", "\u03c3").lower()


def _normalize_domain(value: str) -> str:
    text = _lower(value.strip()).translate(_IDNA_DOTS).lstrip(".")
    # An invisible character after a trailing dot must not keep the dot.
    end = len(text)
    while end and (text[end - 1] == "." or ord(text[end - 1]) in _IDNA_IGNORED):
        end -= 1
    return text[:end]


def _is_invisible(label: str) -> bool:
    return bool(label) and not label.translate(_IDNA_IGNORED)


def _has_stray_character(text: str) -> bool:
    """Whether a name holds non-ASCII text that cannot be part of a hostname."""
    for char in text:
        if char.isascii():
            continue
        category = unicodedata.category(char)
        if char in _BIDI_CONTROLS or category == "Cc":
            return True
        if category.startswith("P"):
            # Fullwidth and halfwidth forms of usable characters are fine.
            folded = unicodedata.normalize("NFKC", char)
            if folded not in _IDNA_PUNCTUATION and not (
                _HOSTNAME_PUNCTUATION.fullmatch(folded)
            ):
                return True
    return False


def _ascii_domain(value: str) -> str:
    text = _normalize_domain(value)
    # The IDNA codec returns ASCII names unchanged (or fails, which also keeps
    # them unchanged), and it is slow across 100k dataset rules.
    if text.isascii():
        return text
    try:
        return ".".join(_ascii_label(label) for label in text.split("."))
    except UnicodeError:
        return text


def _uts46_map(label: str) -> str:
    """Map a label as UTS 46 does, keeping the deviation characters."""
    parts = _DEVIATION_SPLIT.split(label.translate(_IDNA_IGNORED))
    for i in range(0, len(parts), 2):
        folded = unicodedata.normalize("NFKC", parts[i]).casefold()
        parts[i] = unicodedata.normalize("NFKC", folded)
    return unicodedata.normalize("NFC", "".join(parts))


def _ascii_label(label: str) -> str:
    # An invisible label is kept, not dropped from the name, and must not stop
    # the other labels from being converted.
    if label.isascii() or _is_invisible(label):
        return label
    mapped = _uts46_map(_lower(label))
    if not mapped or "." in mapped:
        # An empty label, or one that split in two, is not the name given.
        raise UnicodeError("label maps to an invalid label")
    if mapped.isascii():
        return mapped
    right_to_left = any(unicodedata.bidirectional(c) in ("R", "AL") for c in mapped)
    if (
        not right_to_left
        and _IDNA_DEVIATIONS.isdisjoint(mapped)
        and mapped.lower() == mapped
    ):
        return mapped.encode("idna").decode("ascii")
    # Encode the label as IDNA 2008 does: the codec would map a deviation
    # character away, lowercase a character UTS 46 keeps in uppercase, or reject
    # a right-to-left label that starts or ends with a digit or a vowel mark.
    encoded = "xn--" + mapped.encode("punycode").decode("ascii")
    if len(encoded) > _MAX_LABEL_LENGTH:
        raise UnicodeError("label too long")
    return encoded


def _ascii_keyword(value: str) -> str:
    """Normalize a substring rule, keeping any leading or trailing dots.

    The dots anchor the match at a label boundary: without them ".ads." would
    also match "downloads.com". A keyword made only of dots is dropped.
    """
    text = _lower(value.strip()).translate(_IDNA_DOTS)
    core = text.strip(".")
    if not core:
        return ""
    return text.replace(core, _ascii_domain(core), 1)


class _DomainIndex:
    def __init__(self) -> None:
        self.codes: list[str] = []
        self.skipped_rules = 0
        self._full: dict[str, list[int]] = {}
        self._root: dict[str, list[int]] = {}
        self._plain: list[tuple[str, int]] = []
        self._regex: list[tuple[re.Pattern[str], int]] = []

    def add(self, code: str, rules: list[tuple[int, str]]) -> None:
        index = len(self.codes)
        self.codes.append(code)
        for domain_type, value in rules:
            if domain_type not in (0, 1, 2, 3):
                self.skipped_rules += 1
                continue
            if domain_type == 1:
                self._add_regex(value, index)
                continue
            convert = _ascii_keyword if domain_type == 0 else _ascii_domain
            normalized = convert(value)
            if not normalized:
                self.skipped_rules += 1
                continue
            if domain_type == 0:
                self._plain.append((normalized, index))
            elif domain_type == 3:
                self._append(self._full, normalized, index)
            else:
                self._append(self._root, normalized, index)

    def _add_regex(self, pattern: str, index: int) -> None:
        if not pattern or len(pattern) > _MAX_REGEX_LENGTH:
            self.skipped_rules += 1
            return
        try:
            compiled = re.compile(pattern)
        except re.error:
            self.skipped_rules += 1
            return
        self._regex.append((compiled, index))

    @staticmethod
    def _append(mapping: dict[str, list[int]], key: str, index: int) -> None:
        bucket = mapping.get(key)
        if bucket is None:
            mapping[key] = [index]
        elif index not in bucket:
            bucket.append(index)

    def lookup(self, domain: str) -> list[str]:
        raw = _normalize_domain(domain)
        if len(raw) > _MAX_RAW_DOMAIN_LENGTH:
            raise GeoDataError("domain is too long")
        ascii_domain = _ascii_domain(raw)
        if len(ascii_domain) > _MAX_DOMAIN_LENGTH:
            raise GeoDataError("domain is too long")
        labels = ascii_domain.split(".")
        # Leading invisible labels still leave the parent domain to match. Past
        # them, a label still outside ASCII has no IDNA form, and an empty one
        # (also in a name of only dots) makes this no name at all.
        named = list(itertools.dropwhile(_is_invisible, labels))
        if (
            not named
            or not all(label and label.isascii() for label in named)
            or _NOT_IN_HOSTNAME.search(ascii_domain)
            or _has_stray_character(raw)
        ):
            # The value is not echoed: a URL can carry a password or token.
            raise GeoDataError(
                "invalid domain: give a bare hostname without a scheme, port, "
                "path, empty labels, or punctuation such as quotes, brackets, or "
                "commas"
            )
        seen: set[int] = set()

        def add(index: int) -> None:
            seen.add(index)

        for index in self._full.get(ascii_domain, ()):
            add(index)
        for start in range(len(labels)):
            suffix = ".".join(labels[start:])
            for index in self._root.get(suffix, ()):
                add(index)
        for keyword, index in self._plain:
            if keyword in ascii_domain:
                add(index)
        subjects = [raw] if raw == ascii_domain else [raw, ascii_domain]
        for pattern, index in self._regex:
            if any(pattern.search(subject) for subject in subjects):
                add(index)
        return [self.codes[index] for index in sorted(seen)]


def read_dataset_bytes(path: Path | str) -> bytes:
    """Read a dataset file, refusing anything over MAX_DATASET_BYTES.

    At most one byte past the limit is read, so an oversized or endless file
    (a FIFO, /dev/zero) cannot exhaust memory.
    """
    limit = MAX_DATASET_BYTES

    def read() -> bytes:
        with Path(path).open("rb") as handle:
            return handle.read(limit + 1)

    try:
        payload = retry_while_locked(read)
    except OSError as exc:
        raise GeoDataError(f"geo dataset {path} cannot be read: {exc}") from exc
    if len(payload) > limit:
        raise GeoDataError(f"geo dataset {path} is larger than {limit} bytes")
    return payload


class GeoDataset:
    """In-memory geoip and geosite data."""

    def __init__(
        self,
        ip_index: _IpIndex,
        domain_index: _DomainIndex,
    ) -> None:
        self._ip_index = ip_index
        self._domain_index = domain_index

    @classmethod
    def from_bytes(cls, geoip: bytes, geosite: bytes) -> GeoDataset:
        ip_index = _IpIndex()
        for code, inverse, cidrs in parse_geoip_list(geoip):
            ip_index.add(code, inverse, cidrs)
        domain_index = _DomainIndex()
        for code, rules in parse_geosite_list(geosite):
            domain_index.add(code, rules)
        return cls(ip_index, domain_index)

    @classmethod
    def from_files(cls, geoip_path: Path | str, geosite_path: Path | str) -> GeoDataset:
        return cls.from_bytes(
            read_dataset_bytes(geoip_path), read_dataset_bytes(geosite_path)
        )

    @property
    def ip_entry_count(self) -> int:
        return len(self._ip_index.codes)

    @property
    def site_entry_count(self) -> int:
        return len(self._domain_index.codes)

    @property
    def skipped_rules(self) -> int:
        return self._domain_index.skipped_rules

    def lookup_ip(self, ip: str) -> list[str]:
        """Return country codes whose CIDR sets match ``ip``, in file order."""
        if ip is None or not str(ip).strip():
            return []
        return self._ip_index.lookup(str(ip))

    def lookup_domain(self, domain: str) -> list[str]:
        """Return category codes that match ``domain``, in file order.

        Full, root-domain, and keyword rules are compared case-insensitively
        after IDNA conversion. Regex rules are case-sensitive and run against
        the lowercased domain, matching v2ray's regexp matcher.
        """
        if domain is None or not str(domain).strip():
            return []
        return self._domain_index.lookup(str(domain))
