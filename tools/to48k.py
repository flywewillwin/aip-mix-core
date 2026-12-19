#!/usr/bin/env python
"""Thin wrapper so the converter works before ``pip install``.

    python tools/to48k.py vocal.wav backing.wav
    python tools/to48k.py takes/ --out-dir converted/

The implementation lives in ``src/aip_mix/to48k.py`` so the same behaviour is
available as ``aip-mix to48k ...`` after installation.
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from aip_mix.to48k import main  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(main())
