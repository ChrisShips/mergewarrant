from __future__ import annotations

import hashlib

from ..contracts import EvidenceBundle, Gate, StageResult, compute_evidence_fingerprint
from ..state import PipelineState
from .base import Stage


class AssembleStage(Stage[EvidenceBundle]):
    name = "assemble"
    artifact_field = "evidence"

    def generate(self, state: PipelineState) -> EvidenceBundle:
        assert state.spec is not None
        assert state.plan is not None
        assert state.impl is not None
        assert state.static_report is not None
        assert state.adequacy is not None
        trace_id = state.trace_id or state.run_id
        evidence_material = "|".join(
            [
                state.impl.diff,
                state.policy_decision.model_dump_json() if state.policy_decision else "",
                state.artifact_manifest.model_dump_json() if state.artifact_manifest else "",
            ]
        )
        evidence_sha = hashlib.sha256(evidence_material.encode("utf-8")).hexdigest()
        fingerprint = compute_evidence_fingerprint(
            state.impl.commit_sha or trace_id,
            self.services.settings.policy_version,
            evidence_sha,
        )
        risk = self.services.llm.summarize_risk(state.spec, state.plan, state.static_report, state.adequacy)
        bundle = EvidenceBundle(
            run_id=state.run_id,
            intent=state.intent,
            spec=state.spec,
            plan=state.plan,
            impl=state.impl,
            static_report=state.static_report,
            adequacy=state.adequacy,
            ci_report=state.ci_report,
            release_plan=state.release_plan,
            risk_score=risk,
            fingerprint=fingerprint,
            trace_id=trace_id,
            policy_version=self.services.settings.policy_version,
            policy_decision=state.policy_decision,
            artifact_manifest=state.artifact_manifest,
            llm_calls=state.llm_calls,
            repair_briefs=state.repair_briefs,
            sandbox_isolation=state.sandbox_isolation,
        )
        return bundle

    def verify(self, artifact: EvidenceBundle, state: PipelineState) -> StageResult[EvidenceBundle]:
        if artifact.fingerprint:
            return StageResult(ok=True, artifact=artifact, gate=Gate.NEEDS_HUMAN)
        return StageResult(
            ok=False,
            artifact=artifact,
            gate=Gate.REJECTED,
            feedback="Evidence bundle missing fingerprint.",
        )
