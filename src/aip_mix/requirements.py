"""Machine-readable environment requirements for agents.

When a user's AI clones this project it must be able to answer one question
before doing anything else: *what does this machine need installed?*  This
module turns the dependency contract into a JSON report with an explicit
``report_to_user`` list, so an agent can relay facts instead of guessing.

Nothing here installs anything. It only inspects and explains.
"""
from __future__ import annotations

import platform
import shutil
import sys
from importlib import metadata
from typing import Any

PROJECT_NAME = "aip-mix-core"
MIN_PYTHON = (3, 10)
REQUIRED_PACKAGES = (
    ("numpy", ">=1.24,<3"),
    ("scipy", ">=1.10,<2"),
    ("soundfile", ">=0.12,<1"),
    ("pyloudnorm", ">=0.1.1,<1"),
    ("pedalboard", ">=0.9.26,<0.10"),
)
OPTIONAL_EXTERNAL = (
    ("ffmpeg", "生成 320k MP3 试听；没有也能只出 WAV"),
    ("ffprobe", "诊断辅助；没有不影响混音"),
)


def _installed_version(name: str) -> str | None:
    try:
        return metadata.version(name)
    except Exception:  # noqa: BLE001
        return None


def _spec(name: str, specifier: str) -> str:
    return f"{name}{specifier}"


def _system_install_hints(os_name: str) -> list[str]:
    if os_name == "Windows":
        return [
            "winget install --id Gyan.FFmpeg -e",
            "或 choco install ffmpeg -y",
        ]
    if os_name == "Darwin":
        return ["brew install ffmpeg"]
    return ["sudo apt-get update && sudo apt-get install -y ffmpeg"]


def check_requirements() -> dict[str, Any]:
    """Return the requirement report; never raises on a missing dependency."""
    current = sys.version_info
    python_ok = (current.major, current.minor) >= MIN_PYTHON

    packages: list[dict[str, Any]] = []
    missing_required: list[str] = []
    for name, specifier in REQUIRED_PACKAGES:
        installed = _installed_version(name)
        ok = installed is not None
        if not ok:
            missing_required.append(_spec(name, specifier))
        packages.append({
            "name": name,
            "requirement": specifier,
            "installed_version": installed,
            "ok": ok,
        })

    external: list[dict[str, Any]] = []
    missing_optional: list[str] = []
    for name, why in OPTIONAL_EXTERNAL:
        path = shutil.which(name)
        if not path:
            missing_optional.append(name)
        external.append({
            "name": name,
            "required": False,
            "installed": bool(path),
            "path": path,
            "why": why,
        })

    os_name = platform.system()
    pip_command = (
        f'pip install "{_spec("numpy", REQUIRED_PACKAGES[0][1])}" '
        f'"scipy{REQUIRED_PACKAGES[1][1]}" '
        f'"soundfile{REQUIRED_PACKAGES[2][1]}" '
        f'"pyloudnorm{REQUIRED_PACKAGES[3][1]}" '
        f'"pedalboard{REQUIRED_PACKAGES[4][1]}"'
    )
    install = {
        "pip_editable": "pip install -e .",
        "pip_missing_only": pip_command if missing_required else None,
        "ffmpeg": _system_install_hints(os_name) if missing_optional else [],
    }

    report_to_user: list[str] = []
    report_to_user.append(
        f"Python 需要 {MIN_PYTHON[0]}.{MIN_PYTHON[1]} 或更新；"
        f"当前 {current.major}.{current.minor}.{current.micro}"
        f"（{'已满足' if python_ok else '不满足，需先升级 Python'}）。"
    )
    if missing_required:
        report_to_user.append(
            "缺少必需的 Python 包：" + "、".join(missing_required)
            + f"。安装命令：{install['pip_editable']}（会自动拉取依赖）。"
        )
    else:
        report_to_user.append("必需的 Python 包已全部安装。")
    if missing_optional:
        report_to_user.append(
            "可选软件未安装：" + "、".join(missing_optional)
            + "。只影响 MP3 试听与诊断，不影响 WAV 混音；安装命令："
            + "；".join(install["ffmpeg"]) + "。"
        )
    else:
        report_to_user.append("可选软件 ffmpeg/ffprobe 已就绪，可输出 MP3 试听。")

    return {
        "schema_version": "aip-mix.requirements/v1",
        "ok": python_ok and not missing_required,
        "project": PROJECT_NAME,
        "os": os_name,
        "python": {
            "required": f">={MIN_PYTHON[0]}.{MIN_PYTHON[1]}",
            "current": f"{current.major}.{current.minor}.{current.micro}",
            "ok": python_ok,
            "executable": sys.executable,
        },
        "packages": packages,
        "external": external,
        "missing_required": missing_required,
        "missing_optional": missing_optional,
        "install": install,
        "report_to_user": report_to_user,
    }
