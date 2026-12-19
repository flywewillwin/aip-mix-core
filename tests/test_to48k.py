"""to48k: explicit 48 kHz conversion must be transparent and reproducible."""
from __future__ import annotations

import hashlib
import tempfile
import unittest
from pathlib import Path

import numpy as np
import soundfile as sf

from aip_mix.to48k import TARGET_SR, check_one, convert_one


def _write(path: Path, sr: int, seconds: float = 1.0) -> Path:
    t = np.arange(int(sr * seconds)) / sr
    mono = 0.2 * np.sin(2 * np.pi * 220.0 * t)
    sf.write(str(path), np.stack([mono, mono], axis=1).astype("float32"),
             sr, subtype="PCM_24")
    return path


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


class To48kTests(unittest.TestCase):
    def test_check_flags_44100_as_needing_conversion(self):
        with tempfile.TemporaryDirectory() as temp:
            source = _write(Path(temp) / "v.wav", 44100)
            item = check_one(source)
            self.assertTrue(item["needs_conversion"])
            self.assertEqual(item["sample_rate"], 44100)

    def test_convert_preserves_duration_and_spec_and_leaves_source(self):
        with tempfile.TemporaryDirectory() as temp:
            source = _write(Path(temp) / "v.wav", 44100, seconds=1.0)
            before = _sha(source)
            item = convert_one(source, out_dir=Path(temp) / "out",
                               overwrite=False, ffmpeg=None)  # force scipy path
            self.assertEqual(item["status"], "converted")
            target = Path(item["output"])
            self.assertTrue(target.is_file())
            info = sf.info(str(target))
            self.assertEqual(info.samplerate, TARGET_SR)
            self.assertEqual(info.subtype, "PCM_24")
            self.assertAlmostEqual(info.frames / TARGET_SR, 1.0, places=6)
            self.assertIs(item["duration_preserved"], True)
            self.assertEqual(_sha(source), before, "源文件必须逐字节不变")

    def test_already_48k_is_skipped_without_copy(self):
        with tempfile.TemporaryDirectory() as temp:
            source = _write(Path(temp) / "v.wav", 48000)
            item = convert_one(source, out_dir=Path(temp) / "out",
                               overwrite=False, ffmpeg=None)
            self.assertEqual(item["status"], "already_48k_24bit")
            self.assertEqual(Path(item["output"]).resolve(), source.resolve())
            self.assertFalse((Path(temp) / "out").exists())

    def test_existing_target_requires_overwrite(self):
        with tempfile.TemporaryDirectory() as temp:
            source = _write(Path(temp) / "v.wav", 44100)
            out = Path(temp) / "out"
            out.mkdir()
            (out / "v-48k.wav").write_bytes(b"placeholder")
            with self.assertRaises(FileExistsError):
                convert_one(source, out_dir=out, overwrite=False, ffmpeg=None)


if __name__ == "__main__":
    unittest.main()
