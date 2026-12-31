from __future__ import annotations

from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from pipeline.contracts import AcceptanceCriterion, AdequacyReport, EvidenceBundle, Impl, Plan, Spec, StaticReport, TestResults, compute_fingerprint


class ContractTests(unittest.TestCase):
    def test_contract_serialization_round_trip(self) -> None:
        spec = Spec(goal="demo", acceptance_criteria=[AcceptanceCriterion(id="AC-1", statement="ok", testable=True)])
        plan = Plan()
        impl = Impl(branch="ai/demo", commit_sha="abc", test_results=TestResults())
        evidence = EvidenceBundle(
            run_id="run-1",
            intent="demo",
            spec=spec,
            plan=plan,
            impl=impl,
            static_report=StaticReport(),
            adequacy=AdequacyReport(),
            risk_score=0.1,
            fingerprint="fp",
            trace_id="trace",
        )
        loaded = EvidenceBundle.model_validate_json(evidence.model_dump_json())
        self.assertEqual("run-1", loaded.run_id)
        self.assertEqual("demo", loaded.spec.goal)

    def test_compute_fingerprint_stable(self) -> None:
        self.assertEqual(compute_fingerprint("abc"), compute_fingerprint("abc"))
        self.assertNotEqual(compute_fingerprint("abc"), compute_fingerprint("def"))


if __name__ == "__main__":
    unittest.main()

