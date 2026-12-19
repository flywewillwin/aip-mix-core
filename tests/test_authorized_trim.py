from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

import soundfile as sf

from aip_mix.audio_io import InputError, load_aligned_audio
from aip_mix.config import load_config
from aip_mix.engine import MixSettings
from aip_mix.render import render_mix, sha256
from helpers import SR, confirmed_plan, make_song, write_wav, tone


class AuthorizedLeadTrimTests(unittest.TestCase):
    def test_hash_frames_and_prefix_are_enforced(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            backing = write_wav(root / "backing.wav", tone(1.0))
            source_audio = tone(1.2)
            vocal = write_wav(root / "vocal.wav", source_audio)
            digest = sha256(vocal)
            trim = {"source_sha256": digest, "cut_frame": SR, "cut_s": 1.0,
                    "source_frames": int(1.2 * SR), "removed_frames": int(.2 * SR),
                    "authorized_by": "user", "user_quote": "tail is not singing, cut it",
                    "evidence_path": "unused.json"}
            audio, _, _, report = load_aligned_audio(
                vocal, backing, confirm_same_origin=True,
                authorized_trim=trim, vocal_sha256=digest)
            stored_source, _ = sf.read(str(vocal), always_2d=True, dtype="float64")
            self.assertEqual(len(audio), SR)
            self.assertTrue((audio == stored_source[:SR]).all())
            self.assertTrue(report["authorized_lead_trim"]["applied"])
            bad = {**trim, "source_sha256": "0" * 64}
            with self.assertRaises(InputError):
                load_aligned_audio(vocal, backing, confirm_same_origin=True,
                                   authorized_trim=bad, vocal_sha256=digest)

    def test_unauthorized_long_lead_still_rejected(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            backing = write_wav(root / "backing.wav", tone(1.0))
            vocal = write_wav(root / "vocal.wav", tone(1.2))
            with self.assertRaises(InputError) as caught:
                load_aligned_audio(vocal, backing, confirm_same_origin=True)
            self.assertIn("不允许自动裁切", str(caught.exception))

    def test_candidate_balance_sample_is_not_approvable_or_delivery(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            vocal, backing, plan = make_song(root / "src")
            data = json.loads(plan.read_text(encoding="utf-8"))
            data["source"] = "candidate"
            data["confirmed_by"] = None
            data["candidate_balance_sample"] = True
            data["sample_note"] = "test candidate balance"
            path = root / "candidate.json"
            path.write_text(json.dumps(data), encoding="utf-8")
            config = load_config(); config["ffmpeg"] = None
            result = render_mix(vocal=vocal, backing=backing, plan=path,
                                out=root / "out", config=config,
                                settings=MixSettings(vocal_mode="au-processed"),
                                allow_candidate_draft=True, skip_mp3=True,
                                confirm_same_origin=True)
            self.assertTrue(result["verification"]["ok"], result["verification"]["errors"])
            self.assertEqual(result["report"]["status"], "sample_not_for_delivery")
            self.assertTrue(result["report"]["candidate_balance_sample"])
            self.assertTrue(result["report"]["sample"]["phrase_balance_performed"])
            self.assertGreater(len(result["report"]["phrases"]), 1)
            self.assertFalse(result["delivery"]["listening_approved"])
            self.assertEqual(result["delivery"]["status"], "sample_not_for_delivery")


if __name__ == "__main__":
    unittest.main()
