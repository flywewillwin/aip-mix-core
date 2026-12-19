"""Optional vocal EQ and de-esser driven by the user-confirmed plan.

Two different policies, and they must not be confused:

* **Legacy / absent blocks = literal no-op.** An old plan without ``vocal_eq``
  or ``deess`` is rendered exactly as before; nothing is injected at render
  time. That keeps historical plans bit-identical.
* **Newly generated candidate plans carry explicit repair defaults.**
  :func:`default_repair_blocks` writes them into the plan file, where the user
  can see, edit or delete every band. Emotional moves (air/brightness, mid
  thickness, reverb, delay, saturation, width) are never added here.

Plan fields (all optional; see QUICKSTART.md)::

    "vocal_eq": {"bands": [{"type": "peak", "freq": 320, "gain_db": -2.0, "q": 2.0}]}
    "deess": {"enabled": true, "low_hz": 4000, "high_hz": 10000,
              "reduction_db": 3.0, "attack_ms": 1.0, "release_ms": 40.0}
"""
from __future__ import annotations

import math
from typing import Any

import numpy as np
from scipy.signal import butter, sosfiltfilt

EQ_TYPES = ("highpass", "lowpass", "lowshelf", "highshelf", "peak")
MAX_EQ_BANDS = 8
MIN_FREQ_HZ = 20.0
MAX_FREQ_HZ = 20000.0
MAX_GAIN_DB = 12.0
MAX_DEESS_DB = 12.0
DEESS_DEFAULTS = {"low_hz": 4000.0, "high_hz": 10000.0, "reduction_db": 3.0,
                  "attack_ms": 1.0, "release_ms": 40.0}
DEESS_RANGES = {"low_hz": (2000.0, 8000.0), "high_hz": (3000.0, 16000.0),
                "reduction_db": (0.5, MAX_DEESS_DB), "attack_ms": (0.5, 20.0),
                "release_ms": (10.0, 300.0)}

# Repair-only starting points written into *newly generated* candidate plans.
# They are deliberately visible, editable and deletable in the plan; render
# never injects them. No brightness/air, mid thickness, space or width here.
REPAIR_EQ_BANDS = [
    {"type": "highpass", "freq": 80.0, "gain_db": 0.0, "q": 0.707,
     "purpose": "清理 80Hz 以下多余低频/隆隆声"},
    {"type": "peak", "freq": 220.0, "gain_db": -1.5, "q": 1.8,
     "purpose": "轻微收束低频“轰”，不做音色增厚"},
    {"type": "peak", "freq": 380.0, "gain_db": -1.5, "q": 2.0,
     "purpose": "轻微收束 200–500Hz 的“糊/箱音”"},
]
REPAIR_DEESS = {"enabled": True, "low_hz": 4000.0, "high_hz": 10000.0,
                "reduction_db": 3.0, "attack_ms": 1.0, "release_ms": 40.0,
                "purpose": "齿音峰值控制；无明显峰值时不动作"}


def default_repair_blocks() -> dict[str, Any]:
    """Fresh copy of the visible repair defaults for a newly generated plan."""
    return {"vocal_eq": {"bands": [dict(band) for band in REPAIR_EQ_BANDS]},
            "deess": dict(REPAIR_DEESS)}


def _number(value: Any, name: str, errors: list[str], lo: float, hi: float) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        errors.append(f"{name} 必须是数字，当前 {value!r}")
        return None
    if not math.isfinite(number) or not lo <= number <= hi:
        errors.append(f"{name}={number} 超出允许范围 {lo}–{hi}")
        return None
    return number


def _purpose(raw: dict[str, Any], label: str, errors: list[str]) -> str | None:
    value = raw.get("purpose")
    if value is None:
        return None
    if not isinstance(value, str):
        errors.append(f"{label} purpose 必须是字符串（仅作说明，不参与处理）")
        return None
    return value.strip()


def validate_eq(raw: Any) -> tuple[list[dict[str, Any]], list[str]]:
    """Validate ``plan["vocal_eq"]``; absent/empty means no EQ at all."""
    errors: list[str] = []
    if raw is None:
        return [], errors
    if not isinstance(raw, dict):
        return [], ['vocal_eq 必须是对象，例如 {"bands": [...]}']
    bands_raw = raw.get("bands")
    if bands_raw is None:
        return [], errors
    if not isinstance(bands_raw, list):
        return [], ["vocal_eq.bands 必须是数组"]
    extra = set(raw) - {"bands"}
    if extra:
        errors.append(f"vocal_eq 含未知字段：{sorted(extra)}")
    if len(bands_raw) > MAX_EQ_BANDS:
        errors.append(f"vocal_eq.bands 最多 {MAX_EQ_BANDS} 段，当前 {len(bands_raw)}")
    bands: list[dict[str, Any]] = []
    for index, item in enumerate(bands_raw, 1):
        label = f"vocal_eq.bands 第 {index} 段"
        if not isinstance(item, dict):
            errors.append(f"{label} 必须是对象")
            continue
        extra = set(item) - {"type", "freq", "gain_db", "q", "purpose"}
        if extra:
            errors.append(f"{label} 含未知字段：{sorted(extra)}")
            continue
        kind = str(item.get("type") or "").strip().lower()
        if kind not in EQ_TYPES:
            errors.append(f"{label} type 必须是 {list(EQ_TYPES)} 之一，当前 {item.get('type')!r}")
            continue
        purpose = _purpose(item, label, errors)
        if kind in {"highpass", "lowpass"}:
            freq = _number(item.get("freq"), f"{label} freq", errors, MIN_FREQ_HZ, MAX_FREQ_HZ)
            if freq is None:
                continue
            band = {"type": kind, "freq": freq, "gain_db": 0.0, "q": 0.707}
            if purpose:
                band["purpose"] = purpose
            bands.append(band)
            continue
        freq = _number(item.get("freq"), f"{label} freq", errors, MIN_FREQ_HZ, MAX_FREQ_HZ)
        gain = _number(item.get("gain_db"), f"{label} gain_db", errors, -MAX_GAIN_DB, MAX_GAIN_DB)
        q = _number(item.get("q", 0.707), f"{label} q", errors, 0.1, 12.0)
        if freq is None or gain is None or q is None:
            continue
        band = {"type": kind, "freq": freq, "gain_db": gain, "q": q}
        if purpose:
            band["purpose"] = purpose
        bands.append(band)
    return bands, errors


def validate_deess(raw: Any) -> tuple[dict[str, Any] | None, list[str]]:
    """Validate ``plan["deess"]``; absent or ``enabled=false`` means no de-esser."""
    errors: list[str] = []
    if raw is None:
        return None, errors
    if not isinstance(raw, dict):
        return None, ['deess 必须是对象，例如 {"enabled": true, "reduction_db": 3}']
    allowed = {"enabled", "purpose", *DEESS_DEFAULTS}
    extra = set(raw) - allowed
    if extra:
        return None, [f"deess 含未知字段：{sorted(extra)}"]
    enabled = raw.get("enabled", True)
    if not isinstance(enabled, bool):
        return None, ["deess.enabled 必须是布尔值"]
    purpose = _purpose(raw, "deess", errors)
    if not enabled:
        return {"enabled": False}, errors
    values = {}
    for key, default in DEESS_DEFAULTS.items():
        lo, hi = DEESS_RANGES[key]
        number = _number(raw.get(key, default), f"deess.{key}", errors, lo, hi)
        if number is not None:
            values[key] = number
    if errors:
        return None, errors
    if values["high_hz"] - values["low_hz"] < 500:
        return None, ["deess.high_hz 必须至少比 low_hz 高 500Hz"]
    normalized = {"enabled": True, **values}
    if purpose:
        normalized["purpose"] = purpose
    return normalized, errors


def validate_vocal_processing(plan_data: dict[str, Any]) -> dict[str, Any]:
    """Normalize the optional plan blocks; never enables anything implicitly."""
    bands, eq_errors = validate_eq(plan_data.get("vocal_eq"))
    deess, deess_errors = validate_deess(plan_data.get("deess"))
    enabled = bool(bands) or bool(deess and deess.get("enabled"))
    return {"enabled": enabled, "eq_bands": bands, "deess": deess,
            "errors": eq_errors + deess_errors}


def _sos_for_band(band: dict[str, Any], sr: int) -> np.ndarray:
    kind = band["type"]
    freq = float(band["freq"])
    if freq >= 0.49 * sr:
        raise ValueError(f"EQ 频率 {freq}Hz 超过当前采样率的可用范围")
    if kind == "highpass":
        return butter(2, freq, btype="highpass", fs=sr, output="sos")
    if kind == "lowpass":
        return butter(2, freq, btype="lowpass", fs=sr, output="sos")
    amplitude = 10 ** (float(band["gain_db"]) / 40.0)
    w0 = 2 * math.pi * freq / sr
    cos_w0, sin_w0 = math.cos(w0), math.sin(w0)
    if kind == "peak":
        alpha = sin_w0 / (2 * float(band["q"]))
        b = [1 + alpha * amplitude, -2 * cos_w0, 1 - alpha * amplitude]
        a = [1 + alpha / amplitude, -2 * cos_w0, 1 - alpha / amplitude]
    else:
        alpha = sin_w0 / math.sqrt(2.0)  # shelf slope S = 1
        two_sqrt_a_alpha = 2 * math.sqrt(amplitude) * alpha
        if kind == "lowshelf":
            b = [amplitude * ((amplitude + 1) - (amplitude - 1) * cos_w0 + two_sqrt_a_alpha),
                 2 * amplitude * ((amplitude - 1) - (amplitude + 1) * cos_w0),
                 amplitude * ((amplitude + 1) - (amplitude - 1) * cos_w0 - two_sqrt_a_alpha)]
            a = [(amplitude + 1) + (amplitude - 1) * cos_w0 + two_sqrt_a_alpha,
                 -2 * ((amplitude - 1) + (amplitude + 1) * cos_w0),
                 (amplitude + 1) + (amplitude - 1) * cos_w0 - two_sqrt_a_alpha]
        else:
            b = [amplitude * ((amplitude + 1) + (amplitude - 1) * cos_w0 + two_sqrt_a_alpha),
                 -2 * amplitude * ((amplitude - 1) + (amplitude + 1) * cos_w0),
                 amplitude * ((amplitude + 1) + (amplitude - 1) * cos_w0 - two_sqrt_a_alpha)]
            a = [(amplitude + 1) - (amplitude - 1) * cos_w0 + two_sqrt_a_alpha,
                 2 * ((amplitude - 1) - (amplitude + 1) * cos_w0),
                 (amplitude + 1) - (amplitude - 1) * cos_w0 - two_sqrt_a_alpha]
    return np.array([[b[0] / a[0], b[1] / a[0], b[2] / a[0], 1.0, a[1] / a[0], a[2] / a[0]]])


def vocal_eq(x: np.ndarray, sr: int, bands: list[dict[str, Any]]) -> np.ndarray:
    """Serial zero-phase EQ sections; no gain normalization and no preset."""
    if not bands:
        return x
    y = np.asarray(x, dtype=np.float64)
    for band in bands:
        try:
            y = sosfiltfilt(_sos_for_band(band, sr), y, axis=0)
        except ValueError as exc:
            raise ValueError(f"EQ 段 {band} 无法应用：{exc}") from exc
    return y.astype(np.asarray(x).dtype, copy=False)


def deess(x: np.ndarray, sr: int, low_hz: float = 4000.0, high_hz: float = 10000.0,
          reduction_db: float = 3.0, attack_ms: float = 1.0,
          release_ms: float = 40.0) -> tuple[np.ndarray, float]:
    """Narrow-band sibilance reduction; returns (audio, measured max reduction dB).

    The detector is the 4–10kHz band. Only peaks within 6dB of that band's own
    loudest frame are pulled down, proportionally up to ``reduction_db``; steady
    band energy (no peaks) is left alone instead of being statically dulled.
    """
    y = np.asarray(x, dtype=np.float64)
    hop = max(1, int(round(0.005 * sr)))
    frames = len(y) // hop
    if frames < 8:
        return x, 0.0
    sos = butter(2, [low_hz, high_hz], btype="bandpass", fs=sr, output="sos")
    band = sosfiltfilt(sos, y, axis=0)
    blocks = band[:frames * hop].mean(axis=1).reshape(frames, hop)
    rms = np.sqrt(np.mean(blocks ** 2, axis=1) + 1e-20)
    level = 20 * np.log10(rms + 1e-12)
    active = level > -70.0
    if int(active.sum()) < 8:
        return x, 0.0
    spread = float(np.percentile(level[active], 95)) - float(
        np.percentile(level[active], 50))
    if spread < 3.0:
        return x, 0.0  # steady band energy: a static EQ decision, not de-essing
    threshold = float(level[active].max()) - 6.0
    over = np.clip(level - threshold, 0.0, 6.0)
    target_db = -float(reduction_db) * (over / 6.0)
    frame_s = hop / sr
    attack = math.exp(-frame_s / max(float(attack_ms) / 1000.0, 1e-6))
    release = math.exp(-frame_s / max(float(release_ms) / 1000.0, 1e-6))
    gain_db = np.empty(frames)
    current = 0.0
    for index, value in enumerate(target_db):
        coefficient = attack if value < current else release
        current = coefficient * current + (1 - coefficient) * value
        gain_db[index] = current
    if float(gain_db.min()) >= -0.01:
        return x, 0.0
    curve = np.interp(np.arange(len(y)), np.arange(frames) * hop + hop / 2, gain_db)
    gain = 10 ** (curve / 20)
    out = y - band * (1 - gain[:, None])
    return out.astype(np.asarray(x).dtype, copy=False), float(-gain_db.min())


def apply_vocal_chain(x: np.ndarray, sr: int, processing: dict[str, Any] | None
                      ) -> tuple[np.ndarray, dict[str, Any]]:
    """Apply the plan's optional de-esser + EQ; disabled means a literal no-op."""
    info: dict[str, Any] = {"enabled": False, "eq": {"count": 0, "bands": []},
                            "deess": {"enabled": False, "max_reduction_db": 0.0}}
    if not processing or not processing.get("enabled"):
        return x, info
    y = x
    deess_cfg = processing.get("deess")
    if deess_cfg and deess_cfg.get("enabled"):
        y, measured = deess(
            y, sr, low_hz=float(deess_cfg["low_hz"]), high_hz=float(deess_cfg["high_hz"]),
            reduction_db=float(deess_cfg["reduction_db"]),
            attack_ms=float(deess_cfg["attack_ms"]),
            release_ms=float(deess_cfg["release_ms"]))
        info["deess"] = {**deess_cfg, "max_reduction_db": round(measured, 4)}
    bands = processing.get("eq_bands") or []
    if bands:
        y = vocal_eq(y, sr, bands)
        info["eq"] = {"count": len(bands), "bands": [dict(band) for band in bands]}
    info["enabled"] = True
    return y, info
