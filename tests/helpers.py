from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import soundfile as sf

SR = 48000


def tone(duration: float, amplitude: float = .08, sr: int = SR) -> np.ndarray:
    t = np.arange(round(duration * sr)) / sr
    mono = amplitude * np.sin(2 * np.pi * 220 * t)
    return np.column_stack([mono, mono])


def write_wav(path: Path, audio: np.ndarray, sr: int = SR, subtype: str = "PCM_24") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    sf.write(str(path), audio, sr, subtype=subtype)
    return path


def confirmed_plan(duration: float = 12.0) -> dict:
    return {
        "schema_version": "aip-mix.phrases/v1",
        "source": "user_confirmed",
        "confirmed_by": "user",
        "timebase": "user_confirmed_same_origin",
        "phrases": [
            {"name": "弱句", "start_s": 1.0, "end_s": 2.5, "balance": True},
            {"name": "强句", "start_s": 4.0, "end_s": 5.5, "balance": True},
            {"name": "中句", "start_s": 7.0, "end_s": 8.5, "balance": True},
            {"name": "轻音", "start_s": 9.5, "end_s": 10.8, "balance": False},
        ],
    }


def make_song(root: Path, duration: float = 12.0) -> tuple[Path, Path, Path]:
    vocal = np.zeros((round(duration * SR), 2))
    for start, end, amplitude in ((1.0, 2.5, .025), (4.0, 5.5, .12),
                                  (7.0, 8.5, .06), (9.5, 10.8, .008)):
        segment = tone(end - start, amplitude)
        vocal[round(start * SR):round(start * SR) + len(segment)] = segment
    backing = tone(duration, .025)
    vocal_path = write_wav(root / "vocal.wav", vocal)
    backing_path = write_wav(root / "backing.wav", backing)
    plan_path = root / "plan.json"
    plan_path.write_text(json.dumps(confirmed_plan(duration), ensure_ascii=False), encoding="utf-8")
    return vocal_path, backing_path, plan_path
