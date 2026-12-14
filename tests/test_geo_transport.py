"""Retry behavior of the HTTPS transport. No network access."""

from __future__ import annotations

import http.client
import io
import ssl
import unittest
import urllib.error
from contextlib import redirect_stderr
from pathlib import Path
from tempfile import TemporaryDirectory

from scalvs_metatron.geo_fetch import GeoFetchError, UrlTransport

URL = "https://github.com/v2fly/geoip/releases/download/t/geoip.dat"


class FakeResponse(io.BytesIO):
    def geturl(self) -> str:
        return URL


class StallingResponse(FakeResponse):
    """Delivers some bytes, then times out, like a stalled download."""

    def read(self, size: int = -1) -> bytes:
        if self.tell() == 0:
            return super().read(4)
        raise TimeoutError("The read operation timed out")

    read1 = read  # the transport reads bodies as they arrive


def _http_response(body: bytes, declared: int) -> http.client.HTTPResponse:
    """A real stdlib response whose connection closes after ``body``."""
    wire = f"HTTP/1.1 200 OK\r\nContent-Length: {declared}\r\n\r\n".encode() + body

    class Socket:
        def makefile(self, mode):
            return io.BytesIO(wire)

    response = http.client.HTTPResponse(Socket())
    response.begin()
    response.geturl = lambda: URL
    return response


class FakeOpener:
    def __init__(self, *outcomes) -> None:
        self.outcomes = list(outcomes)
        self.calls = 0

    def open(self, request, timeout=None):
        self.calls += 1
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome


def _http_error(code: int) -> urllib.error.HTTPError:
    return urllib.error.HTTPError(URL, code, "status", {}, None)


def _transport(*outcomes) -> tuple[UrlTransport, FakeOpener]:
    transport = UrlTransport(retry_delays=(0, 0))
    opener = FakeOpener(*outcomes)
    transport._opener = opener
    return transport, opener


class RetryTest(unittest.TestCase):
    def test_stalled_download_is_retried_and_rewritten_from_the_start(self) -> None:
        transport, opener = _transport(
            StallingResponse(b"abcdefgh"), FakeResponse(b"abcdefgh")
        )
        with TemporaryDirectory() as tmp, redirect_stderr(io.StringIO()):
            dest = Path(tmp) / "out"
            transport.download(URL, dest)
            self.assertEqual(dest.read_bytes(), b"abcdefgh")
        self.assertEqual(opener.calls, 2)

    def test_download_cut_short_of_content_length_is_retried(self) -> None:
        transport, opener = _transport(
            _http_response(b"abcd", 8), _http_response(b"abcdefgh", 8)
        )
        with TemporaryDirectory() as tmp, redirect_stderr(io.StringIO()):
            dest = Path(tmp) / "out"
            transport.download(URL, dest)
            self.assertEqual(dest.read_bytes(), b"abcdefgh")
        self.assertEqual(opener.calls, 2)

    def test_checksum_text_cut_short_of_content_length_is_retried(self) -> None:
        transport, opener = _transport(
            _http_response(b"su", 3), _http_response(b"sum", 3)
        )
        with redirect_stderr(io.StringIO()):
            self.assertEqual(transport.read_text(URL), "sum")
        self.assertEqual(opener.calls, 2)

    def test_server_errors_are_retried_for_checksum_text(self) -> None:
        transport, opener = _transport(
            _http_error(503), urllib.error.URLError("reset"), FakeResponse(b"sum")
        )
        with redirect_stderr(io.StringIO()):
            self.assertEqual(transport.read_text(URL), "sum")
        self.assertEqual(opener.calls, 3)

    def test_gives_up_after_the_last_attempt(self) -> None:
        transport, opener = _transport(*[TimeoutError("slow")] * 3)
        with redirect_stderr(io.StringIO()), self.assertRaises(GeoFetchError) as caught:
            transport.read_text(URL)
        self.assertIn("slow", str(caught.exception))
        self.assertEqual(opener.calls, 3)

    def test_permanent_failures_are_not_retried(self) -> None:
        certificate = urllib.error.URLError(ssl.SSLCertVerificationError("bad cert"))
        for failure in (_http_error(404), certificate):
            transport, opener = _transport(failure)
            with self.subTest(failure=failure), self.assertRaises(GeoFetchError):
                transport.read_text(URL)
            self.assertEqual(opener.calls, 1)


if __name__ == "__main__":
    unittest.main()
