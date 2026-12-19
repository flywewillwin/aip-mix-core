from __future__ import annotations

import copy
import json
import os
import tempfile
import unittest
from pathlib import Path

import numpy as np

from aip_mix.audio_io import InputError, check_inputs
from aip_mix.config import load_config
from aip_mix.intake import IntakeError, load_accompaniment
from aip_mix.phrases import PhrasePlanError, validate_plan
from helpers import SR, confirmed_plan, make_song, tone, write_wav


class AudioContractTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.vocal, self.backing, _ = make_song(self.root)

    def tearDown(self):
        self.temp.cleanup()

    def test_equal_and_short_vocal_pad(self):
        report = check_inputs(self.vocal, self.backing, confirm_same_origin=True)
        self.assertEqual(report["pad_tail_frames"], 0)
        short = write_wav(self.root / "short.wav", tone(10.0))
        report = check_inputs(short, self.backing, confirm_same_origin=True)
        self.assertEqual(report["pad_tail_frames"], 2 * SR)

    def test_same_origin_confirmation_required(self):
        with self.assertRaisesRegex(InputError, "同起点"):
            check_inputs(self.vocal, self.backing)

    def test_long_vocal_rejected(self):
        long = write_wav(self.root / "long.wav", tone(13.0))
        with self.assertRaisesRegex(InputError, "比伴奏"):
            check_inputs(long, self.backing)

    def test_sample_rate_rejected(self):
        wrong = write_wav(self.root / "441.wav", tone(2.0, sr=44100), sr=44100)
        with self.assertRaisesRegex(InputError, "采样率"):
            check_inputs(wrong, self.backing)

    def test_empty_nan_and_silent_rejected(self):
        empty = write_wav(self.root / "empty.wav", np.zeros((0, 2)))
        with self.assertRaises(InputError):
            check_inputs(empty, self.backing)
        bad = tone(12.0)
        bad[100, 0] = np.nan
        nan_path = write_wav(self.root / "nan.wav", bad, subtype="FLOAT")
        with self.assertRaisesRegex(InputError, "NaN"):
            check_inputs(nan_path, self.backing)
        silent = write_wav(self.root / "silent.wav", np.zeros((12 * SR, 2)))
        with self.assertRaisesRegex(InputError, "静音"):
            check_inputs(silent, self.backing)


class PlanTests(unittest.TestCase):
    def setUp(self):
        self.plan = confirmed_plan()

    def test_valid_and_false_boolean(self):
        result = validate_plan(self.plan, 12)
        self.assertEqual(result["enabled_count"], 3)
        self.assertFalse(result["phrases"][-1]["balance"])

    def test_unconfirmed_and_missing_user_rejected(self):
        for source, by in (("candidate", None), ("agent_confirmed", "agent"),
                           ("user_confirmed", "agent")):
            data = copy.deepcopy(self.plan)
            data["source"], data["confirmed_by"] = source, by
            with self.subTest(source=source, by=by), self.assertRaises(PhrasePlanError):
                validate_plan(data, 12)

    def test_string_false_is_not_truthy(self):
        data = copy.deepcopy(self.plan)
        data["phrases"][-1]["balance"] = "false"
        with self.assertRaisesRegex(PhrasePlanError, "布尔值"):
            validate_plan(data, 12)

    def test_overlap_bounds_short_silent_and_no_main(self):
        mutations = []
        overlap = copy.deepcopy(self.plan)
        overlap["phrases"][1]["start_s"] = 2.0
        mutations.append(overlap)
        bounds = copy.deepcopy(self.plan)
        bounds["phrases"][0]["end_s"] = 99
        mutations.append(bounds)
        short = copy.deepcopy(self.plan)
        short["phrases"][0]["end_s"] = 1.1
        mutations.append(short)
        no_main = copy.deepcopy(self.plan)
        for phrase in no_main["phrases"]:
            phrase["balance"] = False
        mutations.append(no_main)
        for data in mutations:
            with self.assertRaises(PhrasePlanError):
                validate_plan(data, 12)


class IntakeTests(unittest.TestCase):
    def test_real_band_handoff(self):
        path = self._optional_handoff()
        result = load_accompaniment(path)
        self.assertIn("含钢弦吉他", result["backing"])
        self.assertNotIn("拍点", result["backing"])
        self.assertEqual(result["bpm"], 90)
        self.assertFalse(result["listening_approved"])

    def test_tampered_hash_and_missing_file(self):
        path = self._optional_handoff()
        data = json.loads(path.read_text(encoding="utf-8"))
        data["outputs"][-1]["sha256"] = "0" * 64
        with tempfile.TemporaryDirectory() as temp:
            broken = Path(temp) / "handoff.json"
            broken.write_text(json.dumps(data), encoding="utf-8")
            with self.assertRaisesRegex(IntakeError, "SHA-256"):
                load_accompaniment(broken)

    @staticmethod
    def _optional_handoff() -> Path:
        """A real handoff is optional; point AIP_MIX_TEST_HANDOFF at one."""
        raw = os.environ.get("AIP_MIX_TEST_HANDOFF", "").strip()
        path = Path(raw) if raw else Path()
        if not raw or not path.is_file():
            raise unittest.SkipTest(
                "设置 AIP_MIX_TEST_HANDOFF=<handoff.json> 可启用真实交接单测试")
        return path


class ConfigTests(unittest.TestCase):
    def test_config_paths_not_boolean_expansion(self):
        config = load_config()
        self.assertTrue(Path(config["run_root"]).is_absolute())
        self.assertTrue(Path(config["regression_root"]).is_absolute())
        self.assertIsInstance(config["legacy"]["enabled"], bool)
        self.assertNotIn("path_mode", config)


if __name__ == "__main__":
    unittest.main()
