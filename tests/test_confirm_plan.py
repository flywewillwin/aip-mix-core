"""plan confirm: only a user quote can turn a candidate into a confirmed plan."""
from __future__ import annotations

import copy
import unittest

from aip_mix.phrases import PhrasePlanError, confirm_plan

CANDIDATE = {
    "schema_version": "aip-mix.phrases/v1",
    "source": "candidate",
    "confirmed_by": None,
    "warning": "energy candidate only",
    "timebase": "user_declared_same_origin",
    "phrases": [
        {"name": "句1", "start_s": 0.5, "end_s": 2.0, "balance": True},
        {"name": "句2", "start_s": 2.2, "end_s": 3.8, "balance": True},
    ],
}


class ConfirmPlanTests(unittest.TestCase):
    def test_confirm_records_quote_and_clears_warning(self):
        confirmed = confirm_plan(copy.deepcopy(CANDIDATE),
                                 quote="切点正确，开整", duration_s=4.0)
        self.assertEqual(confirmed["source"], "user_confirmed")
        self.assertEqual(confirmed["confirmed_by"], "user")
        self.assertIn("切点正确，开整", confirmed["confirmation_note"])
        self.assertNotIn("warning", confirmed)
        self.assertTrue(all(p["needs_user_confirmation"] is False
                            for p in confirmed["phrases"]))
        # boundaries are preserved exactly -- confirm must not move phrases
        self.assertEqual([(p["start_s"], p["end_s"]) for p in confirmed["phrases"]],
                         [(0.5, 2.0), (2.2, 3.8)])

    def test_empty_quote_is_rejected(self):
        for bad in ("", "   "):
            with self.assertRaises(PhrasePlanError):
                confirm_plan(copy.deepcopy(CANDIDATE), quote=bad)

    def test_double_confirm_is_rejected(self):
        confirmed = confirm_plan(copy.deepcopy(CANDIDATE), quote="ok")
        with self.assertRaises(PhrasePlanError):
            confirm_plan(confirmed, quote="again")

    def test_missing_phrases_is_rejected(self):
        broken = copy.deepcopy(CANDIDATE)
        broken["phrases"] = []
        with self.assertRaises(PhrasePlanError):
            confirm_plan(broken, quote="ok")

    def test_duration_check_runs_strict_validation(self):
        with self.assertRaises(Exception):
            # last phrase ends at 3.8s but duration says 1.0s -> out of range
            confirm_plan(copy.deepcopy(CANDIDATE), quote="ok", duration_s=1.0)


if __name__ == "__main__":
    unittest.main()
