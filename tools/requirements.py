#!/usr/bin/env python
"""Report what must be installed, using only the standard library.

Run this **before** installing anything:

    python tools/requirements.py

It works with a bare Python (no numpy/soundfile/pedalboard needed), prints a
JSON report, and exits non-zero when a required dependency is missing. Agents
should relay the ``report_to_user`` lines to the user instead of guessing.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from aip_mix.requirements import check_requirements  # noqa: E402

if __name__ == "__main__":
    report = check_requirements()
    print(json.dumps(report, ensure_ascii=False, indent=2))
    raise SystemExit(0 if report["ok"] else 2)
