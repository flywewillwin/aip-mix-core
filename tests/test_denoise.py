"""Opt-in single-pass denoise: validation, effect and render integration."""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

import numpy as np
import soundfile as sf

from aip_mix.config import load_config
from aip_mix.denoise import denoise_audio, validate_denoise
from aip_mix.engine import MixSettings
from aip_mix.render import render_mix
from aip_mix.verify import verify_mix
from helpers import SR, make_song, tone, write_wav


def _rms_db(x) -> float:
    data = np.asarray(x, dtype=np.float64)
    return float(20 * np.log10(np.sqrt(np.mean(data ** 2)) + 1e-20))


class DenoiseValidationTests(unittest.TestCase):
    def test_absent_block_is_disabled(self):
        cfg, errors = validate_denoise(None)
        self.assertIsNone(cfg)
        self.assertEqual(errors, [])

    def test_defaults(self):
        cfg, errors = validate_denoise({"enabled": True})
        self.assertEqual(errors, [])
        self.assertEqual(cfg["method"], "spectral_subtraction")
        self.assertEqual(cfg["alpha"], 1.5)
        self.assertEqual(cfg["beta"], 0.03)
        self.assertEqual(cfg["noise_seconds"], "auto")
        self.assertEqual(cfg["apply_to"], ["lead"])

    def test_ranges_and_unknown_fields(self):
        cases = [
            {"enabled": True, "alpha": 0.5},
            {"enabled": True, "beta": 0.5},
            {"enabled": True, "noise_seconds": 0.1},
            {"enabled": True, "apply_to": ["drums"]},
            {"enabled": True, "method": "ai"},
            {"enabled": True, "surprise": 1},
        ]
        for raw in cases:
            cfg, errors = validate_denoise(raw)
            self.assertIsNone(cfg, raw)
            self.assertTrue(errors, raw)


class DenoiseAudioTests(unittest.TestCase):
    def test_reduces_noise_floor_and_keeps_tone(self):
        rng = np.random.default_rng(7)
        noise = 0.003 * rng.standard_normal((SR * 3, 2))
        tone_part = tone(2.0, 0.08)
        signal = noise.copy()
        signal[SR:SR + len(tone_part)] += tone_part
        audio = signal.astype(np.float32)

        cleaned, info = denoise_audio(audio, SR, {
            "noise_seconds": 0.6, "alpha": 2.5, "beta": 0.02})
        self.assertTrue(info["applied"])
        self.assertEqual(len(cleaned), len(audio))
        self.assertAlmostEqual(float(info["alpha"]), 2.5)

        noise_before = _rms_db(audio[:SR])
        noise_after = _rms_db(cleaned[:SR])
        self.assertLess(noise_after, noise_before - 5.0,
                        f"noise floor should drop: {noise_before} -> {noise_after}")

        a = audio[SR:SR + len(tone_part), 0]
        b = cleaned[SR:SR + len(tone_part), 0]
        corr = float(np.corrcoef(a, b)[0, 1])
        self.assertGreater(corr, 0.97, f"tone must survive, corr={corr}")


    def test_auto_skips_when_no_credible_noise_frames(self):
        """A pure tone with digital silence must not be "denoised" into mush."""
        t = np.arange(SR) / SR
        audio = np.column_stack([0.08 * np.sin(2 * np.pi * 220 * t)] * 2).astype("float32")
        cleaned, info = denoise_audio(audio, SR, {
            "noise_seconds": "auto", "alpha": 1.5, "beta": 0.03})
        self.assertFalse(info["applied"])
        self.assertIn(info["reason"], {"no_noise_like_frames", "already_clean"})
        np.testing.assert_allclose(cleaned, audio, atol=1e-6)

    def test_short_clip_is_skipped(self):
        audio = np.zeros((SR // 4, 2), dtype=np.float32)
        cleaned, info = denoise_audio(audio, SR, {
            "noise_seconds": "auto", "alpha": 2.0, "beta": 0.02})
        self.assertFalse(info["applied"])
        self.assertEqual(info["reason"], "too_short")


class DenoiseRenderTests(unittest.TestCase):
    def test_plan_block_applies_and_verify_accepts(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            vocal, backing, plan = make_song(root / "src")
            data = json.loads(plan.read_text(encoding="utf-8"))
            data["vocal_denoise"] = {
                "enabled": True, "alpha": 2.0, "beta": 0.02,
                "noise_seconds": 0.5, "apply_to": ["lead"],
                "purpose": "测试：单次降噪接入",
            }
            plan.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")

            config = load_config()
            config["ffmpeg"] = None
            out = root / "out"
            result = render_mix(
                vocal=vocal, backing=backing, plan=plan, out=out, config=config,
                settings=MixSettings(vocal_mode="raw-basic"),
                trim_countin_bars=1, bpm=120, skip_mp3=True,
                confirm_same_origin=True)
            report = result["report"]
            self.assertTrue(report["denoise_applied"])
            self.assertTrue(report["vocal_denoise"]["tracks"]["lead"]["applied"])
            self.assertTrue(result["verification"]["ok"], result["verification"]["errors"])

            verified = verify_mix(out, config)
            self.assertTrue(verified["ok"], verified["errors"])
            self.assertTrue(verified["metrics"]["denoise_applied"])

    def test_au_processed_refuses_denoise(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            vocal, backing, plan = make_song(root / "src")
            data = json.loads(plan.read_text(encoding="utf-8"))
            data["vocal_denoise"] = {"enabled": True, "noise_seconds": 0.5}
            plan.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
            config = load_config()
            config["ffmpeg"] = None
            with self.assertRaises(Exception) as ctx:
                render_mix(vocal=vocal, backing=backing, plan=plan,
                           out=root / "out", config=config,
                           settings=MixSettings(vocal_mode="au-processed"),
                           trim_countin_bars=1, bpm=120, skip_mp3=True,
                           confirm_same_origin=True)
            self.assertIn("raw-basic", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
