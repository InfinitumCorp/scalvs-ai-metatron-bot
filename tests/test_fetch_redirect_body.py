"""A redirect body is never read: urllib would buffer all of it in memory."""

from __future__ import annotations

import io
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from scalvs_metatron.geo_fetch import GeoFetchError
from tests.test_fetch_header_deadline import OK, URL, Server, _transport

BODY_BYTES = 4 * 1024 * 1024


def _redirect(location: bytes, body: bytes) -> bytes:
    return (
        b"HTTP/1.1 302 Found\r\nLocation: " + location + b"\r\n"
        b"Content-Length: " + str(BODY_BYTES).encode() + b"\r\n\r\n" + body
    )


ALLOWED = b"https://objects.githubusercontent.com/x"


class _Recording(Server):
    """Remembers how much of the first reply the client pulled off the wire."""

    def connect(self, connection) -> None:
        super().connect(connection)
        if self.connections == 1:
            makefile = connection.sock.makefile

            def keep(mode):
                self.first = makefile(mode)
                self.raw = self.first.raw
                return self.first

            connection.sock.makefile = keep


class RedirectBodyTest(unittest.TestCase):
    def test_large_redirect_body_is_left_unread(self) -> None:
        server = _Recording((_redirect(ALLOWED, b"x" * BODY_BYTES), b""), (OK, b""))
        with server.patch():
            self.assertEqual(_transport(60).read_text(URL), "sum")
        # At most what read-ahead buffering takes along with the headers; the
        # buffer size is interpreter-dependent (128 KiB from Python 3.14), but
        # must stay far below the 4 MiB body.
        self.assertLessEqual(server.raw._fast.tell(), max(64 * 1024, io.DEFAULT_BUFFER_SIZE))
        self.assertLess(server.raw._fast.tell(), BODY_BYTES // 8)

    def test_redirect_with_a_cut_off_body_is_still_followed(self) -> None:
        server = Server((_redirect(ALLOWED, b"short"), b""), (OK, b""))
        with server.patch(), TemporaryDirectory() as tmp:
            dest = Path(tmp) / "out"
            transport = _transport(60)
            transport._retry_delays = ()  # it has to work the first time
            transport.download(URL, dest)
            self.assertEqual(dest.read_bytes(), b"sum")
        self.assertEqual(server.connections, 2)

    def test_refused_redirect_still_connects_only_once(self) -> None:
        server = Server((_redirect(b"https://evil.example/x", b"short"), b""))
        with server.patch():
            with self.assertRaisesRegex(GeoFetchError, "refusing redirect"):
                _transport(60).read_text(URL)
        self.assertEqual(server.connections, 1)


if __name__ == "__main__":
    unittest.main()
