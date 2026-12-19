"""AIP recording and mixing core.

A deterministic, auditable mix chain for a finished stereo accompaniment plus
one or two vocal takes: input checks, per-phrase vocal balance, backing ducking,
one shared space bus, a -14 LUFS / -1 dBTP master, and an independent verify.

This open-source core deliberately contains **no style presets**: every
emotional choice (EQ, space, brightness, compression) must be written into a
plan that a human confirmed.
"""
from __future__ import annotations

from pathlib import Path

# Repository root: <root>/src/aip_mix/__init__.py -> <root>
PROJECT_ROOT = Path(__file__).resolve().parents[2]

__version__ = "0.1.3"
