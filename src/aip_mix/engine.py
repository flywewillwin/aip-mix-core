"""Preserved phrase-balance and mastering algorithms, with explicit settings.

Numeric behavior is adapted from the user-approved 2026-12-12 chain. No pitch
quantization, time stretching, repeated denoise or old global bus coloring.
"""
from __future__ import annotations

import math
from dataclasses import asdict, dataclass
from typing import Any

import numpy as np
import pyloudnorm as pyln
from pedalboard import Compressor, Pedalboard
from scipy.ndimage import gaussian_filter1d
from scipy.signal import butter, sosfiltfilt
from scipy.signal import resample_poly

from .backing_chain import apply_backing_dynamic_eq
from .space import apply_space
from .vocal_chain import apply_vocal_chain


@dataclass
class MixSettings:
    sample_rate: int = 48000
    vocal_mode: str = "au-processed"
    vocal_target_lufs: float = -15.5
    target_phrase_lufs: float | None = None
    max_boost_db: float = 5.0
    max_cut_db: float = 4.0
    smoothing_ms: float = 65.0
    residual_correction_db: float = 1.25
    backing_gain_db: float = 0.0
    duck_depth_db: float = -2.2
    master_target_lufs: float = -14.0
    true_peak_ceil_db: float = -1.0
    clean_before_s: float | None = None
    clean_confirmed: bool = False
    fade_in_s: float = 0.10

    def validate(self) -> None:
        if self.vocal_mode not in {"au-processed", "raw-basic"}:
            raise ValueError("vocal_mode 必须是 au-processed 或 raw-basic；不得猜测用户是否已处理")
        if self.max_boost_db <= 0 or self.max_cut_db <= 0 or self.smoothing_ms <= 0:
            raise ValueError("增益上限和平滑时间必须为正数")
        if not -3 <= self.duck_depth_db <= 0:
            raise ValueError("duck_depth_db 应在 -3–0 dB，超出需另行确认")
        if self.clean_before_s is not None and not self.clean_confirmed:
            raise PermissionError("clean_before_s 只有在用户确认该区间没有演唱后才能使用")


def lufs(x: np.ndarray, sr: int) -> float:
    return float(pyln.Meter(sr).integrated_loudness(x))


def gain_to(x: np.ndarray, target: float, sr: int) -> tuple[np.ndarray, float]:
    current = lufs(x, sr)
    if not np.isfinite(current) or current < -70:
        return x, 0.0
    gain = target - current
    # Preserve aip_mix_v1.gain_to's internal float32 scaling for regression.
    return (x * 10 ** (gain / 20)).astype(np.float32), float(gain)


def basic_vocal_chain(vocal: np.ndarray, sr: int, target: float) -> tuple[np.ndarray, float]:
    vocal = sosfiltfilt(butter(2, 75, btype="highpass", fs=sr, output="sos"), vocal, axis=0)
    vocal = Pedalboard([Compressor(threshold_db=-26, ratio=2.2, attack_ms=12,
                                   release_ms=140)])(vocal, sr)
    return gain_to(vocal, target, sr)


def clean_countin_noise(vocal: np.ndarray, sr: int, settings: MixSettings) -> None:
    if settings.clean_before_s is None:
        return
    end = int(round(settings.clean_before_s * sr))
    fade = int(round(settings.fade_in_s * sr))
    if not 0 <= end < len(vocal) or fade < 0 or end + fade > len(vocal):
        raise ValueError("clean_before_s/fade_in_s 超出人声范围")
    vocal[:end] = 0
    if fade:
        vocal[end:end + fade] *= np.linspace(0, 1, fade)[:, None]


def phrase_loudness(vocal: np.ndarray, sr: int, phrases: list[dict[str, Any]]) -> list[float]:
    meter = pyln.Meter(sr)
    values = []
    for phrase in phrases:
        segment = vocal[int(phrase["start_s"] * sr):int(phrase["end_s"] * sr)]
        if len(segment) < int(.35 * sr):
            raise ValueError(f"{phrase['name']} 短于 0.35s，无法稳定测量 LUFS")
        value = float(meter.integrated_loudness(segment))
        if not np.isfinite(value) or value < -70:
            raise ValueError(f"{phrase['name']} 接近静音，不能作为自动平衡对象")
        values.append(value)
    return values


def automation_curve(n: int, sr: int, phrases: list[dict[str, Any]],
                     gains: np.ndarray, smoothing_ms: float = 65.0) -> np.ndarray:
    target_db = np.zeros(n, dtype=np.float64)
    for phrase, gain in zip(phrases, gains):
        target_db[int(phrase["start_s"] * sr):int(phrase["end_s"] * sr)] = gain
    sigma = max(1.0, smoothing_ms / 1000.0 * sr)
    return gaussian_filter1d(target_db, sigma=sigma, mode="constant", cval=0.0)


def vocal_activity_envelope(vocal: np.ndarray, sr: int, n: int,
                            threshold_db: float = -45.0) -> np.ndarray:
    """Smoothed 0–1 vocal activity shared by full-band and dynamic-EQ ducking."""
    hop = int(.01 * sr)
    frames = n // hop
    mono = vocal[:frames * hop].reshape(frames, hop, vocal.shape[1])
    rms = np.sqrt(np.mean(mono ** 2, axis=(1, 2)) + 1e-20)
    active = (20 * np.log10(rms + 1e-12) > threshold_db).astype(float)
    smoothed = np.zeros(frames)
    env = 0.0
    for i, value in enumerate(active):
        coef = np.exp(-1 / (3 if value > env else 22))
        env = coef * env + (1 - coef) * value
        smoothed[i] = env
    return np.interp(np.arange(n), np.arange(frames) * hop + hop / 2, smoothed)


def smooth_active_duck(vocal: np.ndarray, sr: int, n: int,
                       depth_db: float = -2.2, threshold_db: float = -45.0) -> np.ndarray:
    hop = int(.01 * sr)
    frames = n // hop
    mono = vocal[:frames * hop].reshape(frames, hop, vocal.shape[1])
    rms = np.sqrt(np.mean(mono ** 2, axis=(1, 2)) + 1e-20)
    active = (20 * np.log10(rms + 1e-12) > threshold_db).astype(float)
    smoothed = np.zeros(frames)
    env = 0.0
    for i, value in enumerate(active):
        coef = np.exp(-1 / (3 if value > env else 22))
        env = coef * env + (1 - coef) * value
        smoothed[i] = env
    curve_db = depth_db * smoothed
    return np.interp(np.arange(n), np.arange(frames) * hop + hop / 2, curve_db)


def true_peak_db(x: np.ndarray) -> float:
    y = resample_poly(x, 4, 1, axis=0)
    return 20 * np.log10(float(np.max(np.abs(y))) + 1e-12)


def limiter(x: np.ndarray, ceil_db: float, sr: int, lookahead_ms: float = 5.0,
            release_ms: float = 120.0, fp_ms: float = 1.0) -> np.ndarray:
    x = x.astype(np.float32)
    threshold = 10 ** (ceil_db / 20)
    env = np.max(np.abs(x), axis=1)
    need = np.minimum(1.0, threshold / (env + 1e-9))
    n = max(1, int(sr * fp_ms / 1000))
    frames = len(need) // n
    if frames == 0:
        return x.copy()
    fmin = need[:frames * n].reshape(frames, n).min(axis=1)
    lookahead = max(1, int(lookahead_ms / fp_ms))
    pad = np.pad(fmin, (0, lookahead), constant_values=1.0)
    fmin_la = np.lib.stride_tricks.sliding_window_view(pad, lookahead + 1).min(axis=1)[:frames]
    rise = fp_ms / release_ms
    gain = np.empty(frames)
    current = 1.0
    for i in range(frames):
        current = min(fmin_la[i], current + rise)
        gain[i] = current
    tail = np.full(len(need) - frames * n, gain[-1])
    gain = np.concatenate([gain, tail])
    centers = (np.arange(len(gain)) + .5) * n
    interpolation = np.interp(np.arange(len(x), dtype=np.float64), centers, gain)
    return x * interpolation[:, None]


def master(x: np.ndarray, sr: int, target: float = -14.0,
           ceiling: float = -1.0) -> tuple[np.ndarray, float, float, float, float]:
    gain_db = target - lufs(x, sr)
    internal_ceil = ceiling - .5
    y = x
    loudness = lufs(x, sr)
    peak = true_peak_db(x)
    for _ in range(8):
        y = limiter(x * 10 ** (gain_db / 20), internal_ceil, sr)
        loudness = lufs(y, sr)
        peak = true_peak_db(y)
        if peak > ceiling:
            internal_ceil -= (peak - ceiling) + .05
        elif loudness < target - .05:
            gain_db += target - loudness
        elif loudness > target + .05:
            gain_db -= loudness - target
        else:
            break
    return y, loudness, peak, gain_db, internal_ceil


def bus_diagnostics(dry_lead: np.ndarray, wet: np.ndarray | None,
                    backing: np.ndarray, sr: int) -> dict[str, Any]:
    """Whole-timeline stem comparison; diagnostic, not a masking certificate.

    Integrated LUFS uses pyloudnorm's EBU R128 implementation. Band RMS uses a
    fourth-order Butterworth design with zero-phase filtfilt, unlike the legacy
    STFT power estimate in band_power_db. Pauses and the padded/extended tail are included
    so that A/B versions share the exact same measurement scope.
    """
    from scipy.signal import sosfiltfilt

    vocal = dry_lead if wet is None else dry_lead + wet
    meter = pyln.Meter(sr)
    sos = butter(4, [200, 4000], btype="bandpass", fs=sr, output="sos")

    def item(x: np.ndarray) -> dict[str, float]:
        mono_band = sosfiltfilt(sos, x, axis=0)
        rms = 20 * math.log10(float(np.sqrt(np.mean(x ** 2))) + 1e-12)
        band_rms = 20 * math.log10(
            float(np.sqrt(np.mean(mono_band ** 2))) + 1e-12)
        return {"integrated_lufs": float(meter.integrated_loudness(x)),
                "rms_dbfs": rms, "band_200_4000_rms_dbfs": band_rms}

    vocal_metrics = item(vocal)
    dry_metrics = item(dry_lead)
    backing_metrics = item(backing)
    return {
        "scope": "full output timeline, including pauses, vocal pad and effect tail; "
                 "not phrase-level evidence and not a speech-intelligibility test",
        "vocal_bus_dry_plus_wet": vocal_metrics,
        "dry_lead": dry_metrics,
        "backing_after_static_and_dynamic_processing": backing_metrics,
        "vocal_minus_backing_integrated_lufs": (
            vocal_metrics["integrated_lufs"] - backing_metrics["integrated_lufs"]),
        "vocal_minus_backing_rms_db": vocal_metrics["rms_dbfs"] - backing_metrics["rms_dbfs"],
        "vocal_minus_backing_band_200_4000_rms_db": (
            vocal_metrics["band_200_4000_rms_dbfs"]
            - backing_metrics["band_200_4000_rms_dbfs"]),
        "algorithm": "pyloudnorm integrated LUFS + 4th-order zero-phase "
                     "Butterworth 200-4000Hz RMS; stereo samples averaged by RMS",
    }


def band_power_db(x: np.ndarray, windows_s: list[tuple[float, float]], sr: int,
                  lo: float = 200, hi: float = 4000, nfft: int = 2048,
                  hop: int = 512) -> float:
    mono = x.mean(axis=1)
    freqs = np.fft.rfftfreq(nfft, 1 / sr)
    band = (freqs >= lo) & (freqs <= hi)
    window = np.hanning(nfft)
    powers = []
    for start, end in windows_s:
        segment = mono[int(start * sr):int(end * sr)]
        if len(segment) < nfft:
            continue
        frames = np.lib.stride_tricks.sliding_window_view(segment, nfft)[::hop]
        spectrum = np.abs(np.fft.rfft(frames * window, axis=1)) ** 2
        powers.append(spectrum[:, band].sum(axis=1).mean())
    return 10 * np.log10(float(np.mean(powers)) + 1e-20) if powers else float("nan")


def mix_phrases(vocal: np.ndarray, backing: np.ndarray, sr: int,
                phrases: list[dict[str, Any]], settings: MixSettings,
                vocal_processing: dict[str, Any] | None = None,
                space_processing: dict[str, Any] | None = None,
                backing_processing: dict[str, Any] | None = None,
                sample_info: dict[str, Any] | None = None) -> dict[str, Any]:
    settings.validate()
    if settings.vocal_mode == "raw-basic":
        vocal, process_gain = basic_vocal_chain(vocal, sr, settings.vocal_target_lufs)
    else:
        process_gain = 0.0
    clean_countin_noise(vocal, sr, settings)
    vocal, chain_info = apply_vocal_chain(vocal, sr, vocal_processing)
    before = phrase_loudness(vocal, sr, phrases)
    enabled = [i for i, p in enumerate(phrases) if p["balance"]]
    target = (settings.target_phrase_lufs if settings.target_phrase_lufs is not None
              else float(np.median([before[i] for i in enabled])))
    gains = np.zeros(len(phrases))
    for i in enabled:
        gains[i] = float(np.clip(target - before[i], -settings.max_cut_db,
                                 settings.max_boost_db))
    for iteration in range(2):
        curve = automation_curve(len(vocal), sr, phrases, gains, settings.smoothing_ms)
        balanced = vocal * 10 ** (curve[:, None] / 20)
        levels = phrase_loudness(balanced, sr, phrases)
        if iteration == 0:
            for i in enabled:
                correction = float(np.clip(target - levels[i],
                                            -settings.residual_correction_db,
                                            settings.residual_correction_db))
                gains[i] = float(np.clip(gains[i] + correction,
                                         -settings.max_cut_db, settings.max_boost_db))
    curve = automation_curve(len(vocal), sr, phrases, gains, settings.smoothing_ms)
    balanced = vocal * 10 ** (curve[:, None] / 20)
    after = phrase_loudness(balanced, sr, phrases)

    # Time-based effects are post-balance: repeats/tails must not change the
    # phrase LUFS measurements or the gains calculated above. The duck detector
    # intentionally still follows the dry balanced lead, not its tails.
    space_result = apply_space(balanced, sr, space_processing)
    lead = space_result["lead"]

    original_frames = len(balanced)
    output_frames = len(lead)
    tail_frames = output_frames - original_frames
    backing = backing * 10 ** (settings.backing_gain_db / 20)
    activity = vocal_activity_envelope(balanced, sr, original_frames)
    if backing_processing and backing_processing.get("enabled"):
        backing = apply_backing_dynamic_eq(backing, sr, backing_processing, activity)
    duck_db = smooth_active_duck(balanced, sr, original_frames, settings.duck_depth_db)
    if tail_frames:
        # The optional space-only tail has no dry vocal or backing. Extend the
        # duck curve at unity for array alignment; the backing tail is silence.
        duck_db = np.pad(duck_db, (0, tail_frames), constant_values=0.0)
        backing = np.pad(backing, ((0, tail_frames), (0, 0)))
        activity = np.pad(activity, (0, tail_frames), constant_values=0.0)
    ducked = backing * 10 ** (duck_db[:, None] / 20)
    mix = lead + ducked
    mastered, master_loudness, tp, master_gain, limiter_ceil = master(
        mix, sr, settings.master_target_lufs, settings.true_peak_ceil_db)
    rows = []
    for i, phrase in enumerate(phrases):
        requested = target - before[i] if i in enabled else 0.0
        rows.append({
            "phrase": phrase["name"], "start_s": phrase["start_s"], "end_s": phrase["end_s"],
            "balance": phrase["balance"], "before_lufs": round(before[i], 4),
            "gain_db": round(float(gains[i]), 4), "requested_gain_db": round(requested, 4),
            "after_lufs": round(after[i], 4), "target_main_lufs": round(target, 4),
            "at_gain_limit": bool(i in enabled and abs(gains[i] - requested) > .05),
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
        "vocal_peak_dbfs": float(20 * np.log10(np.max(np.abs(balanced)) + 1e-12)),
        "duration_s": len(lead) / sr,
        "time_stretch": False, "pitch_quantization": False,
        "denoise_repeated": False,
        "master_lufs": float(master_loudness),
        "true_peak_dbfs": float(tp),
        "master_gain_db": float(master_gain),
        "limiter_internal_ceil_db": float(limiter_ceil),
        "final_peak_dbfs": float(20 * np.log10(np.max(np.abs(mastered)) + 1e-12)),
    }
    # Opt-in only: a plan without EQ/de-esser keeps the historical report shape.
    if chain_info.get("enabled"):
        report["vocal_processing"] = chain_info
    if space_result["info"] is not None:
        report["space_processing"] = space_result["info"]
    if sample_info:
        # A sample has one whole-vocal measurement window, not phrase windows.
        # Its zero spread/error must never be presented as phrase uniformity.
        report["sample"] = {**sample_info, "phrase_balance_performed": False,
                            "note": "全曲仅一个 0dB 测量窗；未做逐句平衡，"
                                    "spread/error 不代表乐句均匀度"}
    return {
        "vocal": vocal, "balanced": balanced,
        "dry_lead": space_result["dry_lead"], "lead_with_space": lead,
        "space_wet": space_result["space_wet"],
        "backing": backing, "ducked": ducked,
        "mix": mix, "mastered": mastered, "rows": rows, "report": report,
    }
