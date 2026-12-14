"""A Retry-After header sets how long fetch waits before trying again."""

from __future__ import annotations

import contextlib
import email.message
import io
import unittest
import urllib.error
from email.utils import formatdate
from unittest import mock

from scalvs_metatron import geo_fetch
from scalvs_metatron.geo_fetch import GeoFetchError, UrlTransport

_URL = "https://github.com/v2fly/geoip/releases/download/t/geoip.dat.sha256sum"
_NOW = 1_800_000_000.0


def _http_error(code: int, retry_after: str | None) -> urllib.error.HTTPError:
    headers = email.message.Message()
    if retry_after is not None:
        headers["Retry-After"] = retry_after
    return urllib.error.HTTPError(_URL, code, "busy", headers, io.BytesIO())


class _Response(io.BytesIO):
    length = 0

    def geturl(self) -> str:
        return _URL


class RetryAfterTest(unittest.TestCase):
    def _fetch(self, code: int, retry_after: str | None):
        """Fail once with the given error, then answer. Return the waits."""
        transport = UrlTransport(retry_delays=(2.0, 5.0))
        transport._opener = mock.Mock()
        transport._opener.open.side_effect = [
            _http_error(code, retry_after),
            _Response(b"ok"),
        ]
        self.opener = transport._opener
        with mock.patch.object(geo_fetch.time, "sleep") as sleep, mock.patch.object(
            geo_fetch.time, "time", return_value=_NOW
        ), contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(transport.read_text(_URL), "ok")
        return [call.args[0] for call in sleep.call_args_list]

    def test_seconds_are_waited_out(self) -> None:
        self.assertEqual(self._fetch(429, "60"), [60.0])
        self.assertEqual(self._fetch(503, "120"), [120.0])

    def test_http_date_is_waited_out(self) -> None:
        self.assertEqual(self._fetch(429, formatdate(_NOW + 30, usegmt=True)), [30.0])

    def test_usual_delay_is_the_minimum(self) -> None:
        for value in (None, "0", "", "soon", "-5", "1.5", formatdate(_NOW - 60, usegmt=True)):
            with self.subTest(value=value):
                self.assertEqual(self._fetch(429, value), [2.0])

    def test_a_longer_wait_stops_at_once(self) -> None:
        for value in ("121", "9" * 500, formatdate(_NOW + 3600, usegmt=True)):
            with self.subTest(value=value[:40]):
                with self.assertRaisesRegex(GeoFetchError, "server asked to wait"):
                    self._fetch(429, value)
                self.assertEqual(self.opener.open.call_count, 1)


if __name__ == "__main__":
    unittest.main()
