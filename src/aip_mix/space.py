"""Opt-in send effects: reverb and delay driven only by a user-confirmed plan.

Design rules:

* Absent ``space`` (or both effects disabled) is a literal no-op. No preset and
  no default wet level is injected at render time.
* When an effect is enabled, all of its audible knobs are required in the plan;
  there are no hidden parameter defaults. ``purpose`` is documentation only.
* Effects run **after** phrase balance, so reverb tails and delay repeats do not
  change LUFS measurements or the phrase-gain calculation.
* :func:`render_space_wet` is deterministic. The renderer stores the dry lead
  and the summed wet signal; verify re-renders the wet signal from the archived
  plan and compares it sample-by-sample (PCM24 tolerance), instead of treating
  ``lead + backing == unmastered`` as sufficient proof.

``wet`` is a parallel **send amount**, not a dry/wet crossfade: the dry lead
stays at unity and ``space_wet`` is added on top. This keeps the consonants and
phrase automation upfront. Both pedalboard effects are configured wet-only and
their own dry signal is disabled.
"""
from __future__ import annotations

from typing import Any

import numpy as np
from pedalboard import Delay, Reverb
from scipy.signal import butter, sosfiltfilt

from .vocal_chain import _number, _purpose

ALGORITHM = "pedalboard-space/v1"

EFFECT_SPECS: dict[str, dict[str, tuple[float, float]]] = {
    "reverb": {
        "room_size": (0.05, 0.95),
        "damping": (0.0, 1.0),
        "pre_delay_ms": (0.0, 150.0),
        "wet": (0.0, 0.6),
    },
    "delay": {
        "time_ms": (30.0, 2000.0),
        "feedback": (0.0, 0.75),
        "wet": (0.0, 0.6),
    },
}


def _validate_effect(raw: Any, name: str,
                     errors: list[str]) -> dict[str, Any] | None:
    label = f"space.{name}"
    if raw is None:
        return None
    if not isinstance(raw, dict):
        errors.append(f"{label} 必须是对象；不使用时删掉该块或设 enabled=false")
        return None
    allowed = {"enabled", "purpose", *EFFECT_SPECS[name]}
    extra = set(raw) - allowed
    if extra:
        errors.append(f"{label} 含未知字段：{sorted(extra)}")
        return None
    enabled = raw.get("enabled", True)
    if not isinstance(enabled, bool):
        errors.append(f"{label}.enabled 必须是布尔值")
        return None
    local_errors: list[str] = []
    purpose = _purpose(raw, label, local_errors)
    if not enabled:
        return {"enabled": False}
    values: dict[str, Any] = {"enabled": True}
    for key, (lo, hi) in EFFECT_SPECS[name].items():
        # Deliberately no implicit defaults: an enabled effect must state all
        # audible values in the visible, user-confirmed plan.
        value = _number(raw.get(key), f"{label}.{key}", local_errors, lo, hi)
        if value is not None:
            values[key] = value
    if local_errors:
        errors.extend(local_errors)
        return None
    if purpose:
        values["purpose"] = purpose
    return values


def validate_space(raw: Any) -> dict[str, Any]:
    """Normalize ``plan['space']``; never enables an effect implicitly."""
    errors: list[str] = []
    if raw is None:
        return {"enabled": False, "reverb": None, "delay": None,
                "tail_extension_s": 0.0, "wet_lowcut_hz": None,
                "wet_highcut_hz": None, "errors": errors}
    if not isinstance(raw, dict):
        return {"enabled": False, "reverb": None, "delay": None,
                "tail_extension_s": 0.0, "wet_lowcut_hz": None,
                "wet_highcut_hz": None,
                "errors": ["space 必须是对象，例如 {\"reverb\": {...}, \"delay\": {...}}"]}
    extra = set(raw) - {"reverb", "delay", "tail_extension_s",
                        "wet_lowcut_hz", "wet_highcut_hz"}
    if extra:
        errors.append(f"space 含未知字段：{sorted(extra)}")
    reverb = _validate_effect(raw.get("reverb"), "reverb", errors)
    delay = _validate_effect(raw.get("delay"), "delay", errors)
    tail_extension_s = 0.0
    if "tail_extension_s" in raw:
        value = _number(raw.get("tail_extension_s"), "space.tail_extension_s",
                        errors, 0.0, 10.0)
        if value is not None:
            tail_extension_s = value
    wet_lowcut_hz = None
    wet_highcut_hz = None
    if raw.get("wet_lowcut_hz") is not None:
        wet_lowcut_hz = _number(raw.get("wet_lowcut_hz"), "space.wet_lowcut_hz",
                                errors, 80.0, 1000.0)
    if raw.get("wet_highcut_hz") is not None:
        wet_highcut_hz = _number(raw.get("wet_highcut_hz"), "space.wet_highcut_hz",
                                errors, 1000.0, 20000.0)
    if (wet_lowcut_hz is not None and wet_highcut_hz is not None
            and wet_lowcut_hz >= wet_highcut_hz):
        errors.append("space.wet_lowcut_hz 必须低于 wet_highcut_hz")
    enabled = bool((reverb and reverb.get("enabled")) or
                   (delay and delay.get("enabled")))
    if tail_extension_s > 0 and not enabled:
        errors.append("space.tail_extension_s 只用于保留已开启的混响/延迟尾音；"
                      "请先显式开启 reverb 或 delay")
    if (wet_lowcut_hz is not None or wet_highcut_hz is not None) and not enabled:
        errors.append("space.wet_lowcut_hz/wet_highcut_hz 只处理已开启的湿声")
    return {"enabled": enabled, "reverb": reverb, "delay": delay,
            "tail_extension_s": tail_extension_s,
            "wet_lowcut_hz": wet_lowcut_hz, "wet_highcut_hz": wet_highcut_hz,
            "errors": errors}


def _pre_delay(x: np.ndarray, sr: int, milliseconds: float) -> np.ndarray:
    samples = int(round(milliseconds / 1000.0 * sr))
    if samples <= 0:
        return x
    if samples >= len(x):
        return np.zeros_like(x)
    shifted = np.zeros_like(x)
    shifted[samples:] = x[:-samples]
    return shifted


def _reverb_wet(x: np.ndarray, sr: int, cfg: dict[str, Any]) -> np.ndarray:
    source = _pre_delay(x, sr, float(cfg["pre_delay_ms"]))
    effect = Reverb(room_size=float(cfg["room_size"]),
                    damping=float(cfg["damping"]),
                    wet_level=1.0, dry_level=0.0, width=1.0, freeze_mode=0.0)
    wet = effect(source, sr)
    return (wet * float(cfg["wet"])).astype(np.float32, copy=False)


def _delay_wet(x: np.ndarray, sr: int, cfg: dict[str, Any]) -> np.ndarray:
    effect = Delay(delay_seconds=float(cfg["time_ms"]) / 1000.0,
                   feedback=float(cfg["feedback"]), mix=1.0)
    wet = effect(x, sr)
    return (wet * float(cfg["wet"])).astype(np.float32, copy=False)


def extended_tail_frames(sr: int, space: dict[str, Any] | None) -> int:
    """Optional extra timeline length used to preserve long effect tails."""
    if not space or not space.get("enabled"):
        return 0
    seconds = float(space.get("tail_extension_s", 0.0) or 0.0)
    return int(round(seconds * sr))


def render_space_wet(dry_lead: np.ndarray, sr: int,
                     space: dict[str, Any]) -> np.ndarray:
    """Deterministically render ``reverb + delay`` wet-only signals.

    ``space`` may be the normalized plan block or the ``space_processing``
    report block (both carry the same effect settings). Disabled effects and
    absent blocks contribute silence. Tail extension is a timeline decision
    applied by :func:`apply_space`; this function renders the supplied dry
    signal at its existing length, which is also what verify uses after the
    extended dry stem has been stored.
    """
    source = np.asarray(dry_lead, dtype=np.float32)
    wet = np.zeros(source.shape, dtype=np.float32)
    reverb = space.get("reverb")
    if isinstance(reverb, dict) and reverb.get("enabled"):
        wet = wet + _reverb_wet(source, sr, reverb)
    delay = space.get("delay")
    if isinstance(delay, dict) and delay.get("enabled"):
        wet = wet + _delay_wet(source, sr, delay)
    lowcut = space.get("wet_lowcut_hz")
    highcut = space.get("wet_highcut_hz")
    if lowcut is not None:
        sos = butter(2, float(lowcut), btype="highpass", fs=sr, output="sos")
        wet = sosfiltfilt(sos, wet.astype(np.float64), axis=0).astype(np.float32)
    if highcut is not None:
        sos = butter(2, float(highcut), btype="lowpass", fs=sr, output="sos")
        wet = sosfiltfilt(sos, wet.astype(np.float64), axis=0).astype(np.float32)
    return wet.astype(np.float32, copy=False)


def apply_space(balanced_lead: np.ndarray, sr: int,
                space: dict[str, Any] | None) -> dict[str, Any]:
    """Return dry/wet/lead plus report info; disabled means a literal no-op."""
    if not space or not space.get("enabled"):
        return {"lead": balanced_lead, "dry_lead": balanced_lead,
                "space_wet": None, "info": None}
    original_frames = len(balanced_lead)
    tail_frames = extended_tail_frames(sr, space)
    dry = np.asarray(balanced_lead, dtype=np.float32)
    if tail_frames:
        dry = np.pad(dry, ((0, tail_frames), (0, 0))).astype(np.float32)
    wet = render_space_wet(dry, sr, space)
    lead = (dry + wet).astype(np.float32)
    info = {"enabled": True, "algorithm": ALGORITHM,
            "signal_flow": "post_phrase_balance_parallel_send",
            "wet_semantics": "dry unity + reverb_wet + delay_wet",
            "reverb": space.get("reverb"), "delay": space.get("delay")}
    if tail_frames:
        info.update({"tail_extension_s": tail_frames / sr,
                     "tail_extension_frames": tail_frames,
                     "original_timeline_frames": original_frames})
    if space.get("wet_lowcut_hz") is not None:
        info["wet_lowcut_hz"] = space["wet_lowcut_hz"]
    if space.get("wet_highcut_hz") is not None:
        info["wet_highcut_hz"] = space["wet_highcut_hz"]
    return {"lead": lead, "dry_lead": dry, "space_wet": wet, "info": info}
