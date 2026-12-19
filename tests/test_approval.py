from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from aip_mix.cli import _approve_listening
from aip_mix.config import load_config
from aip_mix.engine import MixSettings
from aip_mix.render import render_mix
from helpers import make_song


class ApprovalTests(unittest.TestCase):
    def test_approval_requires_explicit_user_confirmation(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            vocal, backing, plan = make_song(root / "src", duration=12)
            config = load_config()
            config["ffmpeg"] = None
            out = root / "package"
            render_mix(vocal=str(vocal), backing=str(backing), plan=str(plan), out=out,
                       config=config, settings=MixSettings(), skip_mp3=True,
                       confirm_same_origin=True)
            with self.assertRaisesRegex(PermissionError, "用户真实试听"):
                _approve_listening(str(out), "agent self approval", False)
            with self.assertRaisesRegex(PermissionError, "发布授权"):
                _approve_listening(str(out), "user liked", True, True, False)
            result = _approve_listening(str(out), "user listened and approved", False, True, False)
            self.assertTrue(result["listening_approved"])
            self.assertFalse(result["release_approved"])
            original_approved_at = result["approved_at"]
            with self.assertRaises(FileExistsError):
                _approve_listening(str(out), "changed", False, True, False)
            delivery = json.loads((out / "delivery-manifest.json").read_text(encoding="utf-8"))
            self.assertEqual(delivery["status"], "listening_approved")

            # A later, explicit release grant can extend the existing approval
            # without rewriting the original listening approval.
            released = _approve_listening(str(out), "用户明确授权：标记可发布", True,
                                           False, True)
            self.assertTrue(released["release_approved"])
            self.assertEqual(released["approved_at"], original_approved_at)
            self.assertIn("未上传", released["warning"])
            approval = json.loads((out / "listening-approval.json").read_text(encoding="utf-8"))
            self.assertTrue(approval["release_approved"])
            self.assertEqual(approval["release_approved_by"], "user")
            self.assertEqual(approval["note"], "user listened and approved")
            delivery = json.loads((out / "delivery-manifest.json").read_text(encoding="utf-8"))
            self.assertEqual(delivery["status"], "approved_for_release")
            with self.assertRaises(FileExistsError):
                _approve_listening(str(out), "again", True, True, True)


if __name__ == "__main__":
    unittest.main()
