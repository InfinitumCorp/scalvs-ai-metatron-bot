"""Opt-in geo hook for cyber policy, annotation, and logging.

The hook returns the original record and does not read datasets when geo
routing is off, so the default path stays unchanged.
"""

from __future__ import annotations

import hashlib
import ipaddress
import logging
import shlex
import stat
from collections.abc import Mapping
from pathlib import Path

from scalvs_metatron import geo_loader
from scalvs_metatron.geo_fetch import GeoChecksumError, load_lock, sha256_file
from scalvs_metatron.geo_loader import GeoDataset, GeoDataError, read_dataset_bytes
from scalvs_metatron.paths import geo_data_dir, geo_lock_path, stat_or_none
from scalvs_metatron.settings import is_geo_enabled

logger = logging.getLogger("scalvs_metatron.geo")

_CACHE: dict[tuple[str, str], GeoDataset] = {}


def clear_geo_cache() -> None:
    _CACHE.clear()


def dataset_status(
    lock_path: Path | None = None, data_dir: Path | None = None
) -> dict:
    """Report whether the pinned datasets are on disk and match the lockfile.

    Reads and hashes the files but never parses them or touches the network.
    A file the loader would refuse (not a regular file, or over the dataset
    size limit) is never reported as ok, so ``ready`` means a load can work.
    Raises GeoFetchError when the lockfile itself cannot be used.
    """
    lock_path = geo_lock_path(lock_path)
    lock = load_lock(lock_path)
    data_dir = geo_data_dir(data_dir)
    datasets = []
    for entry in lock["datasets"]:
        path = data_dir / entry["save_as"]
        datasets.append(
            {
                "name": entry["save_as"],
                "tag": entry["tag"],
                "state": _dataset_state(path, entry["sha256"]),
            }
        )
    return {
        "lockfile": str(lock_path),
        "data_dir": str(data_dir),
        "datasets": datasets,
        "ready": all(item["state"] == "ok" for item in datasets),
    }


def _dataset_state(path: Path, expected_sha256: str) -> str:
    """Classify one dataset file for ``dataset_status``."""
    try:
        info = stat_or_none(path)
    except OSError:
        return "unreadable"
    if info is None:
        return "missing"
    if not stat.S_ISREG(info.st_mode):
        return "not a regular file"
    if info.st_size > geo_loader.MAX_DATASET_BYTES:
        # Hashing it would be slow and the loader refuses it anyway.
        return "too large"
    try:
        matches = sha256_file(path) == expected_sha256
    except OSError:
        return "unreadable"
    return "ok" if matches else "checksum mismatch"


def _is_present(path: Path, label: str) -> bool:
    """True for a regular file. A path that cannot be checked is an error."""
    try:
        info = stat_or_none(path)
    except OSError as exc:
        raise GeoDataError(f"{label} cannot be read: {path}") from exc
    return info is not None and stat.S_ISREG(info.st_mode)


def _fetch_command(lock_path: Path | None, data_dir: Path | None) -> str:
    """The fetch that fills the location a load was asked to read."""
    command = "python -m scalvs_metatron fetch"
    if lock_path is not None:
        command += f" --lock {shlex.quote(str(lock_path))}"
    if data_dir is not None:
        command += f" --dest {shlex.quote(str(data_dir))}"
    return command


def load_configured_dataset(
    lock_path: Path | None = None, data_dir: Path | None = None
) -> GeoDataset:
    """Load the pinned datasets after their checksums match the lockfile."""
    hint = _fetch_command(lock_path, data_dir)
    lock_path = geo_lock_path(lock_path)
    if not _is_present(lock_path, "geo lockfile"):
        raise GeoDataError(f"geo lockfile not found: {lock_path}")
    lock = load_lock(lock_path)
    expected = {entry["save_as"]: entry["sha256"] for entry in lock["datasets"]}
    data_dir = geo_data_dir(data_dir)
    payloads = []
    digests = []
    for name in ("geoip.dat", "geosite.dat"):
        path = data_dir / name
        if not _is_present(path, f"geo dataset {name}"):
            raise GeoDataError(
                f"geo dataset {name} is not in {data_dir}. "
                f"Run: {hint}"
            )
        # Hash and parse the same bytes: reading the file a second time could
        # pick up content that was swapped in after the check.
        payload = read_dataset_bytes(path)
        digest = hashlib.sha256(payload).hexdigest()
        if digest != expected.get(name):
            raise GeoChecksumError(
                f"checksum mismatch for {name}: file {digest} does not match "
                f"lockfile {expected.get(name)}. Refusing to load."
            )
        payloads.append(payload)
        digests.append(digest)
    key = (digests[0], digests[1])
    cached = _CACHE.get(key)
    if cached is not None:
        return cached
    dataset = GeoDataset.from_bytes(*payloads)
    _CACHE.clear()
    _CACHE[key] = dataset
    if dataset.skipped_rules:
        logger.warning(
            "geo dataset skipped %s rules that could not be indexed",
            dataset.skipped_rules,
        )
    return dataset


def _value(record: Mapping | None, explicit: str | None, key: str) -> str | None:
    if explicit is not None:
        return explicit
    if record is None:
        return None
    value = record.get(key)
    if value is None:
        return None
    # str() of a list or number would look like a lookup that matched nothing.
    if not isinstance(value, (str, ipaddress.IPv4Address, ipaddress.IPv6Address)):
        raise GeoDataError(f"{key} must be a string")
    return str(value)


def annotate(
    record: Mapping,
    *,
    ip: str | None = None,
    domain: str | None = None,
    config_path=None,
    flag: bool | None = None,
    dataset: GeoDataset | None = None,
):
    """Return ``record`` unchanged when geo routing is off.

    When it is on, return a copy with ``geo.countries`` and ``geo.categories``
    and write one log line.
    """
    if not is_geo_enabled(config_path=config_path, flag=flag):
        return record
    active = dataset if dataset is not None else load_configured_dataset()
    ip_value = _value(record, ip, "ip")
    domain_value = _value(record, domain, "domain")
    countries = active.lookup_ip(ip_value) if ip_value else []
    categories = active.lookup_domain(domain_value) if domain_value else []
    annotated = dict(record)
    annotated["geo"] = {"countries": countries, "categories": categories}
    logger.info(
        "geo annotation countries=%s categories=%s",
        ",".join(countries) if countries else "-",
        ",".join(categories) if categories else "-",
    )
    return annotated


def policy_decision(
    record: Mapping | None = None,
    *,
    ip: str | None = None,
    domain: str | None = None,
    config_path=None,
    flag: bool | None = None,
    dataset: GeoDataset | None = None,
) -> dict:
    """Cyber policy decision. Off keeps the default route and adds nothing."""
    if not is_geo_enabled(config_path=config_path, flag=flag):
        return {"route": "default"}
    annotated = annotate(
        {},
        ip=_value(record, ip, "ip"),
        domain=_value(record, domain, "domain"),
        config_path=config_path,
        flag=True,
        dataset=dataset,
    )
    return {"route": "default", "geo": annotated["geo"]}
