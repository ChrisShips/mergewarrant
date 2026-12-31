from __future__ import annotations

import tomllib
import unittest
from pathlib import Path


REPOSITORY_ROOT = Path(__file__).resolve().parents[2]


class CIContractTests(unittest.TestCase):
    def test_ruff_rules_are_explicit_and_version_stable(self) -> None:
        config = tomllib.loads(
            (REPOSITORY_ROOT / "ai-sdlc-pipeline" / "pyproject.toml").read_text(encoding="utf-8")
        )

        self.assertEqual(["E4", "E7", "E9", "F"], config["tool"]["ruff"]["lint"]["select"])
        self.assertEqual(
            ["E402"],
            config["tool"]["ruff"]["lint"]["per-file-ignores"]["**/test_*.py"],
        )

    def test_pull_request_checks_have_read_permissions(self) -> None:
        workflow = (REPOSITORY_ROOT / ".github" / "workflows" / "ci.yml").read_text(
            encoding="utf-8"
        )

        self.assertIn("permissions:\n  contents: read\n  pull-requests: read\n", workflow)
        self.assertEqual(3, workflow.count("uses: actions/checkout@v6"))
        self.assertIn("uses: actions/setup-python@v6", workflow)
        self.assertIn("uses: actions/setup-node@v6", workflow)
        self.assertIn("uses: gitleaks/gitleaks-action@v3", workflow)


if __name__ == "__main__":
    unittest.main()
