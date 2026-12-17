"""Persisted product settings.

Geo routing is off unless the saved toggle, the process environment, or a
one-shot flag turns it on. The saved value lives in a JSON settings file.
"""

from __future__ import annotations

import json
import os
import stat
import time
import uuid
from contextlib import contextmanager
from pathlib import Path

from scalvs_metatron.paths import settings_path, stat_or_none

ENV_GEO_ENABLED = "INFINITUM_GEO_ENABLED"
_TRUTHY = {"1", "true", "yes", "on"}
_FALSY = {"0", "false", "no", "off"}
_LOCK_TIMEOUT_SECONDS = 10.0


class SettingsError(ValueError):
    """The settings file or INFINITUM_GEO_ENABLED cannot be used."""


class _LockUnavailable(SettingsError):
    """No lock can be had at all, however long the wait.

    The sidecar lock file cannot be opened (e.g. a read-only directory), or
    the filesystem cannot lock files (e.g. NFS without a lock daemon).
    """


def env_geo_override() -> bool | None:
    """Return the process override, or None when the variable is unset.

    An empty value is treated as unset so a blank export keeps the default.
    """
    if ENV_GEO_ENABLED not in os.environ:
        return None
    raw = os.environ.get(ENV_GEO_ENABLED, "")
    if raw.strip() == "":
        return None
    value = raw.strip().lower()
    if value in _TRUTHY:
        return True
    if value in _FALSY:
        return False
    raise SettingsError(
        f"{ENV_GEO_ENABLED} must be on or off (got {raw!r})"
    )


@contextmanager
def _settings_lock(target: Path):
    """Serialize concurrent writers on one settings file with a bounded wait.

    On Windows, another process holding the settings file open without
    FILE_SHARE_DELETE makes ``os.replace`` fail with PermissionError, and
    reading while a writer replaces the file fails the same way; the same
    kind of sharing violation appears between processes elsewhere. An
    advisory exclusive lock (msvcrt.locking on Windows, fcntl.flock
    elsewhere) over a sidecar ``<name>.lock`` file closes that window. A
    process that cannot take the lock within ``_LOCK_TIMEOUT_SECONDS``
    raises instead of blocking forever behind a hung owner.
    """

    import errno

    lock_path = target.with_name(target.name + ".lock")
    handle = None
    try:
        try:
            handle = open(lock_path, "a+b")
        except OSError as exc:
            raise _LockUnavailable(f"settings file cannot be written: {target}") from exc
        deadline = time.monotonic() + _LOCK_TIMEOUT_SECONDS
        while True:
            try:
                if os.name == "nt":
                    import msvcrt

                    msvcrt.locking(handle.fileno(), msvcrt.LK_LOCK, 1)
                else:
                    import fcntl

                    # Non-blocking with our own bounded retry: a plain
                    # blocking LOCK_EX would wait forever if another process
                    # hangs while holding the lock, and _LOCK_TIMEOUT_SECONDS
                    # promises a bounded wait on every platform.
                    fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError as exc:
                # msvcrt LK_LOCK already retries for ~10 s internally, so an
                # error there is a genuine failure (or a dead owner): give up.
                if os.name == "nt":
                    busy = exc.errno in (errno.EACCES, errno.EDEADLOCK)
                else:
                    busy = exc.errno in (
                        getattr(errno, "EAGAIN", 11),
                        getattr(errno, "EWOULDBLOCK", 11),
                        errno.EACCES,
                    )
                if not busy:
                    raise _LockUnavailable(
                        f"settings file cannot be written: {target} "
                        f"(file locking failed: {exc.strerror})"
                    ) from exc
                if time.monotonic() >= deadline:
                    raise SettingsError(
                        f"settings file cannot be written: {target}"
                    ) from exc
                time.sleep(0.05)
        try:
            yield
        finally:
            try:
                if os.name == "nt":
                    import msvcrt

                    handle.seek(0)
                    msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    import fcntl

                    fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
            except OSError:
                pass  # best-effort unlock; the OS releases it at close
    finally:
        if handle is not None:
            handle.close()


# A settings file holds a handful of keys; anything larger is not ours and
# would only waste memory to parse.
_MAX_SETTINGS_BYTES = 1024 * 1024


def _settings_mode(target: Path) -> int | None:
    """Return the file mode of ``target``, or None when it does not exist."""
    try:
        info = stat_or_none(target)
    except OSError as exc:
        raise SettingsError(f"settings file cannot be read: {target}") from exc
    return None if info is None else info.st_mode


def _is_settings_file(target: Path) -> bool:
    mode = _settings_mode(target)
    return mode is not None and stat.S_ISREG(mode)


def _read_settings_unlocked(target: Path) -> dict:
    """Parse one settings file. Missing file yields an empty object."""
    if not _is_settings_file(target):
        return {}
    try:
        with target.open("rb") as handle:
            raw = handle.read(_MAX_SETTINGS_BYTES + 1)
    except FileNotFoundError:
        return {}  # vanished between the is_file() check and the open
    except OSError as exc:
        raise SettingsError(f"settings file cannot be read: {target}") from exc
    if len(raw) > _MAX_SETTINGS_BYTES:
        raise SettingsError(
            f"settings file is larger than {_MAX_SETTINGS_BYTES} bytes: {target}"
        )
    try:
        # utf-8-sig: Windows editors and PowerShell often prepend a BOM.
        data = json.loads(raw.decode("utf-8-sig"))
    except UnicodeDecodeError as exc:
        raise SettingsError(f"settings file is not valid UTF-8: {target}") from exc
    except (ValueError, RecursionError) as exc:
        # Also covers oversized integers and very deep nesting.
        raise SettingsError(f"settings file is not valid JSON: {target}") from exc
    if not isinstance(data, dict):
        raise SettingsError(f"settings file must be a JSON object: {target}")
    return data


def read_settings(path: Path | str | None = None) -> dict:
    """Return the raw settings object. Missing file yields an empty object.

    Reading holds the same cross-process lock as writing so a reader never
    observes the moment the writer swaps the file into place. When no lock can
    be had at all (read-only config directory, filesystem without locking),
    the settings are read without it rather than refused.
    """
    target = settings_path(path)
    mode = _settings_mode(target)
    if mode is not None and stat.S_ISDIR(mode):
        raise SettingsError(f"settings path is a directory, not a file: {target}")
    if mode is None or not stat.S_ISREG(mode):
        return {}
    try:
        with _settings_lock(target):
            # The file can disappear (or appear) while we wait for the lock;
            # the unlocked helper treats a vanished file as empty.
            return _read_settings_unlocked(target)
    except _LockUnavailable:
        return _read_settings_unlocked(target)


def saved_geo_routing(path: Path | str | None = None) -> bool:
    """Return the persisted geo-routing toggle. Missing key means off."""
    data = read_settings(path)
    if "geo_routing" not in data:
        return False
    value = data["geo_routing"]
    if not isinstance(value, bool):
        raise SettingsError("geo_routing must be a JSON boolean")
    return value


def geo_routing_source(
    *,
    config_path: Path | str | None = None,
    flag: bool | None = None,
) -> str:
    """Name the control that decides whether geo routing is effective."""
    if flag is not None:
        return "flag"
    if env_geo_override() is not None:
        return "environment"
    target = settings_path(config_path)
    if _is_settings_file(target) and "geo_routing" in read_settings(target):
        return "config"
    return "default"


def is_geo_enabled(
    *,
    config_path: Path | str | None = None,
    flag: bool | None = None,
) -> bool:
    """Effective geo-routing switch. Default is off.

    Precedence, highest first: process flag, INFINITUM_GEO_ENABLED, the
    persisted ``geo_routing`` value, then off.
    """
    if flag is not None:
        return bool(flag)
    override = env_geo_override()
    if override is not None:
        return override
    return saved_geo_routing(config_path)


def _write_private(path: Path, payload: str) -> None:
    """Create ``path`` readable by its owner only and flush it to disk.

    The settings object can hold other keys, so the file must never exist with
    wider permissions, not even before a later chmod. Without the fsync, a
    power cut after the rename can leave an empty settings file.
    """
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as handle:
        handle.write(payload)
        handle.flush()
        os.fsync(handle.fileno())


def set_geo_routing(enabled: bool, path: Path | str | None = None) -> Path:
    """Persist the geo-routing toggle and leave other keys in place."""
    if not isinstance(enabled, bool):
        raise SettingsError("geo_routing must be a boolean")
    target = settings_path(path)
    # The save renames a new file over the target, which would destroy a device
    # node or FIFO (as root, even /dev/null). Refuse before anything is created.
    mode = _settings_mode(target)
    if mode is not None and not stat.S_ISREG(mode):
        raise SettingsError(f"settings path is not a regular file: {target}")
    # Create the parent first: both the sidecar lock file and the settings
    # file live there. exist_ok keeps concurrent creators from failing.
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise SettingsError(f"settings file cannot be written: {target}") from exc
    with _settings_lock(target):
        data = _read_settings_unlocked(target)
        data["geo_routing"] = enabled
        try:
            payload = json.dumps(data, indent=2, sort_keys=True) + "\n"
        except RecursionError as exc:
            # Nesting can be shallow enough to parse but too deep to write.
            raise SettingsError(
                f"settings file is nested too deeply to rewrite: {target}"
            ) from exc
        # Indenting and \u escapes can grow a readable file past the read
        # limit, and every later command would then refuse it. The payload is
        # ASCII and written without newline translation: one byte a character.
        if len(payload) > _MAX_SETTINGS_BYTES:
            raise SettingsError(f"settings file is too large to rewrite: {target}")
        temporary = None
        try:
            # Replacing a symlink would turn it into a regular file and leave
            # the file it points at (e.g. in a dotfiles repo) stale.
            destination = (
                Path(os.path.realpath(target)) if target.is_symlink() else target
            )
            # A per-writer temporary name keeps two writers from staging to the
            # same file; the lock keeps readers out of the replace window.
            temporary = destination.with_name(
                f"{destination.name}.{os.getpid()}.{uuid.uuid4().hex}.tmp"
            )
            _write_private(temporary, payload)
            # The umask may have removed owner bits from the create mode.
            os.chmod(temporary, 0o600)
            temporary.replace(destination)
            os.chmod(destination, 0o600)
        except BaseException as exc:
            # Includes Ctrl-C, so an interrupted save leaves no temporary file.
            if temporary is not None:
                try:
                    temporary.unlink(missing_ok=True)
                except OSError:
                    pass
            if not isinstance(exc, OSError):
                raise
            raise SettingsError(f"settings file cannot be written: {target}") from exc
    return target


def describe_geo_routing(
    *,
    config_path: Path | str | None = None,
    flag: bool | None = None,
) -> dict[str, str | bool]:
    """User-visible toggle state."""
    target = settings_path(config_path)
    return {
        "geo_routing": saved_geo_routing(target),
        "effective": is_geo_enabled(config_path=target, flag=flag),
        "source": geo_routing_source(config_path=target, flag=flag),
        "config": str(target),
    }
