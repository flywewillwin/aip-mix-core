"""Human-confirmed phrase boundaries; candidates never become facts automatically."""
from __future__ import annotations

import json
import math
from datetime import datetime
from pathlib import Path
from typing import Any

from .backing_chain import validate_backing_processing
from .denoise import validate_denoise
from .routing import validate_mix_route
from .space import validate_space
from .tracks import validate_vocal_tracks
from .vocal_chain import validate_vocal_processing

SCHEMA = "aip-mix.phrases/v1"
STYLE_KEYS = {"primary", "secondary", "avoid", "note", "source"}


class PhrasePlanError(ValueError):
    def __init__(self, errors: list[str]):
        self.errors = errors
        super().__init__("乐句计划校验失败：\n- " + "\n- ".join(errors))


def import_legacy_plan(path: str | Path, *, source_sha256: str | None = None) -> dict[str, Any]:
    data = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    phrases = data.get("phrases")
    if not isinstance(phrases, list):
        raise PhrasePlanError(["旧 plan 缺少 phrases 数组"])
    return {
        "schema_version": SCHEMA,
        "source": "historical_user_confirmed",
        "confirmed_by": "user",
        "confirmation_note": "从历史已使用 phrase plan 显式导入；只用于对应歌曲，不是新歌默认。",
        "timebase": "historical_full_timeline_with_countin",
        "legacy_timebase_note": data.get("timebase"),
        "source_path": str(Path(path).resolve()),
        "source_sha256": source_sha256,
        "phrases": phrases,
    }


def validate_style_intent(raw: Any) -> tuple[dict[str, Any] | None, list[str]]:
    """Validate the optional ``style_intent`` block; it is a record, not a preset."""
    if raw is None:
        return None, []
    if not isinstance(raw, dict):
        return None, ['style_intent 必须是对象，例如 {"primary": "温暖贴耳"}']
    extra = set(raw) - STYLE_KEYS
    if extra:
        return None, [f"style_intent 含未知字段：{sorted(extra)}"]
    errors: list[str] = []
    primary = raw.get("primary")
    if not isinstance(primary, str) or not primary.strip():
        errors.append("style_intent.primary 必须是非空字符串（用户说的情绪/风格原话）")
    style: dict[str, Any] = {"primary": primary.strip() if isinstance(primary, str) else primary}
    for key in ("secondary", "avoid"):
        value = raw.get(key)
        if value is None:
            continue
        if not isinstance(value, list) or not all(
                isinstance(item, str) and item.strip() for item in value):
            errors.append(f"style_intent.{key} 必须是字符串数组")
            continue
        style[key] = [item.strip() for item in value]
    note = raw.get("note")
    if note is not None:
        if not isinstance(note, str):
            errors.append("style_intent.note 必须是字符串")
        else:
            style["note"] = note
    source = raw.get("source")
    if source is not None:
        if not isinstance(source, str) or not source.strip():
            errors.append("style_intent.source 必须是非空字符串")
        else:
            style["source"] = source.strip()
    return None if errors else style, errors


def validate_artistic_dynamics(raw: Any, phrases: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], list[str]]:
    """Validate user-accepted exceptions to loudness uniformity.

    These records do not change gain, limits or audio.  They identify a phrase
    and the measured result at the time of the decision; verify re-checks that
    fingerprint so a changed render cannot inherit the closure by name alone.
    """
    if raw is None:
        return [], []
    if not isinstance(raw, list):
        return [], ["artistic_dynamics 必须是数组"]
    allowed = {"phrase_index", "phrase_name", "start_s", "end_s", "decision",
               "reason", "confirmation_quote", "confirmed_by", "confirmed_at",
               "accepted_gain_db", "accepted_after_lufs",
               "accepted_target_error_db", "tolerance_db"}
    result: list[dict[str, Any]] = []
    errors: list[str] = []
    seen: set[int] = set()
    for pos, item in enumerate(raw, 1):
        label = f"artistic_dynamics[{pos}]"
        if not isinstance(item, dict):
            errors.append(f"{label} 必须是对象")
            continue
        extra = set(item) - allowed
        if extra:
            errors.append(f"{label} 含未知字段：{sorted(extra)}")
            continue
        try:
            index = int(item["phrase_index"])
            phrase = phrases[index - 1]
        except (KeyError, TypeError, ValueError, IndexError):
            errors.append(f"{label} 缺少合法 phrase_index（从1开始）")
            continue
        if index in seen:
            errors.append(f"{label} 重复记录第 {index} 句")
            continue
        seen.add(index)
        if not item.get("confirmation_quote") or item.get("confirmed_by") != "user":
            errors.append(f"{label} 必须保存用户原话且 confirmed_by=user")
        if item.get("decision") != "accept_strong_dynamic":
            errors.append(f"{label} decision 只能是 accept_strong_dynamic")
        if phrase.get("balance") is not True:
            errors.append(f"{label} 只能结案 balance=true 主句的触顶；balance=false 本身不参与平衡")
        for key, expected in (("start_s", phrase["start_s"]), ("end_s", phrase["end_s"])):
            try:
                actual = float(item[key])
            except (KeyError, TypeError, ValueError):
                errors.append(f"{label} 缺少与乐句一致的 {key}")
                continue
            if abs(actual - float(expected)) > 1e-6:
                errors.append(f"{label} 的 {key} 与 phrases 不一致")
        for key in ("accepted_gain_db", "accepted_after_lufs", "accepted_target_error_db"):
            try:
                value = float(item[key])
            except (KeyError, TypeError, ValueError):
                errors.append(f"{label} 缺少合法 {key}")
                continue
            if not math.isfinite(value):
                errors.append(f"{label}.{key} 必须是有限数值")
        tolerance = item.get("tolerance_db", .08)
        try:
            tolerance = float(tolerance)
        except (TypeError, ValueError):
            errors.append(f"{label}.tolerance_db 必须是数值")
            continue
        if not .01 <= tolerance <= .25:
            errors.append(f"{label}.tolerance_db 必须在 0.01–0.25dB")
        normalized = dict(item)
        normalized["phrase_index"] = index
        normalized["tolerance_db"] = tolerance
        result.append(normalized)
    return result, errors


def validate_plan(data: dict[str, Any], duration_s: float, *,
                  require_confirmation: bool = True) -> dict[str, Any]:
    if not isinstance(data, dict):
        raise PhrasePlanError(["plan 顶层必须是 JSON 对象"])
    errors: list[str] = []
    if data.get("schema_version") != SCHEMA:
        errors.append(f"schema_version 必须为 {SCHEMA}")
    # Axis A (input_type) is optional on legacy vocal plans; when present it
    # must never claim the instrumental schema. Axis B (mix_route) records the
    # explicit route-1/route-2 choice; absent stays absent for old plans.
    declared_input_type = data.get("input_type")
    if declared_input_type is not None and declared_input_type != "vocal_backing":
        errors.append("人声+伴奏 plan 的 input_type 只能是 vocal_backing；"
                      "纯伴奏请使用 aip-mix.instrumental-plan/v1 且 input_type=backing_only")
    mix_route, route_errors = validate_mix_route(data.get("mix_route"), required=False)
    errors.extend(route_errors)
    source = data.get("source")
    sample_mode = data.get("sample_mode", False)
    if not isinstance(sample_mode, bool):
        errors.append("sample_mode 必须是布尔值")
        sample_mode = False
    if not isinstance(data.get("candidate_balance_sample", False), bool):
        errors.append("candidate_balance_sample 必须是布尔值")
    if require_confirmation:
        allowed_sources = ({"user_confirmed", "historical_user_confirmed"}
                           if not sample_mode else {"user_requested_sample"})
        if source not in allowed_sources:
            errors.append(f"乐句计划 source={source!r} 未确认；候选边界不能直接渲染")
        if data.get("confirmed_by") != "user":
            errors.append("confirmed_by 必须为 user；Agent/VAD 不能代替用户确认")
    phrases = data.get("phrases")
    if not isinstance(phrases, list) or not phrases:
        errors.append("phrases 必须是非空数组")
        phrases = []
    previous_end = 0.0
    enabled = 0
    normalized = []
    for index, item in enumerate(phrases, 1):
        label = f"第 {index} 句"
        if not isinstance(item, dict):
            errors.append(f"{label} 必须是对象")
            continue
        try:
            start = float(item["start_s"])
            end = float(item["end_s"])
        except (KeyError, TypeError, ValueError):
            errors.append(f"{label} 缺少合法 start_s/end_s")
            continue
        if not (0 <= start < end <= duration_s + 1e-5):
            errors.append(f"{label} 越界：{start:.3f}-{end:.3f} / {duration_s:.3f}s")
        if start < previous_end - .05:
            errors.append(f"{label} 与上一句重叠或倒退；请先修正边界")
        if end - start < .35:
            errors.append(f"{label} 短于 0.35s，无法稳定测量 LUFS；请扩大或合并")
        if sample_mode and (len(phrases) != 1 or start > .001 or end < duration_s - .001):
            errors.append("sample_mode 只允许一个覆盖整条人声的测量窗；它不是乐句边界")
        balance = item.get("balance", True)
        if not isinstance(balance, bool):
            errors.append(f"{label} balance 必须是布尔值")
            balance = False
        if balance:
            enabled += 1
        normalized.append({"name": str(item.get("name") or f"句{index}"),
                           "start_s": start, "end_s": end, "balance": balance})
        previous_end = max(previous_end, end)
    unknown_top = set(data) - {
        "schema_version", "input_type", "mix_route",
        "source", "confirmed_by", "confirmation_note", "timebase",
        "legacy_timebase_note", "source_path", "source_sha256", "warning",
        "processing_policy", "style_intent", "vocal_eq", "deess", "space", "phrases",
        "backing_processing", "artistic_dynamics", "amendment", "vocal_tracks",
        "vocal_denoise",
        "sample_mode", "sample_note", "sample_label", "candidate_balance_sample", "draft_note",
        "input_constraints", "authorized_lead_trim", "track_role_confirmation",
        "version_lineage",
        "enabled_count", "duration_s", "vocal_processing", "space_processing",
        "backing_processing_normalized"}
    if unknown_top:
        errors.append(f"plan 含未知顶层字段：{sorted(unknown_top)}")
    if not enabled and not sample_mode:
        errors.append("至少需要一个 balance=true 的主句；若全部为轻音则无需逐句平衡")
    if sample_mode and (enabled != 1 or normalized[0]["balance"] is not True):
        errors.append("sample_mode 的全曲测量窗必须 balance=true；引擎会测得 0dB 增益，"
                      "不会做逐句平衡")
    for field in ("sample_note", "sample_label", "draft_note"):
        if data.get(field) is not None and not isinstance(data[field], str):
            errors.append(f"{field} 必须是字符串")
    if data.get("input_constraints") is not None and not isinstance(
            data["input_constraints"], dict):
        errors.append("input_constraints 必须是对象（仅记录输入来源/哈希/长度，不代替实际检查）")
    trim = data.get("authorized_lead_trim")
    if trim is not None:
        if not isinstance(trim, dict):
            errors.append("authorized_lead_trim 必须是对象")
        else:
            required = {"source_sha256", "cut_frame", "cut_s", "source_frames",
                        "removed_frames", "user_quote", "authorized_by"}
            missing = required - set(trim)
            if missing:
                errors.append(f"authorized_lead_trim 缺少字段：{sorted(missing)}")
            if trim.get("authorized_by") != "user" or not trim.get("user_quote"):
                errors.append("authorized_lead_trim 必须记录 authorized_by=user 和授权原话")
            try:
                if int(trim["cut_frame"]) <= 0 or int(trim["removed_frames"]) <= 0:
                    raise ValueError
                if int(trim["source_frames"]) != int(trim["cut_frame"]) + int(trim["removed_frames"]):
                    errors.append("authorized_lead_trim 帧数不守恒")
            except (KeyError, TypeError, ValueError):
                errors.append("authorized_lead_trim 帧数字段必须为正整数且守恒")
            if not trim.get("evidence_path"):
                errors.append("authorized_lead_trim.evidence_path 必须指向尾部检查证据")
    for index, phrase in enumerate(normalized):
        raw_phrase = phrases[index] if isinstance(phrases, list) and index < len(phrases) else {}
        for field in ("boundary_basis", "possible_internal_split_s"):
            if field in raw_phrase:
                phrase[field] = raw_phrase[field]
        if "needs_user_confirmation" in raw_phrase:
            phrase["needs_user_confirmation"] = bool(raw_phrase["needs_user_confirmation"])
    style, style_errors = validate_style_intent(data.get("style_intent"))
    errors.extend(style_errors)
    processing = validate_vocal_processing(data)
    errors.extend(processing.pop("errors"))
    denoise, denoise_errors = validate_denoise(data.get("vocal_denoise"))
    errors.extend(denoise_errors)
    space = validate_space(data.get("space"))
    errors.extend(space.pop("errors"))
    backing = validate_backing_processing(data.get("backing_processing"))
    errors.extend(backing.pop("errors"))
    tracks = validate_vocal_tracks(data.get("vocal_tracks"),
                                  require_confirmation=require_confirmation)
    errors.extend(tracks.pop("errors"))
    artistic_dynamics, dynamic_errors = validate_artistic_dynamics(
        data.get("artistic_dynamics"), normalized)
    errors.extend(dynamic_errors)
    if errors:
        raise PhrasePlanError(errors)
    result = dict(data)
    result["phrases"] = normalized
    result["enabled_count"] = enabled
    result["duration_s"] = duration_s
    if style is not None:
        result["style_intent"] = style
    else:
        result.pop("style_intent", None)
    result["vocal_processing"] = processing
    result["vocal_denoise"] = denoise
    result["space_processing"] = space
    result["backing_processing_normalized"] = backing
    result["vocal_tracks_normalized"] = tracks
    # Canonicalize the route spelling only when the field exists; legacy plans
    # without mix_route keep exactly the old normalized key set.
    if data.get("mix_route") is not None and mix_route is not None:
        result["mix_route"] = mix_route
    return result


def load_plan(path: str | Path, duration_s: float, *,
              require_confirmation: bool = True) -> dict[str, Any]:
    data = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    return validate_plan(data, duration_s, require_confirmation=require_confirmation)


def save_plan(path: str | Path, data: dict[str, Any]) -> None:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def confirm_plan(data: dict[str, Any], *, quote: str, confirmed_by: str = "user",
                 duration_s: float | None = None) -> dict[str, Any]:
    """Turn a candidate plan into a user-confirmed one, with an audit trail.

    This is the only sanctioned way to flip ``source`` to ``user_confirmed``:
    it requires the user's own words, records when they were captured, clears
    the candidate warning, and (when a duration is known) re-validates the plan
    under the strict confirmed rules before anything can render.

    It does **not** invent or move phrase boundaries -- the boundaries must
    already be in the candidate file.
    """
    if not isinstance(data, dict):
        raise PhrasePlanError(["plan 根必须是对象"])
    if data.get("source") == "user_confirmed":
        raise PhrasePlanError([
            "plan 已经是 user_confirmed；确认动作只做一次，",
            "如需改边界请新建候选 plan 后再确认"])
    if not isinstance(quote, str) or not quote.strip():
        raise PhrasePlanError(["必须记录用户确认原话（--quote），不能由程序代写"])
    if not isinstance(confirmed_by, str) or not confirmed_by.strip():
        raise PhrasePlanError(["confirmed_by 必须是非空字符串"])
    phrases = data.get("phrases")
    if not isinstance(phrases, list) or not phrases:
        raise PhrasePlanError(["候选 plan 缺少 phrases 数组"])

    quote = quote.strip()
    confirmed = json.loads(json.dumps(data))  # deep copy, JSON-safe
    confirmed["source"] = "user_confirmed"
    confirmed["confirmed_by"] = confirmed_by.strip()
    confirmed["confirmation_note"] = (
        f"用户确认原话：{quote}"
        f"（aip-mix plan confirm 记录于 {datetime.now().isoformat(timespec='seconds')}）"
    )
    confirmed.pop("warning", None)
    confirmed.pop("draft_note", None)
    confirmed.setdefault("timebase", "user_declared_same_origin")
    for phrase in confirmed["phrases"]:
        if isinstance(phrase, dict):
            phrase["needs_user_confirmation"] = False
            if not phrase.get("boundary_basis"):
                phrase["boundary_basis"] = f"用户确认：{quote}"

    if duration_s is not None:
        validate_plan(confirmed, float(duration_s), require_confirmation=True)
    return confirmed
