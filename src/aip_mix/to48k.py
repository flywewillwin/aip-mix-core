"""Convert your own audio to the mix chain's 48 kHz / 24-bit PCM WAV.

Why this exists
---------------
The engine refuses to resample implicitly: a silent sample-rate conversion
changes the audio and makes a mix impossible to reproduce. Converting *before*
the job starts is different -- it is one explicit, auditable step, and this
script does exactly that and reports what it changed.

It never edits the source file. Output goes to ``<name>-48k.wav`` next to the
source (or into ``--out-dir``). Sample rate and duration are compared after the
conversion, so a tool that pads or trims frames is caught immediately.

Usage
-----
    python tools/to48k.py vocal.wav backing.wav
    python tools/to48k.py takes/ --out-dir converted/
    python tools/to48k.py vocal.wav --check          # report only
    aip-mix to48k vocal.wav backing.wav              # same, via the CLI

Exit codes: 0 = every input is usable at 48 kHz, 2 = something still needs
conversion or failed.
"""
from __future__ import annotations

import argparse
import math
import shutil
import subprocess
import sys
from pathlib import Path

TARGET_SR = 48000
TARGET_SUBTYPE = "PCM_24"
AUDIO_SUFFIXES = {".wav", ".flac", ".aiff", ".aif", ".ogg", ".mp3", ".m4a", ".opus"}


def _soundfile():
    try:
        import soundfile as sf  # noqa: F401
        return sf
    except Exception:  # noqa: BLE001
        return None


def collect_inputs(items: list[str]) -> list[Path]:
    found: list[Path] = []
    for raw in items:
        path = Path(raw)
        if path.is_dir():
            found.extend(sorted(p for p in path.rglob("*")
                                if p.suffix.lower() in AUDIO_SUFFIXES))
        elif path.is_file():
            found.append(path)
        else:
            raise FileNotFoundError(f"找不到音频：{raw}")
    # de-duplicate, keep order
    seen: set[Path] = set()
    unique: list[Path] = []
    for path in found:
        resolved = path.resolve()
        if resolved not in seen:
            seen.add(resolved)
            unique.append(path)
    return unique


def probe(path: Path) -> dict:
    sf = _soundfile()
    if sf is not None:
        try:
            info = sf.info(str(path))
            return {"sample_rate": info.samplerate, "channels": info.channels,
                    "frames": info.frames, "format": info.format,
                    "subtype": info.subtype, "readable": True}
        except Exception:  # noqa: BLE001
            pass
    return {"sample_rate": None, "channels": None, "frames": None,
            "format": path.suffix.lower().lstrip("."), "subtype": None,
            "readable": False}


def _ffmpeg_binary(explicit: str | None) -> str | None:
    if explicit:
        return explicit if Path(explicit).is_file() or shutil.which(explicit) else None
    for candidate in ("ffmpeg",):
        found = shutil.which(candidate)
        if found:
            return found
    return None


def _convert_with_ffmpeg(ffmpeg: str, source: Path, target: Path) -> None:
    command = [
        ffmpeg, "-hide_banner", "-loglevel", "error", "-y",
        "-i", str(source),
        "-af", "aresample=resampler=soxr:precision=28",
        "-ar", str(TARGET_SR),
        "-c:a", "pcm_s24le",
        str(target),
    ]
    result = subprocess.run(command, capture_output=True, text=True)
    if result.returncode != 0:
        raise RuntimeError(result.stderr.strip() or "ffmpeg 转换失败")


def _convert_with_scipy(source: Path, target: Path) -> None:
    sf = _soundfile()
    if sf is None:
        raise RuntimeError("没有 ffmpeg，且缺少 soundfile/scipy，无法转换")
    import numpy as np
    from scipy.signal import resample_poly

    data, sr = sf.read(str(source), always_2d=True, dtype="float64")
    if sr != TARGET_SR:
        divisor = math.gcd(int(sr), TARGET_SR)
        data = resample_poly(data, TARGET_SR // divisor, sr // divisor, axis=0)
    sf.write(str(target), data.astype("float32"), TARGET_SR, subtype=TARGET_SUBTYPE)


def check_one(path: Path) -> dict:
    info = probe(path)
    needs = info["sample_rate"] != TARGET_SR
    return {"path": str(path), **info, "needs_conversion": needs}


def convert_one(path: Path, *, out_dir: Path | None, overwrite: bool,
                ffmpeg: str | None) -> dict:
    before = probe(path)
    if before.get("sample_rate") == TARGET_SR and before.get("subtype") == TARGET_SUBTYPE:
        return {"path": str(path), "status": "already_48k_24bit",
                "output": str(path), "before": before, "after": before}

    target_dir = out_dir if out_dir is not None else path.parent
    target_dir.mkdir(parents=True, exist_ok=True)
    target = target_dir / f"{path.stem}-48k.wav"
    if target.exists() and not overwrite:
        raise FileExistsError(f"目标已存在（加 --overwrite 才覆盖）：{target}")

    used = "scipy"
    if ffmpeg:
        _convert_with_ffmpeg(ffmpeg, path, target)
        used = "ffmpeg/soxr"
    else:
        _convert_with_scipy(path, target)

    after = probe(target)
    expected_frames = round(before["frames"] * TARGET_SR / before["sample_rate"]) \
        if before.get("frames") and before.get("sample_rate") else None
    frame_delta = (after["frames"] - expected_frames) if expected_frames is not None else None
    duration_before = (before["frames"] / before["sample_rate"]) if before.get("frames") else None
    duration_after = (after["frames"] / after["sample_rate"]) if after.get("frames") else None
    return {
        "path": str(path),
        "status": "converted",
        "output": str(target),
        "backend": used,
        "before": before,
        "after": after,
        "expected_frames_at_48k": expected_frames,
        "frame_delta": frame_delta,
        "duration_before_s": round(duration_before, 6) if duration_before else None,
        "duration_after_s": round(duration_after, 6) if duration_after else None,
        "duration_preserved": (abs(duration_before - duration_after) <= 1.0 / TARGET_SR
                               if duration_before and duration_after else None),
    }


def _format_rate(info: dict) -> str:
    if info.get("sample_rate") is None:
        return "未知/不可读"
    return f"{info['sample_rate']} Hz / {info.get('channels')}ch / {info.get('subtype')}"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="to48k",
        description="把音频显式转换成 48 kHz / 24-bit PCM WAV（不改源文件）")
    parser.add_argument("inputs", nargs="+", help="音频文件或目录（可多个）")
    parser.add_argument("--out-dir", help="输出目录；默认与原文件同目录")
    parser.add_argument("--check", action="store_true", help="只检查，不转换")
    parser.add_argument("--overwrite", action="store_true", help="允许覆盖已存在的目标文件")
    parser.add_argument("--ffmpeg", help="ffmpeg 可执行文件路径（默认从 PATH 查找）")
    args = parser.parse_args(argv)

    try:
        paths = collect_inputs(args.inputs)
    except FileNotFoundError as exc:
        print(f"错误：{exc}", file=sys.stderr)
        return 2
    if not paths:
        print("没有找到可处理的音频文件。", file=sys.stderr)
        return 2

    ffmpeg = None if args.check else _ffmpeg_binary(args.ffmpeg)
    out_dir = Path(args.out_dir).resolve() if args.out_dir else None
    results: list[dict] = []
    pending = 0
    failed = 0

    for path in paths:
        try:
            if args.check:
                item = check_one(path)
                item["status"] = "needs_conversion" if item["needs_conversion"] else "ok"
                if item["needs_conversion"]:
                    pending += 1
            else:
                item = convert_one(path, out_dir=out_dir,
                                   overwrite=args.overwrite, ffmpeg=ffmpeg)
                if item["status"] == "already_48k_24bit":
                    print(f"✓ {path.name}: 已是 48 kHz / 24-bit，跳过")
                    results.append(item)
                    continue
                print(f"✓ {path.name}  ->  {Path(item['output']).name}")
                print(f"   输入 {_format_rate(item['before'])}")
                print(f"   输出 {_format_rate(item['after'])}  ({item.get('backend')})")
                if item.get("duration_preserved") is False:
                    print(f"   ⚠ 时长不一致：{item['duration_before_s']}s -> "
                          f"{item['duration_after_s']}s；请检查后再混音", file=sys.stderr)
            results.append(item)
        except Exception as exc:  # noqa: BLE001
            failed += 1
            results.append({"path": str(path), "status": "failed", "error": str(exc)})
            print(f"✗ {path}: {exc}", file=sys.stderr)

    if args.check:
        for item in results:
            if item["status"] == "ok":
                print(f"✓ {Path(item['path']).name}: 已是 48 kHz（{_format_rate(item)}）")
            elif item["status"] == "needs_conversion":
                print(f"· {Path(item['path']).name}: 需要转换（{_format_rate(item)}）")
            else:
                print(f"✗ {Path(item['path']).name}: 无法读取（{item.get('error', '')}）")
        if pending or failed:
            print("\n下一步：去掉 --check 再跑一次即可生成 -48k.wav。")
            return 2
        print("\n全部音频已是 48 kHz，可以直接混音。")
        return 0

    if failed:
        print(f"\n完成：{len(results) - failed} 个成功，{failed} 个失败。", file=sys.stderr)
        return 2
    print(f"\n完成：{len(results)} 个文件已处理。源文件未修改。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
