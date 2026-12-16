"""Download pinned v2fly geo datasets and refuse a checksum mismatch.

The binaries are written under the gitignored data directory. This module
never accepts Loyalsoldier or sing-box URLs.
"""

from __future__ import annotations

import argparse
import errno
import hashlib
import http.client
import io
import json
import os
import re
import ssl
import stat
import sys
import time
import urllib.error
import urllib.request
import uuid
from contextvars import ContextVar
from datetime import timezone
from email.utils import parsedate_to_datetime
from pathlib import Path

from scalvs_metatron.geo_loader import MAX_DATASET_BYTES
from scalvs_metatron.paths import (
    HomeDirectoryError,
    geo_data_dir,
    geo_lock_path,
    path_argument,
    retry_while_locked,
    stat_or_none,
)

_RELEASE_URL = re.compile(
    r"^https://github\.com/v2fly/(?P<repo>geoip|domain-list-community)"
    r"/releases/download/(?P<tag>[A-Za-z0-9._-]+)/(?P<asset>[A-Za-z0-9._-]+)$"
)
_ALLOWED = {
    ("v2fly/geoip", "geoip.dat", "geoip.dat"),
    ("v2fly/domain-list-community", "dlc.dat", "geosite.dat"),
}
_FORBIDDEN = ("loyalsoldier", "sing-box", "singbox")
_REDIRECT_HOSTS = {
    "release-assets.githubusercontent.com",
    "objects.githubusercontent.com",
    "github-releases.githubusercontent.com",
}
_MAX_DATASET_BYTES = MAX_DATASET_BYTES
# The lockfile lists two datasets; a much larger file is not a real lockfile.
_MAX_LOCK_BYTES = 1024 * 1024
_MAX_SUM_BYTES = 4096
_USER_AGENT = "scalvs-metatron-geo-fetch"
_REPLACE_TIMEOUT_SECONDS = 10.0
_RETRY_DELAYS_SECONDS = (2.0, 5.0)
# The longest wait a Retry-After header can ask for before fetch gives up.
_MAX_RETRY_AFTER_SECONDS = 120.0
# The socket timeout only catches silence; these bound a server that trickles.
# 30 minutes still lets a dataset at the size cap arrive at about 37 KiB/s.
_DOWNLOAD_DEADLINE_SECONDS = 30 * 60.0
_TEXT_DEADLINE_SECONDS = 120.0
# Exactly the staging names fetch_datasets creates; nothing else is removed.
_STAGING_NAME = re.compile(r"\.(?:geoip|geosite)\.dat\.[0-9]+\.[0-9a-f]{32}\.partial")
# A download in progress keeps its file's mtime fresh (the socket times out
# after minutes of silence), so a day-old staging file has no writer left.
_STALE_STAGING_SECONDS = 24 * 60 * 60


def _transient_replace_error(exc: OSError) -> bool:
    """Windows sharing violations / transient locks on os.replace."""
    return exc.errno in (errno.EACCES, errno.EPERM) or "WinError 5" in str(exc)


def replace_with_retry(source: Path, target: Path, timeout: float = _REPLACE_TIMEOUT_SECONDS) -> None:
    """os.replace with a bounded retry for readers in the target's window.

    Another process that holds ``target`` open without FILE_SHARE_DELETE
    (for example a concurrent fetcher hashing its existing copy) makes the
    swap fail with PermissionError/WinError 5 for as long as that handle
    lives. The handle is closed in a moment, so retry briefly instead of
    failing a fully verified download.
    """
    deadline = time.monotonic() + timeout
    while True:
        try:
            source.replace(target)
            return
        except OSError as exc:
            if not _transient_replace_error(exc) or time.monotonic() >= deadline:
                raise
            time.sleep(0.05)


class GeoFetchError(RuntimeError):
    """The datasets could not be fetched."""


class GeoChecksumError(GeoFetchError):
    """An official sum or a downloaded file did not match the lockfile."""


def _is_transient(exc: BaseException | None) -> bool:
    """True for network failures that another attempt could get past."""
    if isinstance(exc, urllib.error.HTTPError):
        return exc.code == 429 or exc.code >= 500
    if isinstance(exc, urllib.error.URLError):
        # A certificate failure will not fix itself, and must stay loud.
        return not isinstance(exc.reason, ssl.SSLCertVerificationError)
    return isinstance(exc, (TimeoutError, ConnectionError, http.client.HTTPException))


def _retry_after_seconds(exc: BaseException | None) -> float | None:
    """Return the wait an HTTP error asked for, or None when it named none.

    Retry-After is either a number of seconds or an HTTP date. An unreadable
    value counts as absent, so the usual delay applies.
    """
    if not isinstance(exc, urllib.error.HTTPError) or exc.headers is None:
        return None
    value = str(exc.headers.get("Retry-After", "")).strip()
    if re.fullmatch(r"[0-9]+", value):
        return float(value)
    try:
        when = parsedate_to_datetime(value)
        if when.tzinfo is None:
            when = when.replace(tzinfo=timezone.utc)
        return max(0.0, when.timestamp() - time.time())
    except (TypeError, ValueError, OverflowError):
        return None


def _require_complete(response, url: str) -> None:
    """Raise if the connection closed before Content-Length bytes arrived.

    ``HTTPResponse.read(n)`` returns an empty result in that case instead of
    raising, so the cut-off body would look like a checksum mismatch.
    """
    remaining = getattr(response, "length", None)
    if remaining:
        raise GeoFetchError(
            f"download interrupted for {_safe_url(url)}: {remaining} bytes missing"
        ) from http.client.IncompleteRead(b"", remaining)


class _Deadline:
    """Total time one attempt may take, redirects and headers included."""

    def __init__(self, url: str, seconds: float) -> None:
        self.url = url
        self.seconds = seconds
        self.expires = time.monotonic() + seconds

    def check(self) -> None:
        # No cause on the error, so it is not retried.
        if time.monotonic() > self.expires:
            raise GeoFetchError(
                f"download took longer than {self.seconds:g}s for {_safe_url(self.url)}"
            )


# The running attempt's deadline, for responses that urllib creates itself.
_ATTEMPT: ContextVar[_Deadline | None] = ContextVar("_ATTEMPT", default=None)


class _DeadlineRaw(io.RawIOBase):
    """Checks the clock before every receive from the socket."""

    def __init__(self, raw, deadline: _Deadline) -> None:
        self._raw = raw
        self._deadline = deadline

    def readable(self) -> bool:
        return True

    def readinto(self, buffer):
        self._deadline.check()
        return self._raw.readinto(buffer)

    def close(self) -> None:
        try:
            self._raw.close()
        finally:
            super().close()


class _DeadlineResponse(http.client.HTTPResponse):
    """A server can trickle the headers too, so bound every read, not the body.

    One ``readline`` or ``read1`` may receive many times; wrapping the socket
    reader is the only place that sees each of them.
    """

    def __init__(self, sock, *args, **kwargs) -> None:
        super().__init__(sock, *args, **kwargs)
        deadline = _ATTEMPT.get()
        if deadline is not None:
            self.fp = io.BufferedReader(_DeadlineRaw(self.fp.detach(), deadline))


class _DeadlineConnection(http.client.HTTPSConnection):
    response_class = _DeadlineResponse


class _DeadlineHTTPSHandler(urllib.request.HTTPSHandler):
    def https_open(self, req):
        # No context argument: the default one verifies certificate and host.
        return self.do_open(_DeadlineConnection, req)


def _body_chunks(response, size: int, deadline: _Deadline):
    """Yield the body as it arrives, giving up at the deadline.

    ``read(n)`` waits until ``n`` bytes are in, so a trickling server would
    never let the clock be checked; ``read1`` returns what one receive gave.
    """
    while True:
        chunk = response.read1(size)
        if not chunk:
            return
        yield chunk
        deadline.check()


def discard_stream(stream) -> None:
    """Send a stream that cannot be written to the null device.

    What it still buffers would otherwise fail again in the interpreter's exit
    flush, which prints a traceback and replaces the exit code with 120.
    """
    try:
        devnull = os.open(os.devnull, os.O_WRONLY)
        os.dup2(devnull, stream.fileno())
        os.close(devnull)
    except (AttributeError, OSError, ValueError):
        pass


def warn(line: str) -> None:
    """Print one diagnostic. An unwritable stderr must not change the outcome."""
    try:
        print(line, file=sys.stderr, flush=True)
    except OSError:
        discard_stream(sys.stderr)


def _report(line: str) -> None:
    """Print one progress line. An unwritable stdout must not stop the fetch.

    With ``fetch | head -1`` the reader leaves after the first dataset, and a
    redirected log can fill its disk; the second dataset still has to be
    downloaded and verified.
    """
    try:
        print(line, flush=True)
    except OSError as exc:
        # Later lines and the interpreter's exit flush go nowhere instead.
        discard_stream(sys.stdout)
        # Windows reports a closed pipe as EINVAL. That one is deliberate.
        if not (isinstance(exc, BrokenPipeError) or exc.errno == errno.EINVAL):
            warn(f"warning: progress output could not be written: {exc}")


def discard_closed_stderr() -> None:
    """Send diagnostics nowhere when the process started without stderr.

    With ``2>&-`` Python sets sys.stderr to None, and ``print(file=None)``
    writes to stdout, which would mix error text into the results.
    """
    if sys.stderr is None:
        sys.stderr = open(os.devnull, "w", encoding="utf-8", errors="backslashreplace")


def sha256_file(path: Path) -> str:
    def read() -> str:
        digest = hashlib.sha256()
        with path.open("rb") as handle:
            for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                digest.update(chunk)
        return digest.hexdigest()

    return retry_while_locked(read)


def _flush_to_disk(path: Path) -> None:
    """fsync a finished download so the rename cannot outlive its contents.

    Without it, a power cut after the rename can leave a truncated or empty
    dataset where a complete one (old or new) should be.
    """

    def flush() -> None:
        # Windows only flushes a handle that is open for writing.
        with path.open("r+b") as handle:
            os.fsync(handle.fileno())

    retry_while_locked(flush)


def _remove_stale_staging(dest_dir: Path) -> None:
    """Delete staging files left by a fetch that was killed outright.

    Ctrl-C and errors clean up after themselves, but SIGKILL, SIGTERM or a
    power cut cannot, and every such run would leave another dataset-sized
    file behind. Best effort: a failure here must not stop the fetch.
    """
    cutoff = time.time() - _STALE_STAGING_SECONDS
    try:
        candidates = [p for p in dest_dir.iterdir() if _STAGING_NAME.fullmatch(p.name)]
    except OSError:
        return
    for path in candidates:
        try:
            info = path.lstat()
            if stat.S_ISREG(info.st_mode) and info.st_mtime < cutoff:
                path.unlink()
        except OSError:
            continue


def _safe_url(url: str) -> str:
    from urllib.parse import urlsplit, urlunsplit

    parts = urlsplit(url)
    return urlunsplit((parts.scheme, parts.netloc, parts.path, "", ""))


def _forbidden_name(value: str) -> str | None:
    lowered = value.lower()
    for name in _FORBIDDEN:
        if name in lowered:
            return name
    return None


def _split_https(url: str):
    from urllib.parse import urlsplit

    try:
        parts = urlsplit(url)
    except ValueError as exc:
        # urlsplit rejects malformed IPv6 brackets; do not echo the raw URL.
        raise GeoFetchError("refusing a malformed URL") from exc
    if parts.scheme != "https" or not parts.hostname:
        raise GeoFetchError(f"refusing non-https URL {_safe_url(url)}")
    if parts.username or parts.password:
        raise GeoFetchError("refusing a URL that contains credentials")
    return parts


def validate_entry(entry: dict) -> None:
    """Reject anything other than the two pinned v2fly release assets."""
    required = (
        "name",
        "source",
        "tag",
        "asset",
        "url",
        "sha256_url",
        "sha256",
        "license",
        "save_as",
    )
    missing = [key for key in required if key not in entry]
    if missing:
        raise GeoFetchError(f"lockfile entry is missing {', '.join(missing)}")
    non_text = [key for key in required if not isinstance(entry[key], str)]
    if non_text:
        raise GeoFetchError(f"lockfile entry fields must be strings: {', '.join(non_text)}")
    for key in ("name", "source", "tag", "asset", "url", "sha256_url", "save_as"):
        found = _forbidden_name(str(entry[key]))
        if found:
            raise GeoFetchError(f"refusing dataset that names {found}")
    pair = (entry["source"], entry["asset"], entry["save_as"])
    if pair not in _ALLOWED:
        raise GeoFetchError(
            "refusing dataset "
            f"{entry.get('source')} asset {entry.get('asset')} "
            f"saved as {entry.get('save_as')}"
        )
    digest = str(entry["sha256"]).lower()
    if not re.fullmatch(r"[0-9a-f]{64}", digest):
        raise GeoFetchError("lockfile sha256 must be 64 hex characters")
    entry["sha256"] = digest
    match = _RELEASE_URL.fullmatch(str(entry["url"]))
    if not match:
        raise GeoFetchError(f"refusing URL {_safe_url(str(entry['url']))}")
    repo = entry["source"].split("/", 1)[1]
    if match.group("repo") != repo or match.group("tag") != entry["tag"]:
        raise GeoFetchError("release URL does not match the lockfile source and tag")
    if match.group("asset") != entry["asset"]:
        raise GeoFetchError("release URL asset does not match the lockfile")
    if entry["sha256_url"] != entry["url"] + ".sha256sum":
        raise GeoFetchError("sha256 URL must be the official asset name plus .sha256sum")
    _split_https(entry["url"])
    _split_https(entry["sha256_url"])


def load_lock(path: Path) -> dict:
    try:
        with path.open("rb") as handle:
            raw = handle.read(_MAX_LOCK_BYTES + 1)
    except FileNotFoundError as exc:
        raise GeoFetchError(f"geo lockfile not found: {path}") from exc
    except OSError as exc:
        raise GeoFetchError(f"geo lockfile cannot be read: {path}") from exc
    if len(raw) > _MAX_LOCK_BYTES:
        raise GeoFetchError(
            f"geo lockfile is larger than {_MAX_LOCK_BYTES} bytes: {path}"
        )
    try:
        data = json.loads(raw.decode("utf-8-sig"))
    except UnicodeDecodeError as exc:
        raise GeoFetchError(f"geo lockfile is not valid UTF-8: {path}") from exc
    except (ValueError, RecursionError) as exc:
        # Also covers oversized integers and very deep nesting.
        raise GeoFetchError(f"geo lockfile is not valid JSON: {path}") from exc
    if not isinstance(data, dict) or not isinstance(data.get("datasets"), list):
        raise GeoFetchError("geo lockfile must contain a datasets list")
    if not data["datasets"]:
        raise GeoFetchError("geo lockfile does not list any datasets")
    for entry in data["datasets"]:
        if not isinstance(entry, dict):
            raise GeoFetchError("geo lockfile dataset entry must be an object")
        validate_entry(entry)
    saves = [entry["save_as"] for entry in data["datasets"]]
    if saves != ["geoip.dat", "geosite.dat"]:
        raise GeoFetchError("lockfile must list geoip.dat and then geosite.dat")
    return data


def parse_sha256sum(text: str, asset_name: str) -> str:
    """Return the digest for ``asset_name`` from a coreutils .sha256sum file."""
    found: str | None = None
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        parts = line.split()
        if len(parts) < 2:
            raise GeoChecksumError(f"unrecognized sha256sum line for {asset_name}")
        digest, name = parts[0], parts[-1].lstrip("*")
        if name != asset_name:
            continue
        if not re.fullmatch(r"[0-9a-fA-F]{64}", digest):
            raise GeoChecksumError(f"official sha256sum for {asset_name} is not 64 hex characters")
        lowered = digest.lower()
        if found is not None and found != lowered:
            raise GeoChecksumError(f"official sha256sum lists conflicting hashes for {asset_name}")
        found = lowered
    if found is None:
        raise GeoChecksumError(f"official sha256sum has no entry for {asset_name}")
    return found


def validate_redirect(url: str) -> None:
    parts = _split_https(url)
    host = parts.hostname.lower().rstrip(".")
    if host in _REDIRECT_HOSTS or host == "github.com":
        return
    raise GeoFetchError(f"refusing redirect to {_safe_url(url)}")


class _GuardRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        validate_redirect(newurl)
        request = super().redirect_request(req, fp, code, msg, headers, newurl)
        # urllib reads the whole redirect body into memory before following,
        # with no size limit. Nothing uses it, so drop it unread.
        fp.close()
        return request


class UrlTransport:
    """HTTPS transport that only follows GitHub release asset hosts."""

    _retry_delays: tuple[float, ...] = _RETRY_DELAYS_SECONDS
    _download_seconds: float = _DOWNLOAD_DEADLINE_SECONDS
    _text_seconds: float = _TEXT_DEADLINE_SECONDS

    def __init__(self, retry_delays: tuple[float, ...] | None = None) -> None:
        self._opener = urllib.request.build_opener(_GuardRedirect, _DeadlineHTTPSHandler)
        if retry_delays is not None:
            self._retry_delays = retry_delays

    def _with_retry(self, operation, url: str):
        for delay in self._retry_delays:
            try:
                return operation()
            except GeoFetchError as exc:
                if not _is_transient(exc.__cause__):
                    raise
                asked = _retry_after_seconds(exc.__cause__)
                if asked is not None:
                    # Retrying sooner than asked only prolongs a rate limit.
                    if asked > _MAX_RETRY_AFTER_SECONDS:
                        raise GeoFetchError(
                            f"{exc} (server asked to wait {asked:.0f}s; "
                            "run fetch again later)"
                        ) from exc.__cause__
                    delay = max(delay, asked)
                print(
                    f"retrying {_safe_url(url)} in {delay:g}s after: {exc.__cause__}",
                    file=sys.stderr,
                )
                time.sleep(delay)
        return operation()

    def _within(self, seconds: float, url: str, operation):
        deadline = _Deadline(url, seconds)
        token = _ATTEMPT.set(deadline)
        try:
            return operation(deadline)
        finally:
            _ATTEMPT.reset(token)

    def read_text(self, url: str) -> str:
        data = self._with_retry(
            lambda: self._within(
                self._text_seconds, url, lambda d: self._read(url, _MAX_SUM_BYTES, d)
            ),
            url,
        )
        try:
            return data.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise GeoFetchError(f"sha256sum asset is not UTF-8: {_safe_url(url)}") from exc

    def download(self, url: str, dest: Path) -> None:
        self._with_retry(
            lambda: self._within(
                self._download_seconds, url, lambda d: self._download_once(url, dest, d)
            ),
            url,
        )

    def _download_once(self, url: str, dest: Path, deadline: _Deadline) -> None:
        request = urllib.request.Request(url, headers={"User-Agent": _USER_AGENT})
        try:
            response = self._opener.open(request, timeout=120)
        except GeoFetchError:
            raise
        except Exception as exc:
            raise GeoFetchError(f"download failed for {_safe_url(url)}: {exc}") from exc
        try:
            with response:
                validate_redirect(response.geturl())
                written = 0
                with dest.open("wb") as handle:
                    for chunk in _body_chunks(response, 1024 * 1024, deadline):
                        written += len(chunk)
                        if written > _MAX_DATASET_BYTES:
                            raise GeoFetchError(
                                f"download exceeded {_MAX_DATASET_BYTES} bytes for {_safe_url(url)}"
                            )
                        handle.write(chunk)
                _require_complete(response, url)
        except GeoFetchError:
            raise
        except OSError as exc:
            raise GeoFetchError(
                f"download could not be read or written for {_safe_url(url)}: {exc}"
            ) from exc
        except Exception as exc:
            raise GeoFetchError(
                f"download interrupted for {_safe_url(url)}: {exc}"
            ) from exc

    def _read(self, url: str, limit: int, deadline: _Deadline) -> bytes:
        request = urllib.request.Request(url, headers={"User-Agent": _USER_AGENT})
        try:
            response = self._opener.open(request, timeout=60)
        except GeoFetchError:
            raise
        except Exception as exc:
            raise GeoFetchError(f"download failed for {_safe_url(url)}: {exc}") from exc
        try:
            with response:
                validate_redirect(response.geturl())
                data = bytearray()
                for chunk in _body_chunks(response, limit + 1, deadline):
                    data += chunk
                    if len(data) > limit:
                        break
                if len(data) <= limit:
                    _require_complete(response, url)
        except GeoFetchError:
            raise
        except Exception as exc:
            raise GeoFetchError(
                f"response read failed for {_safe_url(url)}: {exc}"
            ) from exc
        if len(data) > limit:
            raise GeoFetchError(f"response exceeded {limit} bytes for {_safe_url(url)}")
        return bytes(data)


def fetch_datasets(
    lock_path: Path,
    dest_dir: Path,
    transport: UrlTransport | None = None,
) -> list[Path]:
    """Download datasets. Raise GeoChecksumError and stop on a mismatch."""
    client = transport or UrlTransport()
    lock = load_lock(lock_path)
    try:
        dest_dir.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise GeoFetchError(f"destination directory cannot be created: {dest_dir}") from exc
    _remove_stale_staging(dest_dir)
    written: list[Path] = []
    for entry in lock["datasets"]:
        official_text = client.read_text(entry["sha256_url"])
        official = parse_sha256sum(official_text, entry["asset"])
        expected = entry["sha256"]
        save_as = entry["save_as"]
        if official != expected:
            raise GeoChecksumError(
                f"checksum mismatch for {save_as}: official .sha256sum {official} "
                f"does not match lockfile {expected}. stopped before writing."
            )
        target = dest_dir / save_as
        existing_digest: str | None = None
        try:
            info = stat_or_none(target)
            if info is not None and stat.S_ISREG(info.st_mode):
                existing_digest = sha256_file(target)
        except OSError as exc:
            raise GeoFetchError(f"existing {save_as} cannot be read: {exc}") from exc
        # The rename below would destroy a device node or FIFO (as root, even
        # /dev/null). A directory makes the rename itself fail.
        if info is not None and not (
            stat.S_ISREG(info.st_mode) or stat.S_ISDIR(info.st_mode)
        ):
            raise GeoFetchError(
                f"{save_as} is not a regular file and was left alone: {target}"
            )
        if existing_digest == expected:
            _report(f"verified existing {save_as} sha256 {expected} ({entry['asset']} {entry['tag']})")
            written.append(target)
            continue
        # A per-writer staging name keeps two concurrent fetch processes from
        # truncating or replacing each other's partial download.
        partial = dest_dir / f".{save_as}.{os.getpid()}.{uuid.uuid4().hex}.partial"
        try:
            try:
                client.download(entry["url"], partial)
            except OSError as exc:
                raise GeoFetchError(
                    f"download could not be written for {_safe_url(entry['url'])}: {exc}"
                ) from exc
            try:
                actual = sha256_file(partial)
            except OSError as exc:
                raise GeoFetchError(f"downloaded {save_as} cannot be read: {exc}") from exc
            if actual != expected:
                raise GeoChecksumError(
                    f"checksum mismatch for {save_as}: downloaded sha256 {actual} "
                    f"does not match expected {expected}. partial file removed."
                )
            try:
                _flush_to_disk(partial)
            except OSError as exc:
                raise GeoFetchError(
                    f"downloaded {save_as} cannot be saved to disk: {exc}"
                ) from exc
            try:
                replace_with_retry(partial, target)
            except OSError as exc:
                raise GeoFetchError(
                    f"{save_as} cannot be put in place at {target}: {exc}"
                ) from exc
        except BaseException:
            # Includes Ctrl-C, so an interrupted fetch leaves no partial file.
            # Best effort: never let cleanup mask the original error.
            try:
                partial.unlink(missing_ok=True)
            except OSError:
                pass
            raise
        _report(f"verified {save_as} sha256 {expected} ({entry['asset']} {entry['tag']})")
        written.append(target)
    return written


def main(
    argv: list[str] | None = None,
    transport: UrlTransport | None = None,
) -> int:
    discard_closed_stderr()
    parser = argparse.ArgumentParser(
        prog="fetch_geo_data",
        description=(
            "Download pinned v2fly geoip.dat and geosite.dat into the gitignored "
            "data directory. Official .sha256sum assets are checked first."
        ),
    )
    # Defaults are resolved after parsing: a given --dest and --help must work
    # where there is no default location.
    parser.add_argument("--lock", type=path_argument)
    parser.add_argument("--dest", type=path_argument)
    args = parser.parse_args(argv)
    try:
        fetch_datasets(
            args.lock or geo_lock_path(),
            args.dest or geo_data_dir(),
            transport=transport,
        )
    except (GeoFetchError, HomeDirectoryError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("interrupted", file=sys.stderr)
        return 130
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
