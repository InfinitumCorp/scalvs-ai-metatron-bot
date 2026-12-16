"""Paths for the saved toggle, the geo lockfile, and the downloaded datasets."""

from __future__ import annotations

import argparse
import errno
import os
import time
from collections.abc import Callable
from pathlib import Path
from typing import TypeVar


_PACKAGE_DIR = Path(__file__).resolve().parent
_LOCKED_READ_TIMEOUT_SECONDS = 2.0
_T = TypeVar("_T")


def path_text(value: str) -> str:
    """argparse type for a path option: refuse an empty value.

    An empty value, typically from an unset shell variable, must not fall
    back to the default: `--config ""` would rewrite the user's own settings.
    """
    if not value:
        raise argparse.ArgumentTypeError("path must not be empty")
    return value


def path_argument(value: str) -> Path:
    # Path("") is ".", so check before converting.
    return Path(path_text(value))


def retry_while_locked(read: Callable[[], _T]) -> _T:
    """Run ``read``, retrying briefly on PermissionError.

    On Windows, opening a file fails that way while another process is
    replacing it, as a concurrent fetch does with a dataset. A file that is
    still unreadable after the timeout raises as usual.
    """
    deadline = time.monotonic() + _LOCKED_READ_TIMEOUT_SECONDS
    while True:
        try:
            return read()
        except PermissionError:
            if time.monotonic() >= deadline:
                raise
            time.sleep(0.05)


# Errors that mean nothing is there to read.
_ABSENT_ERRNOS = (errno.ENOENT, errno.ENOTDIR, errno.ELOOP, errno.EBADF)


def stat_or_none(path: Path) -> os.stat_result | None:
    """Stat ``path``, returning None when nothing is there.

    Any other failure, such as a directory that may not be searched, raises
    OSError. ``Path.is_file`` differs between Python versions there: it raises
    before 3.14 and answers False from 3.14, which would read an unusable
    file as an absent one.
    """
    try:
        return path.stat()
    except OSError as exc:
        if exc.errno in _ABSENT_ERRNOS:
            return None
        raise
    except ValueError:
        return None  # e.g. an embedded null byte: no such file can exist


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


class HomeDirectoryError(ValueError):
    """A default location is needed and there is no home directory."""


def _xdg_base(variable: str, fallback: tuple[str, ...], instead: str) -> Path:
    """Return an XDG base directory, ignoring a relative value.

    The XDG Base Directory spec says a relative path in these variables is
    invalid and must be ignored; using it would tie the settings or dataset
    location to whatever directory the command happens to run from.

    The home directory is looked up only for the fallback: a container user
    with no passwd entry and no HOME has none, and must still be able to use
    the variable. ``instead`` names the other way out in the error.
    """
    value = os.environ.get(variable)
    if value and os.path.isabs(value):
        return Path(value)
    try:
        home = Path.home()
    except RuntimeError as exc:
        raise HomeDirectoryError(
            f"no home directory: set HOME, set {variable} to an absolute path, "
            f"or {instead}"
        ) from exc
    return home.joinpath(*fallback)


def settings_path(explicit: Path | str | None = None) -> Path:
    if explicit:
        return Path(explicit)
    override = os.environ.get("SCALVS_METATRON_CONFIG")
    if override:
        return Path(override)
    base = _xdg_base(
        "XDG_CONFIG_HOME", (".config",), "give --config or SCALVS_METATRON_CONFIG"
    )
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
    base = _xdg_base(
        "XDG_DATA_HOME", (".local", "share"), "give --dest or SCALVS_GEO_DATA_DIR"
    )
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
