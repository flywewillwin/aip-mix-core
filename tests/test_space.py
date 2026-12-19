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
from aip_mix.space import render_space_wet, validate_space
from aip_mix.verify import verify_mix
from helpers import SR, confirmed_plan, make_song


def haze_space() -> dict:
    """A test-only combination; not a default or a song preset."""
    return {
        "reverb": {"enabled": True, "room_size": 0.55, "damping": 0.65,
                   "pre_delay_ms": 18.0, "wet": 0.16,
                   "purpose": "测试用朦胧空间"},
        "delay": {"enabled": True, "time_ms": 220.0, "feedback": 0.28,
                  "wet": 0.08, "purpose": "测试用尾字延迟"},
    }


class SpaceValidationTests(unittest.TestCase):
    def test_absent_and_disabled_are_off(self):
        self.assertFalse(validate_space(None)["enabled"])
        off = validate_space({"reverb": {"enabled": False},
                              "delay": {"enabled": False}})
        self.assertFalse(off["enabled"])
        self.assertEqual(off["errors"], [])
        self.assertFalse(validate_plan(confirmed_plan(), 12)["space_processing"]["enabled"])

    def test_enabled_effect_requires_all_audible_knobs(self):
        for effect, patch in (
                ("reverb", {"room_size": .5, "damping": .5, "wet": .2}),
                ("delay", {"feedback": .2, "wet": .1})):
            raw = {effect: patch}
            result = validate_space(raw)
            self.assertTrue(result["errors"], effect)
            self.assertIn("pre_delay_ms" if effect == "reverb" else "time_ms",
                          " ".join(result["errors"]))

    def test_ranges_and_unknown_fields_rejected(self):
        mutations = [
            {"reverb": {"enabled": True, "room_size": 2, "damping": .5,
                        "pre_delay_ms": 10, "wet": .2}},
            {"reverb": {"enabled": True, "room_size": .5, "damping": .5,
                        "pre_delay_ms": 10, "wet": .2, "width": 1}},
            {"delay": {"enabled": True, "time_ms": 10, "feedback": .2, "wet": .1}},
            {"delay": {"enabled": True, "time_ms": 220, "feedback": .95, "wet": .1}},
            {"delay": {"enabled": True, "time_ms": 220, "feedback": .2,
                       "wet": .1, "pingpong": True}},
            {"unknown": {}},
        ]
        for raw in mutations:
            with self.subTest(raw=raw):
                self.assertTrue(validate_space(raw)["errors"])

    def test_plan_accepts_haze_but_not_implicit_space(self):
        data = copy.deepcopy(confirmed_plan())
        data["space"] = haze_space()
        data["vocal_eq"] = {"bands": [
            {"type": "lowpass", "freq": 12000, "purpose": "雾感：磨掉一点空气锯齿"},
        ]}
        normalized = validate_plan(data, 12)
        self.assertTrue(normalized["space_processing"]["enabled"])
        self.assertEqual(len(normalized["vocal_processing"]["eq_bands"]), 1)
        # Adding style text alone must not enable reverb/delay.
        data.pop("space")
        data["style_intent"] = {"primary": "朦胧/雾感"}
        self.assertFalse(validate_plan(data, 12)["space_processing"]["enabled"])


class SpaceDspTests(unittest.TestCase):
    def test_disabled_is_silent_and_enabled_is_deterministic(self):
        rng = np.random.default_rng(7)
        dry = (rng.normal(0, .01, (SR * 2, 2))).astype(np.float32)
        self.assertEqual(float(np.max(np.abs(render_space_wet(
            dry, SR, {"enabled": False})))), 0.0)
        cfg = validate_space(haze_space())
        first = render_space_wet(dry, SR, cfg)
        second = render_space_wet(dry, SR, cfg)
        self.assertTrue(np.array_equal(first, second))
        self.assertGreater(float(np.sqrt(np.mean(first ** 2))), 1e-5)
        self.assertEqual(first.shape, dry.shape)

    def test_reverb_and_delay_have_tails_beyond_dry_burst(self):
        dry = np.zeros((SR * 3, 2), dtype=np.float32)
        dry[round(.5 * SR):round(.7 * SR)] = .2
        rev = validate_space({"reverb": {"enabled": True, "room_size": .8,
                                         "damping": .4, "pre_delay_ms": 0,
                                         "wet": .5}})
        rev_wet = render_space_wet(dry, SR, rev)
        self.assertGreater(float(np.max(np.abs(rev_wet[round(1.2 * SR):]))), 1e-5)
        dly = validate_space({"delay": {"enabled": True, "time_ms": 200,
                                         "feedback": .4, "wet": .5}})
        delay_wet = render_space_wet(dry, SR, dly)
        # First repeat lands ~0.7s (burst end + 0.2s), after the dry burst.
        self.assertGreater(float(np.max(np.abs(delay_wet[round(.85 * SR):round(.95 * SR)]))),
                           1e-4)


class SpaceRenderTests(unittest.TestCase):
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
                          settings=MixSettings(), skip_mp3=True,
                          confirm_same_origin=True)

    def test_absent_and_explicitly_disabled_space_are_byte_identical(self):
        plain = self.render(self.plan, "out-plain")
        off = self.plan_variant(
            {"space": {"reverb": {"enabled": False}, "delay": {"enabled": False}}},
            "plan-space-off.json")
        disabled = self.render(off, "out-space-off")
        self.assertTrue(plain["verification"]["ok"], plain["verification"]["errors"])
        self.assertTrue(disabled["verification"]["ok"], disabled["verification"]["errors"])
        for name in ("母带_完整时间轴.wav", "混音_未母带.wav",
                     "分轨/lead_逐句平衡.wav", "分轨/backing_随人声轻避让.wav"):
            self.assertEqual(sha256(self.root / "out-plain" / name),
                             sha256(self.root / "out-space-off" / name), name)
        report = json.loads((self.root / "out-space-off" / "混音报告.json")
                            .read_text(encoding="utf-8"))
        self.assertNotIn("space_processing", report)
        self.assertNotIn("space_wet", report["outputs"])
        self.assertFalse((self.root / "out-space-off" / "分轨" /
                          "space_wet_混响延迟.wav").exists())

    def test_haze_combination_renders_and_recomputes_wet_stem(self):
        plan = self.plan_variant({
            "style_intent": {"primary": "朦胧/雾感", "secondary": ["清冷"]},
            "vocal_eq": {"bands": [{"type": "lowpass", "freq": 12000}]},
            "space": haze_space()}, "plan-haze.json")
        result = self.render(plan, "out-haze")
        self.assertTrue(result["verification"]["ok"], result["verification"]["errors"])
        metrics = result["verification"]["metrics"]
        self.assertTrue(metrics["space_processing"]["reverb"])
        self.assertTrue(metrics["space_processing"]["delay"])
        self.assertTrue(metrics["space_processing"]["wet_stem_verified"])
        self.assertLess(metrics["space_wet_recon_residual_dbfs"], -100)
        self.assertEqual(metrics["stem_sum_formula"],
                         "unmastered-(dry_lead+space_wet+backing)")
        wet_path = self.root / "out-haze" / "分轨" / "space_wet_混响延迟.wav"
        self.assertTrue(wet_path.is_file())
        report = json.loads((self.root / "out-haze" / "混音报告.json")
                            .read_text(encoding="utf-8"))
        self.assertEqual(report["space_processing"]["algorithm"], "pedalboard-space/v1")
        delivery = json.loads((self.root / "out-haze" / "delivery-manifest.json")
                              .read_text(encoding="utf-8"))
        self.assertTrue(delivery["space_processing"]["enabled"])
        self.assertIn("space_wet_wav", {f["role"] for f in delivery["files"]})
        # Space is post-balance: phrase gains are exactly the dry-balance gains.
        plain_plan = self.plan_variant({}, "plan-plain.json")
        plain = self.render(plain_plan, "out-plain-for-compare")
        self.assertEqual([r["gain_db"] for r in result["report"]["phrases"]],
                         [r["gain_db"] for r in plain["report"]["phrases"]])

    def test_extra_undeclared_reverb_on_wet_stem_fails_verification(self):
        plan = self.plan_variant({"space": haze_space()}, "plan-space-tamper.json")
        self.render(plan, "out-tamper")
        wet_path = self.root / "out-tamper" / "分轨" / "space_wet_混响延迟.wav"
        wet, sr = sf.read(str(wet_path), always_2d=True, dtype="float64")
        cfg = validate_space({"reverb": {"enabled": True, "room_size": .9,
                                         "damping": .2, "pre_delay_ms": 0,
                                         "wet": .6}})
        extra = render_space_wet(wet.astype(np.float32), sr, cfg)
        sf.write(str(wet_path), wet + extra * .5, sr, subtype="PCM_24")
        # Mirror the same added signal into the unmastered bus, so the old
        # stem-sum equation still holds. Update hashes too: this test must be
        # caught specifically by wet DSP re-computation, not hash/sum checks.
        unmastered_path = self.root / "out-tamper" / "混音_未母带.wav"
        unmastered, unm_sr = sf.read(str(unmastered_path), always_2d=True, dtype="float64")
        self.assertEqual(unm_sr, sr)
        sf.write(str(unmastered_path), unmastered + extra * .5, sr, subtype="PCM_24")
        delivery_path = self.root / "out-tamper" / "delivery-manifest.json"
        delivery = json.loads(delivery_path.read_text(encoding="utf-8"))
        for item in delivery["files"]:
            if item["role"] in {"space_wet_wav", "unmastered_wav"}:
                target = wet_path if item["role"] == "space_wet_wav" else unmastered_path
                item["sha256"] = sha256(target)
                item["size_bytes"] = target.stat().st_size
        delivery_path.write_text(json.dumps(delivery, ensure_ascii=False, indent=2),
                                 encoding="utf-8")
        result = verify_mix(self.root / "out-tamper", self.config)
        self.assertFalse(result["ok"])
        self.assertFalse(any("SHA-256" in error for error in result["errors"]),
                         result["errors"])
        self.assertTrue(any("无法由干 lead" in error for error in result["errors"]),
                        result["errors"])

    def test_missing_wet_stem_fails_instead_of_skipping_sum_check(self):
        plan = self.plan_variant({"space": haze_space()}, "plan-space-missing.json")
        self.render(plan, "out-missing")
        (self.root / "out-missing" / "分轨" / "space_wet_混响延迟.wav").unlink()
        result = verify_mix(self.root / "out-missing", self.config)
        self.assertFalse(result["ok"])
        self.assertTrue(any("湿声分轨" in error for error in result["errors"]))

    def test_wet_eq_and_tail_extension_render_and_recompute(self):
        space = haze_space()
        space.update({"wet_lowcut_hz": 200, "wet_highcut_hz": 7000,
                      "tail_extension_s": 1.25})
        plan = self.plan_variant({"space": space}, "plan-tail.json")
        result = self.render(plan, "out-tail")
        self.assertTrue(result["verification"]["ok"], result["verification"]["errors"])
        expected_frames = 12 * SR + round(1.25 * SR)
        self.assertEqual(result["report"]["duration_s"], expected_frames / SR)
        self.assertEqual(sf.info(str(self.root / "out-tail" / "母带_完整时间轴.wav")).frames,
                         expected_frames)
        dry, _ = sf.read(str(self.root / "out-tail" / "分轨" / "lead_逐句平衡.wav"),
                         always_2d=True)
        backing, _ = sf.read(str(self.root / "out-tail" / "分轨" /
                                 "backing_随人声轻避让.wav"), always_2d=True)
        self.assertEqual(len(dry), expected_frames)
        self.assertLess(float(np.max(np.abs(dry[12 * SR:]))), 1e-7)
        self.assertLess(float(np.max(np.abs(backing[12 * SR:]))), 1e-7)
        self.assertLess(result["verification"]["metrics"]["space_wet_recon_residual_dbfs"],
                        -100)
        self.assertEqual(
            result["report"]["space_processing"]["wet_lowcut_hz"], 200)
        self.assertEqual(
            result["report"]["space_processing"]["wet_highcut_hz"], 7000)

    def test_tail_extension_requires_enabled_space_and_valid_filters(self):
        self.assertTrue(validate_space({"tail_extension_s": 1.0})["errors"])
        bad = haze_space()
        bad.update({"wet_lowcut_hz": 9000, "wet_highcut_hz": 2000})
        self.assertTrue(validate_space(bad)["errors"])

    def test_extra_dry_audio_in_tail_fails_even_if_sum_is_updated(self):
        space = haze_space()
        space["tail_extension_s"] = .5
        plan = self.plan_variant({"space": space}, "plan-tail-tamper.json")
        self.render(plan, "out-tail-tamper")
        lead_path = self.root / "out-tail-tamper" / "分轨" / "lead_逐句平衡.wav"
        lead, sr = sf.read(str(lead_path), always_2d=True, dtype="float64")
        lead[12 * SR:] = .01
        sf.write(str(lead_path), lead, sr, subtype="PCM_24")
        unmastered_path = self.root / "out-tail-tamper" / "混音_未母带.wav"
        unmastered, _ = sf.read(str(unmastered_path), always_2d=True, dtype="float64")
        unmastered[12 * SR:] += .01
        sf.write(str(unmastered_path), unmastered, sr, subtype="PCM_24")
        delivery_path = self.root / "out-tail-tamper" / "delivery-manifest.json"
        delivery = json.loads(delivery_path.read_text(encoding="utf-8"))
        for item in delivery["files"]:
            if item["role"] in {"lead_stem_wav", "unmastered_wav"}:
                target = lead_path if item["role"] == "lead_stem_wav" else unmastered_path
                item["sha256"] = sha256(target)
                item["size_bytes"] = target.stat().st_size
        delivery_path.write_text(json.dumps(delivery, ensure_ascii=False),
                                 encoding="utf-8")
        result = verify_mix(self.root / "out-tail-tamper", self.config)
        self.assertFalse(result["ok"])
        self.assertTrue(any("干 lead 必须为静音" in error for error in result["errors"]),
                        result["errors"])


if __name__ == "__main__":
    unittest.main()
