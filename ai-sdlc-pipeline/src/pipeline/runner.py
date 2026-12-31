from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import random
import time
from typing import Any, Callable

from langgraph.graph import END, START, StateGraph

from .artifacts import ArtifactStore
from .adapters import AdapterSet, default_adapters, github_adapters
from .assistance import is_transient_ci_failure
from .contracts import Gate, ReviewDecision, ReviewTicket, RunRecord, StageAttempt
from .policy import PolicyConfig, PolicyEngine
from .settings import Settings
from .state import PipelineState
from .stages import (
    AdequacyStage,
    AssembleStage,
    CIStage,
    ImplementStage,
    LearnStage,
    PlanStage,
    ReleaseStage,
    ReviewStage,
    SpecStage,
    StaticGateStage,
)


@dataclass(frozen=True)
class RuntimeServices:
    settings: Settings
    adapters: AdapterSet
    artifact_store: ArtifactStore
    policy_engine: PolicyEngine

    @property
    def llm(self):
        return self.adapters.llm

    @property
    def coding_agent(self):
        return self.adapters.coding_agent

    @property
    def repo(self):
        return self.adapters.repo

    @property
    def scanner(self):
        return self.adapters.scanner

    @property
    def review(self):
        return self.adapters.review

    @property
    def release(self):
        return self.adapters.release

    @property
    def ledger(self):
        return self.adapters.ledger


STAGE_SEQUENCE = [
    "spec",
    "plan",
    "implement",
    "static_gate",
    "adequacy",
    "assemble",
    "review",
    "ci",
    "release",
    "learn",
]

HUMAN_WAIT_FAILURE_CLASSES = {
    "spec": "spec_clarification",
    "review": "human_review",
}
HUMAN_WAIT_RESUME_HINTS = {
    "spec": "Run is awaiting specification clarification; use 'resume-spec --clarification ...'.",
    "review": "Run is awaiting human review; use 'resume-review' to approve or reject.",
}


def _build_langgraph(runner: "PipelineRunner"):
    """Build the actual pipeline control plane.

    The graph owns routing only.  Stage implementations remain responsible for
    generating and verifying artifacts; this keeps the workflow declarative
    without hiding SDLC business logic inside graph callbacks.
    """
    # LangGraph's public stubs currently infer `Never` for this Pydantic
    # state shape. Callback signatures below remain explicit, while the
    # third-party graph builder itself is treated as dynamically typed.
    graph: Any = StateGraph(PipelineState)
    graph.add_node("dispatch", runner.dispatch_node)
    graph.add_node("route", runner.route_node)
    graph.add_node("retry_wait", runner.retry_wait_node)
    graph.add_node("rework_implement", runner.rework_implement_node)
    graph.add_node("waiting", runner.waiting_node)
    for stage_name in STAGE_SEQUENCE:
        graph.add_node(stage_name, runner.stage_node(stage_name))
    graph.add_node("failed", runner.failed_node)
    graph.add_node("done", runner.done_node)

    graph.add_edge(START, "dispatch")
    graph.add_conditional_edges(
        "dispatch",
        runner.dispatch_stage,
        {name: name for name in STAGE_SEQUENCE} | {"failed": "failed"},
    )
    for stage_name in STAGE_SEQUENCE:
        graph.add_edge(stage_name, "route")
    graph.add_conditional_edges(
        "route",
        runner.route_after_stage,
        {
            **{name: name for name in STAGE_SEQUENCE},
            "retry_wait": "retry_wait",
            "rework_implement": "rework_implement",
            "waiting": "waiting",
            "failed": "failed",
            "done": "done",
        },
    )
    graph.add_edge("retry_wait", "dispatch")
    graph.add_edge("rework_implement", "dispatch")
    graph.add_edge("waiting", END)
    graph.add_edge("done", END)
    graph.add_edge("failed", END)
    return graph.compile()


class PipelineRunner:
    def __init__(
        self,
        workspace_root: Path,
        target_repo: Path,
        settings: Settings | None = None,
        adapters: AdapterSet | None = None,
    ) -> None:
        self.workspace_root = workspace_root
        self.target_repo = target_repo
        self.settings = settings or Settings.from_env()
        ledger_path = workspace_root / self.settings.ledger_path
        self.artifact_store = ArtifactStore(workspace_root / self.settings.artifacts_dir)
        self.policy_config = PolicyConfig.load(
            target_repo,
            self.settings.policy_path,
            self.settings.policy_version,
        )
        if self.policy_config.version != self.settings.policy_version:
            from dataclasses import replace

            self.settings = replace(self.settings, policy_version=self.policy_config.version)
        self.policy_engine = PolicyEngine(self.policy_config)
        if adapters is not None:
            self.adapters = adapters
        elif self.settings.mode == "github-pr":
            self.adapters = github_adapters(
                workspace_root=workspace_root,
                ledger_path=ledger_path,
                settings=self.settings,
            )
        else:
            self.adapters = default_adapters(
                workspace_root=workspace_root,
                ledger_path=ledger_path,
                settings=self.settings,
            )
        self.services = RuntimeServices(
            settings=self.settings,
            adapters=self.adapters,
            artifact_store=self.artifact_store,
            policy_engine=self.policy_engine,
        )
        self._stage_cache = {
            "spec": SpecStage(self.services),
            "plan": PlanStage(self.services),
            "implement": ImplementStage(self.services),
            "static_gate": StaticGateStage(self.services),
            "adequacy": AdequacyStage(self.services),
            "assemble": AssembleStage(self.services),
            "review": ReviewStage(self.services),
            "ci": CIStage(self.services),
            "release": ReleaseStage(self.services),
            "learn": LearnStage(self.services),
        }
        self.graph = _build_langgraph(self)

    def build_state(
        self,
        intent: str,
        run_id: str | None = None,
        scenario: str | None = None,
        auto_approve: bool = False,
    ) -> PipelineState:
        if run_id is None:
            import uuid

            run_id = uuid.uuid4().hex[:12]
        self.services.scanner.preflight()
        sandbox = self.services.repo.create_sandbox(self.target_repo, run_id)
        index = self.services.repo.build_index(self.target_repo)
        return PipelineState(
            intent=intent,
            target_repo=str(self.target_repo),
            run_id=run_id,
            scenario=scenario,
            index=index,
            sandbox_path=str(sandbox),
            sandbox_isolation=self.settings.effective_sandbox_isolation(),
            trace_id=run_id,
            auto_approve=auto_approve,
        )

    def _stage(self, name: str):
        return self._stage_cache[name]

    @staticmethod
    def _as_state(value: PipelineState | dict[str, Any]) -> PipelineState:
        return value if isinstance(value, PipelineState) else PipelineState.model_validate(value)

    @staticmethod
    def _graph_update(state: PipelineState) -> dict[str, Any]:
        # Returning the full typed state makes all graph writes explicit and
        # keeps Pydantic validation at the graph boundary.
        return state.model_dump(mode="python")

    def stage_node(self, name: str) -> Callable[[PipelineState], dict[str, Any]]:
        stage = self._stage(name)

        def node(raw_state: PipelineState) -> dict[str, Any]:
            state = self._as_state(raw_state)
            # Record the execution boundary before invoking an adapter. If the
            # process dies mid-node, a later retry starts from this stage rather
            # than treating the previous node as the latest checkpoint.
            self.persist_checkpoint(
                state.model_copy(update={"current_stage": name, "status": "running"})
            )
            attempts = dict(state.attempts)
            attempts[name] = attempts.get(name, 0) + 1
            attempt = attempts[name]
            started = time.perf_counter()

            try:
                result = stage.run(state)
                update: dict[str, Any] = {
                    "attempts": attempts,
                    "last_gate": result.gate,
                    "current_stage": name,
                    "last_feedback": result.feedback,
                    "retry_class": None,
                    "retry_delay_seconds": None,
                    "per_stage_timing": {
                        **state.per_stage_timing,
                        name: result.duration_s or 0.0,
                    },
                }
                if result.artifact is not None:
                    update[stage.artifact_field] = result.artifact
                if name == "implement" and result.artifact is not None:
                    update["patch_proposal"] = result.artifact.patch_proposal

                next_state = state.model_copy(update=update)
                next_state = self._capture_stage_artifacts(name, result, next_state)
                policy_rejected = False
                if name == "implement":
                    next_state, policy_rejected = self._evaluate_policy_after_implement(next_state)
                    if policy_rejected:
                        next_state = next_state.model_copy(update={"last_gate": Gate.REJECTED})

                if name == "assemble" and next_state.evidence is not None:
                    self.services.ledger.save_review(
                        next_state.run_id,
                        next_state.evidence,
                        next_state.evidence.fingerprint,
                    )
                if name == "review" and next_state.review_ticket is not None:
                    next_state = self._attach_review_metadata(next_state)
                    if next_state.evidence is not None:
                        self.services.ledger.save_review(
                            next_state.run_id,
                            next_state.evidence,
                            next_state.evidence.fingerprint,
                        )
                    self.services.ledger.save_review_ticket(
                        next_state.run_id,
                        next_state.review_ticket,
                    )

                effective_gate = Gate.REJECTED if policy_rejected else result.gate
                route, failure_class = self._route_for_result(
                    name,
                    effective_gate,
                    attempt,
                    next_state,
                    policy_rejected=policy_rejected,
                )
                outcome = (
                    "waiting"
                    if effective_gate is Gate.NEEDS_HUMAN and route == "wait_human"
                    else "rejected"
                    if effective_gate is Gate.REJECTED
                    else "passed"
                )
                next_state = self._record_attempt(
                    next_state,
                    stage=name,
                    attempt=attempt,
                    outcome=outcome,
                    route=route,
                    feedback=next_state.last_feedback,
                    failure_class=failure_class,
                    duration_s=result.duration_s,
                )
            except Exception as exc:  # noqa: BLE001 - classify graph-node failures durably.
                feedback = f"{type(exc).__name__}: {exc}"
                retryable = self._is_retryable_exception(exc)
                route = (
                    "retry_current"
                    if retryable and attempt < self.settings.max_attempts_for(name)
                    else "fail"
                )
                failure_class = "transient_exception" if retryable else "fatal_exception"
                next_state = state.model_copy(
                    update={
                        "attempts": attempts,
                        "current_stage": name,
                        "last_gate": Gate.REJECTED,
                        "last_feedback": feedback,
                        "retry_class": failure_class,
                        "per_stage_timing": {
                            **state.per_stage_timing,
                            name: round(time.perf_counter() - started, 3),
                        },
                    }
                )
                next_state = self._record_attempt(
                    next_state,
                    stage=name,
                    attempt=attempt,
                    outcome="exception",
                    route=route,
                    feedback=feedback,
                    failure_class=failure_class,
                    duration_s=next_state.per_stage_timing[name],
                )

            if route == "retry_current":
                delay = self._retry_delay(attempt)
                next_state = next_state.model_copy(update={"retry_delay_seconds": delay})
            next_state = next_state.model_copy(update={"next_action": route})
            self.persist_checkpoint(next_state)
            return self._graph_update(next_state)

        return node

    def dispatch_node(self, state: PipelineState) -> dict[str, Any]:
        return {}

    def dispatch_stage(self, raw_state: PipelineState) -> str:
        state = self._as_state(raw_state)
        return state.current_stage if state.current_stage in self._stage_cache else "failed"

    def route_node(self, state: PipelineState) -> dict[str, Any]:
        return {}

    def route_after_stage(self, raw_state: PipelineState) -> str:
        state = self._as_state(raw_state)
        if state.next_action == "advance":
            try:
                index = STAGE_SEQUENCE.index(state.current_stage)
            except ValueError:
                return "failed"
            return STAGE_SEQUENCE[index + 1] if index + 1 < len(STAGE_SEQUENCE) else "done"
        if state.next_action == "retry_current":
            return "retry_wait"
        if state.next_action == "rework_implement":
            return "rework_implement"
        if state.next_action == "wait_human":
            return "waiting"
        return "failed"

    def retry_wait_node(self, raw_state: PipelineState) -> dict[str, Any]:
        state = self._as_state(raw_state)
        delay = state.retry_delay_seconds or 0.0
        if delay:
            time.sleep(delay)
        state = state.model_copy(update={"retry_delay_seconds": None, "next_action": "advance"})
        self.persist_checkpoint(state)
        return self._graph_update(state)

    def rework_implement_node(self, raw_state: PipelineState) -> dict[str, Any]:
        state = self._invalidate_from(self._as_state(raw_state), "implement")
        state = state.model_copy(
            update={"current_stage": "implement", "next_action": "advance", "status": "running"}
        )
        self.persist_checkpoint(state)
        return self._graph_update(state)

    def waiting_node(self, raw_state: PipelineState) -> dict[str, Any]:
        state = self._as_state(raw_state).model_copy(update={"status": "awaiting_human"})
        self.persist_checkpoint(state)
        return self._graph_update(state)

    def done_node(self, raw_state: PipelineState) -> dict[str, Any]:
        state = self._as_state(raw_state)
        if state.review_decision and state.review_decision.approved:
            if self.settings.mode == "github-pr":
                state = state.model_copy(
                    update={"status": "ready_to_merge", "current_stage": "done"}
                )
            else:
                self._merge_if_needed(state)
                state = state.model_copy(update={"status": "merged", "current_stage": "done"})
        elif state.release_plan is not None:
            state = state.model_copy(update={"status": "released", "current_stage": "done"})
        else:
            state = state.model_copy(update={"status": "failed", "current_stage": "failed"})
        self.persist_checkpoint(state)
        self._persist_run(state)
        return self._graph_update(state)

    def failed_node(self, raw_state: PipelineState) -> dict[str, Any]:
        state = self._as_state(raw_state).model_copy(
            update={"status": "failed", "current_stage": "failed"}
        )
        self.persist_checkpoint(state)
        return self._graph_update(state)

    def run_pipeline(self, state: PipelineState) -> PipelineState:
        return self._invoke_graph(state)

    def resume_spec(self, run_id: str, clarification: str) -> PipelineState:
        """Answer a model-raised requirement question and regenerate the spec.

        A clarification is intentionally not treated as an approval.  It
        invalidates the candidate spec and every downstream artifact, then
        re-enters the normal generated -> verified spec gate.
        """

        response = clarification.strip()
        if not response:
            raise ValueError("Specification clarification cannot be empty.")
        state = self._require_human_wait(run_id, "spec")

        state = self._invalidate_from(state, "spec", reset_attempts=True)
        state = state.model_copy(
            update={
                "spec_clarifications": [*state.spec_clarifications, response],
                "current_stage": "spec",
                "status": "running",
                "last_feedback": None,
                "retry_class": None,
                "retry_delay_seconds": None,
                "next_action": "advance",
            }
        )
        return self._invoke_graph(state)

    def resume_review(
        self,
        run_id: str,
        approved: bool,
        reason: str | None = None,
    ) -> PipelineState:
        state = self._require_human_wait(run_id, "review")
        if state.evidence is None:
            raise ValueError("Run has no evidence bundle to review.")
        evidence = state.evidence
        review = self.adapters.ledger.load_review(run_id)
        if review is not None and review["fingerprint"] != evidence.fingerprint:
            raise ValueError("Stale review fingerprint.")
        if state.review_ticket is None and review is not None and review.get("ticket_json"):
            state.review_ticket = ReviewTicket.model_validate_json(review["ticket_json"])
        if state.review_ticket is None:
            raise ValueError("Run has no review ticket to resolve.")
        ticket = self.adapters.review.resolve_ticket(
            state.review_ticket,
            approved=approved,
            reason=reason,
        )
        state.review_ticket = ticket
        state = self._attach_review_metadata(state)
        if state.evidence is not None:
            self.adapters.ledger.save_review(
                state.run_id,
                state.evidence,
                state.evidence.fingerprint,
            )
        self.adapters.ledger.resolve_review(
            run_id,
            approved=bool(ticket.approved),
            reason=ticket.reason,
        )
        self.adapters.ledger.save_review_ticket(run_id, ticket)
        state.auto_approve = bool(ticket.approved)
        state.last_feedback = reason or ("approve" if approved else "reject")
        if ticket.approved:
            state.review_decision = ReviewDecision(
                approved=True,
                fingerprint=evidence.fingerprint,
                reason=ticket.reason,
            )
            state = state.model_copy(
                update={
                    "current_stage": "ci",
                    "status": "running",
                    "next_action": "advance",
                    "retry_class": None,
                    "retry_delay_seconds": None,
                }
            )
            state = self._invoke_graph(state)
        else:
            state.status = "rejected"
            self.persist_checkpoint(state)
        return state

    def retry_stage(self, run_id: str, stage: str, reason: str | None = None) -> PipelineState:
        """Explicitly re-run one stage and all of its downstream dependencies.

        The operation is deliberately not a raw call to ``Stage.run``: it
        invalidates stale evidence and approvals before re-entering the graph.
        """
        if stage not in self._stage_cache:
            expected = ", ".join(STAGE_SEQUENCE)
            raise ValueError(f"Unknown stage: {stage}. Expected one of: {expected}")
        state = self._load_state(run_id)
        if state.status == "merged":
            raise ValueError("Cannot retry a merged run; start a new run instead.")
        self._restore_sandbox(state)
        reusable_review_ticket = None
        if (
            stage == "review"
            and state.evidence is not None
            and state.review_ticket is not None
            and state.review_ticket.fingerprint == state.evidence.fingerprint
        ):
            reusable_review_ticket = state.review_ticket.model_copy(
                update={"approved": None, "reason": None}
            )
        state = self._invalidate_from(state, stage, reset_attempts=True)
        update: dict[str, Any] = {
            "current_stage": stage,
            "status": "running",
            "last_feedback": reason or state.last_feedback,
            "retry_class": "manual_retry",
            "retry_delay_seconds": None,
            "next_action": "advance",
        }
        if reusable_review_ticket is not None:
            update["review_ticket"] = reusable_review_ticket
        state = state.model_copy(update=update)
        return self._invoke_graph(state)

    def resume_run(self, run_id: str) -> PipelineState:
        """Resume an interrupted run from its last persisted checkpoint.

        A process crash leaves the ledger checkpoint at the stage that was
        executing (``status='running'``). Re-entering the graph at that stage
        re-runs it idempotently and continues forward; the attempt counter is
        preserved so the stage's retry budget still applies. Terminal runs are
        returned untouched; human-blocked runs instead require the explicit
        ``resume-spec`` or ``resume-review`` path, so a plain resume can never
        mistake clarification or approval for an interruption.
        """
        state = self._load_state(run_id)
        # Terminal runs are returned untouched; a ``failed`` run is a completed
        # outcome, not an interruption, so it is routed to ``retry-stage`` rather
        # than silently re-executed here.
        if state.status in {"merged", "released", "ready_to_merge", "rejected", "failed"}:
            return state
        if state.status == "awaiting_human":
            hint = HUMAN_WAIT_RESUME_HINTS.get(state.current_stage)
            raise ValueError(hint or f"Run is awaiting human input at {state.current_stage!r}.")
        if state.current_stage not in self._stage_cache:
            raise ValueError(
                f"Run has no resumable stage (current_stage={state.current_stage!r})."
            )
        self._restore_sandbox(state)
        state = state.model_copy(
            update={
                "status": "running",
                "next_action": "advance",
                "retry_class": None,
                "retry_delay_seconds": None,
            }
        )
        return self._invoke_graph(state)

    def _load_state(self, run_id: str) -> PipelineState:
        state = self.adapters.ledger.load_state(run_id)
        if state is None:
            raise ValueError(f"Unknown run_id: {run_id}")
        return state

    def _require_human_wait(self, run_id: str, stage: str) -> PipelineState:
        state = self._load_state(run_id)
        if stage not in HUMAN_WAIT_FAILURE_CLASSES:
            raise ValueError(f"Stage {stage!r} is not a human-wait stage.")
        if state.status != "awaiting_human" or state.current_stage != stage:
            raise ValueError(f"Run is not awaiting human input at {stage!r}.")
        self._restore_sandbox(state)
        return state

    def _restore_sandbox(self, state: PipelineState) -> None:
        if not state.sandbox_path:
            if self.settings.mode == "github-pr":
                raise ValueError(f"Run {state.run_id} has no GitHub worktree to restore.")
            return
        self.services.repo.restore_sandbox(
            Path(state.sandbox_path),
            self.target_repo,
            state.run_id,
            branch=state.impl.branch if state.impl is not None else None,
            commit_sha=state.impl.commit_sha if state.impl is not None else None,
        )

    def _invoke_graph(self, state: PipelineState) -> PipelineState:
        # The ledger is persisted by every stateful graph node.  The larger
        # recursion limit accounts for router/backoff nodes and bounded rework
        # loops; LangGraph's default is intentionally too small for this SDLC
        # workflow when quality gates send control back to implementation.
        self.persist_checkpoint(state)
        output = self.graph.invoke(
            state.model_dump(mode="python"),
            config={
                "recursion_limit": max(
                    100,
                    len(STAGE_SEQUENCE) * (self.settings.max_attempts + 3) * 3,
                )
            },
        )
        final_state = PipelineState.model_validate(output)
        self.persist_checkpoint(final_state)
        self._persist_run(final_state)
        self._maybe_cleanup_sandbox(final_state)
        return final_state

    def _route_for_result(
        self,
        stage: str,
        gate: Gate,
        attempt: int,
        state: PipelineState,
        *,
        policy_rejected: bool,
    ) -> tuple[str, str | None]:
        if gate is Gate.AUTO_PASS:
            return "advance", None
        if gate is Gate.NEEDS_HUMAN:
            failure_class = HUMAN_WAIT_FAILURE_CLASSES.get(stage)
            if failure_class is not None:
                return "wait_human", failure_class
            return "advance", None

        # A human-review rejection and an exhausted repair loop require a new
        # decision or intent; silently retrying either would be unsafe.
        if stage == "review":
            return "fail", "review_rejected"
        if attempt >= self.settings.max_attempts_for(stage):
            return "fail", "retry_budget_exhausted"
        if policy_rejected:
            return "retry_current", "policy_rejected"
        if stage == "implement":
            return "fail", self._implement_failure_class(state)
        if stage in {"static_gate", "adequacy"}:
            return "rework_implement", "quality_gate_rejected"
        if stage == "ci":
            if state.ci_report is not None and is_transient_ci_failure(state.ci_report):
                return "retry_current", "transient_ci_failure"
            return "rework_implement", "ci_quality_failure"
        return "retry_current", "verifier_rejected"

    @staticmethod
    def _implement_failure_class(state: PipelineState) -> str:
        """Name why implementation is blocked instead of always blaming the budget.

        A diff that never applied and a suite that ran and failed need different
        operator responses, so they must not share one failure class.
        """
        failure = state.impl.failure if state.impl is not None else None
        return failure.kind if failure is not None else "repair_budget_exhausted"

    @staticmethod
    def _is_retryable_exception(exc: Exception) -> bool:
        explicit = getattr(exc, "retryable", None)
        if explicit is not None:
            return bool(explicit)
        return isinstance(exc, (ConnectionError, TimeoutError))

    def _record_attempt(
        self,
        state: PipelineState,
        *,
        stage: str,
        attempt: int,
        outcome: str,
        route: str,
        feedback: str | None,
        failure_class: str | None,
        duration_s: float | None,
    ) -> PipelineState:
        record = StageAttempt(
            stage=stage,
            attempt=attempt,
            outcome=outcome,  # type: ignore[arg-type]
            route=route,  # type: ignore[arg-type]
            feedback=feedback,
            failure_class=failure_class,
            duration_s=duration_s,
        )
        return state.model_copy(
            update={
                "execution_history": [*state.execution_history, record],
                "retry_class": failure_class,
            }
        )

    def _retry_delay(self, attempt: int) -> float:
        delay = self.settings.retry_delay_for(attempt)
        jitter = self.settings.retry_jitter_seconds
        return delay + random.uniform(0.0, jitter) if jitter > 0 else delay

    def _invalidate_from(
        self,
        state: PipelineState,
        stage: str,
        *,
        reset_attempts: bool = False,
    ) -> PipelineState:
        """Drop derived state that is no longer valid after a re-entry point."""
        invalidated_fields = {
            "spec": [
                "spec",
                "plan",
                "patch_proposal",
                "impl",
                "static_report",
                "adequacy",
                "evidence",
                "policy_decision",
                "review_ticket",
                "review_decision",
                "ci_report",
                "release_plan",
                "learning_report",
                "repair_briefs",
            ],
            "plan": [
                "plan",
                "patch_proposal",
                "impl",
                "static_report",
                "adequacy",
                "evidence",
                "policy_decision",
                "review_ticket",
                "review_decision",
                "ci_report",
                "release_plan",
                "learning_report",
                "repair_briefs",
            ],
            "implement": [
                "patch_proposal",
                "impl",
                "static_report",
                "adequacy",
                "evidence",
                "policy_decision",
                "review_ticket",
                "review_decision",
                "ci_report",
                "release_plan",
                "learning_report",
                "repair_briefs",
            ],
            "static_gate": [
                "static_report",
                "adequacy",
                "evidence",
                "review_ticket",
                "review_decision",
                "ci_report",
                "release_plan",
                "learning_report",
                "repair_briefs",
            ],
            "adequacy": [
                "adequacy",
                "evidence",
                "review_ticket",
                "review_decision",
                "ci_report",
                "release_plan",
                "learning_report",
                "repair_briefs",
            ],
            "assemble": [
                "evidence",
                "review_ticket",
                "review_decision",
                "ci_report",
                "release_plan",
                "learning_report",
            ],
            "review": [
                "review_ticket",
                "review_decision",
                "ci_report",
                "release_plan",
                "learning_report",
            ],
            "ci": ["ci_report", "release_plan", "learning_report", "repair_briefs"],
            "release": ["release_plan", "learning_report"],
            "learn": ["learning_report"],
        }
        update: dict[str, Any] = {field: None for field in invalidated_fields[stage]}
        # Pydantic collection fields must be reset to their empty collection,
        # not None, when upstream artifacts invalidate their advisory history.
        if "repair_briefs" in invalidated_fields[stage]:
            update["repair_briefs"] = []
        if stage in {"spec", "plan", "implement"}:
            update["merged_files"] = []
        if reset_attempts:
            start = STAGE_SEQUENCE.index(stage)
            update["attempts"] = {
                name: count
                for name, count in state.attempts.items()
                if name not in STAGE_SEQUENCE or STAGE_SEQUENCE.index(name) < start
            }
        review_invalidated = any(
            field in invalidated_fields[stage]
            for field in ("evidence", "review_ticket", "review_decision")
        )
        if review_invalidated:
            self.services.ledger.clear_review(state.run_id)
        return state.model_copy(update=update)

    def _attach_review_metadata(self, state: PipelineState) -> PipelineState:
        if state.evidence is None or state.review_ticket is None:
            return state
        metadata = self._review_ticket_metadata(state.review_ticket)
        if not metadata:
            return state
        evidence = state.evidence.model_copy(
            update={"review_metadata": {**state.evidence.review_metadata, **metadata}}
        )
        return state.model_copy(update={"evidence": evidence})

    def _review_ticket_metadata(self, ticket: ReviewTicket) -> dict[str, Any]:
        metadata = {
            "provider": ticket.provider,
            "repo": ticket.repo,
            "pr_number": ticket.pr_number,
            "pr_url": ticket.pr_url,
            "base_ref": ticket.base_ref,
            "head_ref": ticket.head_ref,
            "head_sha": ticket.head_sha,
        }
        return {key: value for key, value in metadata.items() if value is not None}

    def _capture_stage_artifacts(
        self,
        name: str,
        result: Any,
        state: PipelineState,
    ) -> PipelineState:
        manifest = state.artifact_manifest
        if result.artifact is not None:
            manifest = self.artifact_store.write_json(
                state.run_id,
                f"{name}.json",
                result.artifact,
                manifest,
            )
        if name == "implement" and state.impl is not None and state.impl.diff:
            manifest = self.artifact_store.write_text(
                state.run_id,
                "diff.patch",
                state.impl.diff,
                "patch",
                manifest,
            )
        if name in {"static_gate", "adequacy", "ci"}:
            # Always snapshot the current list, including an empty list after
            # rework invalidation. This replaces the prior attempt's artifact
            # and prevents stale advisory text from entering final evidence.
            manifest = self.artifact_store.write_json(
                state.run_id,
                "repair-briefs.json",
                [brief.model_dump(mode="json") for brief in state.repair_briefs],
                manifest,
            )
        if (
            name == "review"
            and state.review_ticket is not None
            and state.review_ticket.assistant_report is not None
        ):
            manifest = self.artifact_store.write_json(
                state.run_id,
                "review-assistant.json",
                state.review_ticket.assistant_report,
                manifest,
            )
        llm_calls = list(state.llm_calls)
        adapter_calls = getattr(self.adapters.llm, "call_records", None)
        if adapter_calls:
            llm_calls = list(adapter_calls)
            manifest = self.artifact_store.write_json(
                state.run_id,
                "llm-calls.json",
                [call.model_dump(mode="json") for call in llm_calls],
                manifest,
            )
        if manifest is not None:
            self.services.ledger.save_artifact_manifest(state.run_id, manifest)
            return state.model_copy(update={"artifact_manifest": manifest, "llm_calls": llm_calls})
        return state.model_copy(update={"llm_calls": llm_calls})

    def _evaluate_policy_after_implement(self, state: PipelineState) -> tuple[PipelineState, bool]:
        if state.impl is None or state.impl.patch_proposal is None:
            return state, False
        decision = self.policy_engine.evaluate_patch(state.impl.patch_proposal)
        manifest = self.artifact_store.write_json(
            state.run_id,
            "policy-decision.json",
            decision,
            state.artifact_manifest,
        )
        self.services.ledger.save_artifact_manifest(state.run_id, manifest)
        update: dict[str, Any] = {
            "policy_decision": decision,
            "artifact_manifest": manifest,
        }
        if not decision.allowed:
            # Policy violations are the actionable reason for the next patch, but
            # a failing implementation attempt still has to explain itself.
            violations = "; ".join(decision.violations)
            update["last_feedback"] = (
                f"{violations} | {state.last_feedback}" if state.last_feedback else violations
            )
        # An allowed patch says nothing about the stage verdict: clearing the
        # feedback here would erase the implement rejection that is about to be
        # routed and recorded, leaving a failed run with no reason anywhere.
        state = state.model_copy(update=update)
        return state, not decision.allowed

    def _merge_if_needed(self, state: PipelineState) -> None:
        if state.review_decision is None or not state.review_decision.approved:
            return
        if self.settings.mode == "github-pr":
            return
        sandbox = Path(state.sandbox_path) if state.sandbox_path else self.target_repo
        merged_files = self.services.repo.merge_sandbox(sandbox, self.target_repo)
        state.merged_files = merged_files
        record = RunRecord(
            run_id=state.run_id,
            intent=state.intent,
            outcome="merged",
            per_stage_timing=state.per_stage_timing,
            evidence_path=str(self.services.ledger.path),
            model=self.settings.active_model,
            prompt_version=self.settings.prompt_version,
            token_usage=_token_usage(state),
            attempts=state.attempts,
            failure_reasons=self._failure_reasons(state, shipped=True),
            sandbox_isolation=state.sandbox_isolation,
        )
        self.services.ledger.save_run_record(record)
        if state.evidence is not None:
            self.services.ledger.save_review(
                state.run_id,
                state.evidence,
                state.evidence.fingerprint,
            )

    def _persist_run(self, state: PipelineState) -> None:
        # Terminal failures are recorded too: a blocked run without a run record
        # has no durable reason, model or token accounting, so every reader
        # (CLI, console, bench) can only report that it stopped, not why.
        if state.status not in {"merged", "ready_to_merge", "failed", "rejected"}:
            return
        record = RunRecord(
            run_id=state.run_id,
            intent=state.intent,
            outcome=state.status,
            per_stage_timing=state.per_stage_timing,
            evidence_path=str(self.services.ledger.path),
            model=self.settings.active_model,
            prompt_version=self.settings.prompt_version,
            token_usage=_token_usage(state),
            attempts=state.attempts,
            failure_reasons=self._failure_reasons(
                state, shipped=state.status in {"merged", "ready_to_merge"}
            ),
            sandbox_isolation=state.sandbox_isolation,
        )
        self.services.ledger.save_run_record(record)

    @staticmethod
    def _failure_reasons(state: PipelineState, *, shipped: bool) -> list[str]:
        """Explain a terminal run from the durable state.

        ``last_feedback`` is the current stage verdict; when a stage recorded a
        verdict without feedback (an exhausted budget, for example) the blocking
        attempt in ``execution_history`` still names the failure class. A run
        that shipped has no failure to report: its ``last_feedback`` is the
        review reason, which must not be replayed as a failure.
        """
        if shipped:
            return []
        if state.last_feedback:
            return [state.last_feedback]
        for attempt in reversed(state.execution_history):
            if attempt.outcome in {"rejected", "exception"}:
                detail = attempt.feedback or attempt.failure_class
                if detail:
                    return [f"{attempt.stage}: {detail}"]
        return []

    def _maybe_cleanup_sandbox(self, state: PipelineState) -> None:
        if self.settings.sandbox_keep or not state.sandbox_path:
            return
        # Keep failed sandboxes intact so a later ``retry-stage`` can inspect
        # and repair the same working tree. Successful local runs remain safe
        # to clean up automatically.
        if state.status not in {"merged", "released"}:
            return
        import shutil

        shutil.rmtree(state.sandbox_path, ignore_errors=True)

    def persist_checkpoint(self, state: PipelineState) -> None:
        self.services.ledger.save_state(state)

    def status(self, run_id: str) -> PipelineState | None:
        return self.services.ledger.load_state(run_id)

    def inspect(self, run_id: str) -> dict[str, Any]:
        state = self.services.ledger.load_state(run_id)
        review = self.services.ledger.load_review(run_id)
        record = self.services.ledger.load_run_record(run_id)
        return {
            "state": state.model_dump(mode="json") if state else None,
            "review": review,
            "run_record": record.model_dump(mode="json") if record else None,
            "artifact_manifest": self.services.ledger.load_artifact_manifest(run_id),
        }


def _token_usage(state: PipelineState) -> dict[str, int]:
    totals = {"input_tokens": 0, "output_tokens": 0, "total_tokens": 0}
    for call in state.llm_calls:
        if call.input_tokens:
            totals["input_tokens"] += call.input_tokens
        if call.output_tokens:
            totals["output_tokens"] += call.output_tokens
        if call.total_tokens:
            totals["total_tokens"] += call.total_tokens
    return {key: value for key, value in totals.items() if value}


def build_graph(
    workspace_root: Path,
    target_repo: Path,
    settings: Settings | None = None,
    adapters: AdapterSet | None = None,
):
    return PipelineRunner(
        workspace_root=workspace_root,
        target_repo=target_repo,
        settings=settings,
        adapters=adapters,
    ).graph


def run_pipeline(
    intent: str,
    workspace_root: Path,
    target_repo: Path,
    scenario: str | None = None,
    run_id: str | None = None,
    settings: Settings | None = None,
    adapters: AdapterSet | None = None,
) -> PipelineState:
    runner = PipelineRunner(
        workspace_root=workspace_root,
        target_repo=target_repo,
        settings=settings,
        adapters=adapters,
    )
    state = runner.build_state(intent=intent, run_id=run_id, scenario=scenario)
    return runner.run_pipeline(state)
