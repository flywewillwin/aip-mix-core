from __future__ import annotations

import copy
import json
import tempfile
import unittest
from pathlib import Path

import numpy as np
import soundfile as sf

from aip_mix.config import load_config
from aip_mix.engine import MixSettings
from aip_mix.phrases import PhrasePlanError, validate_plan
from aip_mix.render import render_mix, sha256
from aip_mix.vocal_chain import (REPAIR_EQ_BANDS, apply_vocal_chain, default_repair_blocks,
                                 deess, validate_vocal_processing, vocal_eq)
from helpers import SR, confirmed_plan, make_song, write_wav


def band_energy_db(audio: np.ndarray, low: float, high: float, sr: int = SR) -> float:
    mono = audio.mean(axis=1) if audio.ndim > 1 else audio
    spectrum = np.abs(np.fft.rfft(mono * np.hanning(len(mono)))) ** 2
    freqs = np.fft.rfftfreq(len(mono), 1 / sr)
    mask = (freqs >= low) & (freqs <= high)
    return float(10 * np.log10(spectrum[mask].sum() + 1e-20))


def sine(freq: float, duration: float, amplitude: float = .1) -> np.ndarray:
    t = np.arange(round(duration * SR)) / SR
    mono = amplitude * np.sin(2 * np.pi * freq * t)
    return np.column_stack([mono, mono])


class PlanFieldsTests(unittest.TestCase):
    def test_absent_fields_keep_processing_off(self):
        result = validate_plan(confirmed_plan(), 12)
        self.assertFalse(result["vocal_processing"]["enabled"])
        self.assertEqual(result["vocal_processing"]["eq_bands"], [])
        self.assertIsNone(result["vocal_processing"]["deess"])
        self.assertNotIn("style_intent", result)

    def test_style_text_and_chain_are_recorded(self):
        data = copy.deepcopy(confirmed_plan())
        data["style_intent"] = {"primary": "温暖贴耳", "secondary": ["空气感"],
                                "avoid": ["刺耳"], "note": "用户原话：想更近一点"}
        data["vocal_eq"] = {"bands": [
            {"type": "peak", "freq": 320, "gain_db": -2.0, "q": 2.0},
            {"type": "highpass", "freq": 80},
            {"type": "highshelf", "freq": 10000, "gain_db": 1.5}]}
        data["deess"] = {"enabled": True, "reduction_db": 3}
        result = validate_plan(data, 12)
        self.assertEqual(result["style_intent"]["primary"], "温暖贴耳")
        self.assertTrue(result["vocal_processing"]["enabled"])
        self.assertEqual(len(result["vocal_processing"]["eq_bands"]), 3)
        self.assertEqual(result["vocal_processing"]["deess"]["low_hz"], 4000.0)

    def test_disabled_blocks_stay_off(self):
        data = copy.deepcopy(confirmed_plan())
        data["vocal_eq"] = {"bands": []}
        data["deess"] = {"enabled": False}
        result = validate_plan(data, 12)
        self.assertFalse(result["vocal_processing"]["enabled"])

    def test_bad_values_rejected(self):
        mutations = {
            "style_primary": {"style_intent": {"primary": "  "}},
            "style_unknown": {"style_intent": {"primary": "清冷", "mood": "x"}},
            "style_secondary": {"style_intent": {"primary": "清冷", "secondary": "空气感"}},
            "eq_type": {"vocal_eq": {"bands": [{"type": "shelf", "freq": 500, "gain_db": 1}]}},
            "eq_freq": {"vocal_eq": {"bands": [{"type": "peak", "freq": 30000,
                                                "gain_db": 1, "q": 1}]}},
            "eq_gain": {"vocal_eq": {"bands": [{"type": "peak", "freq": 500,
                                                "gain_db": 20, "q": 1}]}},
            "eq_many": {"vocal_eq": {"bands": [
                {"type": "peak", "freq": 500 + i, "gain_db": 1, "q": 1} for i in range(9)]}},
            "eq_unknown_field": {"vocal_eq": {"bands": [
                {"type": "peak", "freq": 500, "gain_db": 1, "q": 1, "slope": 2}]}},
            "deess_range": {"deess": {"enabled": True, "reduction_db": 20}},
            "deess_band": {"deess": {"enabled": True, "low_hz": 6000, "high_hz": 6100}},
            "deess_bool": {"deess": {"enabled": "yes"}},
            "deess_unknown": {"deess": {"enabled": True, "ratio": 3}},
        }
        for name, patch in mutations.items():
            data = copy.deepcopy(confirmed_plan())
            data.update(patch)
            with self.subTest(name=name), self.assertRaises(PhrasePlanError):
                validate_plan(data, 12)

    def test_validate_vocal_processing_is_side_effect_free(self):
        plan = {"vocal_eq": {"bands": []}, "deess": None}
        first = validate_vocal_processing(plan)
        second = validate_vocal_processing(plan)
        self.assertEqual(first, second)
        self.assertEqual(first["errors"], [])

    def test_repair_defaults_are_visible_and_contain_no_emotional_moves(self):
        blocks = default_repair_blocks()
        bands = blocks["vocal_eq"]["bands"]
        self.assertEqual([(b["type"], b["freq"]) for b in bands],
                         [("highpass", 80.0), ("peak", 220.0), ("peak", 380.0)])
        self.assertTrue(all(b["gain_db"] <= 0 for b in bands))
        self.assertNotIn("highshelf", [b["type"] for b in bands])
        self.assertEqual(blocks["deess"]["reduction_db"], 3.0)
        # Every block carries a human-readable reason and survives validation.
        validated = validate_vocal_processing(blocks)
        self.assertEqual(validated["errors"], [])
        self.assertTrue(validated["enabled"])
        self.assertTrue(all(b.get("purpose") for b in validated["eq_bands"]))
        self.assertTrue(validated["deess"].get("purpose"))
        # Mutating the returned copy must not change the module defaults.
        blocks["vocal_eq"]["bands"][0]["freq"] = 999
        self.assertEqual(REPAIR_EQ_BANDS[0]["freq"], 80.0)

    def test_repair_blocks_can_be_deleted_or_trimmed_in_plan(self):
        data = copy.deepcopy(confirmed_plan())
        data.update(default_repair_blocks())
        data["vocal_eq"]["bands"] = [b for b in data["vocal_eq"]["bands"]
                                     if b["freq"] != 380.0]
        data["deess"] = {"enabled": False}
        result = validate_plan(data, 12)
        self.assertEqual([b["freq"] for b in result["vocal_processing"]["eq_bands"]],
                         [80.0, 220.0])
        self.assertFalse(result["vocal_processing"]["deess"]["enabled"])
        data.pop("vocal_eq")
        data.pop("deess")
        self.assertFalse(validate_plan(data, 12)["vocal_processing"]["enabled"])

    def test_unknown_top_level_field_rejected(self):
        data = copy.deepcopy(confirmed_plan())
        data["air_brightness"] = 3
        with self.assertRaises(PhrasePlanError):
            validate_plan(data, 12)

    def test_legacy_import_never_gets_repair_blocks(self):
        from aip_mix.phrases import import_legacy_plan
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "old-plan.json"
            path.write_text(json.dumps(confirmed_plan()), encoding="utf-8")
            imported = import_legacy_plan(path)
        self.assertNotIn("vocal_eq", imported)
        self.assertNotIn("deess", imported)
        self.assertNotIn("processing_policy", imported)


class ProcessorTests(unittest.TestCase):
    def test_eq_cuts_one_band_and_leaves_others(self):
        audio = sine(320, 2.0, .1)
        cut = vocal_eq(audio, SR, [{"type": "peak", "freq": 320, "gain_db": -6.0, "q": 1.5}])
        drop = band_energy_db(cut, 300, 340) - band_energy_db(audio, 300, 340)
        self.assertLess(drop, -4.0)
        other = sine(5000, 2.0, .1)
        other_cut = vocal_eq(other, SR, [{"type": "peak", "freq": 320, "gain_db": -6.0, "q": 1.5}])
        drift = band_energy_db(other_cut, 4800, 5200) - band_energy_db(other, 4800, 5200)
        self.assertLess(abs(drift), 0.5)

    def test_high_shelf_adds_air(self):
        audio = sine(12000, 2.0, .05)
        bright = vocal_eq(audio, SR, [{"type": "highshelf", "freq": 8000, "gain_db": 6.0}])
        lift = band_energy_db(bright, 11500, 12500) - band_energy_db(audio, 11500, 12500)
        self.assertGreater(lift, 4.0)

    def test_deess_reduces_only_sibilance(self):
        bed = sine(220, 3.0, .05)
        t = np.arange(len(bed)) / SR
        bursts = np.zeros(len(bed))
        for start, amplitude in ((.4, .08), (1.4, .2), (2.4, .5)):
            gate = (t >= start) & (t < start + .08)
            bursts[gate] = amplitude * np.sin(2 * np.pi * 6500 * t[gate])
        audio = np.column_stack([bed[:, 0] + bursts, bed[:, 1] + bursts])
        out, measured = deess(audio, SR, reduction_db=4.0)
        self.assertGreater(measured, 0.5)
        loud = slice(int(2.4 * SR), int(2.48 * SR))
        before = band_energy_db(audio[loud], 6000, 7000)
        after = band_energy_db(out[loud], 6000, 7000)
        self.assertLess(after - before, -0.5)
        low_before = band_energy_db(audio, 200, 240)
        low_after = band_energy_db(out, 200, 240)
        self.assertLess(abs(low_after - low_before), 0.3)

    def test_apply_vocal_chain_disabled_is_a_no_op(self):
        audio = sine(220, 1.0, .1)
        for processing in (None, {"enabled": False, "eq_bands": [], "deess": None}):
            out, info = apply_vocal_chain(audio, SR, processing)
            self.assertIs(out, audio)
            self.assertFalse(info["enabled"])

    def test_apply_order_deess_then_eq(self):
        audio = sine(6500, 1.0, .3)
        processing = {"enabled": True,
                      "deess": {"enabled": True, "low_hz": 4000, "high_hz": 10000,
                                "reduction_db": 4.0, "attack_ms": 1.0, "release_ms": 40.0},
                      "eq_bands": [{"type": "highshelf", "freq": 10000, "gain_db": 2.0,
                                    "q": 0.707}]}
        out, info = apply_vocal_chain(audio, SR, processing)
        self.assertTrue(info["enabled"])
        self.assertEqual(info["eq"]["count"], 1)
        self.assertIn("max_reduction_db", info["deess"])


class SuggestPlanTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.config = load_config()
        self.config["ffmpeg"] = None
        self.config["run_root"] = str(self.root / "runs")

    def tearDown(self):
        self.temp.cleanup()

    def test_suggested_plan_contains_visible_repair_defaults(self):
        from aip_mix.cli import _suggest
        vocal_path, _, _ = make_song(self.root / "src")
        target = self.root / "runs" / "candidate.json"
        result = _suggest(str(vocal_path), str(target), self.config)
        self.assertIn("repair_defaults", result)
        plan = json.loads(target.read_text(encoding="utf-8-sig"))
        self.assertEqual(plan["source"], "candidate")
        self.assertEqual([b["freq"] for b in plan["vocal_eq"]["bands"]],
                         [80.0, 220.0, 380.0])
        self.assertTrue(plan["deess"]["enabled"])
        self.assertIn("processing_policy", plan)
        # A candidate still cannot render, but the visible plan validates structurally.
        with self.assertRaises(PhrasePlanError):
            validate_plan(plan, 12)
        normalized = validate_plan(plan, 12, require_confirmation=False)
        self.assertTrue(normalized["vocal_processing"]["enabled"])


class RenderChainTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.vocal, self.backing, self.plan = make_song(self.root / "src")
        self.config = load_config()
        self.config["ffmpeg"] = None

    def tearDown(self):
        self.temp.cleanup()

    def plan_variant(self, patch: dict, name: str) -> Path:
        data = json.loads(self.plan.read_text(encoding="utf-8"))
        data.update(copy.deepcopy(patch))
        path = self.root / "src" / name
        path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        return path

    def render(self, plan: Path, out: str):
        return render_mix(vocal=self.vocal, backing=self.backing, plan=plan,
                          out=self.root / out, config=self.config,
                          settings=MixSettings(), skip_mp3=True, confirm_same_origin=True)

    def test_chain_and_style_intent_reach_report_and_delivery(self):
        plan = self.plan_variant({
            "style_intent": {"primary": "温暖贴耳", "secondary": ["私语感"]},
            "vocal_eq": {"bands": [{"type": "peak", "freq": 320, "gain_db": -2.0, "q": 2.0}]},
            "deess": {"enabled": True, "reduction_db": 3.0}},
            "plan-chain.json")
        result = self.render(plan, "out-chain")
        self.assertTrue(result["verification"]["ok"], result["verification"]["errors"])
        report = json.loads((self.root / "out-chain" / "混音报告.json").read_text(encoding="utf-8"))
        self.assertTrue(report["vocal_processing"]["enabled"])
        self.assertEqual(report["vocal_processing"]["eq"]["count"], 1)
        self.assertEqual(report["style_intent"]["primary"], "温暖贴耳")
        delivery = json.loads(
            (self.root / "out-chain" / "delivery-manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(delivery["style_intent"]["secondary"], ["私语感"])
        self.assertTrue(delivery["vocal_processing"]["enabled"])

    def test_repair_defaults_render_with_visible_purposes(self):
        plan = self.plan_variant(default_repair_blocks(), "plan-repair.json")
        result = self.render(plan, "out-repair")
        self.assertTrue(result["verification"]["ok"], result["verification"]["errors"])
        processing = result["report"]["vocal_processing"]
        self.assertEqual(processing["eq"]["count"], 3)
        self.assertTrue(all(band.get("purpose") for band in processing["eq"]["bands"]))
        self.assertIn("purpose", processing["deess"])

    def test_plan_without_fields_is_byte_identical_audio(self):
        plain = self.render(self.plan, "out-plain")
        self.assertTrue(plain["verification"]["ok"], plain["verification"]["errors"])
        disabled = self.plan_variant({"vocal_eq": {"bands": []}, "deess": {"enabled": False}},
                                     "plan-disabled.json")
        other = self.render(disabled, "out-disabled")
        self.assertTrue(other["verification"]["ok"], other["verification"]["errors"])
        for name in ("母带_完整时间轴.wav", "混音_未母带.wav", "分轨/lead_逐句平衡.wav"):
            self.assertEqual(sha256(self.root / "out-plain" / name),
                             sha256(self.root / "out-disabled" / name), name)
        report = json.loads((self.root / "out-plain" / "混音报告.json").read_text(encoding="utf-8"))
        self.assertNotIn("vocal_processing", report)
        self.assertNotIn("style_intent", report)

    def test_report_claiming_processing_without_plan_fails_verify(self):
        plan = self.plan_variant({
            "vocal_eq": {"bands": [{"type": "peak", "freq": 320, "gain_db": -2.0, "q": 2.0}]}},
            "plan-eq.json")
        self.render(plan, "out-eq")
        report_path = self.root / "out-eq" / "混音报告.json"
        report = json.loads(report_path.read_text(encoding="utf-8"))
        report["vocal_processing"]["eq"]["bands"][0]["gain_db"] = -6.0
        report_path.write_text(json.dumps(report), encoding="utf-8")
        from aip_mix.verify import verify_mix
        result = verify_mix(self.root / "out-eq", self.config)
        self.assertFalse(result["ok"])
        self.assertTrue(any("不一致" in error for error in result["errors"]))


if __name__ == "__main__":
    unittest.main()
