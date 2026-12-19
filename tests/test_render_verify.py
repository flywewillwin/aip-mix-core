from __future__ import annotations

import copy
import json
import shutil
import tempfile
import unittest
from pathlib import Path

import numpy as np
import soundfile as sf

from aip_mix.config import load_config
from aip_mix.engine import MixSettings, master
from aip_mix.render import render_mix, sha256
from aip_mix.verify import verify_mix
from helpers import SR, make_song, tone, write_wav


class RenderTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.vocal, self.backing, self.plan = make_song(self.root / "src")
        self.config = load_config()
        self.config["ffmpeg"] = None
        self.out = self.root / "out"

    def tearDown(self):
        self.temp.cleanup()

    def render(self, **changes):
        settings = MixSettings(**changes)
        return render_mix(vocal=self.vocal, backing=self.backing, plan=self.plan,
                          out=self.out, config=self.config, settings=settings,
                          trim_countin_bars=1, bpm=120, skip_mp3=True,
                          confirm_same_origin=True)

    def test_end_to_end_outputs_and_no_overwrite(self):
        result = self.render()
        self.assertTrue(result["verification"]["ok"], result["verification"]["errors"])
        expected = ["母带_完整时间轴.wav", "母带_无预备拍.wav", "混音_未母带.wav",
                    "分轨/lead_逐句平衡.wav", "分轨/backing_随人声轻避让.wav",
                    "逐句音量自动化.csv", "混音报告.json", "delivery-manifest.json",
                    "handoff.json", "source-hashes.json"]
        for name in expected:
            self.assertTrue((self.out / name).is_file(), name)
        info = sf.info(str(self.out / "母带_完整时间轴.wav"))
        self.assertEqual((info.samplerate, info.subtype), (48000, "PCM_24"))
        self.assertEqual(info.frames, 12 * SR)
        without = sf.info(str(self.out / "母带_无预备拍.wav"))
        self.assertEqual(without.frames, 10 * SR)  # 1 bar at 120 BPM = 2 s
        self.assertFalse(result["delivery"]["listening_approved"])
        before = sha256(self.vocal)
        with self.assertRaises(FileExistsError):
            self.render()
        self.assertEqual(sha256(self.vocal), before)

    def test_unconfirmed_plan_stops_before_outputs(self):
        data = json.loads(self.plan.read_text(encoding="utf-8"))
        data["source"] = "candidate"
        candidate = self.root / "candidate.json"
        candidate.write_text(json.dumps(data), encoding="utf-8")
        with self.assertRaises(ValueError):
            render_mix(vocal=self.vocal, backing=self.backing, plan=candidate,
                       out=self.root / "blocked", config=self.config,
                       settings=MixSettings(), skip_mp3=True, confirm_same_origin=True)

    def test_clean_before_requires_confirmation(self):
        with self.assertRaises(PermissionError):
            self.render(clean_before_s=.2, clean_confirmed=False)

    def test_verify_detects_truncated_replaced_and_bad_gain(self):
        result = self.render()
        master_path = self.out / "母带_完整时间轴.wav"
        data, sr = sf.read(str(master_path), always_2d=True)
        write_wav(master_path, data[:len(data) // 2])
        bad = verify_mix(self.out, self.config)
        self.assertFalse(bad["ok"])
        self.assertTrue(any("帧数" in x or "报告" in x for x in bad["errors"]))

    def test_verify_detects_missing_stem(self):
        self.render()
        (self.out / "分轨" / "lead_逐句平衡.wav").unlink()
        result = verify_mix(self.out, self.config)
        self.assertFalse(result["ok"])
        self.assertTrue(any("lead" in x for x in result["errors"]))

    def test_moved_package_and_delivery_manifest_verify(self):
        self.render()
        moved = self.root / "moved-package"
        shutil.copytree(self.out, moved)
        result = verify_mix(moved / "delivery-manifest.json", self.config)
        self.assertFalse(any("源文件" in error for error in result["errors"]), result["errors"])
        self.assertTrue(result["ok"], result["errors"])

    def test_tampered_source_hash_detected(self):
        self.render()
        source_hashes = json.loads((self.out / "source-hashes.json").read_text(encoding="utf-8"))
        first = next(iter(source_hashes))
        source_hashes[first] = "0" * 64
        (self.out / "source-hashes.json").write_text(json.dumps(source_hashes), encoding="utf-8")
        result = verify_mix(self.out, self.config)
        self.assertFalse(result["ok"])

    def test_over_limit_gain_rejected_even_if_report_says_pass(self):
        self.render()
        report_path = self.out / "混音报告.json"
        report = json.loads(report_path.read_text(encoding="utf-8"))
        report["phrases"][0]["gain_db"] = 9.0
        report_path.write_text(json.dumps(report), encoding="utf-8")
        result = verify_mix(self.out, self.config)
        self.assertFalse(result["ok"])
        self.assertTrue(any("+5/-4" in x for x in result["errors"]))


class MasterTests(unittest.TestCase):
    def test_master_loudness_and_ceiling(self):
        sr = SR
        audio = tone(8.0, .35)
        mastered, loudness, tp, _, _ = master(audio, sr, -14, -1)
        self.assertAlmostEqual(loudness, -14, delta=.3)
        self.assertLessEqual(tp, -.95)
        self.assertLessEqual(20 * np.log10(np.max(np.abs(mastered))), -1.0)


if __name__ == "__main__":
    unittest.main()
