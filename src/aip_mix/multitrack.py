"""Minimal two-track render path: lead phrases + relative support phrases.

This module is only called when a plan explicitly enables ``vocal_tracks``.
The historical :func:`aip_mix.engine.mix_phrases` body is otherwise untouched.
"""
from __future__ import annotations

from dataclasses import asdict
from typing import Any

import numpy as np

from .backing_chain import apply_backing_dynamic_eq
from .engine import (
    MixSettings,
    vocal_activity_envelope,
    automation_curve,
    basic_vocal_chain,
    clean_countin_noise,
    master,
    phrase_loudness,
)
from .space import apply_space
from .vocal_chain import apply_vocal_chain


def role_gap_automation_curve(n: int, sr: int, phrases: list[dict[str, Any]],
                              gains: np.ndarray) -> tuple[np.ndarray, list[dict[str, Any]]]:
    """Hold gain inside each phrase and move roles only through declared gaps.

    This is intentionally not a phoneme/onset detector.  Positive windows are
    user-confirmed phrase boundaries; overlapping windows cannot provide a
    no-mid-word transition and are reported for user listening.
    """
    curve = np.zeros(n, dtype=np.float64)
    bounds = [(max(0, int(round(p["start_s"] * sr))),
               min(n, int(round(p["end_s"] * sr)))) for p in phrases]
    audit: list[dict[str, Any]] = []
    for (start, end), gain in zip(bounds, gains):
        if end > start:
            curve[start:end] = gain
    if bounds and bounds[0][0] > 0:
        start = bounds[0][0]
        pre = max(0, start - int(.065 * sr))
        curve[pre:start] = np.linspace(0.0, gains[0], start - pre, endpoint=False)
    for i in range(len(bounds) - 1):
        end = bounds[i][1]
        next_start = bounds[i + 1][0]
        gap_s = (next_start - end) / sr
        item = {"between_phrases": [i + 1, i + 2], "gap_s": round(gap_s, 6),
                "from_gain_db": float(gains[i]), "to_gain_db": float(gains[i + 1]),
                "transition_in_declared_gap": next_start > end}
        if next_start > end:
            curve[end:next_start] = np.linspace(
                gains[i], gains[i + 1], next_start - end, endpoint=False)
        audit.append(item)
    if bounds and bounds[-1][1] < n:
        end = bounds[-1][1]
        after = min(n, end + int(.18 * sr))
        curve[end:after] = np.linspace(gains[-1], 0.0, after - end, endpoint=False)
    return curve, audit


def _align_length(audio: np.ndarray, frames: int) -> np.ndarray:
    if len(audio) == frames:
        return audio
    if len(audio) < frames:
        return np.pad(audio, ((0, frames - len(audio)), (0, 0)))
    raise ValueError("多轨内部长度不一致；不得自动裁切人声")


def _balance_support(processed: np.ndarray, lead_after: list[float],
                     phrases: list[dict[str, Any]], sr: int,
                     settings: MixSettings, relative_db: float,
                     min_gain_db: float = -4.0,
                     relative_targets_db: list[float] | None = None,
                     gap_transitions: bool = False) -> tuple[np.ndarray, list[dict[str, Any]], np.ndarray]:
    before = phrase_loudness(processed, sr, phrases)
    targets = [float(value) + (relative_targets_db[i] if relative_targets_db is not None
                               else relative_db) for i, value in enumerate(lead_after)]
    gains = np.zeros(len(phrases))
    requested = np.zeros(len(phrases))
    for index, target in enumerate(targets):
        requested[index] = target - before[index]
        gains[index] = float(np.clip(requested[index], min_gain_db,
                                     settings.max_boost_db))
    for iteration in range(2):
        if gap_transitions:
            curve, _ = role_gap_automation_curve(len(processed), sr, phrases, gains)
        else:
            curve = automation_curve(len(processed), sr, phrases, gains,
                                     settings.smoothing_ms)
        balanced = processed * 10 ** (curve[:, None] / 20)
        levels = phrase_loudness(balanced, sr, phrases)
        if iteration == 0:
            for index, target in enumerate(targets):
                correction = float(np.clip(target - levels[index],
                                            -settings.residual_correction_db,
                                            settings.residual_correction_db))
                gains[index] = float(np.clip(gains[index] + correction,
                                              min_gain_db, settings.max_boost_db))
    if gap_transitions:
        curve, _ = role_gap_automation_curve(len(processed), sr, phrases, gains)
    else:
        curve = automation_curve(len(processed), sr, phrases, gains,
                                 settings.smoothing_ms)
    balanced = processed * 10 ** (curve[:, None] / 20)
    after = phrase_loudness(balanced, sr, phrases)
    rows = []
    for index, phrase in enumerate(phrases):
        rows.append({
            "phrase": phrase["name"],
            "start_s": phrase["start_s"],
            "end_s": phrase["end_s"],
            # Support follows every corresponding window, including a lead
            # balance=false deliberately quiet/ending phrase.
            "balance": True,
            "lead_balance": phrase["balance"],
            "before_lufs": round(before[index], 4),
            "gain_db": round(float(gains[index]), 4),
            "requested_gain_db": round(float(requested[index]), 4),
            "after_lufs": round(after[index], 4),
            "lead_after_lufs": round(float(lead_after[index]), 4),
            "relative_target_db": (relative_targets_db[index]
                                   if relative_targets_db is not None else relative_db),
            "target_support_lufs": round(targets[index], 4),
            "target_relative_error_db": round(after[index] - targets[index], 4),
            "at_gain_limit": bool(abs(gains[index] - requested[index]) > .05),
        })
    return balanced, rows, curve


def mix_phrases_with_support(
        lead_vocal: np.ndarray, support_vocal: np.ndarray, backing: np.ndarray,
        sr: int, phrases: list[dict[str, Any]], settings: MixSettings,
        *, lead_processing: dict[str, Any], lead_space: dict[str, Any],
        backing_processing: dict[str, Any], tracks: dict[str, Any],
        sample_info: dict[str, Any] | None = None) -> dict[str, Any]:
    """Render lead and support independently, then master their sum once."""
    settings.validate()
    support_cfg = tracks["support"]
    support_processing = support_cfg["vocal_processing"]
    support_space = support_cfg["space_processing"]
    relative_db = float(support_cfg["relative_to_lead_db"])
    support_min_gain = float(support_cfg.get("min_gain_db", -settings.max_cut_db))
    role_curve = support_cfg.get("role_curve")
    role_points = {int(p["phrase_index"]): p for p in (role_curve or {}).get("points", [])}
    if role_points and set(role_points) != set(range(1, len(phrases) + 1)):
        raise ValueError("role_curve 必须为每个乐句各声明一次，暂不支持隐式默认角色")
    for point in role_points.values():
        reference = int(point.get("reference_phrase_index", 1))
        if reference > len(phrases) or not phrases[reference - 1]["balance"]:
            raise ValueError(f"role_curve 引用句 {reference} 不存在或不参与平衡")
    lead_offsets = [float(role_points.get(i + 1, {}).get("lead_offset_db", 0.0))
                    for i in range(len(phrases))]
    support_relative_targets = [
        float(role_points[i + 1]["support_relative_db"]) if role_points else relative_db
        for i in range(len(phrases))]

    if settings.vocal_mode == "raw-basic":
        lead, process_gain = basic_vocal_chain(
            lead_vocal, sr, settings.vocal_target_lufs)
        support, support_process_gain = basic_vocal_chain(
            support_vocal, sr, settings.vocal_target_lufs)
    else:
        lead, process_gain = lead_vocal, 0.0
        support, support_process_gain = support_vocal, 0.0
    clean_countin_noise(lead, sr, settings)
    clean_countin_noise(support, sr, settings)
    lead, chain_info = apply_vocal_chain(lead, sr, lead_processing)
    support, support_chain_info = apply_vocal_chain(
        support, sr, support_processing)

    before = phrase_loudness(lead, sr, phrases)
    enabled = [i for i, phrase in enumerate(phrases) if phrase["balance"]]
    target = (settings.target_phrase_lufs if settings.target_phrase_lufs is not None
              else float(np.median([before[i] for i in enabled])))
    gains = np.zeros(len(phrases))
    requested = np.zeros(len(phrases))
    self_balance_gains = np.zeros(len(phrases))
    lead_self_after: list[float] | None = None
    for i in enabled:
        requested[i] = target - before[i]
        self_balance_gains[i] = float(np.clip(requested[i], -settings.max_cut_db,
                                              settings.max_boost_db))
        gains[i] = self_balance_gains[i]
    for iteration in range(2):
        curve = automation_curve(len(lead), sr, phrases, gains,
                                 settings.smoothing_ms)
        balanced = lead * 10 ** (curve[:, None] / 20)
        levels = phrase_loudness(balanced, sr, phrases)
        if iteration == 0:
            for i in enabled:
                correction = float(np.clip(target - levels[i],
                                           -settings.residual_correction_db,
                                           settings.residual_correction_db))
                gains[i] = float(np.clip(gains[i] + correction,
                                         -settings.max_cut_db, settings.max_boost_db))
    self_curve = automation_curve(len(lead), sr, phrases, gains,
                                  settings.smoothing_ms)
    self_balanced = lead * 10 ** (self_curve[:, None] / 20)
    lead_self_after = phrase_loudness(self_balanced, sr, phrases)
    self_balance_gains = gains.copy()
    if role_points:
        for i in enabled:
            gains[i] = float(np.clip(gains[i] + lead_offsets[i],
                                     -settings.max_cut_db, settings.max_boost_db))
    role_transitions: list[dict[str, Any]] = []
    if role_points:
        curve, role_transitions = role_gap_automation_curve(len(lead), sr, phrases, gains)
    else:
        curve = automation_curve(len(lead), sr, phrases, gains, settings.smoothing_ms)
    balanced = lead * 10 ** (curve[:, None] / 20)
    after = phrase_loudness(balanced, sr, phrases)
    support_relative_targets = [
        (float(role_points[i + 1]["support_relative_db"])
         if role_points and role_points[i + 1].get("support_target_mode") == "relative_to_lead"
         else (float(lead_self_after[role_points[i + 1]["reference_phrase_index"] - 1]
                     - after[i] + role_points[i + 1]["support_relative_db"])
               if role_points else relative_db))
        for i in range(len(phrases))]

    support_balanced, support_rows, support_curve = _balance_support(
        support, after, phrases, sr, settings, relative_db,
        min_gain_db=support_min_gain, relative_targets_db=support_relative_targets,
        gap_transitions=bool(role_points))

    lead_space_result = apply_space(balanced, sr, lead_space)
    support_space_result = apply_space(support_balanced, sr, support_space)
    original_frames = len(balanced)
    total_frames = max(len(lead_space_result["lead"]),
                       len(support_space_result["lead"]), len(backing))

    def fill(audio: np.ndarray) -> np.ndarray:
        return _align_length(audio, total_frames)

    lead_dry = fill(lead_space_result["dry_lead"])
    lead_wet = (fill(lead_space_result["space_wet"])
                if lead_space_result["space_wet"] is not None else None)
    lead_bus = fill(lead_space_result["lead"])
    support_dry = fill(support_space_result["dry_lead"])
    support_wet = (fill(support_space_result["space_wet"])
                   if support_space_result["space_wet"] is not None else None)
    support_bus = fill(support_space_result["lead"])

    backing = backing * 10 ** (settings.backing_gain_db / 20)
    lead_activity = vocal_activity_envelope(balanced, sr, original_frames)
    support_activity = vocal_activity_envelope(support_balanced, sr, original_frames)
    activity = np.maximum(lead_activity, support_activity)
    if backing_processing and backing_processing.get("enabled"):
        backing = apply_backing_dynamic_eq(backing, sr, backing_processing, activity)
    duck_db = settings.duck_depth_db * activity
    tail_frames = total_frames - original_frames
    if tail_frames:
        duck_db = np.pad(duck_db, (0, tail_frames), constant_values=0.0)
        backing = np.pad(backing, ((0, tail_frames), (0, 0)))
    backing = fill(backing)
    ducked = backing * 10 ** (duck_db[:, None] / 20)

    mix = lead_bus + support_bus + ducked
    mastered, master_loudness, tp, master_gain, limiter_ceil = master(
        mix, sr, settings.master_target_lufs, settings.true_peak_ceil_db)

    rows = []
    for i, phrase in enumerate(phrases):
        rows.append({
            "phrase": phrase["name"], "start_s": phrase["start_s"],
            "end_s": phrase["end_s"], "balance": phrase["balance"],
            "before_lufs": round(before[i], 4),
            "gain_db": round(float(gains[i]), 4),
            "requested_gain_db": round(float(requested[i] + lead_offsets[i]), 4),
            "self_balance_gain_db": round(float(self_balance_gains[i]), 4),
            "lead_role_offset_db": lead_offsets[i],
            "role": (role_points.get(i + 1, {}).get("role")
                     if role_points else "lead"),
            "self_balance_after_lufs": round(lead_self_after[i], 4),
            "after_lufs": round(after[i], 4),
            "target_main_lufs": round(target, 4),
            "self_balance_at_limit": bool(i in enabled and abs(self_balance_gains[i] - requested[i]) > .05),
            "at_gain_limit": bool(i in enabled and (
                abs(gains[i] - requested[i] - lead_offsets[i]) > .05
                or gains[i] <= -settings.max_cut_db + .001
                or gains[i] >= settings.max_boost_db - .001)),
        })
    spread_before = max(before[i] for i in enabled) - min(before[i] for i in enabled)
    spread_after = max(after[i] for i in enabled) - min(after[i] for i in enabled)
    max_error = max(abs(after[i] - target) for i in enabled)
    report = {
        "version": "aip-mix.phrase_balance/v1",
        "settings": asdict(settings),
        "basic_chain_gain_db": float(process_gain),
        "target_main_phrase_lufs": float(target),
        "main_phrase_spread_before_db": float(spread_before),
        "main_phrase_spread_after_db": float(spread_after),
        "max_abs_phrase_error_after_db": float(max_error),
        "phrases": rows,
        "support_phrases": support_rows,
        "vocal_tracks": {
            "enabled": True,
            "lead": {"id": "lead", "role": "lead",
                     "source": "top-level vocal_eq/deess/space"},
            "support": {
                "id": "support", "role": support_cfg["role"],
                "relative_to_lead_db": relative_db,
                "balance_mode": ("per_phrase_role_curve_after_individual_lead_balance"
                                 if role_points else
                                 "each_window_targets_lead_after_lufs_plus_relative_db"),
                "role_curve": ({"points": [role_points[i] for i in sorted(role_points)],
                                **{k: v for k, v in role_curve.items() if k != "points"}}
                               if role_curve else None),
                "role_transitions": role_transitions,
                "basic_chain_gain_db": float(support_process_gain),
                "processing": support_chain_info,
                "space_processing": support_space_result["info"],
                "automation_csv": "伴唱逐句相对平衡.csv",
                "gain_limits_db": [settings.max_boost_db, support_min_gain],
                "gain_limit_basis": (
                    "user_authorized_support_only" if support_min_gain < -4.0
                    else "default_support_limit"),
                "gain_limit_authorization": support_cfg.get("gain_limit_authorization"),
            },
        },
        "vocal_peak_dbfs": float(20 * np.log10(np.max(np.abs(balanced)) + 1e-12)),
        "duration_s": total_frames / sr,
        "time_stretch": False, "pitch_quantization": False,
        "denoise_repeated": False,
        "master_lufs": float(master_loudness),
        "true_peak_dbfs": float(tp),
        "master_gain_db": float(master_gain),
        "limiter_internal_ceil_db": float(limiter_ceil),
        "final_peak_dbfs": float(20 * np.log10(np.max(np.abs(mastered)) + 1e-12)),
    }
    if chain_info.get("enabled"):
        report["vocal_processing"] = chain_info
    if lead_space_result["info"] is not None:
        report["space_processing"] = lead_space_result["info"]
    if sample_info:
        report["sample"] = {**sample_info, "phrase_balance_performed": False,
                            "note": "样片只有一个全曲测量窗；主唱和伴唱的窗口修正"
                                    "不代表已确认乐句的逐句平衡或均匀度"}
    return {
        "vocal": lead, "balanced": balanced,
        "dry_lead": lead_dry, "lead_with_space": lead_bus,
        "space_wet": lead_wet,
        "support_vocal": support, "support_balanced": support_balanced,
        "support_curve": support_curve,
        "dry_support": support_dry, "support_with_space": support_bus,
        "support_space_wet": support_wet,
        "backing": backing, "ducked": ducked,
        "mix": mix, "mastered": mastered, "rows": rows,
        "support_rows": support_rows, "report": report,
        "original_frames": original_frames, "total_frames": total_frames,
    }
