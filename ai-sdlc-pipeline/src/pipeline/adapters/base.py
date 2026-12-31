from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from ..contracts import (
    AdequacyReport,
    CIReport,
    EvidenceBundle,
    Impl,
    IndexEntry,
    LearningReport,
    Plan,
    PatchProposal,
    QualityGateStage,
    QualityRepairBrief,
    ReleasePlan,
    ReviewAssistantReport,
    ReviewTicket,
    Spec,
    StaticReport,
    TestResults,
)


class LLMAdapter(ABC):
    @abstractmethod
    def generate_spec(
        self,
        intent: str,
        feedback: str | None = None,
        index: list[IndexEntry] | None = None,
        scenario: str | None = None,
        retrieved: dict[str, str] | None = None,
    ) -> Spec:
        raise NotImplementedError

    @abstractmethod
    def generate_plan(self, intent: str, spec: Spec, index: list[IndexEntry], feedback: str | None = None) -> Plan:
        raise NotImplementedError

    @abstractmethod
    def summarize_risk(self, spec: Spec, plan: Plan, static_report: StaticReport, adequacy: AdequacyReport) -> float:
        raise NotImplementedError

    @abstractmethod
    def generate_release_plan(self, evidence: EvidenceBundle) -> ReleasePlan:
        raise NotImplementedError

    @abstractmethod
    def generate_learning_report(self, evidence: EvidenceBundle) -> LearningReport:
        raise NotImplementedError

    @abstractmethod
    def generate_repair_brief(
        self,
        *,
        stage: QualityGateStage,
        attempt: int,
        source_fingerprint: str,
        intent: str,
        spec: Spec,
        plan: Plan,
        deterministic_feedback: str,
        evidence_items: list[dict[str, str]],
    ) -> QualityRepairBrief:
        """Explain a failed deterministic gate without changing its verdict."""
        raise NotImplementedError

    @abstractmethod
    def generate_review_assistant_report(self, evidence: EvidenceBundle) -> ReviewAssistantReport:
        """Produce a grounded reading aid; never a review decision."""
        raise NotImplementedError


class CodingAgentAdapter(ABC):
    @abstractmethod
    def propose_patch(
        self,
        sandbox_path: Path,
        intent: str,
        spec: Spec,
        plan: Plan,
        feedback: str | None = None,
        retrieved: dict[str, str] | None = None,
    ) -> PatchProposal:
        raise NotImplementedError


class RepoAdapter(ABC):
    @abstractmethod
    def build_index(self, repo_path: Path) -> list[IndexEntry]:
        raise NotImplementedError

    @abstractmethod
    def create_sandbox(self, repo_path: Path, run_id: str) -> Path:
        raise NotImplementedError

    @abstractmethod
    def restore_sandbox(
        self,
        sandbox_path: Path,
        target_repo: Path,
        run_id: str,
        branch: str | None = None,
        commit_sha: str | None = None,
    ) -> None:
        """Reattach an existing sandbox after the orchestrator process restarts."""

        raise NotImplementedError

    @abstractmethod
    def capture_repair_base(self, sandbox_path: Path) -> str:
        """Capture the exact repository state every repair attempt starts from."""

        raise NotImplementedError

    @abstractmethod
    def restore_repair_base(self, sandbox_path: Path, token: str) -> None:
        """Restore a captured repair base before generating the next attempt."""

        raise NotImplementedError

    @abstractmethod
    def discard_repair_base(self, sandbox_path: Path, token: str) -> None:
        """Discard any temporary state created by ``capture_repair_base``."""

        raise NotImplementedError

    @abstractmethod
    def apply_plan(
        self,
        sandbox_path: Path,
        intent: str,
        spec: Spec,
        plan: Plan,
        feedback: str | None = None,
    ) -> Impl:
        raise NotImplementedError

    @abstractmethod
    def apply_patch_proposal(
        self,
        sandbox_path: Path,
        proposal: PatchProposal,
        intent: str,
        spec: Spec,
    ) -> Impl:
        raise NotImplementedError

    @abstractmethod
    def run_tests(self, sandbox_path: Path) -> TestResults:
        raise NotImplementedError

    @abstractmethod
    def merge_sandbox(self, sandbox_path: Path, target_repo: Path) -> list[str]:
        raise NotImplementedError

    @abstractmethod
    def compute_commit_sha(self, sandbox_path: Path) -> str:
        raise NotImplementedError

    @abstractmethod
    def summarize_diff(self, sandbox_path: Path, target_repo: Path) -> str:
        raise NotImplementedError


class ScannerAdapter(ABC):
    def preflight(self) -> None:
        """Raise ``GateToolingError`` if required gate tools cannot run here.

        Called before a run spends any model tokens and again before the static
        gate. Adapters without external tools have nothing to check.
        """

    @abstractmethod
    def run_static_checks(self, sandbox_path: Path) -> StaticReport:
        raise NotImplementedError

    @abstractmethod
    def run_adequacy_checks(self, sandbox_path: Path, impl: Impl, tests: TestResults) -> AdequacyReport:
        raise NotImplementedError

    @abstractmethod
    def run_ci_checks(self, sandbox_path: Path, impl: Impl, static_report: StaticReport, adequacy: AdequacyReport) -> CIReport:
        raise NotImplementedError


class ReviewAdapter(ABC):
    @abstractmethod
    def create_ticket(self, evidence: EvidenceBundle) -> ReviewTicket:
        raise NotImplementedError

    @abstractmethod
    def resolve_ticket(self, ticket: ReviewTicket, approved: bool, reason: str | None = None) -> ReviewTicket:
        raise NotImplementedError

    @abstractmethod
    def attach_assistant_report(
        self,
        ticket: ReviewTicket,
        report: ReviewAssistantReport,
    ) -> ReviewTicket:
        """Attach an advisory report without changing approval state."""
        raise NotImplementedError


class ReleaseAdapter(ABC):
    @abstractmethod
    def prepare_release(self, evidence: EvidenceBundle) -> ReleasePlan:
        raise NotImplementedError

    @abstractmethod
    def verify_release(self, plan: ReleasePlan, sandbox_path: Path) -> CIReport:
        raise NotImplementedError


class LedgerStore(Protocol):
    def save_state(self, state) -> None: ...

    def load_state(self, run_id: str): ...

    def save_review(self, run_id: str, evidence: EvidenceBundle, fingerprint: str) -> None: ...

    def save_review_ticket(self, run_id: str, ticket: ReviewTicket) -> None: ...

    def clear_review(self, run_id: str) -> None: ...

    def resolve_review(self, run_id: str, approved: bool, reason: str | None = None) -> None: ...

    def load_review(self, run_id: str): ...

    def save_run_record(self, record) -> None: ...

    def load_run_record(self, run_id: str): ...

    def save_artifact_manifest(self, run_id: str, manifest) -> None: ...

    def load_artifact_manifest(self, run_id: str): ...


@dataclass(frozen=True)
class AdapterSet:
    llm: LLMAdapter
    repo: RepoAdapter
    scanner: ScannerAdapter
    review: ReviewAdapter
    release: ReleaseAdapter
    ledger: LedgerStore
    coding_agent: CodingAgentAdapter | None = None
