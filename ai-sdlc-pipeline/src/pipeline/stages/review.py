from __future__ import annotations

from ..assistance import guarded_review_assistant_report
from ..contracts import Gate, ReviewDecision, StageResult
from ..state import PipelineState
from .base import Stage


class ReviewStage(Stage[ReviewDecision]):
    name = "review"
    artifact_field = "review_decision"

    def generate(self, state: PipelineState) -> ReviewDecision:
        assert state.evidence is not None
        if (
            state.review_ticket is not None
            and state.review_ticket.fingerprint == state.evidence.fingerprint
        ):
            ticket = state.review_ticket
            return ReviewDecision(
                approved=False,
                fingerprint=ticket.fingerprint,
                reason="pending-human-review",
            )

        ticket = self.services.review.create_ticket(state.evidence)
        report = guarded_review_assistant_report(state.evidence, self.services.llm)
        if report is not None:
            ticket = self.services.review.attach_assistant_report(ticket, report)
        state.review_ticket = ticket
        return ReviewDecision(approved=False, fingerprint=ticket.fingerprint, reason="pending-human-review")

    def verify(self, artifact: ReviewDecision, state: PipelineState) -> StageResult[ReviewDecision]:
        assert state.evidence is not None
        ticket = state.review_ticket or self.services.review.create_ticket(state.evidence)
        if artifact.fingerprint != state.evidence.fingerprint:
            return StageResult(
                ok=False,
                artifact=artifact,
                gate=Gate.REJECTED,
                feedback="Stale fingerprint rejected.",
            )
        if state.auto_approve and self.services.settings.mode != "github-pr":
            self.services.review.resolve_ticket(ticket, approved=True, reason="auto-approved")
            decision = ReviewDecision(approved=True, fingerprint=ticket.fingerprint, reason="auto-approved")
            return StageResult(ok=True, artifact=decision, gate=Gate.AUTO_PASS, feedback=decision.reason)
        return StageResult(
            ok=False,
            artifact=artifact,
            gate=Gate.NEEDS_HUMAN,
            feedback="Awaiting human review.",
        )
