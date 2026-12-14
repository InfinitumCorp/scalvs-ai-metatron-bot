"""The indexed lookup and fast CIDR decoder agree with straightforward ones."""

from __future__ import annotations

import ipaddress
import random
import string
import unittest

from scalvs_metatron.geo_loader import GeoDataError, GeoDataset, parse_geoip_list
from tests.dat_encode import (
    encode_geoip_list,
    encode_geosite_list,
    length_field,
    varint_field,
)


def _expected(entries, text: str) -> list[str]:
    """Reference matcher built on the standard library."""
    address = ipaddress.ip_address(text)
    subjects = [address]
    if address.version == 6 and address.ipv4_mapped is not None:
        subjects.append(address.ipv4_mapped)
    found = []
    for code, cidrs, inverse in entries:
        covered = False
        for raw, prefix in cidrs:
            network = ipaddress.ip_network((raw, prefix), strict=False)
            covered = covered or any(subject in network for subject in subjects)
        if covered != inverse:
            found.append(code)
    return found


class IndexAgreementTest(unittest.TestCase):
    def test_random_overlapping_cidrs(self) -> None:
        rnd = random.Random(1234)
        # A small address pool forces nesting, duplicates, and shared CIDRs.
        v4_pool = [bytes([10, rnd.randrange(4), rnd.randrange(4), rnd.randrange(256)]) for _ in range(12)]
        v6_pool = [bytes([0x20, 0x01, rnd.randrange(3)]) + rnd.randbytes(13) for _ in range(12)]
        entries = []
        for number in range(12):
            cidrs = [(rnd.choice(v4_pool), rnd.choice((0, 5, 8, 15, 16, 24, 31, 32))) for _ in range(3)]
            cidrs += [(rnd.choice(v6_pool), rnd.choice((3, 16, 24, 32, 64, 127, 128))) for _ in range(3)]
            # /0 would make every entry match everything; keep only a few.
            if number % 5:
                cidrs = [(raw, prefix or 12) for raw, prefix in cidrs]
            entries.append((f"C{number}", cidrs, number % 4 == 3))
        dataset = GeoDataset.from_bytes(encode_geoip_list(entries), b"")

        probes = []
        for raw in v4_pool:
            value = int.from_bytes(raw, "big")
            for delta in (-65536, -256, -1, 0, 1, 256, 65536):
                probes.append(str(ipaddress.IPv4Address(value + delta)))
            probes.append("::ffff:" + str(ipaddress.IPv4Address(value)))
        for raw in v6_pool:
            value = int.from_bytes(raw, "big")
            for delta in (-(1 << 64), -1, 0, 1, 1 << 64, 1 << 100):
                probes.append(str(ipaddress.IPv6Address(value + delta)))
        for probe in probes:
            with self.subTest(probe=probe):
                self.assertEqual(dataset.lookup_ip(probe), _expected(entries, probe))

    def test_every_prefix_length_round_trips(self) -> None:
        for raw, bits in ((bytes([10, 1, 2, 3]), 32), (bytes.fromhex("20010db8" * 4), 128)):
            for prefix in range(bits + 1):
                payload = encode_geoip_list([("AA", [(raw, prefix)])])
                with self.subTest(bits=bits, prefix=prefix):
                    self.assertEqual(parse_geoip_list(payload), [("AA", False, [(raw, prefix)])])

    def test_non_canonical_cidr_encodings_still_parse(self) -> None:
        address = bytes([192, 0, 2, 0])
        variants = {
            # Same length as the canonical record, different layout.
            "prefix first": varint_field(2, 24) + length_field(1, address),
            "prefix omitted": length_field(1, address),
            "unknown extra field": length_field(1, address) + varint_field(2, 24) + varint_field(9, 1),
        }
        for name, cidr in variants.items():
            entry = length_field(1, b"AA") + length_field(2, cidr)
            prefix = 0 if name == "prefix omitted" else 24
            with self.subTest(name):
                self.assertEqual(
                    parse_geoip_list(length_field(1, entry)),
                    [("AA", False, [(address, prefix)])],
                )

    def test_truncated_cidr_record_is_rejected(self) -> None:
        entry = length_field(1, b"AA") + b"\x12\x08\x0a\x04\xc0"
        with self.assertRaises(GeoDataError):
            parse_geoip_list(length_field(1, entry))

    def test_out_of_range_prefix_is_rejected(self) -> None:
        for raw, prefix in ((bytes(4), 33), (bytes(16), 129), (bytes(5), 8)):
            with self.subTest(length=len(raw), prefix=prefix), self.assertRaises(GeoDataError):
                GeoDataset.from_bytes(encode_geoip_list([("AA", [(raw, prefix)])]), b"")


class DomainLengthTest(unittest.TestCase):
    def test_longest_dns_name_is_looked_up(self) -> None:
        name = ".".join(["a" * 63, "b" * 63, "c" * 63, "d" * 61])
        self.assertEqual(len(name), 253)
        dataset = GeoDataset.from_bytes(b"", b"")
        self.assertEqual(dataset.lookup_domain(name), [])
        # A trailing root dot does not count against the limit.
        self.assertEqual(dataset.lookup_domain(name + "."), [])

    def test_oversized_domain_is_rejected(self) -> None:
        dataset = GeoDataset.from_bytes(b"", b"")
        # Over the DNS limit, over the pre-IDNA limit, and a long non-ASCII name.
        for name in ("a" * 254, "a." * 100_000 + "com", "\u00e9." * 100 + "com"):
            with self.subTest(length=len(name)), self.assertRaises(GeoDataError):
                dataset.lookup_domain(name)


class HostnameShapeTest(unittest.TestCase):
    def test_urls_and_addresses_are_rejected_without_being_echoed(self) -> None:
        dataset = GeoDataset.from_bytes(b"", b"")
        for value in (
            "https://example.com",
            "example.com/path",
            "example.com:443",
            "user:hunter2@example.com",
            "example.com?q=1",
            "example.com#top",
            "example.com\\path",
            "example.com other.com",
            # Fullwidth solidus, which IDNA folds to "/".
            "example.com\uff0fpath",
        ):
            with self.subTest(value=value):
                with self.assertRaises(GeoDataError) as caught:
                    dataset.lookup_domain(value)
                self.assertNotIn("example.com", str(caught.exception))

    def test_stray_punctuation_is_an_error_not_a_clean_result(self) -> None:
        dataset = GeoDataset.from_bytes(
            b"", encode_geosite_list(
                [{"code": "ADS", "domains": [{"domain_type": 2, "value": "example.com"}]}]
            )
        )
        self.assertEqual(dataset.lookup_domain("example.com"), ["ADS"])
        for value in (
            "example.com,",
            "example.com;",
            '"example.com"',
            "'example.com'",
            "<example.com>",
            "(example.com)",
            "[example.com]",
            "*.example.com",
            "example.com%00",
            "example.com|x",
            "example.com\x00",
            "exam\x7fple.com",
            # Fullwidth comma, which IDNA folds to ",".
            "example.com\uff0c",
        ):
            with self.subTest(value=value):
                with self.assertRaises(GeoDataError) as caught:
                    dataset.lookup_domain(value)
                self.assertNotIn("example.com", str(caught.exception))

    def test_non_ascii_punctuation_is_an_error_not_a_clean_result(self) -> None:
        dataset = GeoDataset.from_bytes(
            b"", encode_geosite_list(
                [{"code": "ADS", "domains": [{"domain_type": 2, "value": "example.com"}]}]
            )
        )
        for value in (
            "\u201cexample.com\u201d",  # smart double quotes
            "\u2018example.com\u2019",  # smart single quotes
            "\u00abexample.com\u00bb",  # guillemets
            "\u300cexample.com\u300d",  # corner brackets
            "example.com\u3001",  # ideographic comma
            "example.com\u2026",  # ellipsis
            "example.com\u2024",  # one dot leader
            "example.com\u2014",  # em dash
            "exam\u2010ple.com",  # typographic hyphen
            "\u200eexample.com",  # left-to-right mark
            "example.com\u202c",  # pop directional formatting
            "example.com\u2069",  # pop directional isolate
            "example.com\u0085x",  # C1 control
            "example.com\u009f",
        ):
            with self.subTest(value=ascii(value)):
                with self.assertRaises(GeoDataError) as caught:
                    dataset.lookup_domain(value)
                self.assertNotIn("example.com", str(caught.exception))

    def test_punctuation_that_idna_allows_is_still_looked_up(self) -> None:
        dataset = GeoDataset.from_bytes(b"", b"")
        for value in (
            "l\u00b7l.cat",  # Catalan middle dot
            "\u05d0\u05f3.example",  # Hebrew geresh
            "\u05d0\u05f4\u05d1.example",  # Hebrew gershayim
            "\u30a2\u30fb\u30a4.jp",  # katakana middle dot
            "\uff71\uff65\uff72.jp",  # its halfwidth form
            "\u0f40\u0f0b\u0f41.example",  # Tibetan tsheg
            "a\uff0db\uff3fc.example",  # fullwidth hyphen and low line
            "\u2603.net",  # symbol names are registered and resolve
        ):
            with self.subTest(value=ascii(value)):
                self.assertEqual(dataset.lookup_domain(value), [])

    def test_right_to_left_label_with_a_digit_or_vowel_mark_matches(self) -> None:
        labels = (
            "\u05d01",  # Hebrew letter, then a digit
            "1\u05d0",
            "\u05d0\u05b8",  # ends in a vowel point
            "\u0627\u0664",  # Arabic letter, Arabic-Indic digit
        )
        for label in labels:
            listed = "xn--" + label.encode("punycode").decode("ascii") + ".example"
            unicode_name = f"{label}.example"
            for rule, query in ((listed, unicode_name), (unicode_name, listed)):
                with self.subTest(rule=ascii(rule), query=ascii(query)):
                    dataset = GeoDataset.from_bytes(
                        b"",
                        encode_geosite_list(
                            [{"code": "ADS", "domains": [{"domain_type": 2, "value": rule}]}]
                        ),
                    )
                    self.assertEqual(dataset.lookup_domain(query), ["ADS"])

    def test_invisible_characters_do_not_hide_a_listed_domain(self) -> None:
        dataset = GeoDataset.from_bytes(
            b"",
            encode_geosite_list(
                [
                    {
                        "code": "ADS",
                        "domains": [
                            {"domain_type": 2, "value": "xn--zca.example"},  # \u00df
                            {"domain_type": 2, "value": "xn--4db.example"},  # \u05d0
                        ],
                    }
                ]
            ),
        )
        for char in ("\u00ad", "\u034f", "\u200b", "\u2060", "\ufe0f", "\ufeff", "\U000e0100"):
            for letter in ("\u00df", "\u05d0"):
                with self.subTest(value=ascii(letter + char)):
                    self.assertEqual(
                        dataset.lookup_domain(f"{letter}{char}.example"), ["ADS"]
                    )

    def test_a_name_with_no_valid_labels_is_an_error_not_a_clean_result(self) -> None:
        dataset = GeoDataset.from_bytes(
            b"", encode_geosite_list(
                [{"code": "ADS", "domains": [{"domain_type": 2, "value": "evil.com"}]}]
            )
        )
        for value in (
            "evil..com",
            "ads..evil.com",
            "evil\u3002\u3002com",
            "evil.\u00ad.com",
            ".",
            "..",
            "\u00ad",
            # No IDNA form: private use, a replacement character, a character
            # that maps to a dot, and a label too long once encoded.
            "\ue000.evil.com",
            "\ufffd.evil.com",
            "\u2488.evil.com",
            "\u00fc" * 70 + ".evil.com",
        ):
            with self.subTest(value=ascii(value)):
                with self.assertRaisesRegex(GeoDataError, "invalid domain"):
                    dataset.lookup_domain(value)

    def test_leading_or_trailing_dots_and_invisible_characters_still_match(self) -> None:
        dataset = GeoDataset.from_bytes(
            b"", encode_geosite_list(
                [{"code": "ADS", "domains": [{"domain_type": 3, "value": "evil.com"}]}]
            )
        )
        for value in (
            ".evil.com",
            "evil.com..",
            "evil.com.\u00ad",
            "evil.com\u3002\ufeff",
        ):
            with self.subTest(value=ascii(value)):
                self.assertEqual(dataset.lookup_domain(value), ["ADS"])

    def test_a_leading_invisible_label_does_not_hide_a_parent_domain(self) -> None:
        dataset = GeoDataset.from_bytes(
            b"",
            encode_geosite_list(
                [{"code": "ADS", "domains": [{"domain_type": 2, "value": "m\u00fcnchen.de"}]}]
            ),
        )
        self.assertEqual(dataset.lookup_domain("\u3164.m\u00fcnchen.de"), ["ADS"])

    def test_every_other_ascii_character_is_rejected(self) -> None:
        dataset = GeoDataset.from_bytes(b"", b"")
        allowed = set(string.ascii_letters + string.digits + ".-_")
        for code in range(128):
            char = chr(code)
            value = f"a{char}b.test"
            with self.subTest(code=code):
                if char in allowed:
                    self.assertEqual(dataset.lookup_domain(value), [])
                else:
                    with self.assertRaises(GeoDataError):
                        dataset.lookup_domain(value)

    def test_unusual_hostnames_are_still_looked_up(self) -> None:
        dataset = GeoDataset.from_bytes(b"", b"")
        for value in ("  Example.COM.\n", "_dmarc.example.com", "b\u00fccher.de", "localhost"):
            with self.subTest(value=value):
                self.assertEqual(dataset.lookup_domain(value), [])


if __name__ == "__main__":
    unittest.main()
