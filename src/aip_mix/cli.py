from __future__ import annotations

import argparse
import json
import sys
import traceback
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any

from . import __version__
from .audio_io import check_inputs, inspect_audio
from .config import load_config, doctor
from .engine import MixSettings
from .intake import load_accompaniment
from .phrases import (confirm_plan, import_legacy_plan, load_plan, save_plan,
                      validate_plan)
from .render import RenderError, render_mix
from .routing import ROUTE_FINISHED_MIX, normalize_route
from .verify import verify_mix

INPUT_VOCAL_BACKING = "vocal_backing"
INPUT_TYPES = (INPUT_VOCAL_BACKING,)


def normalize_input_type(value: str | None) -> str:
    """CLI uses dashes; canonical JSON/report tokens use underscores."""
    if value is None:
        return INPUT_VOCAL_BACKING
    token = value.strip().replace("-", "_")
    if token not in INPUT_TYPES:
        raise ValueError(f"--input-type={value!r} 非法；该版本只支持 vocal-backing")
    return token


def emit(data: Any) -> None:
    print(json.dumps(data, ensure_ascii=False, indent=2))


def _config(args: argparse.Namespace) -> dict[str, Any]:
    return load_config(getattr(args, "config", None))


def _within(path: Path, roots: list[str | Path]) -> bool:
    resolved = path.resolve()
    for root in roots:
        try:
            resolved.relative_to(Path(root).resolve())
            return True
        except ValueError:
            pass
    return False


def _check_out(path: str | Path, config: dict[str, Any]) -> Path:
    target = Path(path).resolve()
    roots = [config["output_root"], config["run_root"], config["regression_root"]]
    if not _within(target, roots):
        raise PermissionError(f"输出目录必须位于 ai-mix output/run 根内：{target}")
    if target == Path(config["aip_root"]).resolve() or target.drive == target:
        raise PermissionError("拒绝把磁盘根或 AIP 根作为输出目录")
    return target


def _duration_from_args(args: argparse.Namespace) -> float:
    if args.duration_s is not None:
        return float(args.duration_s)
    if args.vocal:
        return inspect_audio(args.vocal)["duration_s"]
    raise ValueError("需要 --vocal 或 --duration-s 来校验乐句边界")


def build_parser() -> argparse.ArgumentParser:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--config", help="本地配置 JSON；默认 config/aip-mix.local.json")
    parser = argparse.ArgumentParser(
        prog="aip-mix",
        description="确定性人声 + 伴奏混音核心（逐句平衡、避让、共享空间、母带、独立验收）")
    parser.add_argument("--version", action="version", version=__version__)
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("doctor", parents=[common], help="检查依赖、ffmpeg 与可写目录")

    sub.add_parser(
        "requirements", parents=[common],
        help="列出运行本工具需要安装的软件，并给出可转述给用户的说明")

    to48 = sub.add_parser(
        "to48k",
        help="把你的音频显式转换成 48 kHz / 24-bit PCM WAV（不改源文件）")
    to48.add_argument("inputs", nargs="+", help="音频文件或目录（可多个）")
    to48.add_argument("--out-dir", help="输出目录；默认与原文件同目录")
    to48.add_argument("--check", action="store_true", help="只检查，不转换")
    to48.add_argument("--overwrite", action="store_true", help="允许覆盖已存在的目标文件")
    to48.add_argument("--ffmpeg", help="ffmpeg 可执行文件路径（默认从 PATH 查找）")

    denoise = sub.add_parser(
        "denoise", parents=[common],
        help="预览单次谱减降噪后的干声（不改源文件；确认后写进 plan）")
    denoise.add_argument("--vocal", required=True)
    denoise.add_argument("--out", required=True)
    denoise.add_argument("--alpha", type=float, default=1.5,
                         help="过减因子 1.0–4.0；推荐 1.5(轻) / 2.0(中)，越大越伤气声（默认 1.5）")
    denoise.add_argument("--beta", type=float, default=0.03,
                         help="残噪地板 0.0–0.1，避免音乐噪声（默认 0.03）")
    denoise.add_argument("--noise-seconds", default="auto",
                         help="噪声取样窗：'auto' 或 0.2–10 秒")
    denoise.add_argument("--report", help="可选：把降噪报告写到该 JSON 路径")

    intake = sub.add_parser("intake", parents=[common], help="验证伴奏 handoff")
    intake.add_argument("--handoff", required=True)
    intake.add_argument("--backing")
    intake.add_argument("--no-hash", action="store_true")

    check = sub.add_parser("check-input", parents=[common], help="检查同起点人声/伴奏")
    check.add_argument("--vocal", required=True)
    check.add_argument("--backing", help="省略时从 --handoff 选择正式伴奏")
    check.add_argument("--handoff")
    check.add_argument("--confirm-same-origin", action="store_true")
    check.add_argument("--allow-short-vocal-pad", action="store_true", default=True)

    plan = sub.add_parser("plan", parents=[common])
    plan_sub = plan.add_subparsers(dest="plan_command", required=True)
    validate = plan_sub.add_parser("validate", parents=[common])
    validate.add_argument("--plan", required=True)
    validate.add_argument("--vocal")
    validate.add_argument("--backing", help="校验纯伴奏 plan 时用于推导时长")
    validate.add_argument("--duration-s", type=float)
    validate.add_argument("--candidate", action="store_true", help="只检查结构，不要求确认")
    legacy = plan_sub.add_parser("import-legacy", parents=[common])
    legacy.add_argument("--source", required=True)
    legacy.add_argument("--out", required=True)
    suggest = plan_sub.add_parser("suggest-boundaries", parents=[common])
    suggest.add_argument("--vocal", required=True)
    suggest.add_argument("--out", required=True)

    confirm = plan_sub.add_parser("confirm", parents=[common])
    confirm.add_argument("--plan", required=True)
    confirm.add_argument("--quote", required=True,
                         help="用户确认乐句边界的原话（必填，不能由程序代写）")
    confirm.add_argument("--by", default="user", help="确认人；默认 user")
    confirm.add_argument("--out", help="另存路径；省略则原地把候选改为已确认")
    confirm.add_argument("--vocal", help="可选：用真实人声时长做确认态校验")
    confirm.add_argument("--duration-s", type=float,
                         help="可选：没有 --vocal 时用明确时长做确认态校验")

    quick = sub.add_parser(
        "quickdraft", parents=[common],
        help="一条命令：转 48 kHz、检查输入、候选切句、渲染草稿（不可交付）")
    quick.add_argument("--vocal", required=True)
    quick.add_argument("--backing", required=True)
    quick.add_argument("--vocal-mode", required=True,
                       choices=["raw-basic", "au-processed"],
                       help="raw-basic=原始录音需基础校准；au-processed=已在音频软件处理过")
    quick.add_argument("--confirm-same-origin", action="store_true",
                       help="必须先与用户确认人声与伴奏同起点")
    quick.add_argument("--out", required=True)
    quick.add_argument("--skip-mp3", action="store_true")
    quick.add_argument("--denoise", choices=["light", "medium"],
                       help="给候选 plan 预置降噪：light=1.5/0.03，medium=2.0/0.03；默认不开")

    render = sub.add_parser("render", parents=[common], help="生成新版本混音交付包")
    # Axis A: input type is explicit. This build supports one input type.
    render.add_argument("--input-type", choices=["vocal-backing"],
                        default="vocal-backing",
                        help="该版本只支持 vocal-backing：成品伴奏 + 人声")
    # Axis B: every new mix job starts with an explicit route choice.
    render.add_argument("--mix-route", required=True,
                        choices=["finished-mix"],
                        help="finished-mix=成品伴奏 + 人声（该版本唯一路线）")
    render.add_argument("--vocal", help="人声 WAV（必填）")
    render.add_argument("--support-vocal", help="可选第二轨；plan 必须显式声明 vocal_tracks")
    render.add_argument("--candidate-draft", action="store_true",
                        help="仅把候选乐句/角色生成 draft_not_for_delivery 试听草稿，不可审批/交付")
    render.add_argument("--backing", help="省略时必须给 --handoff，由清单选择正式伴奏")
    render.add_argument("--plan", required=True)
    render.add_argument("--handoff")
    render.add_argument("--confirm-same-origin", action="store_true",
                        help="vocal-backing 必填：用户已确认人声与伴奏同起点；不做自动对齐")
    render.add_argument("--out", required=True)
    render.add_argument("--vocal-mode", choices=["au-processed", "raw-basic"],
                        help="vocal-backing 必填：au-processed（AU 已处理）或 raw-basic")
    render.add_argument("--vocal-target-lufs", type=float)
    render.add_argument("--target-phrase-lufs", type=float)
    render.add_argument("--backing-gain-db", type=float)
    render.add_argument("--duck-depth-db", type=float)
    render.add_argument("--max-boost-db", type=float)
    render.add_argument("--max-cut-db", type=float)
    render.add_argument("--smoothing-ms", type=float)
    render.add_argument("--master-target-lufs", type=float)
    render.add_argument("--ceiling-db", type=float)
    render.add_argument("--clean-before-s", type=float)
    render.add_argument("--confirm-clean-before", action="store_true")
    render.add_argument("--trim-countin-bars", type=float, default=0)
    render.add_argument("--trim-s", type=float)
    render.add_argument("--bpm", type=float)
    render.add_argument("--skip-mp3", action="store_true")

    verify = sub.add_parser("verify", parents=[common])
    verify.add_argument("--version", required=True, dest="version_dir")

    approve = sub.add_parser("approve-listening", parents=[common])
    approve.add_argument("--version", required=True, dest="version_dir")
    approve.add_argument("--note", default="用户试听认可")
    approve.add_argument("--confirm-user-listened", action="store_true",
                         help="确认用户已实际试听并明确认可")
    approve.add_argument("--release", action="store_true", help="同时标记可发布；仍不代表已上传")
    approve.add_argument("--confirm-user-release", action="store_true",
                         help="确认用户另有明确发布授权")

    ticket = sub.add_parser("ticket", parents=[common])
    ticket.add_argument("path")
    return parser


def _suggest(vocal: str, out: str, config: dict[str, Any]) -> dict[str, Any]:
    import numpy as np
    import soundfile as sf
    from scipy.ndimage import binary_closing, binary_opening

    from .vocal_chain import default_repair_blocks
    data, sr = sf.read(vocal, always_2d=True, dtype="float64")
    mono = data.mean(axis=1)
    hop = int(.02 * sr)
    frames = len(mono) // hop
    rms = np.sqrt(np.mean(mono[:frames * hop].reshape(frames, hop) ** 2, axis=1) + 1e-20)
    active = 20 * np.log10(rms) > -45
    active = binary_closing(active, structure=np.ones(25))
    active = binary_opening(active, structure=np.ones(8))
    edges = np.diff(np.r_[False, active, False].astype(int))
    starts, ends = np.where(edges == 1)[0], np.where(edges == -1)[0]
    phrases = []
    for index, (start, end) in enumerate(zip(starts, ends), 1):
        start_s, end_s = max(0, start * .02 - .08), min(len(mono) / sr, end * .02 + .12)
        if end_s - start_s >= .35:
            phrases.append({"name": f"候选句{index}", "start_s": round(start_s, 3),
                            "end_s": round(end_s, 3), "balance": True})
    result = {"schema_version": "aip-mix.phrases/v1", "source": "candidate",
              "confirmed_by": None,
              "warning": "仅为能量候选，可能把吉他/噪声并入或拆开换气；必须人工试听、修改并确认。",
              "processing_policy": "已显式写入修理型起点（80Hz 清理、220/380Hz 轻收、齿音），"
                                   "可在本 plan 中查看、修改或删除；亮度/中频厚薄/混响/延迟/"
                                   "饱和/宽度等情绪处理未加入，必须用户明确确认。"
                                   "删除 vocal_eq/deess 整块即完全不做这些处理。",
              **default_repair_blocks(),
              "timebase": "user_declared_same_origin", "phrases": phrases}
    target = _check_out(out, config)
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.exists():
        raise FileExistsError(f"候选计划已存在，拒绝覆盖：{target}")
    save_plan(target, result)
    return {"ok": True, "plan": str(target), "candidates": len(phrases),
            "repair_defaults": ["highpass:80", "peak:220:-1.5", "peak:380:-1.5",
                                 "deess:4000-10000:3dB"],
            "next": "人工修改边界，并确认/删除可见的修理段与齿音；情绪类处理需另行明确确认；"
                    "之后运行 aip-mix plan confirm --plan <本文件> --quote \"用户原话\"。"}


def _quickdraft(*, vocal: str, backing: str, vocal_mode: str, out: str,
                config: dict[str, Any], skip_mp3: bool,
                denoise: str | None = None) -> dict[str, Any]:
    """One command: convert to 48 kHz, check, suggest phrases, render a draft.

    The draft is never deliverable: the candidate plan is not user-confirmed,
    so the renderer marks it ``draft_not_for_delivery``. The caller must show
    the candidate phrases to the user and then run ``plan confirm``.
    """
    from types import SimpleNamespace

    from .audio_io import check_inputs
    from .config import resolve_tool
    from .to48k import convert_one

    target = _check_out(out, config)
    if target.exists() and any(target.iterdir()):
        raise FileExistsError(
            f"输出目录已有内容，拒绝覆盖：{target}；请换一个新版本号")
    if denoise and vocal_mode != "raw-basic":
        raise ValueError(
            "--denoise 只能与 raw-basic 一起用；au-processed 表示用户已处理过，"
            "不能再叠加降噪")

    stamp = datetime.now().strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:6]
    work = Path(config["run_root"]) / f"quickdraft-{stamp}"
    work.mkdir(parents=True, exist_ok=False)
    converted: dict[str, Any] = {}
    ffmpeg = resolve_tool(config.get("ffmpeg", "ffmpeg"))
    for label, path in (("vocal", vocal), ("backing", backing)):
        item = convert_one(Path(path), out_dir=work / "converted",
                           overwrite=False, ffmpeg=ffmpeg)
        converted[label] = {
            key: item.get(key)
            for key in ("status", "output", "before", "after", "duration_preserved")
        }
    vocal48 = converted["vocal"]["output"]
    backing48 = converted["backing"]["output"]

    check = check_inputs(vocal48, backing48,
                         expected_sr=config["audio"]["sample_rate"],
                         confirm_same_origin=True)
    plan_path = work / "plan-candidate.json"
    suggestion = _suggest(vocal48, str(plan_path), config)
    if denoise:
        preset = {"light": (1.5, 0.03), "medium": (2.0, 0.03)}[denoise]
        data = json.loads(plan_path.read_text(encoding="utf-8"))
        data["vocal_denoise"] = {
            "enabled": True,
            "alpha": preset[0],
            "beta": preset[1],
            "noise_seconds": "auto",
            "apply_to": ["lead"],
            "purpose": f"quickdraft --denoise {denoise}（候选，待用户确认）",
        }
        plan_path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n",
                             encoding="utf-8")
    settings = _settings(SimpleNamespace(vocal_mode=vocal_mode), config)
    rendered = render_mix(
        vocal=vocal48, backing=backing48, plan=str(plan_path), handoff=None,
        out=target, config=config, support_vocal=None,
        allow_candidate_draft=True, settings=settings,
        mix_route=ROUTE_FINISHED_MIX, confirm_same_origin=True,
        trim_countin_bars=0, trim_s=None, bpm=None, skip_mp3=skip_mp3)
    return {
        "ok": True,
        "mode": "draft_not_for_delivery",
        "out": str(target),
        "plan_candidate": str(plan_path),
        "candidate_phrases": suggestion.get("candidates"),
        "denoise": denoise,
        "converted": converted,
        "input_check": check,
        "verification": rendered.get("verification"),
        "next": (
            "这是不可交付的草稿。把候选句子（起止秒）列给用户确认；"
            "用户确认后运行 aip-mix plan confirm --plan <plan_candidate> "
            "--quote \"用户原话\" --vocal <vocal-48k>，再正式 render。"),
    }


def _denoise_preview(args: argparse.Namespace, config: dict[str, Any]) -> dict[str, Any]:
    """Render one denoise pass to a new WAV so the user can A/B it."""
    import soundfile as sf

    from .denoise import denoise_audio, validate_denoise

    cfg, errors = validate_denoise({
        "enabled": True,
        "alpha": args.alpha,
        "beta": args.beta,
        "noise_seconds": args.noise_seconds,
        "apply_to": ["lead"],
        "purpose": "CLI 预览；确认后再写入 plan 的 vocal_denoise",
    })
    if errors:
        raise ValueError("；".join(errors))
    sr_expected = config["audio"]["sample_rate"]
    info = inspect_audio(args.vocal, sr_expected)
    audio, sr = sf.read(str(args.vocal), always_2d=True, dtype="float64")
    y, denoise_info = denoise_audio(audio, sr, cfg)
    out = _check_out(args.out, config)
    if out.exists():
        raise FileExistsError(f"输出已存在，拒绝覆盖：{out}；请换一个文件名")
    out.parent.mkdir(parents=True, exist_ok=True)
    sf.write(str(out), y, sr, subtype="PCM_24")

    def rms_db(data) -> float:
        import numpy as np
        return float(20 * np.log10(np.sqrt(np.mean(np.asarray(data) ** 2)) + 1e-20))

    result = {
        "ok": True,
        "out": str(out.resolve()),
        "input": info,
        "denoise": denoise_info,
        "rms_dbfs_before": round(rms_db(audio), 2),
        "rms_dbfs_after": round(rms_db(y), 2),
        "next": ("先 A/B 试听；确认后把同样的 alpha/beta/noise_seconds 写进 plan 的 "
                 "vocal_denoise 块（enabled=true），再正式 render。"),
    }
    if args.report:
        target = _check_out(args.report, config)
        if target.exists():
            raise FileExistsError(f"报告已存在，拒绝覆盖：{target}")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n",
                          encoding="utf-8")
        result["report"] = str(target.resolve())
    return result


def _approve_listening(version_dir: str, note: str, release: bool,
                       confirm_user_listened: bool = False,
                       confirm_user_release: bool = False) -> dict[str, Any]:
    root = Path(version_dir)
    report_path = root / "混音报告.json"
    if report_path.is_file():
        report_for_kind = json.loads(report_path.read_text(encoding="utf-8-sig"))
        if (report_for_kind.get("status") in {"sample_not_for_delivery",
                                               "draft_not_for_delivery"}
                or report_for_kind.get("sample")
                or report_for_kind.get("candidate_balance_sample")
                or report_for_kind.get("draft_candidate")):
            raise PermissionError("样片/候选乐句草稿不是成品，不能执行试听认可或 release；"
                                  "请另建正式版本并确认乐句和轨道角色 plan")
    approval_path = root / "listening-approval.json"
    previous = None
    if approval_path.is_file():
        previous = json.loads(approval_path.read_text(encoding="utf-8-sig"))
    can_add_release = bool(
        previous and release and not previous.get("release_approved")
        and previous.get("listening_approved") is True
        and previous.get("approved_by") == "user" and confirm_user_release)
    if not confirm_user_listened and not can_add_release:
        raise PermissionError("必须有用户真实试听反馈，并传 --confirm-user-listened；"
                              "技术 verify 不能代替用户认可")
    if release and not confirm_user_release:
        raise PermissionError("标记 release 还需要用户明确的发布授权：--confirm-user-release")
    delivery_path = root / "delivery-manifest.json"
    delivery = json.loads(delivery_path.read_text(encoding="utf-8-sig"))
    verification = verify_mix(root)
    if not verification["ok"]:
        raise RenderError("技术验收未通过，不能标记试听/发布认可")
    if previous is not None and not can_add_release:
        raise FileExistsError("该版本已有试听审批；如用户改变意见，请新建版本，不覆盖审批记录")
    if previous is not None:
        # Add a separate, later release grant without rewriting the original
        # listening approval timestamp/note.
        approval = dict(previous)
        approval.update({
            "release_approved": True,
            "release_approved_by": "user",
            "release_approved_at": datetime.now().isoformat(timespec="seconds"),
            "release_approval_note": note,
            "release_note": "仅表示可对外交付；视频上传/发布由用户执行。",
        })
    else:
        approval = {"listening_approved": True, "approved_by": "user", "note": note,
                    "approved_at": datetime.now().isoformat(timespec="seconds"),
                    "release_approved": bool(release),
                    "release_note": "仅表示可交付发布；视频上传由用户执行。"}
    approval_path.write_text(
        json.dumps(approval, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    delivery.update(approval)
    delivery["status"] = "approved_for_release" if release else "listening_approved"
    delivery_path.write_text(json.dumps(delivery, ensure_ascii=False, indent=2) + "\n",
                             encoding="utf-8")
    handoff_path = root / "handoff.json"
    if handoff_path.is_file():
        handoff = json.loads(handoff_path.read_text(encoding="utf-8-sig"))
        handoff["status"] = "ready"
        handoff["summary"] = ("用户已试听认可；可作为发布候选，未上传" if release else
                              "用户已试听认可；尚未明确发布授权")
        handoff["next_steps"] = (["用户上传视频；本部门不声称已发布"] if release else
                                 ["等待用户决定是否发布；如需修改则新建版本"])
        if isinstance(handoff.get("music"), dict):
            handoff["music"].update(approval)
            handoff["music"]["status"] = delivery["status"]
        handoff_path.write_text(json.dumps(handoff, ensure_ascii=False, indent=2) + "\n",
                                encoding="utf-8")
    return {"ok": True, **approval, "version": str(root),
            "warning": "未上传、未声称已发布" if release else None}


def run_ticket(path: str, config: dict[str, Any]) -> dict[str, Any]:
    ticket_path = Path(path).resolve()
    ticket = json.loads(ticket_path.read_text(encoding="utf-8-sig"))
    allowed = {"schema_version", "task_id", "command", "args"}
    unknown = set(ticket) - allowed
    if ticket.get("schema_version") != "aip-mix.ticket/v1" or unknown:
        raise ValueError(f"ticket schema 非法或含未知字段：{sorted(unknown)}")
    command = ticket["command"]
    args = ticket.get("args", {})
    if not isinstance(args, dict):
        raise ValueError("ticket.args 必须是对象")
    if command not in {"intake", "check-input", "plan-validate", "render", "verify"}:
        raise PermissionError(f"不允许的 ticket 命令：{command}")
    if command == "intake":
        if set(args) - {"handoff", "backing", "verify_hash"}:
            raise PermissionError("intake ticket 含未授权参数")
        backing_override = (_resolve_ticket_path(ticket_path, args["backing"])
                            if args.get("backing") else None)
        return load_accompaniment(_resolve_ticket_path(ticket_path, args["handoff"]),
                                  backing_override=backing_override,
                                  verify_hash=bool(args.get("verify_hash", True)))
    if command == "verify":
        if set(args) - {"version"}:
            raise PermissionError("verify ticket 含未授权参数")
        return verify_mix(_resolve_ticket_path(ticket_path, args["version"]), config)
    if command == "plan-validate":
        if set(args) - {"plan", "duration_s", "backing"}:
            raise PermissionError("plan-validate ticket 含未授权参数")
        plan = _resolve_ticket_path(ticket_path, args["plan"])
        raw = json.loads(Path(plan).read_text(encoding="utf-8-sig"))
        duration = float(args["duration_s"])
        return validate_plan(raw, duration)
    if command == "check-input":
        if set(args) - {"vocal", "backing", "handoff", "confirm_same_origin"}:
            raise PermissionError("check-input ticket 含未授权参数")
        backing = (_resolve_ticket_path(ticket_path, args["backing"])
                   if args.get("backing") else None)
        handoff = (_resolve_ticket_path(ticket_path, args["handoff"])
                   if args.get("handoff") else None)
        if handoff:
            accompaniment = load_accompaniment(handoff, backing_override=backing)
            backing = accompaniment["backing"]
        else:
            accompaniment = None
        if not backing:
            raise ValueError("check-input ticket 需要 backing 或 handoff")
        report = check_inputs(_resolve_ticket_path(ticket_path, args["vocal"]), backing,
                              timebase=("accompaniment_handoff_same_origin" if handoff else
                                        "user_declared_same_origin"),
                              confirm_same_origin=bool(args.get("confirm_same_origin", False)))
        report["accompaniment"] = accompaniment
        return report
    if command == "render":
        allowed_args = {"vocal", "backing", "plan", "handoff", "out", "vocal_mode",
                        "backing_gain_db", "trim_countin_bars", "trim_s", "bpm",
                        "clean_before_s", "confirm_clean_before", "skip_mp3",
                        "confirm_same_origin", "input_type", "mix_route"}
        extra = set(args) - allowed_args
        if extra:
            raise PermissionError(f"render ticket 含未授权参数：{sorted(extra)}")
        resolved = {key: (_resolve_ticket_path(ticket_path, value)
                          if key in {"vocal", "backing", "plan", "handoff", "out"} and value else value)
                    for key, value in args.items()}
        out = _check_out(resolved["out"], config)
        settings = _settings(argparse.Namespace(**resolved), config)
        ticket_input_type = normalize_input_type(resolved.get("input_type"))
        ticket_route = normalize_route(resolved.get("mix_route"))
        if resolved.get("mix_route") is not None and ticket_route is None:
            raise PermissionError("render ticket 的 mix_route 只能是 finished_mix")
        common = dict(out=out, config=config, settings=settings,
                      plan=resolved["plan"], handoff=resolved.get("handoff"),
                      trim_countin_bars=float(resolved.get("trim_countin_bars", 0)),
                      trim_s=resolved.get("trim_s"), bpm=resolved.get("bpm"),
                      skip_mp3=bool(resolved.get("skip_mp3", False)))
        return render_mix(vocal=resolved["vocal"], backing=resolved.get("backing"),
                          mix_route=ticket_route,
                          confirm_same_origin=bool(resolved.get("confirm_same_origin", False)),
                          **common)
    raise AssertionError(command)


def _resolve_ticket_path(ticket: Path, value: str) -> str:
    path = Path(value)
    if not path.is_absolute():
        path = ticket.parent / path
    return str(path.resolve())


def _settings(args: argparse.Namespace, config: dict[str, Any]) -> MixSettings:
    audio = config["audio"]
    def value(name: str, default: Any) -> Any:
        got = getattr(args, name, None)
        return default if got is None else got
    settings = MixSettings(
        sample_rate=audio["sample_rate"],
        vocal_mode=getattr(args, "vocal_mode", None) or "au-processed",
        vocal_target_lufs=value("vocal_target_lufs", audio["vocal_target_lufs"]),
        target_phrase_lufs=value("target_phrase_lufs", None),
        max_boost_db=value("max_boost_db", audio["max_boost_db"]),
        max_cut_db=value("max_cut_db", audio["max_cut_db"]),
        smoothing_ms=value("smoothing_ms", audio["smoothing_ms"]),
        backing_gain_db=value("backing_gain_db", audio["backing_gain_db"]),
        duck_depth_db=value("duck_depth_db", audio["duck_depth_db"]),
        master_target_lufs=value("master_target_lufs", audio["master_lufs"]),
        true_peak_ceil_db=value("ceiling_db", audio["true_peak_ceil_db"]),
        clean_before_s=value("clean_before_s", None),
        clean_confirmed=bool(getattr(args, "confirm_clean_before", False)),
    )
    # Keep explicit CLI overrides separate from config defaults so a plan can
    # recall its own static/full-band settings when the CLI did not specify one.
    # Private attributes are intentionally excluded from asdict/report shape.
    settings._cli_backing_gain_db = getattr(args, "backing_gain_db", None)
    settings._cli_duck_depth_db = getattr(args, "duck_depth_db", None)
    settings.validate()
    return settings


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.command == "to48k":
        from .to48k import main as run_to48k

        converted: list[str] = list(args.inputs)
        if args.out_dir:
            converted += ["--out-dir", args.out_dir]
        if args.check:
            converted.append("--check")
        if args.overwrite:
            converted.append("--overwrite")
        if args.ffmpeg:
            converted += ["--ffmpeg", args.ffmpeg]
        return run_to48k(converted)
    started = datetime.now().isoformat(timespec="seconds")
    config = {}
    run_dir = None
    try:
        config = _config(args)
        run_id = datetime.now().strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:8]
        run_dir = Path(config["run_root"]) / run_id
        if args.command == "doctor":
            result = doctor(config)
        elif args.command == "denoise":
            result = _denoise_preview(args, config)
        elif args.command == "requirements":
            from .requirements import check_requirements

            result = check_requirements()
        elif args.command == "intake":
            result = load_accompaniment(args.handoff, backing_override=args.backing,
                                        verify_hash=not args.no_hash)
        elif args.command == "check-input":
            if not args.backing and not args.handoff:
                raise ValueError("check-input 需要 --backing，或给 --handoff")
            accompaniment = None
            backing = args.backing
            timebase = "user_declared_same_origin"
            if args.handoff:
                accompaniment = load_accompaniment(args.handoff, backing_override=backing)
                backing = accompaniment["backing"]
                timebase = "accompaniment_handoff_same_origin"
            result = check_inputs(args.vocal, backing, timebase=timebase,
                                  confirm_same_origin=args.confirm_same_origin)
            result["accompaniment"] = accompaniment
        elif args.command == "plan":
            if args.plan_command == "validate":
                raw_plan = json.loads(Path(args.plan).read_text(encoding="utf-8-sig"))
                result = load_plan(args.plan, _duration_from_args(args),
                                   require_confirmation=not args.candidate)
            elif args.plan_command == "import-legacy":
                import hashlib
                source = Path(args.source)
                result = import_legacy_plan(source, source_sha256=hashlib.sha256(
                    source.read_bytes()).hexdigest())
                target = Path(args.out)
                if target.exists():
                    raise FileExistsError(f"拒绝覆盖：{target}")
                save_plan(target, result)
            elif args.plan_command == "confirm":
                data = json.loads(Path(args.plan).read_text(encoding="utf-8-sig"))
                duration = (_duration_from_args(args)
                            if (args.vocal or args.duration_s is not None) else None)
                confirmed = confirm_plan(data, quote=args.quote,
                                         confirmed_by=args.by, duration_s=duration)
                target = Path(args.out) if args.out else Path(args.plan)
                if args.out and target.exists():
                    raise FileExistsError(f"拒绝覆盖：{target}")
                save_plan(target, confirmed)
                result = {
                    "ok": True,
                    "plan": str(target.resolve()),
                    "source": "user_confirmed",
                    "confirmed_by": confirmed.get("confirmed_by"),
                    "phrases": len(confirmed["phrases"]),
                    "validated_with_duration": duration is not None,
                    "next": "用该 plan 运行 aip-mix render 生成正式版本",
                }
            else:
                result = _suggest(args.vocal, args.out, config)
        elif args.command == "quickdraft":
            if not args.confirm_same_origin:
                raise ValueError(
                    "quickdraft 需要先与用户确认人声与伴奏同起点；"
                    "确认后加 --confirm-same-origin")
            result = _quickdraft(
                vocal=args.vocal, backing=args.backing,
                vocal_mode=args.vocal_mode, out=args.out, config=config,
                skip_mp3=args.skip_mp3, denoise=args.denoise)
        elif args.command == "render":
            normalize_input_type(args.input_type)  # validates the (single) input type
            route = normalize_route(args.mix_route)
            if route is None:
                raise ValueError(f"--mix-route={args.mix_route!r} 非法；只能是 finished-mix")
            raw_plan = json.loads(Path(args.plan).read_text(encoding="utf-8-sig"))
            schema = raw_plan.get("schema_version")
            if schema != "aip-mix.phrases/v1":
                raise ValueError(
                    f"plan schema_version={schema!r} 不受支持；该版本只接受 "
                    "aip-mix.phrases/v1（人声乐句计划）")
            out = _check_out(args.out, config)
            settings = _settings(args, config)
            missing = []
            if not args.vocal:
                missing.append("--vocal")
            if not args.vocal_mode:
                missing.append("--vocal-mode au-processed|raw-basic")
            if not args.confirm_same_origin:
                missing.append("--confirm-same-origin")
            if missing:
                raise ValueError("render 缺少必填参数：" + "；".join(missing))
            result = render_mix(vocal=args.vocal, backing=args.backing, plan=args.plan,
                                handoff=args.handoff, out=out, config=config,
                                support_vocal=args.support_vocal,
                                allow_candidate_draft=args.candidate_draft,
                                settings=settings, mix_route=route,
                                confirm_same_origin=args.confirm_same_origin,
                                trim_countin_bars=args.trim_countin_bars,
                                trim_s=args.trim_s, bpm=args.bpm,
                                skip_mp3=args.skip_mp3)
        elif args.command == "verify":
            result = verify_mix(args.version_dir, config)
        elif args.command == "approve-listening":
            result = _approve_listening(args.version_dir, args.note, args.release,
                                        args.confirm_user_listened,
                                        args.confirm_user_release)
        elif args.command == "ticket":
            result = run_ticket(args.path, config)
        else:
            raise AssertionError(args.command)
        emit(result)
        if run_dir:
            from .evidence import RunRecorder
            recorder = RunRecorder(run_dir, task_id=getattr(args, "command", "unknown"))
            recorder.event("command", "ok", evidence={"started": started})
            recorder.finish(0, evidence={"command": args.command})
        if args.command == "verify" and not result.get("ok"):
            return 2
        return 0
    except Exception as exc:  # noqa: BLE001
        error = {"ok": False, "error": type(exc).__name__, "message": str(exc),
                 "command": args.command}
        emit(error)
        if config.get("run_root") and run_dir:
            from .evidence import RunRecorder
            recorder = RunRecorder(run_dir, task_id=args.command)
            recorder.finish(1, error=f"{type(exc).__name__}: {exc}")
        if __debug__ and "-v" in sys.argv:
            traceback.print_exc()
        return 1
