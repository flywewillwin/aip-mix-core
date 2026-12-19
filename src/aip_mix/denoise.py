"""Opt-in single-pass denoise for raw vocal takes.

Design rules (department contract):

* **Off unless the plan says so.** No denoise is ever injected implicitly; an
  absent ``vocal_denoise`` block is a literal no-op.
* **Single pass, never "repeated strong denoise".** The report records what was
  done and with which parameters; the tool refuses to run on a take the user
  already processed (``au-processed``) because that would stack processing.
* **Repair, not colour.** Spectral subtraction only reduces an estimated noise
  floor; it does not gate, de-ess, EQ, compress or stretch anything.

Algorithm: Berouti-style spectral subtraction on an STFT magnitude spectrum,
keeping the original phase. The noise profile comes either from an explicit
leading window or, in ``auto`` mode, from the quietest frames of the take.
"""
from __future__ import annotations

from typing import Any

import numpy as np
from scipy.ndimage import uniform_filter1d
from scipy.signal import istft, stft

METHOD = "spectral_subtraction"
ALLOWED_FIELDS = {"enabled", "method", "alpha", "beta", "noise_seconds",
                  "apply_to", "purpose"}
ALLOWED_TARGETS = ("lead", "support")


class DenoiseError(ValueError):
    def __init__(self, errors: list[str]):
        self.errors = errors
        super().__init__("降噪设置非法：\n- " + "\n- ".join(errors))


def validate_denoise(raw: Any) -> tuple[dict[str, Any] | None, list[str]]:
    """Validate the optional ``vocal_denoise`` block (absent = disabled)."""
    if raw is None:
        return None, []
    errors: list[str] = []
    if not isinstance(raw, dict):
        return None, ["vocal_denoise 必须是对象"]
    extra = set(raw) - ALLOWED_FIELDS
    if extra:
        errors.append(f"vocal_denoise 含未知字段：{sorted(extra)}")

    enabled = raw.get("enabled", False)
    if not isinstance(enabled, bool):
        errors.append("vocal_denoise.enabled 必须是布尔值")
        enabled = False

    method = raw.get("method", METHOD)
    if method != METHOD:
        errors.append(f"vocal_denoise.method 只支持 {METHOD!r}")

    alpha = raw.get("alpha", 1.5)
    try:
        alpha = float(alpha)
        if not 1.0 <= alpha <= 4.0:
            raise ValueError
    except (TypeError, ValueError):
        errors.append("vocal_denoise.alpha 必须在 1.0–4.0（越大去得越狠）")
        alpha = 1.5

    beta = raw.get("beta", 0.03)
    try:
        beta = float(beta)
        if not 0.0 <= beta <= 0.1:
            raise ValueError
    except (TypeError, ValueError):
        errors.append("vocal_denoise.beta 必须在 0.0–0.1（残噪地板，避免音乐噪声）")
        beta = 0.03

    noise_seconds = raw.get("noise_seconds", "auto")
    if noise_seconds != "auto":
        try:
            noise_seconds = float(noise_seconds)
            if not 0.2 <= noise_seconds <= 10.0:
                raise ValueError
        except (TypeError, ValueError):
            errors.append("vocal_denoise.noise_seconds 必须是 'auto' 或 0.2–10 秒")
            noise_seconds = "auto"

    apply_to = raw.get("apply_to", ["lead"])
    if not isinstance(apply_to, list) or not apply_to or \
            any(item not in ALLOWED_TARGETS for item in apply_to):
        errors.append(f"vocal_denoise.apply_to 必须是 {list(ALLOWED_TARGETS)} 的非空子集")
        apply_to = ["lead"]

    purpose = raw.get("purpose")
    if purpose is not None and (not isinstance(purpose, str) or not purpose.strip()):
        errors.append("vocal_denoise.purpose 必须是非空字符串")

    if errors:
        return None, errors
    return {
        "enabled": enabled,
        "method": METHOD,
        "alpha": alpha,
        "beta": beta,
        "noise_seconds": noise_seconds,
        "apply_to": list(apply_to),
        "purpose": purpose.strip() if isinstance(purpose, str) else None,
    }, []


def _dbfs(value: float) -> float:
    return float(20 * np.log10(max(float(value), 1e-12)))


def _noise_frames(magnitude: np.ndarray, sr: int, noise_seconds: float | str,
                  nperseg: int, noverlap: int) -> tuple[np.ndarray, str, float]:
    """Return (noise magnitude mean per bin, source, window seconds)."""
    hop = nperseg - noverlap
    total = magnitude.shape[1]
    frame_s = hop / sr

    if noise_seconds != "auto":
        frames = max(1, min(total, int(round(float(noise_seconds) / frame_s))))
        return magnitude[:, :frames].mean(axis=1), "explicit_window", frames * frame_s

    # auto: a noise profile must come from a window that actually contains room
    # tone. Pure digital silence teaches the subtractor nothing, and a tonal
    # onset is *signal*, not noise -- so require both "not digital silence" and
    # a noise-like (spectrally flat) frame before choosing.
    frame_rms = np.sqrt(np.mean(magnitude ** 2, axis=0) + 1e-20)
    frame_db = 20 * np.log10(frame_rms + 1e-20)
    loudest = float(np.percentile(frame_db, 90))
    digital_floor = max(-85.0, loudest - 70.0)
    eps = 1e-12
    flatness = (np.exp(np.mean(np.log(magnitude + eps), axis=0))
                / np.mean(magnitude + eps, axis=0))
    usable = np.where((frame_db > digital_floor) & (flatness > 0.12))[0]
    if usable.size < 3:
        return np.zeros(magnitude.shape[0]), "none", 0.0

    lead_frames = max(1, min(total, int(round(0.5 / frame_s))))
    lead_mean_db = float(np.mean(frame_db[:lead_frames]))
    lead_flat = float(np.mean(flatness[:lead_frames]))
    if (lead_mean_db > digital_floor and lead_mean_db <= loudest - 12.0
            and lead_flat > 0.12):
        return (magnitude[:, :lead_frames].mean(axis=1),
                "leading_quiet_window", lead_frames * frame_s)

    quiet_count = max(1, int(round(usable.size * 0.10)))
    order = usable[np.argsort(frame_db[usable])[:quiet_count]]
    return (magnitude[:, order].mean(axis=1), "quietest_usable_frames",
            quiet_count * frame_s)


def denoise_audio(audio: np.ndarray, sr: int,
                  cfg: dict[str, Any]) -> tuple[np.ndarray, dict[str, Any]]:
    """Run one deterministic spectral-subtraction pass on a stereo/mono array."""
    x = np.asarray(audio, dtype=np.float64)
    squeeze = x.ndim == 1
    if squeeze:
        x = x[:, None]
    if len(x) < int(0.3 * sr):
        return (x[:, 0] if squeeze else x), {
            "applied": False, "reason": "too_short", "method": METHOD}

    nperseg = 1024
    noverlap = 768

    # Safety guard for ``auto`` mode: if the estimated noise floor is already
    # far below the programme material, the "quietest frames" are probably the
    # signal's own onsets/tails, not noise. Subtracting them would thin out a
    # clean take, so skip instead of damaging it.
    if cfg.get("noise_seconds") == "auto":
        _, _, probe = stft(x[:, 0], fs=sr, nperseg=nperseg, noverlap=noverlap,
                           window="hann")
        probe_mag = np.abs(probe)
        probe_noise, probe_source, _ = _noise_frames(
            probe_mag, sr, "auto", nperseg, noverlap)
        if probe_source == "none":
            return (x[:, 0] if squeeze else x), {
                "applied": False,
                "reason": "no_noise_like_frames",
                "method": METHOD,
                "recommendation": (
                    "没有找到可信的噪声帧（安静段也可能是数字静音或音头），"
                    "未执行降噪；素材本身应该不需要。"),
            }
        noise_rms = float(np.sqrt(np.mean(probe_noise ** 2) + 1e-20))
        frame_rms = np.sqrt(np.mean(probe_mag ** 2, axis=0) + 1e-20)
        programme = float(np.percentile(frame_rms, 90))
        snr_db = float(20 * np.log10(max(programme, 1e-20) / max(noise_rms, 1e-20)))
        if snr_db > 35.0:
            return (x[:, 0] if squeeze else x), {
                "applied": False,
                "reason": "already_clean",
                "method": METHOD,
                "estimated_snr_db": round(snr_db, 1),
                "noise_source": probe_source,
                "recommendation": (
                    f"估计信噪比约 {snr_db:.0f} dB，素材已很干净；"
                    "没有执行降噪，避免削掉换气与气声。"),
            }

    out = np.zeros_like(x)
    profiles: list[dict[str, Any]] = []
    for channel in range(x.shape[1]):
        _, _, spectrum = stft(x[:, channel], fs=sr, nperseg=nperseg,
                              noverlap=noverlap, window="hann")
        magnitude = np.abs(spectrum)
        phase = spectrum / (magnitude + 1e-20)
        noise_mag, source, window_s = _noise_frames(
            magnitude, sr, cfg["noise_seconds"], nperseg, noverlap)
        before_floor = _dbfs(float(np.sqrt(np.mean(noise_mag ** 2) + 1e-20)))
        # Frequency-dependent over-subtraction: full strength below 6 kHz where
        # rumble/hum/room tone live, tapering above it so breath and "air" are
        # not scrubbed into a dull, lisping tail.
        freqs = np.linspace(0.0, sr / 2.0, magnitude.shape[0])
        alpha_curve = np.full_like(freqs, float(cfg["alpha"]))
        air = freqs > 6000.0
        if np.any(air):
            alpha_curve[air] = float(cfg["alpha"]) * np.interp(
                freqs[air], [6000.0, 12000.0, 20000.0], [1.0, 0.7, 0.55])
        gain = np.maximum(
            1.0 - alpha_curve[:, None] * (noise_mag[:, None] / (magnitude + 1e-20)),
            float(cfg["beta"]))
        # Smooth the gain surface so isolated bins do not turn into "musical
        # noise" (birdies); a 3-frame x 3-bin box is deliberately small.
        gain = uniform_filter1d(gain, size=3, axis=1, mode="nearest")
        gain = uniform_filter1d(gain, size=3, axis=0, mode="nearest")
        cleaned = magnitude * gain
        after_floor = _dbfs(float(np.sqrt(np.mean(
            np.maximum(noise_mag - cfg["alpha"] * noise_mag,
                       cfg["beta"] * noise_mag) ** 2) + 1e-20)))
        _, restored = istft(cleaned * phase, fs=sr, nperseg=nperseg,
                            noverlap=noverlap, window="hann")
        if len(restored) < len(x):
            restored = np.pad(restored, (0, len(x) - len(restored)))
        out[:, channel] = restored[:len(x)]
        profiles.append({
            "channel": channel,
            "noise_source": source,
            "noise_window_s": round(float(window_s), 3),
            "noise_floor_before_dbfs": round(before_floor, 2),
            "noise_floor_after_estimate_dbfs": round(after_floor, 2),
        })

    result = out[:, 0] if squeeze else out
    floors = [profile["noise_floor_before_dbfs"] for profile in profiles]
    quietest = max(floors) if floors else None  # dBFS values are negative
    recommendation = None
    if quietest is not None and quietest < -70.0:
        recommendation = ("素材底噪已很低（估计 %.1f dBFS），降噪收益有限，"
                          "建议不开，或先用小 alpha 试听" % quietest)
    return result.astype(np.float32), {
        "applied": True,
        "method": METHOD,
        "alpha": cfg["alpha"],
        "beta": cfg["beta"],
        "noise_seconds": cfg["noise_seconds"],
        "channels": int(x.shape[1]),
        "profiles": profiles,
        "recommendation": recommendation,
        "note": ("单次谱减；保留原始相位，不 gate、不压缩、不拉伸。"
                 "参数由 plan 显式给出，不是默认处理。"),
    }
