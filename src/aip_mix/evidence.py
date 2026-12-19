"""Standalone run evidence and handoff writing.

Every render writes a small, machine-readable paper trail next to the audio:

* ``run-evidence/job-manifest.json`` -- task, status, outputs, evidence;
* ``run-evidence/events.jsonl`` -- append-only event log;
* ``handoff.json`` -- the ``aip.handoff/v1`` envelope for the next department
  or for the user's archive.

This module intentionally has no third-party dependency and no host coupling:
the same files are produced on any machine, so a run is auditable even when the
optional shared kernel used by the original internal deployment is absent.
"""
from __future__ import annotations

import hashlib
import json
from datetime import datetime
from pathlib import Path
from typing import Any, Iterable

RUN_SCHEMA = "aip.run-manifest/v1"
HANDOFF_SCHEMA = "aip.handoff/v1"


def sha256(path: str | Path, chunk: int = 1 << 20) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for block in iter(lambda: handle.read(chunk), b""):
            digest.update(block)
    return digest.hexdigest()


def file_record(path: str | Path) -> dict[str, Any]:
    item = Path(path)
    return {
        "path": str(item.resolve()),
        "name": item.name,
        "size_bytes": item.stat().st_size if item.is_file() else None,
        "sha256": sha256(item) if item.is_file() else None,
    }


class RunRecorder:
    """Minimal recorder: one manifest at finish(), one line per event()."""

    def __init__(self, root: str | Path, task_id: str,
                 inputs: Iterable[str] | None = None) -> None:
        self.root = Path(root)
        self.task_id = task_id
        self.inputs = list(inputs or [])
        self.started_at = datetime.now().isoformat(timespec="seconds")
        self.events: list[dict[str, Any]] = []

    def _dir(self) -> Path:
        self.root.mkdir(parents=True, exist_ok=True)
        return self.root

    def event(self, kind: str, status: str,
              evidence: dict[str, Any] | None = None) -> None:
        record = {
            "at": datetime.now().isoformat(timespec="seconds"),
            "kind": kind,
            "status": status,
            "evidence": evidence or {},
        }
        self.events.append(record)
        with (self._dir() / "events.jsonl").open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(record, ensure_ascii=False) + "\n")

    def finish(self, exit_code: int, evidence: dict[str, Any] | None = None,
               outputs: Iterable[str | Path] | None = None,
               error: str | None = None) -> dict[str, Any]:
        manifest = {
            "schema_version": RUN_SCHEMA,
            "task_id": self.task_id,
            "started_at": self.started_at,
            "finished_at": datetime.now().isoformat(timespec="seconds"),
            "status": "ok" if exit_code == 0 else "failed",
            "exit_code": int(exit_code),
            "inputs": [file_record(p) for p in self.inputs if Path(p).is_file()],
            "outputs": [file_record(p) for p in (outputs or []) if Path(p).is_file()],
            "events": len(self.events),
            "evidence": evidence or {},
        }
        if error:
            manifest["error"] = error
        target = self._dir() / "job-manifest.json"
        target.write_text(json.dumps(manifest, ensure_ascii=False, indent=2),
                          encoding="utf-8")
        return manifest


def build_handoff(*, handoff_id: str, status: str, summary: str,
                  from_department: str, to_department: str,
                  inputs: list[dict[str, Any]], outputs: list[dict[str, Any]],
                  commands: list[str], evidence: dict[str, Any],
                  next_steps: list[str], rollback: str,
                  music: dict[str, Any], run_manifest: str) -> dict[str, Any]:
    return {
        "schema_version": HANDOFF_SCHEMA,
        "handoff_id": handoff_id,
        "created_at": datetime.now().isoformat(timespec="seconds"),
        "from_department": from_department,
        "to_department": to_department,
        "status": status,
        "summary": summary,
        "inputs": inputs,
        "outputs": outputs,
        "commands": commands,
        "evidence": evidence,
        "next_steps": next_steps,
        "rollback": rollback,
        "music": music,
        "run_manifest": run_manifest,
    }


def write_handoff(path: str | Path, data: dict[str, Any]) -> None:
    Path(path).write_text(json.dumps(data, ensure_ascii=False, indent=2),
                          encoding="utf-8")
