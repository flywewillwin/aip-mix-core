"""Standalone evidence writing: run manifest, events and handoff envelope."""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from aip_mix.evidence import (HANDOFF_SCHEMA, RUN_SCHEMA, RunRecorder,
                              build_handoff, file_record, sha256, write_handoff)


class EvidenceTests(unittest.TestCase):
    def test_file_record_hashes_real_file(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "a.bin"
            path.write_bytes(b"abc123")
            record = file_record(path)
            self.assertEqual(record["name"], "a.bin")
            self.assertEqual(record["size_bytes"], 6)
            self.assertEqual(record["sha256"], sha256(path))

    def test_run_recorder_writes_manifest_and_events(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / "run-evidence"
            output = Path(temp) / "master.wav"
            output.write_bytes(b"wav")
            recorder = RunRecorder(root, task_id="demo", inputs=[])
            recorder.event("mix", "ok", evidence={"master_lufs": -14.0})
            manifest = recorder.finish(0, evidence={"k": 1}, outputs=[output])
            self.assertEqual(manifest["schema_version"], RUN_SCHEMA)
            self.assertEqual(manifest["status"], "ok")
            self.assertEqual(manifest["events"], 1)
            self.assertEqual(len(manifest["outputs"]), 1)
            self.assertTrue((root / "job-manifest.json").is_file())
            events = (root / "events.jsonl").read_text(encoding="utf-8").splitlines()
            self.assertEqual(len(events), 1)
            self.assertEqual(json.loads(events[0])["kind"], "mix")

    def test_failed_run_is_marked(self):
        with tempfile.TemporaryDirectory() as temp:
            recorder = RunRecorder(Path(temp) / "ev", task_id="demo")
            manifest = recorder.finish(1, error="boom")
            self.assertEqual(manifest["status"], "failed")
            self.assertEqual(manifest["error"], "boom")
            self.assertEqual(manifest["exit_code"], 1)

    def test_handoff_envelope_round_trips(self):
        payload = build_handoff(
            handoff_id="mix-demo", status="ready", summary="ok",
            from_department="recording_mix", to_department="archive",
            inputs=[{"path": "in.wav"}], outputs=[{"path": "out.wav"}],
            commands=["aip-mix render"], evidence={"master_lufs": -14.0},
            next_steps=["listen"], rollback="new version dir",
            music={"sample_rate": 48000}, run_manifest=RUN_SCHEMA)
        self.assertEqual(payload["schema_version"], HANDOFF_SCHEMA)
        self.assertEqual(payload["handoff_id"], "mix-demo")
        self.assertEqual(payload["music"]["sample_rate"], 48000)
        with tempfile.TemporaryDirectory() as temp:
            target = Path(temp) / "handoff.json"
            write_handoff(target, payload)
            loaded = json.loads(target.read_text(encoding="utf-8"))
            self.assertEqual(loaded["schema_version"], HANDOFF_SCHEMA)


if __name__ == "__main__":
    unittest.main()
