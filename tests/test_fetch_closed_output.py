"""A closed stdout pipe must not stop a fetch. No network is used."""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[1]

# Runs in a child process: serve both datasets from memory, then call one of
# the two fetch entry points.
_CHILD = """
import hashlib, json, sys
from pathlib import Path
from scalvs_metatron import cli, geo_fetch

entry_point, lock, dest = sys.argv[1:]
files = {}
for entry in json.loads(Path(lock).read_text())["datasets"]:
    payload = entry["save_as"].encode()
    files[entry["url"]] = payload
    files[entry["sha256_url"]] = (
        hashlib.sha256(payload).hexdigest() + "  " + entry["asset"] + "\\n"
    ).encode()
geo_fetch.UrlTransport.read_text = lambda self, url: files[url].decode()
geo_fetch.UrlTransport.download = lambda self, url, path: path.write_bytes(files[url])
args = ["--lock", lock, "--dest", dest]
if entry_point == "cli":
    raise SystemExit(cli.main(["fetch", *args]))
raise SystemExit(geo_fetch.main(args))
"""


def _write_lock(path: Path) -> None:
    lock = json.loads((ROOT / "data" / "geo.lock.json").read_text(encoding="utf-8"))
    for entry in lock["datasets"]:
        entry["sha256"] = hashlib.sha256(entry["save_as"].encode()).hexdigest()
    path.write_text(json.dumps(lock), encoding="utf-8")


class ClosedOutputFetchTest(unittest.TestCase):
    def _fetch(self, entry_point: str, dest: Path, lock: Path, unbuffered: bool):
        env = dict(os.environ)
        env.pop("PYTHONUNBUFFERED", None)
        if unbuffered:
            env["PYTHONUNBUFFERED"] = "1"
        read_end, write_end = os.pipe()
        # Closed before the child starts, so its first write already fails.
        os.close(read_end)
        try:
            return subprocess.run(
                [sys.executable, "-c", _CHILD, entry_point, str(lock), str(dest)],
                cwd=ROOT,
                env=env,
                stdout=write_end,
                stderr=subprocess.PIPE,
                timeout=60,
            )
        finally:
            os.close(write_end)

    def test_both_datasets_are_fetched_and_the_exit_is_clean(self) -> None:
        for entry_point in ("cli", "script"):
            for unbuffered in (False, True):
                with self.subTest(entry_point=entry_point, unbuffered=unbuffered):
                    with TemporaryDirectory() as tmp:
                        lock = Path(tmp) / "geo.lock.json"
                        _write_lock(lock)
                        dest = Path(tmp) / "geo"
                        # The second run takes the "verified existing" path.
                        for _ in range(2):
                            result = self._fetch(entry_point, dest, lock, unbuffered)
                            self.assertEqual(result.stderr.decode(), "")
                            self.assertEqual(result.returncode, 0)
                            self.assertEqual(
                                sorted(path.name for path in dest.iterdir()),
                                ["geoip.dat", "geosite.dat"],
                            )


if __name__ == "__main__":
    unittest.main()
