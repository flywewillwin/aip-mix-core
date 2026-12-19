from __future__ import annotations

import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path

from aip_mix.cli import _check_out, run_ticket
from aip_mix.config import load_config


class TicketTests(unittest.TestCase):
    def setUp(self):
        self.config = load_config()
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)

    def tearDown(self):
        self.temp.cleanup()

    def write_ticket(self, data: dict) -> Path:
        path = self.root / "ticket.json"
        path.write_text(json.dumps(data), encoding="utf-8")
        return path

    def test_unknown_command_and_field_rejected(self):
        path = self.write_ticket({"schema_version": "aip-mix.ticket/v1",
                                  "command": "render", "args": {}, "shell": "bad"})
        with self.assertRaises(ValueError):
            run_ticket(str(path), self.config)

    def test_render_ticket_rejects_unauthorized_dsp(self):
        path = self.write_ticket({"schema_version": "aip-mix.ticket/v1",
                                  "command": "render",
                                  "args": {"pitch_correct": True}})
        with self.assertRaisesRegex(PermissionError, "未授权"):
            run_ticket(str(path), self.config)

    def test_output_path_must_stay_in_roots(self):
        outside = self.root / "outside"
        with self.assertRaises(PermissionError):
            _check_out(outside, self.config)
        inside = Path(self.config["output_root"]) / "ticket-tests" / "v001"
        self.assertEqual(_check_out(inside, self.config), inside.resolve())

    def test_intake_ticket_relative_path_resolution(self):
        raw = os.environ.get("AIP_MIX_TEST_HANDOFF", "").strip()
        source = Path(raw) if raw else Path()
        if not raw or not source.is_file():
            self.skipTest("设置 AIP_MIX_TEST_HANDOFF=<handoff.json> 可启用该测试")
        # Copy into a temp dir: the test must never write next to a real handoff.
        with tempfile.TemporaryDirectory() as temp:
            ticket_dir = Path(temp)
            shutil.copy2(source, ticket_dir / "handoff.json")
            ticket = ticket_dir / "test-intake-ticket.json"
            ticket.write_text(json.dumps({"schema_version": "aip-mix.ticket/v1",
                                          "command": "intake",
                                          "args": {"handoff": "handoff.json"}}),
                              encoding="utf-8")
            result = run_ticket(str(ticket), self.config)
            self.assertTrue(result["ok"])


if __name__ == "__main__":
    unittest.main()
