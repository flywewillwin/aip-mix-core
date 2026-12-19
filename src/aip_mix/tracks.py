"""Explicit two-track support on top of the legacy single-lead path.

The lead keeps using the top-level ``vocal_eq``/``deess``/``space`` blocks and
the existing phrase-balance algorithm.  An optional ``vocal_tracks`` list
declares both inputs and gives the support track its own processing blocks.

Absent ``vocal_tracks`` means exactly the historical single-track behaviour.
No support processing, gain or routing is injected implicitly.
"""
from __future__ import annotations

from typing import Any

from .space import validate_space
from .vocal_chain import validate_vocal_processing

TRACK_IDS = ("lead", "support")
CONFIRMED_SUPPORT_ROLES = ("backing_vocal", "harmony", "double")
SUPPORT_ROLES = ("support_pending_role", *CONFIRMED_SUPPORT_ROLES)


def validate_vocal_tracks(raw: Any, *, require_confirmation: bool = True) -> dict[str, Any]:
    empty = {"enabled": False, "lead": None, "support": None, "errors": []}
    if raw is None:
        return empty
    errors: list[str] = []
    if not isinstance(raw, list) or len(raw) != 2:
        return {**empty, "errors": ["vocal_tracks 必须显式包含 lead 和 support 两个轨道对象"]}

    tracks: dict[str, dict[str, Any]] = {}
    for index, item in enumerate(raw, 1):
        label = f"vocal_tracks[{index}]"
        if not isinstance(item, dict):
            errors.append(f"{label} 必须是对象")
            continue
        track_id = item.get("id")
        if track_id not in TRACK_IDS:
            errors.append(f"{label}.id 只能是 lead/support，当前 {track_id!r}")
            continue
        if track_id in tracks:
            errors.append(f"vocal_tracks 重复声明 {track_id}")
            continue
        tracks[track_id] = item

    if set(tracks) != set(TRACK_IDS):
        errors.append("vocal_tracks 必须且只能各声明一次 lead、support")
    lead = tracks.get("lead") or {}
    support = tracks.get("support") or {}

    if lead:
        extra = set(lead) - {"id", "role"}
        if extra:
            errors.append(f"lead 轨道只声明 id/role；主唱处理沿用顶层 vocal_eq/deess/space，"
                          f"未知字段：{sorted(extra)}")
        if lead.get("role") != "lead":
            errors.append("vocal_tracks lead.role 必须为 lead")

    normalized_support: dict[str, Any] | None = None
    if support:
        extra = set(support) - {
            "id", "role", "relative_to_lead_db", "min_gain_db",
            "gain_limit_authorization", "role_curve", "vocal_eq", "deess", "space"}
        if extra:
            errors.append(f"support 轨道含未知字段：{sorted(extra)}")
        role = support.get("role")
        if role not in SUPPORT_ROLES:
            errors.append(f"support.role 必须是 {list(SUPPORT_ROLES)} 之一；"
                          "角色未确认时用 support_pending_role")
        if role == "support_pending_role" and require_confirmation:
            errors.append("低音轨角色仍是 support_pending_role；用户确认是伴唱/和声/double "
                          "后，才能把 plan 作为正式已确认版本渲染")
        relative = support.get("relative_to_lead_db")
        try:
            relative = float(relative)
            if not -18.0 <= relative <= 0.0:
                raise ValueError
        except (TypeError, ValueError):
            errors.append("support.relative_to_lead_db 必须是 -18–0 的数字；"
                          "例如 -7 表示每句目标为主唱对应句 LUFS 减 7dB")
            relative = -7.0

        min_gain = -4.0
        raw_min_gain = support.get("min_gain_db", -4.0)
        try:
            min_gain = float(raw_min_gain)
            if not -12.0 <= min_gain <= -4.0:
                raise ValueError
        except (TypeError, ValueError):
            errors.append("support.min_gain_db 必须在 -12–-4；默认 -4，不能放宽主唱下限")
            min_gain = -4.0
        authorization = support.get("gain_limit_authorization")
        if min_gain < -4.0:
            if not isinstance(authorization, dict):
                errors.append("伴唱衰减下限低于 -4dB 必须提供 gain_limit_authorization")
            else:
                if authorization.get("authorized_by") != "user" or not authorization.get("user_quote"):
                    errors.append("gain_limit_authorization 必须记录 authorized_by=user 和用户原话")
                if abs(float(authorization.get("min_gain_db", 0)) - min_gain) > 1e-9:
                    errors.append("gain_limit_authorization.min_gain_db 必须与 support.min_gain_db 一致")
        role_curve = support.get("role_curve")
        normalized_curve: list[dict[str, Any]] | None = None
        if role_curve is not None:
            if not isinstance(role_curve, dict):
                errors.append("support.role_curve 必须是对象")
            else:
                points = role_curve.get("points")
                if not isinstance(points, list) or not points:
                    errors.append("support.role_curve.points 必须是非空数组")
                else:
                    normalized_curve = []
                    seen: set[int] = set()
                    for pos, point in enumerate(points, 1):
                        if not isinstance(point, dict):
                            errors.append(f"role_curve.points[{pos}] 必须是对象")
                            continue
                        extra_point = set(point) - {
                            "phrase_index", "support_relative_db", "lead_offset_db",
                            "support_target_mode", "reference_phrase_index",
                            "transition", "role"}
                        if extra_point:
                            errors.append(f"role_curve.points[{pos}] 含未知字段：{sorted(extra_point)}")
                        try:
                            index = int(point["phrase_index"])
                            rel = float(point["support_relative_db"])
                            offset = float(point.get("lead_offset_db", 0.0))
                            if index <= 0 or index in seen:
                                raise ValueError("index")
                            if not -18 <= rel <= 12 or not -12 <= offset <= 12:
                                raise ValueError("range")
                            seen.add(index)
                            target_mode = str(point.get("support_target_mode") or "relative_to_lead")
                            if target_mode not in {"relative_to_lead", "lead_reference_phrase"}:
                                raise ValueError("support_target_mode 不受支持")
                            reference = point.get("reference_phrase_index", 1)
                            reference = int(reference)
                            if reference <= 0:
                                raise ValueError("reference_phrase_index")
                            normalized_curve.append({
                                "phrase_index": index, "support_relative_db": rel,
                                "lead_offset_db": offset,
                                "support_target_mode": target_mode,
                                "reference_phrase_index": reference,
                                "transition": point.get("transition") or "phrase_boundary_65ms",
                                "role": str(point.get("role") or "adjustable")})
                        except (KeyError, TypeError, ValueError) as exc:
                            errors.append(f"role_curve.points[{pos}] 非法：{exc}")
                    if role_curve.get("confirmation_quote") and not isinstance(
                            role_curve.get("confirmation_quote"), str):
                        errors.append("role_curve.confirmation_quote 必须是字符串")
        processing = validate_vocal_processing(support)
        errors.extend(f"support.{message}" for message in processing.pop("errors"))
        space = validate_space(support.get("space"))
        errors.extend(f"support.{message}" for message in space.pop("errors"))
        normalized_support = {
            "id": "support",
            "role": role,
            "relative_to_lead_db": relative,
            "min_gain_db": min_gain,
            "gain_limit_authorization": authorization,
            "role_curve": ({**role_curve, "points": normalized_curve}
                            if normalized_curve is not None else None),
            # Keep the explicit source blocks for independent verification.
            "vocal_eq": support.get("vocal_eq"),
            "deess": support.get("deess"),
            "space": support.get("space"),
            "vocal_processing": processing,
            "space_processing": space,
        }

    if errors:
        return {**empty, "errors": errors}
    return {
        "enabled": True,
        "lead": {"id": "lead", "role": "lead"},
        "support": normalized_support,
        "errors": [],
    }
