"""Paths for the saved toggle, the geo lockfile, and the downloaded datasets."""

from __future__ import annotations

import os
from pathlib import Path


_PACKAGE_DIR = Path(__file__).resolve().parent


def source_root() -> Path | None:
    """Return the product source root that holds data/geo.lock.json.

    ``SCALVS_METATRON_ROOT`` wins, then the checkout this package runs from.
    An installed package has no checkout and returns None. The working
    directory is deliberately not searched: a lockfile found there would
    decide which dataset hashes are trusted.
    """
    override = os.environ.get("SCALVS_METATRON_ROOT")
    if override:
        return Path(override)
    checkout = _PACKAGE_DIR.parent
    if (checkout / "data" / "geo.lock.json").is_file():
        return checkout
    return None


def settings_path(explicit: Path | str | None = None) -> Path:
    if explicit:
        return Path(explicit)
    override = os.environ.get("SCALVS_METATRON_CONFIG")
    if override:
        return Path(override)
    xdg = os.environ.get("XDG_CONFIG_HOME")
    base = Path(xdg) if xdg else Path.home() / ".config"
    return base / "scalvs-metatron" / "settings.json"


def geo_data_dir(explicit: Path | str | None = None) -> Path:
    if explicit:
        return Path(explicit)
    override = os.environ.get("SCALVS_GEO_DATA_DIR")
    if override:
        return Path(override)
    root = source_root()
    if root is not None:
        return root / "data" / "geo"
    xdg = os.environ.get("XDG_DATA_HOME")
    base = Path(xdg) if xdg else Path.home() / ".local" / "share"
    return base / "scalvs-metatron" / "geo"


def geo_lock_path(explicit: Path | str | None = None) -> Path:
    if explicit:
        return Path(explicit)
    override = os.environ.get("SCALVS_GEO_LOCKFILE")
    if override:
        return Path(override)
    root = source_root()
    if root is not None:
        return root / "data" / "geo.lock.json"
    # Installed package: use the copy of the pins that ships inside it.
    return _PACKAGE_DIR / "geo.lock.json"
