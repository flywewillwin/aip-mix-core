from __future__ import annotations

import copy
import json
import tempfile
import unittest
from pathlib import Path

import numpy as np

from aip_mix.config import load_config
from aip_mix.engine import MixSettings
from aip_mix.phrases import validate_plan
from aip_mix.render import RenderError, render_mix, sha256
from aip_mix.verify import verify_mix
from helpers import confirmed_plan, make_song


class BackingProcessingTests(unittest.TestCase):
    def test_validation_is_opt_in_and_rejects_unknown_or_bad_bands(self):
        self.assertFalse(validate_plan(confirmed_plan(), 12)["backing_processing_normalized"]["enabled"])
        data = copy.deepcopy(confirmed_plan())
        data["backing_processing"] = {
            "static_gain_db": -1.0, "fullband_duck_depth_db": -2.7,
            "dynamic_eq": {"bands": [
                {"freq": 1400, "q": 1.4, "depth_db": -1.5}]}}
        normalized = validate_plan(data, 12)
        self.assertTrue(normalized["backing_processing_normalized"]["enabled"])
        self.assertEqual(normalized["backing_processing_normalized"]["static_gain_db"], -1.0)
        self.assertEqual(normalized["backing_processing_normalized"]["fullband_duck_depth_db"], -2.7)
        legacy = validate_plan(copy.deepcopy(confirmed_plan()), 12)
        self.assertIsNone(legacy["backing_processing_normalized"]["static_gain_db"])
        self.assertIsNone(legacy["backing_processing_normalized"]["fullband_duck_depth_db"])
        bad = copy.deepcopy(data)
        bad["backing_processing"]["dynamic_eq"]["bands"][0]["freq"] = 10
        with self.assertRaises(Exception):
            validate_plan(bad, 12)
        bad = copy.deepcopy(data)
        bad["backing_processing"]["dynamic_eq"]["bands"][0]["threshold_db"] = -40
        with self.assertRaises(Exception):
            validate_plan(bad, 12)

    def test_dynamic_eq_changes_audio_and_is_reported(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            vocal, backing, plan = make_song(root / "src")
            config = load_config()
            config["ffmpeg"] = None
            plain = render_mix(vocal=vocal, backing=backing, plan=plan,
                               out=root / "plain", config=config,
                               settings=MixSettings(), skip_mp3=True,
                               confirm_same_origin=True)
            data = json.loads(plan.read_text(encoding="utf-8"))
            data["backing_processing"] = {
                "static_gain_db": -1.0, "fullband_duck_depth_db": -2.7,
                "dynamic_eq": {"enabled": True, "bands": [
                    {"freq": 1400, "q": 1.4, "depth_db": -1.5,
                     "purpose": "test only"}]}}
            dynamic_plan = root / "dynamic.json"
            dynamic_plan.write_text(json.dumps(data), encoding="utf-8")
            result = render_mix(vocal=vocal, backing=backing, plan=dynamic_plan,
                                out=root / "dynamic", config=config,
                                settings=MixSettings(), skip_mp3=True,
                                confirm_same_origin=True)
            self.assertTrue(result["verification"]["ok"],
                            result["verification"]["errors"])
            self.assertNotEqual(
                sha256(root / "plain" / "分轨" / "backing_随人声轻避让.wav"),
                sha256(root / "dynamic" / "分轨" / "backing_随人声轻避让.wav"))
            # Vocal processing remains identical when only backing changes.
            self.assertEqual(
                sha256(root / "plain" / "分轨" / "lead_逐句平衡.wav"),
                sha256(root / "dynamic" / "分轨" / "lead_逐句平衡.wav"))
            report = result["report"]
            self.assertEqual(report["backing_processing"]["dynamic_eq"]["bands"][0]["freq"],
                             1400.0)
            self.assertEqual(report["settings"]["backing_gain_db"], -1.0)
            self.assertEqual(report["settings"]["duck_depth_db"], -2.7)
            self.assertNotIn("bus_diagnostics", report)
            checked = verify_mix(root / "dynamic", config)
            self.assertTrue(checked["ok"], checked["errors"])
            self.assertIn("bus_diagnostics", checked["metrics"])

            report_path = root / "dynamic" / "混音报告.json"
            tampered = json.loads(report_path.read_text(encoding="utf-8"))
            tampered["backing_processing"]["dynamic_eq"]["bands"][0]["depth_db"] = -6
            report_path.write_text(json.dumps(tampered), encoding="utf-8")
            failed = verify_mix(root / "dynamic", config)
            self.assertFalse(failed["ok"])
            self.assertTrue(any("伴奏动态 EQ" in error for error in failed["errors"]))

            conflict = copy.deepcopy(data)
            conflict["backing_processing"]["static_gain_db"] = -2.0
            conflict_path = root / "conflict.json"
            conflict_path.write_text(json.dumps(conflict), encoding="utf-8")
            explicit = MixSettings()
            explicit._cli_backing_gain_db = -1.0
            with self.assertRaisesRegex(RenderError, "冲突"):
                render_mix(vocal=vocal, backing=backing, plan=conflict_path,
                           out=root / "must-not-exist", config=config,
                           settings=explicit, skip_mp3=True,
                           confirm_same_origin=True)
            self.assertFalse((root / "must-not-exist").exists())


if __name__ == "__main__":
    unittest.main()
