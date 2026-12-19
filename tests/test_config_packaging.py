"""A wheel/sdist install must work without the source-tree config example."""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from aip_mix import config as cfg


class PackagedConfigTests(unittest.TestCase):
    def test_packaged_default_has_required_keys(self):
        data = json.loads(cfg.PACKAGED_DEFAULT.read_text(encoding="utf-8"))
        for key in ("aip_root", "run_root", "output_root", "regression_root",
                    "audio", "legacy"):
            self.assertIn(key, data)
        self.assertEqual(data["audio"]["sample_rate"], 48000)

    def test_install_without_source_example_falls_back_to_packaged_default(self):
        with tempfile.TemporaryDirectory() as temp:
            missing = Path(temp) / "no-such-example.json"
            with mock.patch.object(cfg, "EXAMPLE", missing):
                merged = cfg.load_config()
        root = Path(merged["aip_root"])
        self.assertTrue(root.is_absolute())
        self.assertEqual(Path(merged["output_root"]), root / "output")
        self.assertEqual(Path(merged["run_root"]), root / "output" / "runs")


if __name__ == "__main__":
    unittest.main()
