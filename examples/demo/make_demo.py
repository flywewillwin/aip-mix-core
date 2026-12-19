#!/usr/bin/env python
"""Generate a tiny synthetic song so you can try the whole chain offline.

    python examples/demo/make_demo.py
    # then follow the printed commands, or read examples/demo/README.md

Why 44.1 kHz? Deliberately, so the demo also exercises ``aip-mix to48k`` --
the same first step real users need. Nothing here is musical; it is a fixture.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

import numpy as np
import soundfile as sf

SR = 44100
DURATION_S = 8.0


def _envelope(n: int, start_s: float, end_s: float, sr: int, fade_s: float = 0.03) -> np.ndarray:
    env = np.zeros(n)
    i0, i1 = int(start_s * sr), int(end_s * sr)
    env[i0:i1] = 1.0
    fade = int(fade_s * sr)
    if fade:
        env[i0:i0 + fade] = np.linspace(0, 1, fade)
        env[i1 - fade:i1] = np.linspace(1, 0, fade)
    return env


def main() -> int:
    parser = argparse.ArgumentParser(description="生成演示用合成人声/伴奏与已确认 plan")
    parser.add_argument("--out", default="examples/demo/out", help="输出目录")
    parser.add_argument("--sr", type=int, default=SR, help="演示采样率（默认 44100）")
    args = parser.parse_args()

    sr = args.sr
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    n = int(sr * DURATION_S)
    t = np.arange(n) / sr

    # Two sung phrases with a breath gap between them.
    vocal = (0.25 * np.sin(2 * np.pi * 220.0 * t) * _envelope(n, 1.5, 3.5, sr)
             + 0.22 * np.sin(2 * np.pi * 247.0 * t) * _envelope(n, 4.0, 7.0, sr))
    backing = ((0.18 * np.sin(2 * np.pi * 110.0 * t)
                + 0.10 * np.sin(2 * np.pi * 165.0 * t)
                + 0.05 * np.sin(2 * np.pi * 330.0 * t)) * _envelope(n, 0.2, 7.6, sr))

    for name, mono in (("vocal.wav", vocal), ("backing.wav", backing)):
        sf.write(str(out / name), np.stack([mono, mono], axis=1).astype("float32"),
                 sr, subtype="PCM_24")

    plan = {
        "schema_version": "aip-mix.phrases/v1",
        "source": "user_confirmed",
        "confirmed_by": "user",
        "confirmation_note": "demo fixture: boundaries already confirmed",
        "timebase": "user_declared_same_origin",
        "phrases": [
            {"name": "句1", "start_s": 1.45, "end_s": 3.55, "balance": True},
            {"name": "句2", "start_s": 3.95, "end_s": 7.0, "balance": True},
        ],
    }
    (out / "plan.json").write_text(json.dumps(plan, ensure_ascii=False, indent=2),
                                   encoding="utf-8")

    print(f"演示素材已生成：{out.resolve()}")
    print("下一步：")
    print(f"  aip-mix to48k {out}/vocal.wav {out}/backing.wav")
    print(f"  aip-mix check-input --vocal {out}/vocal-48k.wav "
          f"--backing {out}/backing-48k.wav --confirm-same-origin")
    print(f"  aip-mix render --mix-route finished-mix "
          f"--vocal {out}/vocal-48k.wav --backing {out}/backing-48k.wav "
          f"--plan {out}/plan.json --vocal-mode raw-basic --confirm-same-origin "
          f"--out output/demo-v1")
    print("  aip-mix verify --version output/demo-v1")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
