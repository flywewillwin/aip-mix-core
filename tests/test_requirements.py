"""requirements: the install contract an agent must relay to the user."""
from __future__ import annotations

import unittest
from unittest import mock

from aip_mix.requirements import (MIN_PYTHON, REQUIRED_PACKAGES,
                                  check_requirements)


class RequirementsTests(unittest.TestCase):
    def test_report_shape_and_user_text(self):
        report = check_requirements()
        self.assertEqual(report["schema_version"], "aip-mix.requirements/v1")
        self.assertIsInstance(report["ok"], bool)
        self.assertGreaterEqual(len(report["report_to_user"]), 2)
        self.assertTrue(all(isinstance(line, str) and line.strip()
                            for line in report["report_to_user"]))
        self.assertIn(report["os"], {"Windows", "Linux", "Darwin", "Java"})

    def test_python_and_package_contract(self):
        report = check_requirements()
        self.assertEqual(report["python"]["required"],
                         f">={MIN_PYTHON[0]}.{MIN_PYTHON[1]}")
        self.assertEqual([p["name"] for p in report["packages"]],
                         [name for name, _ in REQUIRED_PACKAGES])
        for package in report["packages"]:
            self.assertIn("installed_version", package)
            self.assertIn("requirement", package)

    def test_optional_ffmpeg_is_never_required(self):
        report = check_requirements()
        for item in report["external"]:
            self.assertFalse(item["required"])
            self.assertIn("why", item)

    def test_install_hint_present(self):
        report = check_requirements()
        self.assertIn("pip_editable", report["install"])
        if report["missing_optional"]:
            self.assertTrue(report["install"]["ffmpeg"])
        if report["missing_required"]:
            self.assertTrue(report["install"]["pip_missing_only"])

    def test_missing_package_is_reported_to_user(self):
        real = __import__("aip_mix.requirements", fromlist=["_installed_version"])
        with mock.patch.object(real, "_installed_version",
                               side_effect=lambda name: None if name == "numpy" else "9.9.9"):
            report = check_requirements()
        self.assertFalse(report["ok"])
        self.assertTrue(any("numpy" in item for item in report["missing_required"]))
        self.assertTrue(any("numpy" in line for line in report["report_to_user"]))
        self.assertIn("pip install", report["install"]["pip_missing_only"])


if __name__ == "__main__":
    unittest.main()
