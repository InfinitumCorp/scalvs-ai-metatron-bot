"""Headers and redirects that trickle in must hit the deadline too.

Requests go through the real urllib opener; only the socket is fake.
"""

from __future__ import annotations

import http.client
import io
import time
import unittest
from contextlib import redirect_stderr
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock

from scalvs_metatron.geo_fetch import GeoFetchError, UrlTransport

URL = "https://github.com/v2fly/geoip/releases/download/t/geoip.dat"
OK = b"HTTP/1.1 200 OK\r\nContent-Length: 3\r\n\r\nsum"
REDIRECT = (
    b"HTTP/1.1 302 Found\r\nLocation: https://objects.githubusercontent.com/x\r\n"
    b"Content-Length: 0\r\n\r\n"
)


class Wire(io.RawIOBase):
    """``fast`` arrives at once, then ``slow`` one byte per receive."""

    def __init__(self, fast: bytes, slow: bytes, pause: float) -> None:
        self._fast = io.BytesIO(fast)
        self._slow = io.BytesIO(slow)
        self._pause = pause

    def readable(self) -> bool:
        return True

    def readinto(self, buffer) -> int:
        count = self._fast.readinto(buffer)
        if count:
            return count
        time.sleep(self._pause)
        return self._slow.readinto(memoryview(buffer)[:1])


class Server:
    """Stands in for HTTPSConnection.connect; one reply per connection."""

    def __init__(self, *replies: tuple[bytes, bytes], pause: float = 0.005) -> None:
        self.replies = list(replies)
        self.pause = pause
        self.connections = 0

    def connect(self, connection) -> None:
        fast, slow = self.replies[min(self.connections, len(self.replies) - 1)]
        self.connections += 1
        stream = Wire(fast, slow, self.pause)

        class Socket:
            def sendall(self, data) -> None:
                pass

            def makefile(self, mode):
                return io.BufferedReader(stream)

            def close(self) -> None:
                pass

        connection.sock = Socket()

    def patch(self):
        server = self
        return mock.patch.object(
            http.client.HTTPSConnection,
            "connect",
            lambda connection: server.connect(connection),
        )


def _transport(seconds: float) -> UrlTransport:
    transport = UrlTransport(retry_delays=(0, 0))
    transport._download_seconds = seconds
    transport._text_seconds = seconds
    return transport


class HeaderDeadlineTest(unittest.TestCase):
    def _assert_stopped(self, server: Server, seconds: float = 0.05) -> None:
        transport = _transport(seconds)
        with server.patch(), redirect_stderr(io.StringIO()):
            with self.assertRaisesRegex(GeoFetchError, "took longer than") as caught:
                transport.read_text(URL)
        # The message names the URL that was asked for, and there is no retry.
        self.assertIn(URL, str(caught.exception))

    def test_trickled_status_and_headers(self) -> None:
        server = Server((b"", OK.replace(b"\r\n", b"\r\nX-A: " + b"a" * 200 + b"\r\n", 1)))
        self._assert_stopped(server)
        self.assertEqual(server.connections, 1)

    def test_endless_continue_responses(self) -> None:
        server = Server((b"", b"HTTP/1.1 100 Continue\r\n\r\n" * 20 + OK))
        self._assert_stopped(server)
        self.assertEqual(server.connections, 1)

    def test_trickled_chunk_size_line(self) -> None:
        head = b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n"
        server = Server((head, b"0" * 200 + b"3\r\nsum\r\n0\r\n\r\n"))
        started = time.monotonic()
        self._assert_stopped(server)
        # Cut off mid-line, not after the second the whole line takes.
        self.assertLess(time.monotonic() - started, 0.8)

    def test_redirect_hops_share_one_deadline(self) -> None:
        # Each hop takes about 0.4s, inside the 0.7s limit on its own; two hops
        # (0.8s) do not fit. Wide margins keep this stable on loaded hosts.
        hop = REDIRECT[-20:]
        server = Server(
            (REDIRECT[:-20], hop), (REDIRECT[:-20], hop), (b"", OK), pause=0.02
        )
        self._assert_stopped(server, seconds=0.7)
        self.assertEqual(server.connections, 2)

    def test_redirected_download_within_the_deadline_is_complete(self) -> None:
        server = Server((REDIRECT, b""), (b"", OK), pause=0)
        with server.patch(), TemporaryDirectory() as tmp:
            dest = Path(tmp) / "out"
            _transport(60).download(URL, dest)
            self.assertEqual(dest.read_bytes(), b"sum")
        self.assertEqual(server.connections, 2)


if __name__ == "__main__":
    unittest.main()
