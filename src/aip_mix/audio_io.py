"""Strict audio origin/length contracts for newly recorded tracks."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import numpy as np
import soundfile as sf


class InputError(ValueError):
    def __init__(self, errors: list[str]):
        self.errors = errors
        super().__init__("输入音频检查失败：\n- " + "\n- ".join(errors))


def inspect_audio(path: str | Path, expected_sr: int = 48000) -> dict[str, Any]:
    item = Path(path)
    if not item.is_file():
        raise FileNotFoundError(f"音频不存在：{item}")
    info = sf.info(str(item))
    if info.samplerate != expected_sr:
        raise InputError([f"{item.name} 采样率 {info.samplerate} != {expected_sr}；"
                          "请先在音频软件中统一，本部门不隐式重采样"])
    data, sr = sf.read(str(item), always_2d=True, dtype="float64")
    if len(data) == 0:
        raise InputError([f"{item.name} 是空音频"])
    if not np.isfinite(data).all():
        raise InputError([f"{item.name} 含 NaN/Inf，必须先修复或重新导出"])
    peak = float(np.max(np.abs(data))) if data.size else 0.0
    return {
        "path": str(item.resolve()), "frames": len(data), "sample_rate": sr,
        "channels": info.channels, "subtype": info.subtype,
        "duration_s": len(data) / sr, "peak_dbfs": 20 * np.log10(max(peak, 1e-12)),
        "finite": True, "non_silent": bool(peak > 1e-7),
        "sha256": None,
    }


def check_inputs(vocal_path: str | Path, backing_path: str | Path,
                 expected_sr: int = 48000,
                 timebase: str = "user_declared_same_origin",
                 allow_pad_tail: bool = True,
                 confirm_same_origin: bool = False,
                 allow_long_vocal_frames: bool = False) -> dict[str, Any]:
    errors: list[str] = []
    vocal_error = None
    try:
        vocal = inspect_audio(vocal_path, expected_sr)
    except InputError as exc:
        vocal = None
        vocal_error = exc.errors
        errors.extend(exc.errors)
    try:
        backing = inspect_audio(backing_path, expected_sr)
    except InputError as exc:
        backing = None
        errors.extend(exc.errors)
    if vocal and not vocal["non_silent"]:
        errors.append("人声接近全静音，不能进行逐句平衡")
    if backing and not backing["non_silent"]:
        errors.append("伴奏接近全静音")
    pad_frames = 0
    if vocal and backing:
        if vocal["frames"] > backing["frames"] and not allow_long_vocal_frames:
            errors.append(f"人声 {vocal['frames']} 帧比伴奏 {backing['frames']} 帧长 "
                          f"{vocal['frames'] - backing['frames']} 帧；请核对尾部/起点，"
                          "不允许自动裁切")
        elif vocal["frames"] < backing["frames"]:
            pad_frames = backing["frames"] - vocal["frames"]
            if not allow_pad_tail:
                errors.append(f"人声比伴奏短 {pad_frames} 帧，且当前不允许补尾静音")
        if vocal["channels"] > 2 or backing["channels"] > 2:
            errors.append("仅支持单声道/立体声输入；多轨文件请先导出人声总线和正式伴奏")
    if timebase not in {"user_declared_same_origin", "accompaniment_handoff_same_origin"}:
        errors.append(f"未知 timebase={timebase}")
    if not confirm_same_origin:
        errors.append("必须由用户确认人声与伴奏同起点（--confirm-same-origin）；"
                      "handoff 不能证明本次录音对齐")
    if errors:
        raise InputError(errors)
    return {
        "ok": True,
        "timebase": timebase,
        "same_origin_confirmed": True,
        "alignment_shift_samples": 0,
        "time_stretch": False,
        "pitch_shift": False,
        "vocal": vocal,
        "backing": backing,
        "pad_tail_frames": pad_frames,
        "pad_tail_s": pad_frames / expected_sr,
        "rule": "零移动；人声仅可在短于伴奏时补尾部静音。任何起点疑问必须由用户核对，不用 RMS/onset 猜测。",
    }


def load_aligned_support_audio(path: str | Path, backing_frames: int,
                               expected_sr: int = 48000) -> tuple[np.ndarray, dict[str, Any]]:
    """Load a second vocal on the same zero origin; never trim its active audio."""
    report = inspect_audio(path, expected_sr)
    if not report["non_silent"]:
        raise InputError(["第二轨人声接近全静音，请确认是否导出错文件"])
    if report["channels"] > 2:
        raise InputError(["第二轨只支持单声道/立体声"])
    if report["frames"] > backing_frames:
        raise InputError([
            f"第二轨人声 {report['frames']} 帧比伴奏 {backing_frames} 帧长 "
            f"{report['frames'] - backing_frames} 帧；请核对尾部/起点，不允许自动裁切"])
    pad_frames = backing_frames - report["frames"]
    audio, sr = sf.read(str(path), always_2d=True, dtype="float64")
    if audio.shape[1] == 1:
        audio = np.repeat(audio, 2, axis=1)
    if pad_frames:
        audio = np.pad(audio, ((0, pad_frames), (0, 0)))
    report.update({"pad_tail_frames": pad_frames,
                   "pad_tail_s": pad_frames / expected_sr,
                   "same_origin_policy": "user_declared_shared_zero; no shift/stretch/trim"})
    return audio, report


def load_aligned_audio(vocal_path: str | Path, backing_path: str | Path,
                       expected_sr: int = 48000,
                       timebase: str = "user_declared_same_origin",
                       confirm_same_origin: bool = False,
                       authorized_trim: dict[str, Any] | None = None,
                       vocal_sha256: str | None = None) -> tuple[np.ndarray, np.ndarray, int, dict]:
    # For a one-off authorized tail removal, run every original input check
    # except the length gate, then validate the exact frame/hash decision.
    original_frames = None
    if authorized_trim is not None:
        checked = check_inputs(vocal_path, backing_path, expected_sr=expected_sr,
                               timebase=timebase, confirm_same_origin=confirm_same_origin,
                               allow_long_vocal_frames=True)
        vocal_report = checked["vocal"]
        backing_report = checked["backing"]
        original_frames = vocal_report["frames"]
        cut_frame = int(authorized_trim["cut_frame"])
        if vocal_sha256 and str(authorized_trim.get("source_sha256", "")).lower() != vocal_sha256.lower():
            raise InputError(["authorized_lead_trim.source_sha256 与原始主唱不一致"])
        if cut_frame != backing_report["frames"] or not 0 < cut_frame < original_frames:
            raise InputError(["授权裁切终点必须精确等于伴奏帧数，且只移除主唱尾部"])
        if int(authorized_trim["source_frames"]) != original_frames:
            raise InputError(["authorized_lead_trim.source_frames 与实际主唱不一致"])
        if int(authorized_trim["removed_frames"]) != original_frames - cut_frame:
            raise InputError(["authorized_lead_trim.removed_frames 与实际裁切量不一致"])
        if abs(float(authorized_trim["cut_s"]) - cut_frame / expected_sr) > .0001:
            raise InputError(["authorized_lead_trim.cut_s 与帧数不一致"])
        report = {
            **checked, "ok": True, "same_origin_confirmed": True,
            "alignment_shift_samples": 0, "time_stretch": False, "pitch_shift": False,
            "vocal": vocal_report, "backing": backing_report,
            "authorized_lead_trim": {
                **authorized_trim, "applied": True,
                "source_path": str(Path(vocal_path).resolve()),
                "removed_start_s": cut_frame / expected_sr,
                "removed_end_s": original_frames / expected_sr,
                "removed_frames_actual": original_frames - cut_frame,
                "source_wav_modified": False,
                "policy": "one-off user-authorized non-singing tail removal; no generic trimming",
            },
            "pad_tail_frames": 0, "pad_tail_s": 0.0,
        }
    else:
        report = check_inputs(vocal_path, backing_path, expected_sr=expected_sr,
                              timebase=timebase, confirm_same_origin=confirm_same_origin)
    vocal, sr = sf.read(str(vocal_path), always_2d=True, dtype="float64")
    backing, br = sf.read(str(backing_path), always_2d=True, dtype="float64")
    if vocal.shape[1] == 1:
        vocal = np.repeat(vocal, 2, axis=1)
    if backing.shape[1] == 1:
        backing = np.repeat(backing, 2, axis=1)
    if original_frames is not None:
        vocal = vocal[:int(authorized_trim["cut_frame"])].copy()
    elif len(vocal) < len(backing):
        vocal = np.pad(vocal, ((0, len(backing) - len(vocal)), (0, 0)))
    return vocal, backing, sr, report
