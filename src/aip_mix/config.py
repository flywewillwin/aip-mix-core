from __future__ import annotations

import json
import os
import re
import shutil
import sys
from pathlib import Path
from typing import Any

from . import PROJECT_ROOT

EXAMPLE = PROJECT_ROOT / "config" / "aip-mix.example.json"
PACKAGED_DEFAULT = Path(__file__).with_name("default_config.json")
LOCAL = PROJECT_ROOT / "config" / "aip-mix.local.json"


def _expand(value: Any, aip_root: Path, path_mode: bool = False) -> Any:
    if isinstance(value, str):
        if not path_mode:
            return value
        text = value.replace("${AIP_ROOT}", str(aip_root)).replace(
            "${PROJECT_ROOT}", str(PROJECT_ROOT))
        text = os.path.expandvars(text)
        looks_path = ("${" in value or "/" in value or "\\" in value
                      or re.match(r"^[A-Za-z]:", value) or value.startswith((".", "~")))
        if not looks_path:
            return text
        path = Path(text).expanduser()
        if not path.is_absolute():
            path = PROJECT_ROOT / path
        return str(path.resolve())
    if isinstance(value, dict):
        path_keys = {"aip_root", "python", "ffmpeg", "ffprobe", "run_root", "output_root",
                     "regression_root", "accompaniment_run_roots", "demucs_python"}
        return {k: _expand(v, aip_root, path_mode or k in path_keys) for k, v in value.items()}
    if isinstance(value, list):
        return [_expand(v, aip_root, path_mode) for v in value]
    return value


def deep_merge(base: dict, override: dict) -> dict:
    out = dict(base)
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = deep_merge(out[key], value)
        else:
            out[key] = value
    return out


def load_config(path: str | Path | None = None) -> dict[str, Any]:
    # A source checkout ships config/aip-mix.example.json next to the code; a
    # wheel/sdist install only has the packaged default. In that case outputs
    # belong under the current working directory, not inside site-packages.
    if EXAMPLE.is_file():
        config = json.loads(EXAMPLE.read_text(encoding="utf-8"))
        relative_base = PROJECT_ROOT
    else:
        config = json.loads(PACKAGED_DEFAULT.read_text(encoding="utf-8"))
        relative_base = Path.cwd()
    local = Path(path) if path else LOCAL
    if local.exists():
        config = deep_merge(config, json.loads(local.read_text(encoding="utf-8-sig")))
    raw_root = str(os.getenv("AIP_ROOT") or config["aip_root"])
    raw_root = raw_root.replace("${PROJECT_ROOT}", str(PROJECT_ROOT))
    aip_root = Path(raw_root).expanduser()
    aip_root = (aip_root if aip_root.is_absolute() else relative_base / aip_root).resolve()
    config["aip_root"] = str(aip_root)
    config = _expand(config, aip_root)
    config["config_path"] = str(Path(path).resolve() if path else local.resolve())
    return config


def resolve_tool(value: str) -> str | None:
    found = shutil.which(value)
    if found:
        return found
    path = Path(value)
    return str(path) if path.is_file() else None


def doctor(config: dict[str, Any]) -> dict[str, Any]:
    checks = []

    def add(name: str, ok: bool, detail: str = "", required: bool = True, path: str | None = None):
        checks.append({"name": name, "ok": ok, "required": required,
                       "detail": detail, "path": path})

    add("python", sys.version_info >= (3, 10), sys.version.split()[0], path=sys.executable)
    for module in ("numpy", "scipy", "soundfile", "pyloudnorm", "pedalboard"):
        try:
            imported = __import__(module)
            add(f"python:{module}", True, getattr(imported, "__version__", "installed"))
        except Exception as exc:  # noqa: BLE001
            add(f"python:{module}", False, type(exc).__name__)
    for name in ("ffmpeg", "ffprobe"):
        resolved = resolve_tool(config.get(name, name))
        add(name, bool(resolved), path=resolved, required=False)
    for key in ("run_root", "output_root"):
        path = Path(config[key])
        try:
            path.mkdir(parents=True, exist_ok=True)
            probe = path / ".write-test"
            probe.write_text("ok", encoding="utf-8")
            probe.unlink()
            add(f"writable:{key}", True, path=str(path))
        except OSError as exc:
            add(f"writable:{key}", False, type(exc).__name__, path=str(path))
    failed = [c["name"] for c in checks if c["required"] and not c["ok"]]
    return {"schema_version": "aip-mix.doctor/v1", "ok": not failed,
            "project_root": str(PROJECT_ROOT), "aip_root": config["aip_root"],
            "checks": checks, "failed_required": failed}
