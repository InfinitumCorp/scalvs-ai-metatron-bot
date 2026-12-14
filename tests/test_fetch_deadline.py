"""A download that trickles in must hit an overall deadline. No network access."""

from __future__ import annotations

import http.client
import io
import time
import unittest
from contextlib import redirect_stderr
from pathlib import Path
from tempfile import TemporaryDirectory

from scalvs_metatron.geo_fetch import GeoFetchError, UrlTransport

URL = "https://github.com/v2fly/geoip/releases/download/t/geoip.dat"


class DripStream(io.RawIOBase):
    """Headers arrive at once; then one byte per read, never a socket timeout."""

    def __init__(self, head: bytes, body: bytes) -> None:
        self._head = io.BytesIO(head)
        self._body = io.BytesIO(body)

    def readable(self) -> bool:
        return True

    def readinto(self, buffer) -> int:
        count = self._head.readinto(buffer)
        if count:
            return count
        time.sleep(0.005)
        return self._body.readinto(memoryview(buffer)[:1])


def _response(header: str, body: bytes) -> http.client.HTTPResponse:
    stream = DripStream(f"HTTP/1.1 200 OK\r\n{header}\r\n\r\n".encode(), body)

    class Socket:
        def makefile(self, mode):
            return io.BufferedReader(stream)

    response = http.client.HTTPResponse(Socket())
    response.begin()
    response.geturl = lambda: URL
    return response


def _sized() -> http.client.HTTPResponse:
    return _response("Content-Length: 200", b"a" * 200)


def _chunked() -> http.client.HTTPResponse:
    return _response("Transfer-Encoding: chunked", b"c8\r\n" + b"a" * 200 + b"\r\n0\r\n\r\n")


class Opener:
    def __init__(self, make) -> None:
        self.make = make
        self.calls = 0

    def open(self, request, timeout=None):
        self.calls += 1
        return self.make()


def _transport(make, seconds: float) -> tuple[UrlTransport, Opener]:
    transport = UrlTransport(retry_delays=(0, 0))
    transport._download_seconds = seconds
    transport._text_seconds = seconds
    opener = Opener(make)
    transport._opener = opener
    return transport, opener


class DeadlineTest(unittest.TestCase):
    def test_trickling_download_is_stopped_and_not_retried(self) -> None:
        for make in (_sized, _chunked):
            transport, opener = _transport(make, 0.05)
            with self.subTest(make=make.__name__), TemporaryDirectory() as tmp:
                with redirect_stderr(io.StringIO()):
                    with self.assertRaisesRegex(GeoFetchError, "took longer than"):
                        transport.download(URL, Path(tmp) / "out")
                self.assertEqual(opener.calls, 1)

    def test_trickling_checksum_text_is_stopped_and_not_retried(self) -> None:
        for make in (_sized, _chunked):
            transport, opener = _transport(make, 0.05)
            with self.subTest(make=make.__name__), redirect_stderr(io.StringIO()):
                with self.assertRaisesRegex(GeoFetchError, "took longer than"):
                    transport.read_text(URL)
                self.assertEqual(opener.calls, 1)

    def test_slow_download_within_the_deadline_is_complete(self) -> None:
        for make in (_sized, _chunked):
            transport, _ = _transport(make, 60)
            with self.subTest(make=make.__name__), TemporaryDirectory() as tmp:
                dest = Path(tmp) / "out"
                transport.download(URL, dest)
                self.assertEqual(dest.read_bytes(), b"a" * 200)
                self.assertEqual(transport.read_text(URL), "a" * 200)


if __name__ == "__main__":
    unittest.main()
