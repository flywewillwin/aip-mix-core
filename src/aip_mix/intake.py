"""Read accompaniment handoffs without importing aip_band."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

import soundfile as sf


class IntakeError(ValueError):
    def __init__(self, errors: list[str]):
        self.errors = errors
        super().__init__("伴奏交接校验失败：\n- " + "\n- ".join(errors))


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _find_declared_hash(handoff: dict[str, Any], path: Path) -> str | None:
    target = str(path.resolve()).lower()
    for section in ("outputs", "inputs"):
        for item in handoff.get(section, []):
            if isinstance(item, dict) and item.get("path"):
                if str(Path(item["path"]).resolve()).lower() == target:
                    return item.get("sha256")
    return None


def load_accompaniment(path: str | Path, *, verify_hash: bool = True,
                      backing_override: str | Path | None = None) -> dict[str, Any]:
    source = Path(path)
    data = json.loads(source.read_text(encoding="utf-8-sig"))
    errors: list[str] = []
    music = data.get("music") if isinstance(data.get("music"), dict) else data
    if data.get("schema_version") == "aip.handoff/v1":
        if data.get("to_department") not in {"recording_mix", "mix", "录音混音部"}:
            errors.append(f"handoff.to_department={data.get('to_department')!r} 不是录音混音部")
        if data.get("status") not in {"ready", "done"}:
            errors.append(f"handoff.status={data.get('status')!r}，不能作为可接收伴奏")
    elif music.get("schema_version") != "aip-band.delivery/v1":
        errors.append("既不是 aip.handoff/v1，也不是 aip-band.delivery/v1")

    if music.get("structure_locked") is not True:
        errors.append("伴奏 structure_locked 不是 true")
    for field in ("bpm", "prep_bars", "sample_rate", "duration_s"):
        if field not in music:
            errors.append(f"music 缺少 {field}")
    try:
        bpm = float(music.get("bpm"))
        if not 20 <= bpm <= 300:
            errors.append("bpm 超出 20–300")
    except (TypeError, ValueError):
        errors.append("bpm 不是有效数字")

    selected = None
    if backing_override:
        selected = Path(backing_override)
    else:
        # A full guitar mix is preferred only when explicitly present; never
        # choose click guides or the click-only file.
        for key in ("full_with_guitar_wav", "backing_wav"):
            candidate = music.get(key)
            if candidate:
                selected = Path(candidate)
                break
    if selected is None:
        errors.append("music 缺少 full_with_guitar_wav/backing_wav，且未显式指定伴奏")
    else:
        if "拍点" in selected.name or "click" in selected.name.lower():
            errors.append(f"选中的文件疑似拍点 guide，不能作为正式伴奏：{selected.name}")
        if not selected.is_file():
            errors.append(f"伴奏文件不存在：{selected}")
        else:
            info = sf.info(str(selected))
            if int(music.get("sample_rate", 0)) and info.samplerate != int(music["sample_rate"]):
                errors.append(f"伴奏采样率 {info.samplerate} 与 handoff {music['sample_rate']} 不一致")
            expected_duration = music.get("duration_s")
            if expected_duration is not None and abs(info.frames / info.samplerate - float(expected_duration)) > .01:
                errors.append("伴奏时长与 handoff 不一致："
                              f"{info.frames / info.samplerate:.6f} vs {float(expected_duration):.6f}")
            declared = _find_declared_hash(data, selected)
            if verify_hash and declared:
                actual = _sha256(selected)
                if actual.lower() != str(declared).lower():
                    errors.append(f"伴奏 SHA-256 与 handoff 不一致：{selected}")

    chart_path = music.get("chart_json")
    chart = None
    if chart_path and Path(chart_path).is_file():
        chart = json.loads(Path(chart_path).read_text(encoding="utf-8-sig"))
        if abs(float(chart.get("bpm", -1)) - float(music.get("bpm", -2))) > 1e-6:
            errors.append("chart BPM 与 delivery 不一致")
        stats = chart.get("stats", {})
        if music.get("bars") is not None and stats.get("bar_count") != music.get("bars"):
            errors.append("chart 小节数与 delivery 不一致")
        if music.get("chord_segments") is not None and stats.get("chord_count") != music.get("chord_segments"):
            errors.append("chart 和弦段数与 delivery 不一致")

    if errors:
        raise IntakeError(errors)
    return {
        "ok": True,
        "handoff_path": str(source.resolve()),
        "song_id": music.get("song_id"),
        "backing": str(selected.resolve()),
        "backing_sha256": _sha256(selected) if selected and selected.is_file() else None,
        "chart_path": str(Path(chart_path).resolve()) if chart_path and Path(chart_path).is_file() else None,
        "bpm": float(music["bpm"]),
        "prep_bars": int(music["prep_bars"]),
        "time_signature": music.get("time_signature", "4/4"),
        "duration_s": float(music["duration_s"]),
        "sample_rate": int(music["sample_rate"]),
        "channels": music.get("channels"),
        "structure_locked": True,
        "listening_approved": bool(music.get("listening_approved", False)),
        "vocal_entries_confirmed": bool(music.get("vocal_entries_confirmed", False)),
        "downstream_rule": music.get("downstream", {}).get("rule"),
        "warnings": ([] if music.get("listening_approved", False) else
                     ["伴奏尚未标记用户试听认可；本次仅可作为技术准备/混音版本，不能冒充已定版伴奏。"]),
    }
