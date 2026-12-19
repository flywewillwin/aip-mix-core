"""Independent verification of a rendered aip-mix version directory."""
from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any

import numpy as np
import soundfile as sf

from .backing_chain import validate_backing_processing
from .engine import bus_diagnostics, lufs, true_peak_db
from .phrases import validate_artistic_dynamics
from .space import ALGORITHM, render_space_wet, validate_space
from .tracks import validate_vocal_tracks
from .vocal_chain import validate_vocal_processing


def _read(path: Path) -> tuple[np.ndarray, int, Any]:
    data, sr = sf.read(str(path), always_2d=True, dtype="float64")
    return data, sr, sf.info(str(path))


def _archived_plan(root: Path) -> dict[str, Any] | None:
    path = root / "phrase-plan-source.json"
    if not path.is_file():
        return None
    return json.loads(path.read_text(encoding="utf-8-sig"))


def check_style_and_processing(root: Path, report: dict[str, Any], errors: list[str],
                               metrics: dict[str, Any]) -> None:
    """Record the user's style intent and cross-check the opt-in vocal chain.

    Nothing here scores the style or re-auditions EQ/齿音; it only fails when the
    report and the archived plan disagree about what was switched on.
    """
    style = report.get("style_intent")
    if isinstance(style, dict) and style.get("primary"):
        metrics["style_intent_primary"] = style["primary"]
        metrics["style_intent_secondary"] = style.get("secondary", [])
    processing = report.get("vocal_processing") or {}
    claimed = bool(processing.get("enabled"))
    if claimed:
        metrics["vocal_processing"] = {
            "eq_bands": int(processing.get("eq", {}).get("count", 0)),
            "deess_max_reduction_db": float(
                processing.get("deess", {}).get("max_reduction_db", 0.0)),
        }
    plan_path = root / "phrase-plan-source.json"
    if not plan_path.is_file():
        if claimed:
            errors.append("报告声称做了人声 EQ/齿音，但缺少 phrase-plan-source.json，无法复核")
        return
    archived_plan = json.loads(plan_path.read_text(encoding="utf-8-sig"))
    planned = validate_vocal_processing(archived_plan)
    if planned["errors"]:
        errors.extend(f"plan 的 EQ/齿音设置非法：{item}" for item in planned["errors"])
        return
    planned_denoise = (archived_plan.get("vocal_denoise") or {}).get("enabled", False)
    reported_denoise = bool((report.get("vocal_denoise") or {}).get("enabled"))
    metrics["denoise_applied"] = reported_denoise
    if planned_denoise and not reported_denoise:
        errors.append("plan 开启了 vocal_denoise，但混音报告没有记录该处理")
    if reported_denoise and not planned_denoise:
        errors.append("混音报告声称做了降噪，但 phrase-plan-source.json 未开启")
    if planned["enabled"] and not claimed:
        errors.append("plan 启用了人声 EQ/齿音，但混音报告没有记录该项处理")
        return
    if claimed and not planned["enabled"]:
        errors.append("混音报告声称启用了人声 EQ/齿音，但 plan 未启用")
        return
    if not claimed:
        return
    reported_bands = (processing.get("eq") or {}).get("bands") or []
    if [dict(band) for band in planned["eq_bands"]] != [dict(band) for band in reported_bands]:
        errors.append("混音报告的 EQ 段与 phrase-plan-source.json 不一致")
    planned_deess = planned.get("deess") or {}
    reported_deess = processing.get("deess") or {}
    if bool(planned_deess.get("enabled")) != bool(reported_deess.get("enabled")):
        errors.append("混音报告的齿音设置与 phrase-plan-source.json 不一致")


def check_space_processing(root: Path, report: dict[str, Any], errors: list[str],
                           metrics: dict[str, Any]) -> dict[str, Any] | None:
    """Cross-check the opt-in reverb/delay block against the archived plan.

    Returns the normalized plan space block (or ``None`` for legacy packages).
    Unlike a report-only claim check, the caller also re-renders the wet stem
    from the stored dry lead and compares the actual samples.
    """
    processing = report.get("space_processing") or {}
    claimed = bool(processing.get("enabled"))
    plan_data = _archived_plan(root)
    if plan_data is None:
        if claimed:
            errors.append("报告声称做了混响/延迟，但缺少 phrase-plan-source.json，无法复核")
        return None
    planned = validate_space(plan_data.get("space"))
    if planned["errors"]:
        errors.extend(f"plan 的混响/延迟设置非法：{item}" for item in planned["errors"])
        return None
    if planned["enabled"] and not claimed:
        errors.append("plan 启用了混响/延迟，但混音报告没有记录该项处理")
    if claimed and not planned["enabled"]:
        errors.append("混音报告声称启用了混响/延迟，但 plan 未启用（未声明处理）")
    if claimed and processing.get("algorithm") != ALGORITHM:
        errors.append(f"未知空间算法标识：{processing.get('algorithm')!r}；"
                      f"当前可复核算法为 {ALGORITHM}")
    if claimed != planned["enabled"]:
        return planned
    if not claimed:
        return planned
    for effect in ("reverb", "delay"):
        expected = planned.get(effect)
        actual = processing.get(effect)
        if bool(expected and expected.get("enabled")) != bool(actual and actual.get("enabled")):
            errors.append(f"混音报告的 {effect} 开关与 phrase-plan-source.json 不一致")
            continue
        if expected and expected.get("enabled"):
            for key, value in expected.items():
                if key == "purpose":
                    continue
                if not isinstance(actual, dict) or actual.get(key) != value:
                    errors.append(
                        f"混音报告的 {effect}.{key} 与 phrase-plan-source.json 不一致")
    for key in ("tail_extension_s", "wet_lowcut_hz", "wet_highcut_hz"):
        if processing.get(key) != planned.get(key) and not (
                key == "tail_extension_s" and not planned.get(key)
                and processing.get(key) is None):
            errors.append(f"混音报告的 space.{key} 与 phrase-plan-source.json 不一致")
    metrics["space_processing"] = {
        "reverb": bool(planned.get("reverb") and planned["reverb"].get("enabled")),
        "delay": bool(planned.get("delay") and planned["delay"].get("enabled")),
        "algorithm": processing.get("algorithm"),
        "wet_stem_verified": False,
        "tail_extension_s": float(planned.get("tail_extension_s") or 0.0),
    }
    return planned


def check_backing_processing(root: Path, report: dict[str, Any], errors: list[str],
                             metrics: dict[str, Any]) -> dict[str, Any]:
    processing = report.get("backing_processing") or {}
    claimed = bool(processing.get("enabled"))
    plan_path = root / "phrase-plan-source.json"
    if not plan_path.is_file():
        if claimed:
            errors.append("报告声称做了伴奏动态 EQ，但缺少归档 plan")
        return {"enabled": False}
    plan_data = json.loads(plan_path.read_text(encoding="utf-8-sig"))
    planned = validate_backing_processing(plan_data.get("backing_processing"))
    if planned["errors"]:
        errors.extend(f"plan 的伴奏动态 EQ 非法：{item}" for item in planned["errors"])
        return planned
    if planned["enabled"] != claimed:
        errors.append("伴奏动态 EQ 的 plan 开关与混音报告不一致")
    if claimed:
        expected = planned["dynamic_eq"]
        actual = processing.get("dynamic_eq") or {}
        if expected.get("bands") != actual.get("bands"):
            errors.append("混音报告的伴奏动态 EQ 频段/深度与归档 plan 不一致")
        metrics["backing_dynamic_eq"] = {
            "enabled": True, "bands": len(expected.get("bands") or [])}
    settings = report.get("settings") or {}
    for key, report_key in (("static_gain_db", "backing_gain_db"),
                            ("fullband_duck_depth_db", "duck_depth_db")):
        expected_value = planned.get(key)
        if expected_value is None:
            continue
        actual_value = settings.get(report_key)
        if actual_value is None or abs(float(actual_value) - expected_value) > 1e-6:
            errors.append(f"混音报告 settings.{report_key} 与归档 plan {key} 不一致")
    return planned


def _dbfs(value: float) -> float:
    return 20 * np.log10(max(float(value), 1e-12))


def apply_artistic_decision_to_report(report: dict[str, Any], verification: dict[str, Any],
                                      artistic_records: list[dict[str, Any]]) -> None:
    """Move verified accepted gain-limit items out of the open-decision list.

    Raw loudness spread/error stay untouched.  This changes only decision
    metadata, never phrase gains or audio.
    """
    metrics = verification.get("metrics") or {}
    accepted = {item["phrase"]: item for item in
                metrics.get("accepted_artistic_dynamics", [])
                if item.get("decision") == "accepted_strong_dynamic"}
    if not accepted:
        return
    report["artistic_dynamics"] = artistic_records
    closed = list(report.get("closed_user_artistic_decisions") or [])
    still_open = []
    for decision in report.get("needs_user_decision", []):
        phrase = decision.get("phrase")
        if phrase in accepted and decision.get("reason") == "gain_limit_reached":
            detail = accepted[phrase]
            closed.append({**decision,
                           "resolution": "user_confirmed_artistic_dynamic_keep_strong",
                           "closed_at": artistic_records[0].get("confirmed_at"),
                           "confirmation_quote": detail.get("confirmation_quote"),
                           "verified_after_lufs": detail.get("verified_after_lufs"),
                           "target_error_db": detail.get("target_error_db"),
                           "further_gain_reduction_requested": False})
        else:
            still_open.append(decision)
    report["needs_user_decision"] = still_open
    if closed:
        report["closed_user_artistic_decisions"] = closed
    report["phrase_balance_assessment"] = {
        "raw_main_phrase_spread_after_db": metrics.get("phrase_spread_after_db"),
        "raw_main_phrase_max_target_error_db": metrics.get("phrase_max_error_db"),
        "spread_excluding_accepted_artistic_dynamics_db": metrics.get(
            "phrase_spread_after_excluding_accepted_artistic_db"),
        "max_target_error_excluding_accepted_artistic_dynamics_db": metrics.get(
            "phrase_max_error_excluding_accepted_artistic_db"),
        "accepted_artistic_phrase_indices": sorted({
            item["phrase_index"] for item in accepted.values()}),
        "note": "原始七句差/误差保留；用户明确接受句7强唱动态，不要求继续衰减。"
                "句8为balance=false的收尾轻音，本就不参与主句目标。",
    }


def verify_mix(output: str | Path, config: dict[str, Any] | None = None,
               *, packaging_required: bool = True) -> dict[str, Any]:
    root = Path(output)
    if root.is_file() and root.name == "delivery-manifest.json":
        root = root.parent
    errors: list[str] = []
    warnings: list[str] = []
    metrics: dict[str, Any] = {}
    report_path = root / "混音报告.json"
    if not report_path.is_file():
        return {"ok": False, "errors": ["缺少混音报告.json"], "warnings": [], "metrics": {}}
    report = json.loads(report_path.read_text(encoding="utf-8-sig"))
    outputs = report.get("outputs", {})

    def local_path(value: Any, default_relative: str) -> Path:
        if value:
            candidate = Path(value)
            if candidate.is_file():
                return candidate
        return root / default_relative

    master_path = local_path(outputs.get("master_full"), "母带_完整时间轴.wav")
    if not master_path.is_file():
        errors.append(f"缺少母带：{master_path}")
        return {"ok": False, "errors": errors, "warnings": warnings, "metrics": metrics}

    master, sr, info = _read(master_path)
    metrics["frames"] = len(master)
    metrics["duration_s"] = len(master) / sr
    metrics["sample_rate"] = sr
    metrics["subtype"] = info.subtype
    if sr != 48000:
        errors.append(f"母带采样率 {sr} != 48000")
    if info.subtype != "PCM_24":
        errors.append(f"母带 subtype={info.subtype}，要求 PCM_24")
    if len(master) == 0 or not np.isfinite(master).all():
        errors.append("母带为空或含 NaN/Inf")
        return {"ok": False, "errors": errors, "warnings": warnings, "metrics": metrics}
    sample_peak = 20 * np.log10(float(np.max(np.abs(master))) + 1e-12)
    tp = true_peak_db(master)
    loudness = lufs(master, sr)
    metrics.update(master_lufs=loudness, true_peak_dbfs=tp, sample_peak_dbfs=sample_peak)
    if abs(loudness + 14.0) > .3:
        errors.append(f"母带 LUFS {loudness:.3f} 超出 -14.0±0.3")
    if tp > -1.0:
        errors.append(f"4x 真峰 {tp:.3f} dBTP 超过 -1 dBTP")
    if sample_peak > -1.0:
        errors.append(f"采样峰值 {sample_peak:.3f} dBFS 超过 -1 dBFS")
    if abs(loudness - float(report.get("master_lufs", loudness))) > .05:
        errors.append("报告 master_lufs 与独立测量不一致")
    if abs(tp - float(report.get("true_peak_dbfs", tp))) > .05:
        errors.append("报告 true_peak 与独立测量不一致")

    expected_frames = round(float(report.get("duration_s", 0)) * sr)
    if expected_frames and abs(len(master) - expected_frames) > 2:
        errors.append(f"母带帧数 {len(master)} 与报告 {expected_frames} 不一致")

    lead_path = local_path(outputs.get("lead_stem"), "分轨/lead_逐句平衡.wav")
    backing_path = local_path(outputs.get("backing_stem"), "分轨/backing_随人声轻避让.wav")
    unmastered_path = local_path(outputs.get("unmastered"), "混音_未母带.wav")
    plan_space = check_space_processing(root, report, errors, metrics)
    check_backing_processing(root, report, errors, metrics)
    archived_before_tracks = _archived_plan(root) or {}
    track_config = validate_vocal_tracks(archived_before_tracks.get("vocal_tracks"),
                                         require_confirmation=False)
    if track_config["errors"]:
        errors.extend(f"归档 plan 的 vocal_tracks 非法：{item}"
                      for item in track_config["errors"])
    multitrack = bool(track_config.get("enabled"))
    support_path = local_path(outputs.get("support_stem"),
                              "分轨/support_逐句相对平衡.wav")
    support_wet_path = local_path(outputs.get("support_space_wet"),
                                  "分轨/support_space_wet_混响延迟.wav")
    if multitrack:
        support_wet = None
        if not support_path.is_file():
            errors.append(f"双轨 plan 缺少伴唱干声：{support_path}")
        else:
            support, support_sr, support_info = _read(support_path)
            if support_sr != sr or len(support) != len(master):
                errors.append("support 与母带采样率/帧数不一致")
            if support_info.subtype != "PCM_24":
                errors.append("support 不是 PCM_24")
            support_cfg = track_config["support"]
            support_processing = validate_vocal_processing(support_cfg)
            support_reported = ((report.get("vocal_tracks") or {}).get("support") or {})
            reported_processing = support_reported.get("processing") or {}
            if bool(support_processing["enabled"]) != bool(reported_processing.get("enabled")):
                errors.append("伴唱 EQ/齿音开关与报告不一致")
            if support_processing["enabled"]:
                if support_processing["eq_bands"] != ((reported_processing.get("eq") or {}).get("bands") or []):
                    errors.append("伴唱 EQ 段与归档 plan 不一致")
            expected_relative = float(support_cfg["relative_to_lead_db"])
            if float(support_reported.get("relative_to_lead_db", -999)) != expected_relative:
                errors.append("伴唱相对主唱目标与归档 plan 不一致")
            metrics["multitrack"] = {
                "enabled": True, "role": support_cfg["role"],
                "relative_to_lead_db": expected_relative,
                "support_wet_stem_verified": False}
        support_space = validate_space((track_config["support"] or {}).get("space"))
        if support_space["errors"]:
            errors.extend(f"伴唱 space 非法：{item}" for item in support_space["errors"])
        support_space_enabled = bool(support_space.get("enabled"))
        if support_space_enabled:
            if not support_wet_path.is_file():
                errors.append(f"伴唱启用了空间但缺少湿声分轨：{support_wet_path}")
            elif 'support' in locals():
                support_wet, wet_sr, wet_info = _read(support_wet_path)
                if wet_sr != sr or support_wet.shape != support.shape:
                    errors.append("support_space_wet 与伴唱干声/母带格式不一致")
                if wet_info.subtype != "PCM_24":
                    errors.append("support_space_wet 不是 PCM_24")
                if support_wet.shape == support.shape:
                    expected = render_space_wet(support, sr, support_space)
                    difference = support_wet - expected
                    residual = _dbfs(np.sqrt(np.mean(difference ** 2)))
                    metrics["support_space_wet_recon_residual_dbfs"] = residual
                    if residual > -100:
                        errors.append("伴唱湿声无法由 support 干声和归档 plan 重算："
                                      f"残差 {residual:.1f} dBFS")
                    else:
                        metrics["multitrack"]["support_wet_stem_verified"] = True
    elif support_path.is_file() or outputs.get("support_stem"):
        errors.append("归档 plan 未声明双轨，但存在额外 support 分轨/输出记录")
    for label, path in (("lead", lead_path), ("backing", backing_path),
                        ("unmastered", unmastered_path)):
        if not path.is_file():
            errors.append(f"缺少 {label} 分轨/混音：{path}")
            continue
        audio, rate, stem_info = _read(path)
        if rate != sr or len(audio) != len(master):
            errors.append(f"{label} 与母带采样率/帧数不一致")
        if stem_info.subtype != "PCM_24":
            errors.append(f"{label} 不是 PCM_24")
        if label == "lead":
            lead = audio
        elif label == "backing":
            backing = audio
        else:
            unmastered = audio
    if plan_space and plan_space.get("tail_extension_s") and 'lead' in locals():
        original = report.get("input", {}).get("backing", {}).get("frames")
        expected_tail = round(float(plan_space["tail_extension_s"]) * sr)
        if original and len(master) != int(original) + expected_tail:
            errors.append("母带帧数不等于原伴奏时间轴 + space.tail_extension_s；"
                          "尾音延伸不得改变原时间轴或藏入额外音频")
        if original and len(lead) == len(master):
            if float(np.max(np.abs(lead[int(original):]))) > 1e-7:
                errors.append("尾音延伸段的干 lead 必须为静音；只能存在已重算的湿声")
            if 'backing' in locals() and float(np.max(np.abs(backing[int(original):]))) > 1e-7:
                errors.append("尾音延伸段的伴奏必须为静音；不得额外添加伴奏/音频")
    space_enabled = bool(plan_space and plan_space.get("enabled"))
    if 'lead' in locals() and 'backing' in locals() and 'unmastered' in locals():
        wet = None
        wet_path = local_path((outputs.get("space_wet") if space_enabled else None),
                              "分轨/space_wet_混响延迟.wav")
        declared_wet = bool((report.get("space_processing") or {}).get("enabled"))
        if space_enabled or declared_wet:
            if not wet_path.is_file():
                errors.append(f"启用了混响/延迟但缺少湿声分轨：{wet_path}")
            else:
                wet, wet_sr, wet_info = _read(wet_path)
                if wet_sr != sr or wet.shape != lead.shape:
                    errors.append("space_wet 与干 lead 的采样率/帧数/声道不一致")
                if wet_info.subtype != "PCM_24":
                    errors.append("space_wet 不是 PCM_24")
                if space_enabled and wet.shape == lead.shape and wet_sr == sr:
                    # Re-render from the *stored dry lead*, not from the report.
                    # This is the anti-"just trust the JSON" check: any extra
                    # reverb/delay/noise on the wet bus changes the samples.
                    expected_wet = render_space_wet(lead, sr, plan_space)
                    difference = wet - expected_wet.astype(np.float64)
                    wet_error_db = _dbfs(np.sqrt(np.mean(difference ** 2)))
                    wet_max_error = float(np.max(np.abs(difference)))
                    metrics["space_wet_recon_residual_dbfs"] = wet_error_db
                    metrics["space_wet_recon_max_abs"] = wet_max_error
                    if wet_error_db > -100.0:
                        errors.append(
                            "湿声分轨无法由干 lead + phrase-plan-source.json 的声明参数重算："
                            f"残差 {wet_error_db:.1f} dBFS；可能存在未声明的空间处理或替换")
                    else:
                        metrics["space_processing"]["wet_stem_verified"] = True
        elif wet_path.is_file() or outputs.get("space_wet"):
            errors.append("存在 plan 未声明的混响/延迟湿声分轨或输出记录")

        if lead.shape == backing.shape == unmastered.shape:
            if multitrack and 'support' not in locals():
                errors.append("无法进行双轨求和：support 分轨缺失或读取失败")
            support_term = (support if multitrack and 'support' in locals()
                            and support.shape == lead.shape else None)
            support_wet_term = (support_wet if multitrack and support_wet is not None
                                and support_wet.shape == lead.shape else None)
            if multitrack and support_term is not None:
                residual = unmastered - lead - backing - support_term
                formula = "unmastered-(dry_lead+support+backing"
                if wet is not None and wet.shape == lead.shape:
                    residual = residual - wet
                    formula += "+lead_space_wet"
                if support_wet_term is not None:
                    residual = residual - support_wet_term
                    formula += "+support_space_wet"
                formula += ")"
            elif wet is not None and wet.shape == lead.shape:
                residual = unmastered - lead - wet - backing
                formula = "unmastered-(dry_lead+space_wet+backing)"
            else:
                residual = unmastered - lead - backing
                formula = "unmastered-(lead+backing)"
            residual_db = _dbfs(np.sqrt(np.mean(residual ** 2)))
            metrics["stem_sum_residual_dbfs"] = residual_db
            if wet is not None or space_enabled:
                metrics["stem_sum_formula"] = formula
            if residual_db > -80:
                errors.append(f"未母带混音与分轨不符（{formula}），"
                              f"残差 {residual_db:.1f} dBFS；可能有未声明处理")

    if 'lead' in locals() and 'backing' in locals() and 'wet' in locals():
        try:
            diagnostics = bus_diagnostics(lead, wet, backing, sr)
            metrics["bus_diagnostics"] = diagnostics
            reported = report.get("bus_diagnostics") or {}
            if reported:
                for key in ("vocal_minus_backing_integrated_lufs",
                            "vocal_minus_backing_band_200_4000_rms_db"):
                    if key in reported and abs(float(reported[key]) - diagnostics[key]) > .08:
                        errors.append(f"报告 {key} 与独立 stem 测量不一致")
        except Exception as exc:  # noqa: BLE001 - diagnostic must not hide audio errors
            warnings.append(f"总线诊断无法计算：{type(exc).__name__}: {exc}")

    rows = report.get("phrases", [])
    sample = report.get("sample") if isinstance(report.get("sample"), dict) else None
    sample_mode = report.get("status") == "sample_not_for_delivery" or bool(sample)
    candidate_balance_sample = bool(report.get("candidate_balance_sample"))
    if sample_mode and not candidate_balance_sample:
        if not sample or sample.get("phrase_balance_performed") is not False:
            errors.append("样片必须明确记录 phrase_balance_performed=false")
        if len(rows) != 1 or rows[0].get("phrase") != "全曲测量窗（非乐句）":
            errors.append("样片只能有一个全曲测量窗，不能伪装成已确认乐句")
        if any(abs(float(row.get("gain_db", 0))) > .001 for row in rows):
            errors.append("样片要求 0dB 静态人声，不允许逐句/窗口增益")
        metrics["sample_not_for_delivery"] = True
        metrics["phrase_balance_performed"] = False
    elif candidate_balance_sample:
        if not sample or sample.get("phrase_balance_performed") is not True:
            errors.append("候选乐句平衡样片必须明确记录已按候选窗口做临时平衡")
        if archived_before_tracks.get("source") != "candidate":
            errors.append("候选乐句平衡样片的归档 plan 必须为 source=candidate")
        metrics["sample_not_for_delivery"] = True
        metrics["phrase_balance_performed"] = True
        metrics["phrase_balance_scope"] = "unconfirmed_candidate_windows"
        metrics["delivery_allowed"] = False
    enabled = [row for row in rows if row.get("balance") is True]
    if not enabled:
        errors.append("报告没有 balance=true 主句")
    target = float(report.get("target_main_phrase_lufs", float("nan")))
    archived = _archived_plan(root) or {}
    track_config = validate_vocal_tracks(archived.get("vocal_tracks"),
                                         require_confirmation=False)
    multitrack = bool(track_config.get("enabled"))
    artistic_records, artistic_errors = validate_artistic_dynamics(
        archived.get("artistic_dynamics"), archived.get("phrases") or [])
    errors.extend(f"归档 plan 的 artistic_dynamics 非法：{item}" for item in artistic_errors)
    artistic_by_index = {int(item["phrase_index"]): item for item in artistic_records}
    accepted_indices: set[int] = set()
    accepted_details: list[dict[str, Any]] = []
    measured_after: list[tuple[int, float]] = []
    # A missing/unreadable lead stem skips the phrase loop; keep the later
    # role-curve branch defined so verification reports errors instead of
    # crashing with UnboundLocalError.
    role_curve_active = False
    if 'lead' in locals():
        meter = __import__("pyloudnorm").Meter(sr)
        for phrase_index, row in enumerate(rows, 1):
            start = round(float(row["start_s"]) * sr)
            end = round(float(row["end_s"]) * sr)
            segment = lead[start:end]
            if len(segment) < int(.35 * sr):
                errors.append(f"{row['phrase']} 时长不足")
                continue
            actual = float(meter.integrated_loudness(segment))
            row["verified_after_lufs"] = actual
            role_curve_active = bool((((report.get("vocal_tracks") or {}).get("support") or {})
                                       .get("role_curve") or {}).get("points"))
            if row.get("balance") is True:
                if not role_curve_active:
                    measured_after.append((phrase_index, actual))
                if abs(actual - float(row.get("after_lufs", actual))) > .08:
                    errors.append(f"{row['phrase']} 报告 after_lufs 与分轨实测不符")
            gain = float(row.get("gain_db", 0))
            if gain > 5.0 + .001 or gain < -4.0 - .001:
                errors.append(f"{row['phrase']} 增益 {gain} 超出 +5/-4 dB")
            if row.get("balance") is False and abs(gain) > .001:
                errors.append(f"非平衡句 {row['phrase']} 必须为 0dB，实际 {gain}")
            acceptance = artistic_by_index.get(phrase_index)
            if acceptance is None:
                continue
            tolerance = float(acceptance["tolerance_db"])
            valid = True
            if acceptance.get("phrase_name") not in {None, row.get("phrase")}:
                errors.append(f"第 {phrase_index} 句艺术动态结案的 phrase_name 与报告不一致")
                valid = False
            for key, actual_value in (("start_s", row.get("start_s")),
                                      ("end_s", row.get("end_s"))):
                if abs(float(actual_value) - float(acceptance[key])) > 1e-6:
                    errors.append(f"第 {phrase_index} 句艺术动态结案的 {key} 与报告不一致")
                    valid = False
            if row.get("balance") is not True or row.get("at_gain_limit") is not True:
                errors.append(f"第 {phrase_index} 句不再是触顶主句，不能沿用增益上限结案")
                valid = False
            if abs(gain - float(acceptance["accepted_gain_db"])) > .001:
                errors.append(f"第 {phrase_index} 句增益已改变，原艺术动态结案失效")
                valid = False
            target_error = actual - target
            if abs(actual - float(acceptance["accepted_after_lufs"])) > tolerance:
                errors.append(f"第 {phrase_index} 句实测响度已改变，原艺术动态结案失效")
                valid = False
            if abs(target_error - float(acceptance["accepted_target_error_db"])) > tolerance:
                errors.append(f"第 {phrase_index} 句相对目标的误差已改变，原艺术动态结案失效")
                valid = False
            detail = {"phrase_index": phrase_index, "phrase": row.get("phrase"),
                      "gain_db": gain, "verified_after_lufs": actual,
                      "target_error_db": target_error,
                      "decision": "accepted_strong_dynamic",
                      "confirmation_quote": acceptance.get("confirmation_quote")}
            if valid:
                accepted_indices.add(phrase_index)
                accepted_details.append(detail)
            else:
                detail["decision"] = "invalidated_needs_new_user_decision"
                accepted_details.append(detail)
    if accepted_details:
        metrics["accepted_artistic_dynamics"] = accepted_details
    if role_curve_active:
        other_spread = 0.0
        other_max_error = 0.0
        metrics["legacy_uniform_spread_not_applicable"] = True
        metrics["role_curve_lead_final_lufs"] = {
            str(i): row.get("verified_after_lufs") for i, row in enumerate(rows, 1)}
        metrics["role_curve_lead_offsets_db"] = {
            str(i): row.get("lead_role_offset_db", 0.0) for i, row in enumerate(rows, 1)}
        transitions = (((report.get("vocal_tracks") or {}).get("support") or {})
                        .get("role_transitions") or [])
        metrics["role_transitions"] = transitions
        for item in transitions:
            if not item.get("transition_in_declared_gap"):
                warnings.append(f"角色交接 {item.get('between_phrases')} 没有声明间隙，可能在字中突变")
        metrics["phrase_balance_needs_decision"] = any(
            row.get("self_balance_at_limit") or row.get("at_gain_limit") for row in rows)
        for i, row in enumerate(rows, 1):
            expected_gain = max(-4.0, min(5.0,
                float(row.get("self_balance_gain_db", 0))
                + float(row.get("lead_role_offset_db", 0))))
            if abs(float(row.get("gain_db", 0)) - expected_gain) > .002:
                errors.append(f"主唱第 {i} 句最终增益与自身平衡+角色偏移不一致")
            if row.get("at_gain_limit"):
                warnings.append(f"主唱第 {i} 句角色互让触及 +5/-4dB 限制，角色偏移未完全执行")
    if measured_after:
        spread = max(value for _, value in measured_after) - min(value for _, value in measured_after)
        max_error = max(abs(value - target) for _, value in measured_after)
        metrics["phrase_spread_after_db"] = spread
        metrics["phrase_max_error_db"] = max_error
        other_values = [value for index, value in measured_after if index not in accepted_indices]
        other_spread = (max(other_values) - min(other_values)) if len(other_values) >= 2 else 0.0
        other_max_error = max((abs(value - target) for value in other_values), default=0.0)
        metrics["phrase_spread_after_excluding_accepted_artistic_db"] = other_spread
        metrics["phrase_max_error_excluding_accepted_artistic_db"] = other_max_error
        balance_needs_decision = not sample_mode and (other_spread > .5 or other_max_error > .5)
        if not sample_mode and other_spread > .5:
            if accepted_indices:
                warnings.append(f"排除已确认艺术动态后，主句响度差仍有 {other_spread:.3f}dB >0.5；需要用户决定")
            else:
                warnings.append(f"主句响度差 {spread:.3f}dB >0.5；可能触顶，需要用户决定")
        if not sample_mode and other_max_error > .5:
            if accepted_indices:
                warnings.append(f"排除已确认艺术动态后，主句最大目标误差仍有 {other_max_error:.3f}dB >0.5；需要用户决定")
            else:
                warnings.append(f"主句最大目标误差 {max_error:.3f}dB >0.5；需要用户决定")
        if sample_mode and spread > .5:
            warnings.append("样片的全曲单窗数据不代表乐句均匀度；本版未做逐句平衡")
        metrics["phrase_balance_needs_decision"] = bool(balance_needs_decision)
    if multitrack and 'support' in locals():
        support_rows = report.get("support_phrases") or []
        if len(support_rows) != len(rows):
            errors.append("伴唱逐句行数与主唱不一致")
        support_needs: list[dict[str, Any]] = []
        support_target_errors: list[float] = []
        meter_support = __import__("pyloudnorm").Meter(sr)
        for index, (row, lead_row) in enumerate(zip(support_rows, rows), 1):
            start = round(float(lead_row["start_s"]) * sr)
            end = round(float(lead_row["end_s"]) * sr)
            segment = support[start:end]
            actual = float(meter_support.integrated_loudness(segment))
            row["verified_after_lufs"] = actual
            if abs(actual - float(row.get("after_lufs", actual))) > .08:
                errors.append(f"伴唱第 {index} 句 after_lufs 与分轨实测不符")
            support_min_gain = float(track_config["support"].get("min_gain_db", -4.0))
            support_gain = float(row.get("gain_db", 0))
            if support_gain > 5.001 or support_gain < support_min_gain - .001:
                errors.append(f"伴唱第 {index} 句增益超出 +5/{support_min_gain:g} dB")
            relative = float(track_config["support"]["relative_to_lead_db"])
            role_points = {int(p["phrase_index"]): p for p in
                           ((track_config["support"].get("role_curve") or {}).get("points") or [])}
            point = role_points.get(index)
            if point and point.get("support_target_mode") == "lead_reference_phrase":
                ref = int(point.get("reference_phrase_index", 1))
                ref_row = rows[ref - 1]
                reference_lufs = float(ref_row.get("self_balance_after_lufs",
                                                    ref_row.get("verified_after_lufs")))
                expected_target = reference_lufs + float(point["support_relative_db"])
            else:
                expected_target = (float(lead_row.get("verified_after_lufs"))
                                    + (float(point["support_relative_db"]) if point else relative))
            target_error = actual - expected_target
            support_target_errors.append(target_error)
            row["verified_relative_error_db"] = target_error
            if abs(target_error) > .5 and row.get("at_gain_limit") is not True:
                warnings.append(f"伴唱第 {index} 句相对目标误差 {target_error:.3f}dB >0.5")
            if row.get("at_gain_limit"):
                support_needs.append({
                    "track": "support", "phrase_index": index,
                    "phrase": row.get("phrase"), "reason": "support_gain_limit_reached",
                    "gain_db": row.get("gain_db"),
                    "verified_relative_error_db": target_error,
                    "requested_gain_db": row.get("requested_gain_db")})
        metrics["support_phrase_max_abs_relative_error_db"] = max(
            (abs(value) for value in support_target_errors), default=0.0)
        metrics["support_needs_user_decision"] = support_needs
        support_min_gain = float(track_config["support"].get("min_gain_db", -4.0))
        metrics["support_gain_limits_db"] = [5.0, support_min_gain]
        metrics["support_gain_limit_basis"] = (
            "user_authorized_support_only" if support_min_gain < -4.0 else "default_support_limit")
        if support_needs:
            warnings.append(f"{len(support_needs)} 个伴唱句子触及 +5/{support_min_gain:g}dB 上限；"
                            "相对主唱目标可能未精确达到，需要用户决定")

    decisions = []
    closed_decisions: list[dict[str, Any]] = []
    for decision in list(report.get("closed_user_artistic_decisions") or []):
        phrase_name = decision.get("phrase")
        matching_index = next((i for i, row in enumerate(rows, 1)
                               if row.get("phrase") == phrase_name), None)
        if matching_index not in accepted_indices:
            errors.append(f"报告中的艺术动态结案缺少当前归档/音频验证：{phrase_name}")
        elif not any(item.get("phrase") == phrase_name for item in closed_decisions):
            closed_decisions.append(decision)
    for decision in list(report.get("needs_user_decision", [])):
        phrase_name = decision.get("phrase")
        matching_index = next((i for i, row in enumerate(rows, 1)
                               if row.get("phrase") == phrase_name), None)
        if matching_index in accepted_indices and decision.get("reason") == "gain_limit_reached":
            if not any(item.get("phrase") == phrase_name for item in closed_decisions):
                closed_decisions.append(decision)
        else:
            decisions.append(decision)
    if closed_decisions:
        metrics["closed_user_artistic_decisions"] = closed_decisions
    if (metrics.get("phrase_balance_needs_decision")
            and (other_spread > .5 or other_max_error > .5) and not decisions):
        decisions.append({"reason": "phrase_spread_or_target_error_over_0.5_db"})
    if decisions:
        warnings.append(f"{len(decisions)} 个句子触及增益限制，需用户决定是否接受或另给处理授权")
        metrics["needs_user_decision"] = decisions
    elif accepted_indices:
        metrics["needs_user_decision"] = []
    listening = report.get("needs_user_listening", [])
    if listening:
        if sample_mode:
            listening = [x for x in listening if "能量差" not in x]
        warnings.extend(listening)

    trim = report.get("countin_trim")
    without = outputs.get("master_without_countin")
    if trim and without:
        path = local_path(without, "母带_无预备拍.wav")
        if not path.is_file():
            errors.append(f"缺少去预备拍母带：{path}")
        else:
            audio, rate, info2 = _read(path)
            expected = len(master) - int(trim["cut_frames"])
            if rate != sr or len(audio) != expected:
                errors.append(f"去预备拍帧数 {len(audio)} != {expected}")
            else:
                difference = audio - master[trim["cut_frames"]:]
                if float(np.max(np.abs(difference))) > 1e-6:
                    errors.append("去预备拍内容不是母带对应尾部")
                metrics["without_countin_frames"] = len(audio)

    trim_record = report.get("input", {}).get("authorized_lead_trim")
    if trim_record:
        try:
            original_path = Path(trim_record["source_path"])
            if not original_path.is_file():
                warnings.append("授权裁切的原始主唱已离线，无法重算保留样本；已封存输入报告仍保留")
            else:
                original, original_sr, _original_info = _read(original_path)
                cut = int(trim_record["cut_frame"])
                expected_backing_frames = int(
                    (report.get("input", {}).get("backing") or {}).get("frames", 0))
                if original_sr != sr or len(original) != int(trim_record["source_frames"]):
                    errors.append("授权裁切原始主唱采样率/帧数与记录不符")
                elif cut >= len(original) or cut != expected_backing_frames:
                    errors.append("授权裁切帧数无效或与原始伴奏长度不一致")
                else:
                    import hashlib
                    actual_hash = hashlib.sha256(original_path.read_bytes()).hexdigest()
                    if actual_hash != str(trim_record.get("source_sha256", "")).lower():
                        errors.append("授权裁切原始主唱哈希与记录不一致")
                    if int(trim_record.get("removed_frames", -1)) != len(original) - cut:
                        errors.append("授权裁切移除帧数与原始文件不一致")
                    metrics["authorized_lead_trim_verified"] = {
                        "cut_frame": cut, "removed_frames": len(original) - cut,
                        "removed_start_s": cut / sr, "removed_end_s": len(original) / sr,
                        "source_sha256": trim_record.get("source_sha256"),
                        "source_wav_modified": False}
            evidence_path = root / "authorized-tail-evidence.json"
            if not evidence_path.is_file():
                errors.append("授权裁切缺少随版本保存的尾部能量证据")
            else:
                evidence = json.loads(evidence_path.read_text(encoding="utf-8-sig"))
                if int(evidence.get("tail_frames", -1)) != int(trim_record["removed_frames"]):
                    errors.append("尾部能量证据帧数与裁切记录不一致")
                if str(evidence.get("sha256", "")) != str(trim_record["source_sha256"]):
                    errors.append("尾部能量证据源哈希与裁切记录不一致")
        except Exception as exc:  # noqa: BLE001
            errors.append(f"授权裁切核验失败：{type(exc).__name__}: {exc}")

    source_hash_path = root / "source-hashes.json"
    if source_hash_path.is_file():
        import hashlib
        hashes = json.loads(source_hash_path.read_text(encoding="utf-8"))
        for name, expected_hash in hashes.items():
            path = Path(name)
            if not path.is_file():
                warnings.append(f"原始输入已离线，无法复核源哈希（不影响已封存成品）：{name}")
                continue
            digest = hashlib.sha256(path.read_bytes()).hexdigest()
            if digest != expected_hash:
                errors.append(f"源文件在渲染后发生变化：{name}")

    delivery_path = root / "delivery-manifest.json"
    if delivery_path.is_file():
        delivery = json.loads(delivery_path.read_text(encoding="utf-8-sig"))
        if delivery.get("listening_approved") is not False:
            approval_path = root / "listening-approval.json"
            if not approval_path.is_file():
                errors.append("delivery 声称试听已认可，但缺少 listening-approval.json")
        for item in delivery.get("files", []):
            relative = item.get("relative_path")
            if not relative:
                errors.append("delivery files 含缺少 relative_path 的记录")
                continue
            path = root / relative
            if not path.is_file():
                errors.append(f"delivery 成品缺失：{relative}")
                continue
            import hashlib
            digest = hashlib.sha256(path.read_bytes()).hexdigest()
            if digest != item.get("sha256"):
                errors.append(f"delivery 成品哈希不匹配：{relative}")

    if config is None:
        try:
            from .config import load_config
            config = load_config()
        except Exception:  # noqa: BLE001
            config = {}
    ffmpeg = config.get("ffmpeg") if config else None
    if ffmpeg and Path(ffmpeg).is_file():
        for index, mp3 in enumerate(report.get("mp3s", []), 1):
            mp3_path = Path(mp3)
            if not mp3_path.is_file():
                candidate = root / (Path(mp3).name if index == 1 else Path(mp3).name)
                if candidate.is_file():
                    mp3_path = candidate
            if not mp3_path.is_file():
                errors.append(f"缺少 MP3：{mp3}")
                continue
            result = subprocess.run([ffmpeg, "-v", "error", "-i", str(mp3_path), "-f", "null", "-"],
                                    capture_output=True, text=True, encoding="utf-8",
                                    errors="replace")
            if result.returncode != 0 or result.stderr.strip():
                errors.append(f"MP3 解码失败：{Path(mp3).name} {result.stderr[-300:]}")

    draft = bool(report.get("draft_candidate")) or report.get("status") == "draft_not_for_delivery"
    if draft:
        metrics["draft_not_for_delivery"] = True
        metrics["candidate_phrases_not_user_confirmed"] = True
        metrics["delivery_allowed"] = False
        if archived.get("source") != "candidate":
            errors.append("草稿报告对应的归档 plan 不是 source=candidate")
    approval = {}
    approval_path = root / "listening-approval.json"
    if approval_path.is_file():
        approval = json.loads(approval_path.read_text(encoding="utf-8-sig"))
        if approval.get("approved_by") != "user" or not approval.get("listening_approved"):
            errors.append("listening-approval.json 不是有效的用户试听认可")
    check_style_and_processing(root, report, errors, metrics)
    ok = not errors
    return {
        "schema_version": "aip-mix.verify/v1", "ok": ok,
        "technical_gate": "pass" if ok else "fail",
        "listening_approved": bool(approval.get("listening_approved", False)),
        "release_approved": bool(approval.get("release_approved", False)),
        **({"draft_not_for_delivery": True} if draft else {}),
        "errors": errors, "warnings": warnings, "metrics": metrics,
        "note": "技术 verify 不代替用户试听；主唱/伴奏频带差也不是绝对语音可懂度证明。",
    }
