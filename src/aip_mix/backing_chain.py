"""Opt-in backing-bus dynamic EQ for frequency masking, not a new default.

The detector envelope is the same vocal-activity envelope used by full-band
ducking. Each declared peaking filter is fully inserted at envelope=1 and
bypassed at envelope=0, then smoothly crossfaded by that envelope. This keeps
the arrangement's level during pauses and avoids permanently carving a fixed
frequency out of the backing.

Absent ``backing_processing`` remains a literal no-op for historical plans.
"""
from __future__ import annotations

from typing import Any

import numpy as np
from scipy.signal import sosfiltfilt

from .vocal_chain import _number, _purpose, _sos_for_band

ALGORITHM = "vocal-active-peaking-crossfade/v1"
MAX_BANDS = 4
FREQ_RANGE_HZ = (80.0, 8000.0)
Q_RANGE = (0.3, 4.0)
DEPTH_RANGE_DB = (-6.0, 0.0)


def validate_backing_processing(raw: Any) -> dict[str, Any]:
    errors: list[str] = []
    empty = {"enabled": False, "dynamic_eq": None,
             "static_gain_db": None, "fullband_duck_depth_db": None,
             "errors": errors}
    if raw is None:
        return empty
    if not isinstance(raw, dict):
        errors.append("backing_processing 必须是对象；不使用时删掉该块")
        return empty
    extra = set(raw) - {"dynamic_eq", "static_gain_db", "fullband_duck_depth_db"}
    if extra:
        errors.append(f"backing_processing 含未知字段：{sorted(extra)}")
    # Optional recallable render settings. None means "not in plan"; the CLI
    # keeps its existing config/default/override behavior for legacy plans.
    static_gain_db = None
    fullband_depth_db = None
    if raw.get("static_gain_db") is not None:
        static_gain_db = _number(raw.get("static_gain_db"),
                                 "backing_processing.static_gain_db",
                                 errors, -12.0, 6.0)
    if raw.get("fullband_duck_depth_db") is not None:
        fullband_depth_db = _number(raw.get("fullband_duck_depth_db"),
                                    "backing_processing.fullband_duck_depth_db",
                                    errors, -3.0, 0.0)
    eq_raw = raw.get("dynamic_eq")
    if eq_raw is None:
        return {**empty, "static_gain_db": static_gain_db,
                "fullband_duck_depth_db": fullband_depth_db}
    if not isinstance(eq_raw, dict):
        errors.append("backing_processing.dynamic_eq 必须是对象")
        return {**empty, "static_gain_db": static_gain_db,
                "fullband_duck_depth_db": fullband_depth_db}
    allowed = {"enabled", "purpose", "bands"}
    unknown = set(eq_raw) - allowed
    if unknown:
        errors.append(f"backing_processing.dynamic_eq 含未知字段：{sorted(unknown)}")
        return {**empty, "static_gain_db": static_gain_db,
                "fullband_duck_depth_db": fullband_depth_db}
    enabled = eq_raw.get("enabled", True)
    if not isinstance(enabled, bool):
        errors.append("backing_processing.dynamic_eq.enabled 必须是布尔值")
        return {**empty, "static_gain_db": static_gain_db,
                "fullband_duck_depth_db": fullband_depth_db}
    purpose = _purpose(eq_raw, "backing_processing.dynamic_eq", errors)
    if not enabled:
        return {"enabled": False, "dynamic_eq": {"enabled": False},
                "static_gain_db": static_gain_db,
                "fullband_duck_depth_db": fullband_depth_db, "errors": errors}
    bands_raw = eq_raw.get("bands")
    if not isinstance(bands_raw, list) or not 1 <= len(bands_raw) <= MAX_BANDS:
        errors.append(f"backing_processing.dynamic_eq.bands 必须是 1–{MAX_BANDS} 段数组")
        return {**empty, "static_gain_db": static_gain_db,
                "fullband_duck_depth_db": fullband_depth_db}
    bands = []
    for index, item in enumerate(bands_raw, 1):
        label = f"backing_processing.dynamic_eq.bands 第 {index} 段"
        if not isinstance(item, dict):
            errors.append(f"{label} 必须是对象")
            continue
        unknown_band = set(item) - {"freq", "q", "depth_db", "purpose"}
        if unknown_band:
            errors.append(f"{label} 含未知字段：{sorted(unknown_band)}")
            continue
        local_errors: list[str] = []
        freq = _number(item.get("freq"), f"{label}.freq", local_errors, *FREQ_RANGE_HZ)
        q = _number(item.get("q"), f"{label}.q", local_errors, *Q_RANGE)
        depth = _number(item.get("depth_db"), f"{label}.depth_db",
                        local_errors, *DEPTH_RANGE_DB)
        band_purpose = _purpose(item, label, local_errors)
        if local_errors:
            errors.extend(local_errors)
            continue
        band = {"freq": freq, "q": q, "depth_db": depth}
        if band_purpose:
            band["purpose"] = band_purpose
        bands.append(band)
    if errors:
        return {**empty, "static_gain_db": static_gain_db,
                "fullband_duck_depth_db": fullband_depth_db}
    normalized = {"enabled": True, "bands": bands}
    if purpose:
        normalized["purpose"] = purpose
    return {"enabled": True, "dynamic_eq": normalized,
            "static_gain_db": static_gain_db,
            "fullband_duck_depth_db": fullband_depth_db, "errors": errors}


def apply_backing_dynamic_eq(backing: np.ndarray, sr: int,
                             processing: dict[str, Any] | None,
                             active_envelope: np.ndarray) -> np.ndarray:
    """Apply declared dynamic cuts using an existing vocal activity envelope."""
    if not processing or not processing.get("enabled"):
        return backing
    eq = processing.get("dynamic_eq") or {}
    if not eq.get("enabled"):
        return backing
    y = np.asarray(backing, dtype=np.float64)
    weight = np.asarray(active_envelope, dtype=np.float64)[:, None]
    for band in eq["bands"]:
        peak = {"type": "peak", "freq": float(band["freq"]),
                "gain_db": float(band["depth_db"]), "q": float(band["q"])}
        cut = sosfiltfilt(_sos_for_band(peak, sr), y, axis=0)
        y = y + (cut - y) * weight
    return y
