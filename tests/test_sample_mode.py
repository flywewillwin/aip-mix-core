from __future__ import annotations

import copy
import json
import tempfile
import unittest
from pathlib import Path

from aip_mix.cli import _approve_listening
from aip_mix.config import load_config
from aip_mix.engine import MixSettings
from aip_mix.phrases import PhrasePlanError, validate_plan
from aip_mix.render import render_mix
from aip_mix.verify import verify_mix
from helpers import make_song


def sample_plan(duration: float = 12.0) -> dict:
    return {
        "schema_version": "aip-mix.phrases/v1",
        "source": "user_requested_sample",
        "confirmed_by": "user",
        "sample_mode": True,
        "sample_label": "SAMPLE_NOT_FINAL",
        "timebase": "user_confirmed_same_origin",
        "space": {
            "reverb": {"enabled": True, "room_size": .45, "damping": .65,
                       "pre_delay_ms": 18, "wet": .09},
            "delay": {"enabled": True, "time_ms": 175, "feedback": .18, "wet": .04},
        },
        "phrases": [{"name": "全曲测量窗（非乐句）", "start_s": 0,
                     "end_s": duration, "balance": True}],
    }


class SampleModeTests(unittest.TestCase):
    def test_requires_explicit_sample_source_and_one_full_window(self):
        plan = sample_plan()
        result = validate_plan(copy.deepcopy(plan), 12.0)
        self.assertTrue(result["sample_mode"])
        self.assertFalse(result["phrases"][0]["balance"] is False)

        wrong_source = copy.deepcopy(plan)
        wrong_source["source"] = "user_confirmed"
        with self.assertRaises(PhrasePlanError):
            validate_plan(wrong_source, 12.0)

        two_windows = copy.deepcopy(plan)
        two_windows["phrases"].append({"name": "第二窗", "start_s": 6,
                                       "end_s": 12, "balance": True})
        with self.assertRaises(PhrasePlanError):
            validate_plan(two_windows, 12.0)

        partial = copy.deepcopy(plan)
        partial["phrases"][0]["end_s"] = 10
        with self.assertRaises(PhrasePlanError):
            validate_plan(partial, 12.0)

    def test_sample_renders_zero_gain_and_cannot_be_approved(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            vocal, backing, _ = make_song(root / "src")
            plan_path = root / "sample-plan.json"
            plan_path.write_text(json.dumps(sample_plan(), ensure_ascii=False),
                                 encoding="utf-8")
            config = load_config()
            config["ffmpeg"] = None
            out = root / "sample-out"
            result = render_mix(vocal=str(vocal), backing=str(backing),
                                plan=plan_path, out=out, config=config,
                                settings=MixSettings(), skip_mp3=True,
                                confirm_same_origin=True)
            self.assertTrue(result["verification"]["ok"],
                            result["verification"]["errors"])
            self.assertEqual(result["report"]["status"], "sample_not_for_delivery")
            self.assertFalse(result["report"]["sample"]["phrase_balance_performed"])
            self.assertEqual(result["report"]["phrases"][0]["gain_db"], 0.0)
            self.assertFalse(result["report"]["phrases"][0]["at_gain_limit"])
            self.assertTrue(result["verification"]["metrics"]["sample_not_for_delivery"])
            self.assertFalse(
                result["verification"]["metrics"]["phrase_balance_performed"])
            self.assertLess(
                result["verification"]["metrics"]["space_wet_recon_residual_dbfs"], -100)

            with self.assertRaises(PermissionError):
                _approve_listening(str(out), "只是样片", False, True, False)
            self.assertFalse((out / "listening-approval.json").exists())

            # A report claiming phrase balance is also rejected independently.
            report_path = out / "混音报告.json"
            report = json.loads(report_path.read_text(encoding="utf-8"))
            report["sample"]["phrase_balance_performed"] = True
            report_path.write_text(json.dumps(report, ensure_ascii=False),
                                   encoding="utf-8")
            checked = verify_mix(out, config)
            self.assertFalse(checked["ok"])
            self.assertTrue(any("phrase_balance_performed=false" in error
                                for error in checked["errors"]))


if __name__ == "__main__":
    unittest.main()
