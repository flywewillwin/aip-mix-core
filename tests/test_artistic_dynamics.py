from __future__ import annotations

import copy
import json
import tempfile
import unittest
from pathlib import Path

from aip_mix.config import load_config
from aip_mix.engine import MixSettings
from aip_mix.phrases import PhrasePlanError, validate_plan
from aip_mix.render import render_mix
from aip_mix.verify import verify_mix
from helpers import confirmed_plan, make_song


class ArtisticDynamicDecisionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.vocal, self.backing, self.plan = make_song(self.root / "src")
        self.config = load_config()
        self.config["ffmpeg"] = None
        self.out = self.root / "out"

    def tearDown(self):
        self.temp.cleanup()

    def _render(self, plan_path=None, out=None):
        return render_mix(
            vocal=self.vocal, backing=self.backing, plan=plan_path or self.plan,
            out=out or self.out, config=self.config, settings=MixSettings(),
            skip_mp3=True, confirm_same_origin=True)

    def _accepted_record(self, result):
        row = result["report"]["phrases"][1]
        return {
            "phrase_index": 2,
            "phrase_name": row["phrase"],
            "start_s": row["start_s"],
            "end_s": row["end_s"],
            "decision": "accept_strong_dynamic",
            "reason": "strong section is intentional",
            "confirmation_quote": "这一句本来就是发力点，不处理",
            "confirmed_by": "user",
            "confirmed_at": "2026-12-16T14:00:00",
            "accepted_gain_db": row["gain_db"],
            "accepted_after_lufs": row["after_lufs"],
            "accepted_target_error_db": row["after_lufs"] - result["report"]["target_main_phrase_lufs"],
            "tolerance_db": 0.08,
        }

    def test_requires_user_quote_and_matching_window(self):
        data = copy.deepcopy(confirmed_plan())
        row = data["phrases"][1]
        data["artistic_dynamics"] = [{
            "phrase_index": 2, "start_s": row["start_s"], "end_s": row["end_s"],
            "decision": "accept_strong_dynamic", "confirmed_by": "agent",
            "confirmation_quote": "", "accepted_gain_db": -4,
            "accepted_after_lufs": -12, "accepted_target_error_db": 6}]
        with self.assertRaises(PhrasePlanError):
            validate_plan(data, 12)

    def test_verified_acceptance_closes_only_matching_decision(self):
        initial = self._render()
        self.assertTrue(initial["verification"]["ok"])
        self.assertTrue(initial["report"]["needs_user_decision"])
        acceptance = self._accepted_record(initial)

        data = json.loads(self.plan.read_text(encoding="utf-8"))
        data["artistic_dynamics"] = [acceptance]
        accepted_plan = self.root / "accepted-plan.json"
        accepted_plan.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        result = self._render(accepted_plan, self.root / "accepted-out")
        self.assertTrue(result["verification"]["ok"], result["verification"]["errors"])
        self.assertEqual(
            [item["phrase"] for item in result["report"]["needs_user_decision"]], ["弱句"])
        self.assertEqual(len(result["report"]["closed_user_artistic_decisions"]), 1)
        self.assertEqual(
            [item["phrase"] for item in result["verification"]["metrics"]["needs_user_decision"]],
            ["弱句"])
        self.assertIn("phrase_spread_after_db", result["verification"]["metrics"])
        self.assertIn(
            "phrase_spread_after_excluding_accepted_artistic_db",
            result["verification"]["metrics"])
        self.assertTrue(result["verification"]["metrics"]["phrase_balance_needs_decision"])

        # A changed gain invalidates the closure instead of hiding a regression.
        archive = self.root / "accepted-out" / "phrase-plan-source.json"
        archived = json.loads(archive.read_text(encoding="utf-8"))
        archived["artistic_dynamics"][0]["accepted_gain_db"] = -3.5
        archive.write_text(json.dumps(archived), encoding="utf-8")
        checked = verify_mix(self.root / "accepted-out", self.config)
        self.assertFalse(checked["ok"])
        self.assertTrue(any("结案失效" in error for error in checked["errors"]))

        # Deleting the archived evidence must not leave the report closed.
        archived["artistic_dynamics"] = []
        archive.write_text(json.dumps(archived), encoding="utf-8")
        checked = verify_mix(self.root / "accepted-out", self.config)
        self.assertFalse(checked["ok"])
        self.assertTrue(any("缺少当前归档/音频验证" in error for error in checked["errors"]))


if __name__ == "__main__":
    unittest.main()
