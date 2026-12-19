"""Versioned high-level mix render and delivery package."""
from __future__ import annotations

import csv
import hashlib
import json
import shutil
import subprocess
from datetime import datetime
from pathlib import Path
from typing import Any

import numpy as np
import soundfile as sf

from .audio_io import load_aligned_audio, load_aligned_support_audio
from .engine import MixSettings, band_power_db, bus_diagnostics, mix_phrases
from .intake import load_accompaniment
from .phrases import load_plan
from .routing import normalize_route


class RenderError(RuntimeError):
    pass


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def ensure_new_dir(path: Path) -> None:
    if path.exists() and any(path.iterdir()):
        raise FileExistsError(f"输出目录已有内容，拒绝覆盖：{path}；请使用新版本目录")
    path.mkdir(parents=True, exist_ok=True)


def _mp3(ffmpeg: str | None, source: Path, target: Path) -> None:
    if not ffmpeg:
        return
    result = subprocess.run([ffmpeg, "-hide_banner", "-loglevel", "error", "-y",
                             "-i", str(source), "-codec:a", "libmp3lame", "-b:a", "320k",
                             str(target)], capture_output=True, text=True,
                            encoding="utf-8", errors="replace")
    if result.returncode != 0:
        raise RenderError(f"MP3 生成失败：{result.stderr[-1200:]}")


def render_mix(*, vocal: str | Path, backing: str | Path | None, plan: str | Path,
               out: str | Path, config: dict[str, Any],
               settings: MixSettings, handoff: str | Path | None = None,
               trim_countin_bars: float = 0.0, trim_s: float | None = None,
               bpm: float | None = None, skip_mp3: bool = False,
               confirm_same_origin: bool = False,
               support_vocal: str | Path | None = None,
               allow_candidate_draft: bool = False,
               mix_route: str | None = None) -> dict[str, Any]:
    output = Path(out).resolve()
    intake = None
    if handoff:
        intake = load_accompaniment(handoff, backing_override=backing)
        backing = intake["backing"]
        bpm = bpm or intake["bpm"]
        if intake["sample_rate"] != settings.sample_rate:
            raise RenderError("handoff 采样率与 MixSettings 不一致")
    timebase = ("accompaniment_handoff_same_origin" if intake else
                "user_declared_same_origin")
    raw_plan_preview = json.loads(Path(plan).read_text(encoding="utf-8-sig"))
    vocal_source_sha256 = sha256(Path(vocal))
    vocal_audio, backing_audio, sr, input_report = load_aligned_audio(
        vocal, backing, expected_sr=settings.sample_rate,
        timebase=timebase, confirm_same_origin=confirm_same_origin,
        authorized_trim=raw_plan_preview.get("authorized_lead_trim"),
        vocal_sha256=vocal_source_sha256)
    draft_candidate = bool(allow_candidate_draft)
    plan_data = load_plan(plan, len(vocal_audio) / sr,
                          require_confirmation=not allow_candidate_draft)
    # Explicit route axis: CLI flag and archived plan must agree when both are
    # given. Absent route (legacy callers/old plans) stays absent and never
    # changes DSP.
    cli_route = normalize_route(mix_route)
    plan_route = normalize_route(plan_data.get("mix_route"))
    if mix_route is not None and cli_route is None:
        raise RenderError(f"--mix-route={mix_route!r} 非法；只能是 finished-mix")
    if cli_route and plan_route and cli_route != plan_route:
        raise RenderError(
            f"命令行 --mix-route={cli_route} 与 plan mix_route={plan_route} 冲突；"
            "路线必须在 plan 与入口保持一致")
    resolved_route = plan_route or cli_route
    tracks = plan_data.get("vocal_tracks_normalized") or {"enabled": False}
    if tracks.get("enabled") and not support_vocal:
        raise RenderError("plan 声明双轨，但缺少 --support-vocal")
    if support_vocal and not tracks.get("enabled"):
        raise RenderError("提供了 --support-vocal，但 plan 未显式声明 vocal_tracks；"
                          "拒绝把第二轨 secretly 混入")
    if draft_candidate and not allow_candidate_draft:
        raise RenderError("候选乐句/未确认角色只能生成明确标记的草稿样片；"
                          "正式渲染需用户确认 plan，或显式使用 allow_candidate_draft")
    support_audio = None
    support_report = None
    if support_vocal:
        support_audio, support_report = load_aligned_support_audio(
            support_vocal, len(backing_audio), expected_sr=sr)
        if len(vocal_audio) != len(backing_audio):
            raise RenderError("主唱与伴奏长度对齐异常")
        input_report["support_vocal"] = support_report

    # Opt-in single-pass denoise, before any tonal/compression processing.
    # Absent block = literal no-op; never stacked onto a take the user already
    # processed in their DAW.
    denoise_cfg = plan_data.get("vocal_denoise") or {}
    denoise_report: dict[str, Any] | None = None
    if denoise_cfg.get("enabled"):
        if settings.vocal_mode != "raw-basic":
            raise RenderError(
                "vocal_denoise 只能与 raw-basic 一起用；au-processed 表示用户已在"
                "音频软件里处理过，禁止再叠加降噪")
        targets = denoise_cfg.get("apply_to") or ["lead"]
        if "support" in targets and support_audio is None:
            raise RenderError("vocal_denoise.apply_to 含 support，但没有提供 --support-vocal")
        from .denoise import denoise_audio

        denoise_report = {"enabled": True, "targets": list(targets), "tracks": {}}
        if "lead" in targets:
            vocal_audio, lead_info = denoise_audio(vocal_audio, sr, denoise_cfg)
            denoise_report["tracks"]["lead"] = lead_info
        if "support" in targets:
            support_audio, support_info = denoise_audio(support_audio, sr, denoise_cfg)
            denoise_report["tracks"]["support"] = support_info
        denoise_report["applied"] = any(
            bool(track.get("applied")) for track in denoise_report["tracks"].values())
    constraints = plan_data.get("input_constraints") or {}
    for hash_key, path in (("lead_sha256", vocal), ("support_sha256", support_vocal),
                           ("backing_sha256", backing)):
        expected = constraints.get(hash_key)
        if expected and str(expected).lower() != sha256(Path(path)).lower():
            raise RenderError(f"plan input_constraints.{hash_key} 与实际输入不一致；"
                              "请核对是否换了人声/伴奏，勿复用旧草稿参数")
    if plan_data.get("timebase") not in {
            None, "user_confirmed_same_origin", "user_declared_same_origin",
            "historical_full_timeline_with_countin",
            "accompaniment_handoff_same_origin"}:
        raise RenderError(f"plan timebase={plan_data.get('timebase')!r}，需核对是否与本次音频同起点")

    # Plan-recallable backing settings make a rendered package reproducible.
    # They fill omitted CLI values; an explicit conflicting CLI override is an
    # error rather than a silent difference from the archived plan.
    planned_backing = plan_data.get("backing_processing_normalized") or {}
    for key, attr, cli_attr in (
            ("static_gain_db", "backing_gain_db", "cli_backing_gain_db"),
            ("fullband_duck_depth_db", "duck_depth_db", "cli_duck_depth_db")):
        planned_value = planned_backing.get(key)
        if planned_value is None:
            continue
        cli_value = getattr(settings, "_" + cli_attr, None)
        if cli_value is not None and abs(float(cli_value) - float(planned_value)) > 1e-9:
            raise RenderError(
                f"命令行 {attr}={cli_value} 与 plan backing_processing.{key}="
                f"{planned_value} 冲突；请修改 plan 或去掉命令行覆盖")
        setattr(settings, attr, float(planned_value))
    settings.validate()

    ensure_new_dir(output)
    stems = output / "分轨"
    stems.mkdir()
    (output / "input-audio-report.json").write_text(
        json.dumps(input_report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    shutil.copy2(plan, output / "phrase-plan-source.json")
    if input_report.get("authorized_lead_trim", {}).get("evidence_path"):
        evidence_source = Path(input_report["authorized_lead_trim"]["evidence_path"])
        if not evidence_source.is_file():
            raise RenderError(f"尾部裁切证据不存在：{evidence_source}")
        shutil.copy2(evidence_source, output / "authorized-tail-evidence.json")
    source_hashes = {str(Path(vocal).resolve()): sha256(Path(vocal)),
                     str(Path(backing).resolve()): sha256(Path(backing)),
                     str(Path(plan).resolve()): sha256(Path(plan))}
    if support_vocal:
        source_hashes[str(Path(support_vocal).resolve())] = sha256(Path(support_vocal))
    (output / "source-hashes.json").write_text(
        json.dumps(source_hashes, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    sample_info = ({
        "label": plan_data.get("sample_label") or "SAMPLE_NOT_FINAL",
        "source": plan_data.get("source"),
        "note": plan_data.get("sample_note"),
        "phrase_balance_performed": False,
    } if plan_data.get("sample_mode") else None)
    if plan_data.get("candidate_balance_sample"):
        if not draft_candidate:
            raise RenderError("candidate_balance_sample 只能与 --candidate-draft 一起使用")
        sample_info = {
            "label": plan_data.get("sample_label") or "SAMPLE_NOT_FOR_DELIVERY",
            "source": "candidate_phrase_balance_draft",
            "note": plan_data.get("sample_note") or
                    "按候选乐句做临时逐句平衡，仅供试听；边界和低轨角色未确认，不是正式成品。",
            "phrase_balance_performed": True,
            "candidate_phrases_not_user_confirmed": True,
            "delivery_allowed": False,
        }
    if tracks.get("enabled"):
        from .multitrack import mix_phrases_with_support
        result = mix_phrases_with_support(
            vocal_audio, support_audio, backing_audio, sr, plan_data["phrases"], settings,
            lead_processing=plan_data.get("vocal_processing"),
            lead_space=plan_data.get("space_processing"),
            backing_processing=plan_data.get("backing_processing_normalized"),
            tracks=tracks, sample_info=sample_info)
    else:
        result = mix_phrases(vocal_audio, backing_audio, sr, plan_data["phrases"], settings,
                             vocal_processing=plan_data.get("vocal_processing"),
                             space_processing=plan_data.get("space_processing"),
                             backing_processing=plan_data.get("backing_processing_normalized"),
                             sample_info=sample_info)
    report = result["report"]
    report["vocal_denoise"] = denoise_report or {"enabled": False}
    report["denoise_applied"] = bool(denoise_report)
    if sample_info is not None and "sample" not in report:
        report["sample"] = sample_info
    if plan_data.get("candidate_balance_sample"):
        report["sample"] = sample_info
    report["input"] = input_report
    report["accompaniment"] = intake
    report["source_hashes"] = source_hashes
    if plan_data.get("style_intent"):
        report["style_intent"] = plan_data["style_intent"]
    backing_info = (plan_data.get("backing_processing_normalized") or {})
    if backing_info.get("enabled"):
        report["backing_processing"] = {
            **backing_info,
            "algorithm": "vocal-active-peaking-crossfade/v1",
            "detector": "same smoothed vocal activity envelope as full-band ducking; "
                        "no static permanent cut and no automatic frequency discovery",
        }
    report["phrase_plan"] = {"path": str(Path(plan).resolve()),
                             "source": plan_data.get("source"),
                             "confirmed_by": plan_data.get("confirmed_by"),
                             "timebase": plan_data.get("timebase")}
    report["listening_approved"] = False
    report["release_approved"] = False
    report["same_origin_confirmed_by_user"] = bool(confirm_same_origin)
    if resolved_route:
        # Metadata only; route never alters the vocal DSP chain.
        report["mix_route"] = resolved_route

    # The approved script converted these buses to float32 before PCM24 write.
    sf.write(stems / "lead_逐句平衡.wav", result["dry_lead"].astype(np.float32), sr, subtype="PCM_24")
    if result["space_wet"] is not None:
        sf.write(stems / "space_wet_混响延迟.wav", result["space_wet"], sr, subtype="PCM_24")
        report["space_processing"].update({
            "dry_source_stem": "分轨/lead_逐句平衡.wav",
            "wet_stem": "分轨/space_wet_混响延迟.wav",
            "verification": "verify 从干 lead 与归档 plan 确定性重算湿声，并核对未母带=干lead+湿声+backing",
        })
    if tracks.get("enabled"):
        sf.write(stems / "support_逐句相对平衡.wav", result["dry_support"], sr, subtype="PCM_24")
        if result["support_space_wet"] is not None:
            sf.write(stems / "support_space_wet_混响延迟.wav",
                     result["support_space_wet"], sr, subtype="PCM_24")
        with (output / "伴唱逐句相对平衡.csv").open("w", encoding="utf-8-sig", newline="") as handle:
            writer = csv.DictWriter(handle, fieldnames=list(result["support_rows"][0]))
            writer.writeheader()
            writer.writerows(result["support_rows"])
    sf.write(stems / "backing_随人声轻避让.wav", result["ducked"].astype(np.float32), sr, subtype="PCM_24")
    sf.write(output / "混音_未母带.wav", result["mix"].astype(np.float32), sr, subtype="PCM_24")
    sf.write(output / "母带_完整时间轴.wav", result["mastered"].astype(np.float32), sr, subtype="PCM_24")
    with (output / "逐句音量自动化.csv").open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(result["rows"][0]))
        writer.writeheader()
        writer.writerows(result["rows"])

    main_windows = [(p["start_s"], p["end_s"]) for p in plan_data["phrases"] if p["balance"]]
    # The legacy band metric deliberately uses the original, unextended dry
    # balance windows. New whole-timeline diagnostics are computed separately.
    lead_band = band_power_db(result["balanced"], main_windows, sr)
    backing_band = band_power_db(result["ducked"][:len(result["balanced"])], main_windows, sr)
    report["lead_vs_backing_band_db"] = lead_band - backing_band
    report["lead_band_db"] = lead_band
    report["backing_band_db"] = backing_band
    if plan_data.get("sample_mode"):
        # Keep legacy/formal report shapes unchanged unless this diagnostic
        # view was explicitly requested for a sound/style comparison sample.
        report["bus_diagnostics"] = bus_diagnostics(
            result["dry_lead"], result["space_wet"], result["ducked"], sr)
    report["needs_user_decision"] = [
        {"phrase": row["phrase"], "reason": "gain_limit_reached", "gain_db": row["gain_db"]}
        for row in result["rows"] if row["at_gain_limit"]]
    report["needs_user_listening"] = []
    if not np_finite(lead_band - backing_band) or lead_band - backing_band < 6:
        report["needs_user_listening"].append(
            "关键句 200–4000Hz 主唱/伴奏能量差不足 +6dB 或窗口不足；需人工确认是否被盖住")

    trim_frames = 0
    if trim_s is not None and trim_countin_bars:
        raise RenderError("trim_s 与 trim_countin_bars 只能二选一")
    if trim_countin_bars:
        if not bpm or bpm <= 0:
            raise RenderError("去预备拍需要 handoff BPM 或显式 --bpm")
        trim_s = trim_countin_bars * 4 * 60 / bpm
    if trim_s is not None:
        trim_frames = int(round(float(trim_s) * sr))
        if trim_frames <= 0 or trim_frames >= len(result["mastered"]):
            raise RenderError("预备拍裁剪位置无效或超过音频；未输出无预备拍版本")
        sf.write(output / "母带_无预备拍.wav", result["mastered"][trim_frames:].astype(np.float32), sr,
                 subtype="PCM_24")
        report["countin_trim"] = {"bars": trim_countin_bars, "bpm": bpm,
                                  "cut_s": trim_frames / sr, "cut_frames": trim_frames,
                                  "remaining_s": (len(result["mastered"]) - trim_frames) / sr}

    mp3s = []
    ffmpeg = config.get("ffmpeg")
    if not skip_mp3:
        _mp3(ffmpeg, output / "母带_完整时间轴.wav", output / "母带_完整试听_320k.mp3")
        mp3s.append(output / "母带_完整试听_320k.mp3")
        if trim_frames:
            _mp3(ffmpeg, output / "母带_无预备拍.wav", output / "母带_无预备拍_320k.mp3")
            mp3s.append(output / "母带_无预备拍_320k.mp3")

    report["outputs"] = {
        "master_full": str(output / "母带_完整时间轴.wav"),
        "master_without_countin": str(output / "母带_无预备拍.wav") if trim_frames else None,
        "unmastered": str(output / "混音_未母带.wav"),
        "lead_stem": str(stems / "lead_逐句平衡.wav"),
        "backing_stem": str(stems / "backing_随人声轻避让.wav"),
    }
    if result["space_wet"] is not None:
        report["outputs"]["space_wet"] = str(stems / "space_wet_混响延迟.wav")
    if tracks.get("enabled"):
        report["outputs"]["support_stem"] = str(stems / "support_逐句相对平衡.wav")
        report["outputs"]["support_phrase_csv"] = str(output / "伴唱逐句相对平衡.csv")
        if result["support_space_wet"] is not None:
            report["outputs"]["support_space_wet"] = str(
                stems / "support_space_wet_混响延迟.wav")
    report["mp3s"] = [str(x) for x in mp3s]
    if draft_candidate:
        report["draft_candidate"] = True
    candidate_balance_sample = bool(plan_data.get("candidate_balance_sample"))
    report["status"] = ("sample_not_for_delivery" if candidate_balance_sample else
                        "draft_not_for_delivery" if draft_candidate else
                        "sample_not_for_delivery" if plan_data.get("sample_mode")
                        else "technical_pass_waiting_listening")
    if candidate_balance_sample:
        report["candidate_balance_sample"] = True
        report["sample_not_for_delivery"] = True
        report["phrase_balance_performed_on_candidate_windows"] = True
        report["delivery_allowed"] = False
    if draft_candidate:
        report["draft_note"] = (
            "候选乐句草稿样片，只用于听空间、相对层次和临时逐句平衡；不是用户确认乐句，"
            "不是正式交付，不可 approve-listening、release 或发 ready_for_video。")
    report["finished_at"] = datetime.now().isoformat(timespec="seconds")
    (output / "混音报告.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    # Verification is implemented independently and called after report exists.
    from .verify import verify_mix
    verification = verify_mix(output)
    if plan_data.get("artistic_dynamics"):
        from .verify import apply_artistic_decision_to_report
        apply_artistic_decision_to_report(
            report, verification, plan_data["artistic_dynamics"])
        (output / "混音报告.json").write_text(
            json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        # Re-check after moving accepted items out of the open-decision list.
        verification = verify_mix(output)
    (output / "verify-report.json").write_text(
        json.dumps(verification, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    if not verification["ok"]:
        raise RenderError("质量门禁失败：\n" + "\n".join(verification["errors"][:10]))
    delivery = build_delivery(output, report, verification, intake)
    (output / "delivery-manifest.json").write_text(
        json.dumps(delivery, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    write_evidence(output, report, delivery, source_hashes)
    return {"out": str(output), "report": report, "verification": verification,
            "delivery": delivery}


def np_finite(value: float) -> bool:
    import math
    return math.isfinite(value)


def build_delivery(output: Path, report: dict[str, Any], verification: dict[str, Any],
                   intake: dict[str, Any] | None) -> dict[str, Any]:
    master = Path(report["outputs"]["master_full"])
    info = sf.info(str(master))
    file_roles = {
        "master_full_wav": master,
        "unmastered_wav": Path(report["outputs"]["unmastered"]),
        "lead_stem_wav": Path(report["outputs"]["lead_stem"]),
        "backing_stem_wav": Path(report["outputs"]["backing_stem"]),
        "phrase_csv": output / "逐句音量自动化.csv",
        "mix_report": output / "混音报告.json",
        "verify_report": output / "verify-report.json",
    }
    if report["outputs"]["master_without_countin"]:
        file_roles["master_without_countin_wav"] = Path(report["outputs"]["master_without_countin"])
    if report["outputs"].get("space_wet"):
        file_roles["space_wet_wav"] = Path(report["outputs"]["space_wet"])
    if report["outputs"].get("support_stem"):
        file_roles["support_stem_wav"] = Path(report["outputs"]["support_stem"])
        file_roles["support_phrase_csv"] = Path(report["outputs"]["support_phrase_csv"])
    if report["outputs"].get("support_space_wet"):
        file_roles["support_space_wet_wav"] = Path(report["outputs"]["support_space_wet"])
    if (output / "authorized-tail-evidence.json").is_file():
        file_roles["authorized_tail_evidence"] = output / "authorized-tail-evidence.json"
    for index, mp3 in enumerate(report.get("mp3s", []), 1):
        file_roles[f"mp3_{index}"] = Path(mp3)
    files = [{"role": role, "path": str(path.resolve()),
              "relative_path": path.relative_to(output).as_posix(),
              "size_bytes": path.stat().st_size, "sha256": sha256(path)}
             for role, path in file_roles.items() if path.is_file()]
    delivery = {
        "schema_version": "aip-mix.delivery/v1",
        "department": "recording_mix",
        "created_at": report.get("finished_at"),
        "status": report["status"],
        **({"draft_candidate": True, "draft_not_for_delivery": True}
           if report.get("draft_candidate") else {}),
        "listening_approved": False,
        "release_approved": False,
        "source_accompaniment": intake,
        "sample_rate": info.samplerate,
        "channels": info.channels,
        "duration_s": info.frames / info.samplerate,
        "master_lufs": report["master_lufs"],
        "true_peak_dbfs": report["true_peak_dbfs"],
        "main_phrase_spread_after_db": report["main_phrase_spread_after_db"],
        "lead_vs_backing_band_db": report["lead_vs_backing_band_db"],
        "needs_user_decision": (
            verification["metrics"].get("needs_user_decision", report["needs_user_decision"])
            + verification["metrics"].get("support_needs_user_decision", [])),
        "needs_user_listening": report["needs_user_listening"],
        "master_full_wav": str(master),
        "master_without_countin_wav": report["outputs"]["master_without_countin"],
        "unmastered_wav": report["outputs"]["unmastered"],
        "lead_stem_wav": report["outputs"]["lead_stem"],
        "backing_stem_wav": report["outputs"]["backing_stem"],
        "phrase_csv": str(output / "逐句音量自动化.csv"),
        "mix_report": str(output / "混音报告.json"),
        "verify_report": str(output / "verify-report.json"),
        "files": files,
        "next_user_action": ("这是按候选乐句临时平衡的草稿样片，不是成品；请确认/修正切句，"
                             "试听主唱与伴唱清晰度、7dB相对关系、齿音、长尾和伴奏避让。"
                             "若伴唱仍触及增益下限，需决定是否接受现状或另议电平；不可审批、发布或发 ready_for_video。"
                             if report.get("candidate_balance_sample") else
                             "这是候选乐句/角色草稿，不是成品；只试听主唱与伴唱层次，"
                             "并确认/修正乐句边界和低轨角色；不可审批、发布或发 ready_for_video。"
                             if report["status"] == "draft_not_for_delivery" else
                             "这是空间味道样片，不是成品；只试听混响/延迟/磨暗，"
                             "不评价或宣称乐句均匀度，不做交付/试听认可。"
                             if report["status"] == "sample_not_for_delivery"
                             else "试听完整母带；确认乐句平衡、是否被伴奏盖住和收尾轻音。用户认可前不标发布版。"),
    }
    if report.get("input", {}).get("authorized_lead_trim"):
        delivery["authorized_lead_trim"] = report["input"]["authorized_lead_trim"]
        file_roles["authorized_tail_evidence"] = output / "authorized-tail-evidence.json"
    if report.get("closed_user_artistic_decisions"):
        delivery["closed_user_artistic_decisions"] = report["closed_user_artistic_decisions"]
    if report.get("phrase_balance_assessment"):
        delivery["phrase_balance_assessment"] = report["phrase_balance_assessment"]
    # Only present when this is an explicitly labelled sound/style sample.
    if report.get("sample"):
        delivery["sample"] = report["sample"]
    # Only present when the user-confirmed plan asked for them.
    if report.get("style_intent"):
        delivery["style_intent"] = report["style_intent"]
    if (report.get("vocal_processing") or {}).get("enabled"):
        delivery["vocal_processing"] = report["vocal_processing"]
    if (report.get("vocal_denoise") or {}).get("enabled"):
        delivery["vocal_denoise"] = report["vocal_denoise"]
    if (report.get("space_processing") or {}).get("enabled"):
        delivery["space_processing"] = report["space_processing"]
        delivery["space_wet_stem_wav"] = report["outputs"].get("space_wet")
    if (report.get("backing_processing") or {}).get("enabled"):
        delivery["backing_processing"] = report["backing_processing"]
    return delivery


def write_evidence(output: Path, report: dict[str, Any], delivery: dict[str, Any],
                   source_hashes: dict[str, str]) -> None:
    from .evidence import RunRecorder, build_handoff, file_record, write_handoff

    recorder = RunRecorder(output / "run-evidence", task_id=output.name,
                           inputs=list(source_hashes))
    recorder.event("mix", "ok", evidence={
        "master_lufs": report["master_lufs"], "true_peak_dbfs": report["true_peak_dbfs"],
        "spread_after": report["main_phrase_spread_after_db"]})
    outputs = [Path(report["outputs"]["master_full"]),
               Path(report["outputs"]["unmastered"]),
               output / "逐句音量自动化.csv", output / "混音报告.json"]
    if report["outputs"]["master_without_countin"]:
        outputs.append(Path(report["outputs"]["master_without_countin"]))
    manifest = recorder.finish(0, evidence={"source_hashes": source_hashes}, outputs=outputs)
    handoff = build_handoff(
        handoff_id=f"mix-{output.name}",
        status="in_progress" if report["status"] == "sample_not_for_delivery" else "ready",
        summary=("候选乐句平衡草稿样片，不是成品；边界未确认，不可交付/试听认可"
                 if report.get("candidate_balance_sample") else
                 "空间味道样片，不是成品；未做逐句平衡，不可交付/试听认可"
                 if report["status"] == "sample_not_for_delivery"
                 else "混音技术验收通过，等待用户试听；未标发布认可"),
        from_department="recording_mix", to_department="video_or_archive",
        inputs=[file_record(Path(x)) for x in source_hashes],
        outputs=[file_record(x) for x in outputs],
        commands=["aip-mix render", "aip-mix verify"],
        evidence={"master_lufs": report["master_lufs"],
                  "true_peak_dbfs": report["true_peak_dbfs"],
                  "job_manifest": str(output / "run-evidence" / "job-manifest.json")},
        next_steps=(["仅用于试听候选乐句平衡；用户确认/修正切句并决定伴唱触顶处理后，"
                      "另建正式版本目录"]
                     if report.get("candidate_balance_sample") else
                     ["仅用于试听轻雾方向；若用户要成品，另确认乐句边界与正式 plan，"
                      "新建正式版本目录"]
                     if report["status"] == "sample_not_for_delivery"
                     else ["用户试听并确认", "认可后另写 approved_for_release；不得覆盖本版本"]),
        rollback="使用新的 vN 目录；源人声、伴奏和 plan 未修改。",
        music=delivery, run_manifest=manifest["schema_version"])
    write_handoff(output / "handoff.json", handoff)
