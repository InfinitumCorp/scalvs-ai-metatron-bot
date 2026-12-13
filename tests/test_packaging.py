"""What a built package ships, and that it runs outside the checkout."""

from __future__ import annotations

import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tarfile
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[1]


@unittest.skipUnless(importlib.util.find_spec("setuptools"), "setuptools not installed")
class PackagingTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        tmp = TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        cls.base = Path(tmp.name).resolve()
        # Build from a copy so the checkout gets no egg-info or build output.
        source = cls.base / "source"
        shutil.copytree(
            ROOT / "scalvs_metatron",
            source / "scalvs_metatron",
            ignore=shutil.ignore_patterns("__pycache__"),
        )
        for name in ("pyproject.toml", "README.md", "THIRD_PARTY_NOTICES"):
            shutil.copy2(ROOT / name, source / name)
        cls.lib = cls.base / "lib"
        done = subprocess.run(
            [
                sys.executable,
                "-c",
                "import setuptools; setuptools.setup()",
                "egg_info",
                "build_py",
                "-d",
                str(cls.lib),
            ],
            cwd=source,
            capture_output=True,
            text=True,
        )
        if done.returncode != 0:
            raise AssertionError(done.stderr)
        sources = source / "scalvs_metatron.egg-info" / "SOURCES.txt"
        cls.sources = sources.read_text(encoding="utf-8").splitlines()

    def test_third_party_notices_are_distributed(self) -> None:
        self.assertIn("THIRD_PARTY_NOTICES", self.sources)

    def test_built_package_runs_with_its_bundled_pins(self) -> None:
        env = {
            key: value
            for key, value in os.environ.items()
            if not key.startswith(("SCALVS_", "INFINITUM_", "XDG_"))
        }
        env["PYTHONPATH"] = str(self.lib)
        env["XDG_CONFIG_HOME"] = str(self.base / "config")
        env["XDG_DATA_HOME"] = str(self.base / "share")
        done = subprocess.run(
            [sys.executable, "-m", "scalvs_metatron", "status", "--json"],
            cwd=self.base,
            env=env,
            capture_output=True,
            text=True,
        )
        self.assertEqual(done.returncode, 1, done.stderr)
        report = json.loads(done.stdout)
        self.assertEqual(
            Path(report["lockfile"]), self.lib / "scalvs_metatron" / "geo.lock.json"
        )
        self.assertEqual(
            Path(report["data_dir"]), self.base / "share" / "scalvs-metatron" / "geo"
        )
        self.assertEqual(
            [dataset["state"] for dataset in report["datasets"]],
            ["missing", "missing"],
        )


@unittest.skipUnless(importlib.util.find_spec("setuptools"), "setuptools not installed")
class SourceDistributionTest(unittest.TestCase):
    def test_sdist_carries_test_inputs_but_no_downloaded_datasets(self) -> None:
        with TemporaryDirectory() as tmp:
            source = Path(tmp) / "source"
            for name in ("scalvs_metatron", "scripts", "tests"):
                shutil.copytree(
                    ROOT / name,
                    source / name,
                    ignore=shutil.ignore_patterns("__pycache__"),
                )
            top = (
                ".gitignore",
                "MANIFEST.in",
                "README.md",
                "THIRD_PARTY_NOTICES",
                "pyproject.toml",
                "data/geo.lock.json",
            )
            (source / "data" / "geo").mkdir(parents=True)
            for name in top:
                shutil.copy2(ROOT / name, source / name)
            # Stand-ins for a developer's fetched datasets.
            (source / "data" / "geo" / "geoip.dat").write_bytes(b"downloaded")
            (source / "data" / "geo" / "geosite.dat").write_bytes(b"downloaded")
            out = Path(tmp) / "out"
            done = subprocess.run(
                [
                    sys.executable,
                    "-c",
                    "import sys; from setuptools import build_meta;"
                    " build_meta.build_sdist(sys.argv[1])",
                    str(out),
                ],
                cwd=source,
                capture_output=True,
                text=True,
            )
            self.assertEqual(done.returncode, 0, done.stderr)
            (archive,) = out.glob("*.tar.gz")
            with tarfile.open(archive) as sdist:
                names = {name.partition("/")[2] for name in sdist.getnames()}
        needed = (
            *top,
            "scalvs_metatron/geo.lock.json",
            "scripts/fetch_geo_data.py",
            "tests/__init__.py",
            "tests/dat_encode.py",
            "tests/fixtures/geoip.dat",
            "tests/fixtures/geosite.dat",
        )
        self.assertEqual([name for name in needed if name not in names], [])
        self.assertEqual([name for name in names if name.startswith("data/geo/")], [])


if __name__ == "__main__":
    unittest.main()
