from __future__ import annotations

import copy
import json
import tempfile
import unittest
from pathlib import Path

import numpy as np
import soundfile as sf

from aip_mix.cli import _approve_listening
from aip_mix.config import load_config
from aip_mix.engine import MixSettings
from aip_mix.phrases import PhrasePlanError, validate_plan
from aip_mix.render import RenderError, render_mix, sha256
from aip_mix.tracks import validate_vocal_tracks
from aip_mix.verify import verify_mix
from helpers import SR, confirmed_plan, make_song, tone, write_wav


def two_tracks(role: str = "backing_vocal") -> list[dict]:
    return [
        {"id": "lead", "role": "lead"},
        {
            "id": "support", "role": role, "relative_to_lead_db": -7.0,
            "vocal_eq": {"bands": [
                {"type": "highpass", "freq": 80.0, "q": .707},
                {"type": "peak", "freq": 380.0, "gain_db": -1.0, "q": 2.0},
            ]},
            "deess": {"enabled": True, "low_hz": 4000, "high_hz": 10000,
                      "reduction_db": 2.5, "attack_ms": 1, "release_ms": 40},
            "space": {
                "reverb": {"enabled": True, "room_size": .72, "damping": .55,
                           "pre_delay_ms": 70, "wet": .12},
                "delay": {"enabled": False},
                "wet_lowcut_hz": 250, "wet_highcut_hz": 6500,
            },
        },
    ]


class TrackPlanTests(unittest.TestCase):
    def test_support_lower_cut_requires_user_authorization_and_lead_stays_limited(self):
        tracks = two_tracks()
        tracks[1]["min_gain_db"] = -8.0
        invalid = validate_vocal_tracks(tracks, require_confirmation=False)
        self.assertTrue(any("gain_limit_authorization" in e for e in invalid["errors"]))
        tracks[1]["gain_limit_authorization"] = {
            "authorized_by": "user", "user_quote": "倾向放宽没问题", "min_gain_db": -8.0}
        valid = validate_vocal_tracks(tracks, require_confirmation=False)
        self.assertFalse(valid["errors"], valid["errors"])
        self.assertEqual(valid["support"]["min_gain_db"], -8.0)
        lead = {"id": "lead", "role": "lead", "min_gain_db": -8.0}
        self.assertTrue(any("lead 轨道" in e for e in validate_vocal_tracks(
            [lead, tracks[1]], require_confirmation=False)["errors"]))

    def test_pending_role_requires_candidate_mode(self):
        data = confirmed_plan()
        data["vocal_tracks"] = two_tracks("support_pending_role")
        with self.assertRaises(PhrasePlanError) as caught:
            validate_plan(data, 12)
        self.assertIn("support_pending_role", str(caught.exception))
        normalized = validate_plan(data, 12, require_confirmation=False)
        self.assertTrue(normalized["vocal_tracks_normalized"]["enabled"])

    def test_invalid_relative_target_and_missing_track_rejected(self):
        data = confirmed_plan()
        data["vocal_tracks"] = two_tracks()
        data["vocal_tracks"][1]["relative_to_lead_db"] = 3
        with self.assertRaises(PhrasePlanError):
            validate_plan(data, 12)
        data["vocal_tracks"] = data["vocal_tracks"][:1]
        with self.assertRaises(PhrasePlanError):
            validate_plan(data, 12)


class MultitrackRenderTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.vocal, self.backing, self.plan = make_song(self.root / "src")
        lead, _ = sf.read(str(self.vocal), always_2d=True)
        self.support = write_wav(self.root / "src" / "support.wav", lead * .45)
        self.config = load_config()
        self.config["ffmpeg"] = None

    def tearDown(self):
        self.temp.cleanup()

    def plan_data(self) -> dict:
        data = json.loads(self.plan.read_text(encoding="utf-8"))
        data["vocal_tracks"] = two_tracks()
        data["vocal_eq"] = {"bands": [{"type": "highpass", "freq": 80}]}
        data["space"] = {
            "reverb": {"enabled": True, "room_size": .65, "damping": .6,
                       "pre_delay_ms": 55, "wet": .1},
            "delay": {"enabled": False},
            "tail_extension_s": .4,
        }
        return data

    def write_plan(self, data: dict, name: str = "two-plan.json") -> Path:
        path = self.root / "src" / name
        path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        return path

    def render(self, *, plan: Path, out: Path, support: Path | None = None,
               use_support: bool = True, draft: bool = False):
        return render_mix(
            vocal=self.vocal, backing=self.backing, plan=plan, out=out,
            config=self.config, settings=MixSettings(vocal_mode="au-processed"),
            support_vocal=(support if support is not None else self.support)
            if use_support else None,
            allow_candidate_draft=draft,
            skip_mp3=True, confirm_same_origin=True)

    def test_two_track_independent_stems_relative_phrases_and_verify(self):
        plan = self.write_plan(self.plan_data())
        result = self.render(plan=plan, out=self.root / "out")
        self.assertTrue(result["verification"]["ok"], result["verification"]["errors"])
        self.assertFalse(result["verification"].get("draft_not_for_delivery", False))
        root = self.root / "out"
        self.assertTrue((root / "分轨" / "support_逐句相对平衡.wav").is_file())
        self.assertTrue((root / "分轨" / "support_space_wet_混响延迟.wav").is_file())
        self.assertTrue((root / "伴唱逐句相对平衡.csv").is_file())
        metrics = result["verification"]["metrics"]
        self.assertEqual(metrics["stem_sum_formula"],
                         "unmastered-(dry_lead+support+backing+lead_space_wet+support_space_wet)")
        self.assertTrue(metrics["multitrack"]["support_wet_stem_verified"])
        self.assertLess(metrics["support_space_wet_recon_residual_dbfs"], -100)
        support_rows = result["report"]["support_phrases"]
        self.assertEqual(len(support_rows), 4)
        for row in support_rows:
            self.assertAlmostEqual(row["relative_target_db"], -7, places=6)
            self.assertAlmostEqual(row["target_support_lufs"],
                                   row["lead_after_lufs"] - 7, places=3)
            if not row["at_gain_limit"]:
                self.assertLess(abs(row["target_relative_error_db"]), .5)
        delivery = json.loads((root / "delivery-manifest.json").read_text(encoding="utf-8"))
        self.assertIn("support_stem_wav", {item["role"] for item in delivery["files"]})

    def test_missing_support_and_unexpected_support_are_rejected(self):
        plan = self.write_plan(self.plan_data())
        with self.assertRaises(RenderError):
            self.render(plan=plan, out=self.root / "missing", use_support=False)
        single = self.plan
        with self.assertRaises(RenderError):
            self.render(plan=single, out=self.root / "unexpected")

    def test_support_longer_than_backing_stops_before_render(self):
        long_support = write_wav(self.root / "src" / "long.wav",
                                 tone(13.0, amplitude=.01))
        plan = self.write_plan(self.plan_data())
        with self.assertRaises(ValueError) as caught:
            self.render(plan=plan, out=self.root / "long", support=long_support)
        self.assertIn("不允许自动裁切", str(caught.exception))
        self.assertFalse((self.root / "long").exists())

    def test_candidate_draft_is_verifiable_but_not_approvable(self):
        data = self.plan_data()
        data["source"] = "candidate"
        data["confirmed_by"] = None
        data["vocal_tracks"] = two_tracks("support_pending_role")
        plan = self.write_plan(data, "candidate.json")
        result = self.render(plan=plan, out=self.root / "draft", draft=True)
        self.assertTrue(result["verification"]["ok"], result["verification"]["errors"])
        self.assertTrue(result["verification"]["draft_not_for_delivery"])
        self.assertEqual(result["report"]["status"], "draft_not_for_delivery")
        with self.assertRaises(PermissionError):
            _approve_listening(str(self.root / "draft"), "not a real approval", False,
                               confirm_user_listened=True)

    def test_tampered_support_wet_fails_dsp_recomputation(self):
        plan = self.write_plan(self.plan_data())
        self.render(plan=plan, out=self.root / "tamper")
        root = self.root / "tamper"
        wet_path = root / "分轨" / "support_space_wet_混响延迟.wav"
        wet, sr = sf.read(str(wet_path), always_2d=True)
        sf.write(str(wet_path), wet + .001, sr, subtype="PCM_24")
        delivery_path = root / "delivery-manifest.json"
        delivery = json.loads(delivery_path.read_text(encoding="utf-8"))
        for item in delivery["files"]:
            if item["relative_path"] == "分轨/support_space_wet_混响延迟.wav":
                item["sha256"] = sha256(wet_path)
                item["size_bytes"] = wet_path.stat().st_size
        delivery_path.write_text(json.dumps(delivery, ensure_ascii=False), encoding="utf-8")
        result = verify_mix(root, self.config)
        self.assertFalse(result["ok"])
        self.assertTrue(any("伴唱湿声无法" in error for error in result["errors"]),
                        result["errors"])


if __name__ == "__main__":
    unittest.main()
