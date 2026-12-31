from __future__ import annotations

import json
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from tests.support import copy_toy_service, process_runner


class PipelineIntegrationTests(unittest.TestCase):
    def test_pipeline_happy_path_runs_review_boundary(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            target_repo = copy_toy_service(workspace)
            runner = process_runner(workspace, target_repo)
            state = runner.build_state(
                "Add pagination to list tasks",
                scenario="pagination",
                auto_approve=True,
            )
            result = runner.run_pipeline(state)
            self.assertEqual("merged", result.status)
            self.assertIsNotNone(result.evidence)
            self.assertTrue(result.evidence.fingerprint)

    def test_inspect_result_is_json_serializable(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            target_repo = copy_toy_service(workspace)
            runner = process_runner(workspace, target_repo)
            result = runner.run_pipeline(
                runner.build_state(
                    "Add pagination to list tasks",
                    scenario="pagination",
                    auto_approve=True,
                )
            )

            payload = json.loads(json.dumps(runner.inspect(result.run_id)))

            self.assertEqual(result.run_id, payload["state"]["run_id"])
            self.assertEqual(result.run_id, payload["run_record"]["run_id"])

    def test_resume_review_local_preserves_merged_files(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            target_repo = copy_toy_service(workspace)
            runner = process_runner(workspace, target_repo)
            state = runner.build_state(
                "Add pagination to list tasks",
                scenario="pagination",
                auto_approve=False,
            )
            awaiting = runner.run_pipeline(state)

            result = runner.resume_review(awaiting.run_id, approved=True, reason="approved")

            self.assertEqual("merged", result.status)
            self.assertIn("tests/test_service.py", result.merged_files)


if __name__ == "__main__":
    unittest.main()
