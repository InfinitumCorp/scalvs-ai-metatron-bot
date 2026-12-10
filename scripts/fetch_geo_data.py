#!/usr/bin/env python3
"""Download pinned v2fly geo datasets into the gitignored data directory."""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scalvs_metatron.geo_fetch import main

if __name__ == "__main__":
    # main() resolves the same paths the loader reads, including the
    # SCALVS_GEO_DATA_DIR and SCALVS_GEO_LOCKFILE overrides.
    raise SystemExit(main())
