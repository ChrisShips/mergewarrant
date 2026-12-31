from __future__ import annotations

import json
import os
import re
import subprocess
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any, Callable, Literal

from ..contracts import (
    AdequacyReport,
    CIReport,
    EvidenceBundle,
    Impl,
    ReviewAssistantReport,
    ReviewTicket,
    StaticReport,
)
from ..redaction import redact_text
from ..settings import Settings
from ..utils import (
    RUNTIME_PATH_PARTS,
    open_validated_http_request,
    validate_outbound_http_url,
)
from .base import ReviewAdapter
from .local import (
    LocalAdapters,
    LocalLedgerStore,
    LocalReleaseAdapter,
    LocalRepoAdapter,
    LocalScannerAdapter,
    build_model_adapters,
)

GitRunner = Callable[[list[str], Path, dict[str, str] | None], str]


@dataclass(frozen=True)
class WorktreeInfo:
    branch: str
    git_root: Path
    worktree_root: Path
    target_rel: Path


def _is_runtime_path(relative_path: str) -> bool:
    """Report whether a Git-reported path is pipeline runtime output.

    Sandboxes, virtualenvs and ``.pipeline-artifacts`` tool logs live inside the
    worktree because that is where the tools run. They are excluded from every
    other "is this business code?" view (copy, hash, retrieval, scanning), and
    the Git cleanliness view owes the same answer: the pipeline writing its own
    logs is not the target repository being dirty.
    """
    return any(part in RUNTIME_PATH_PARTS for part in PurePosixPath(relative_path).parts)


class GitWorktreeRepoAdapter(LocalRepoAdapter):
    def __init__(
        self,
        workspace_root: Path,
        base_ref: str,
        settings: Settings | None = None,
        branch_prefix: str = "ai",
        git_runner: GitRunner | None = None,
    ) -> None:
        super().__init__(workspace_root=workspace_root, settings=settings)
        self.base_ref = base_ref
        self.branch_prefix = branch_prefix.strip("/") or "ai"
        self._git_runner = git_runner or self._run_git
        self._worktrees_by_sandbox: dict[Path, WorktreeInfo] = {}
        self._worktrees_by_branch: dict[str, WorktreeInfo] = {}

    def create_sandbox(self, repo_path: Path, run_id: str) -> Path:
        git_root = Path(self._git(["rev-parse", "--show-toplevel"], cwd=repo_path)).resolve()
        target_rel = repo_path.resolve().relative_to(git_root)
        branch = f"{self.branch_prefix}/{run_id}"
        worktree_root = self.workspace_root / ".pipeline" / "runs" / run_id / "worktree"
        if worktree_root.exists():
            raise RuntimeError(f"Worktree already exists: {worktree_root}")
        worktree_root.parent.mkdir(parents=True, exist_ok=True)
        self._git(
            ["worktree", "add", "-b", branch, str(worktree_root), self.base_ref],
            cwd=git_root,
        )
        sandbox_path = (worktree_root / target_rel).resolve()
        info = WorktreeInfo(
            branch=branch,
            git_root=git_root,
            worktree_root=worktree_root.resolve(),
            target_rel=target_rel,
        )
        self._worktrees_by_sandbox[sandbox_path] = info
        self._worktrees_by_branch[branch] = info
        return sandbox_path

    def restore_sandbox(
        self,
        sandbox_path: Path,
        target_repo: Path,
        run_id: str,
        branch: str | None = None,
        commit_sha: str | None = None,
    ) -> None:
        """Validate and re-register the worktree recorded in a durable checkpoint."""

        git_root = Path(self._git(["rev-parse", "--show-toplevel"], cwd=target_repo)).resolve()
        target_rel = target_repo.resolve().relative_to(git_root)
        worktree_root = (self.workspace_root / ".pipeline" / "runs" / run_id / "worktree").resolve()
        expected_sandbox = (worktree_root / target_rel).resolve()
        candidate = sandbox_path.resolve()
        if candidate != expected_sandbox:
            raise ValueError(f"GitHub worktree path does not match run {run_id}.")
        if not candidate.is_dir() or not worktree_root.is_dir():
            raise FileNotFoundError(f"GitHub worktree no longer exists: {worktree_root}")

        actual_root = Path(
            self._git(["rev-parse", "--show-toplevel"], cwd=worktree_root)
        ).resolve()
        if actual_root != worktree_root:
            raise ValueError("Recorded GitHub worktree resolves to an unexpected git root.")

        expected_branch = branch or f"{self.branch_prefix}/{run_id}"
        actual_branch = self._git(["rev-parse", "--abbrev-ref", "HEAD"], cwd=worktree_root)
        if actual_branch != expected_branch:
            raise ValueError(
                f"GitHub worktree branch changed: expected {expected_branch}, got {actual_branch}."
            )
        actual_sha = self._git(["rev-parse", "HEAD"], cwd=worktree_root)
        if commit_sha is not None and actual_sha != commit_sha:
            raise ValueError("GitHub worktree head changed since the checkpoint was written.")

        info = WorktreeInfo(
            branch=expected_branch,
            git_root=git_root,
            worktree_root=worktree_root,
            target_rel=target_rel,
        )
        untracked = self._untracked_paths(info)
        if untracked:
            raise ValueError(
                "GitHub worktree has untracked files outside its recorded state: "
                + ", ".join(untracked[:5])
            )
        if commit_sha is None:
            self._reconcile_legacy_repair_state(info)
        elif self._changed_tracked_paths(info):
            raise ValueError("GitHub worktree has tracked changes outside its recorded commit.")
        self._worktrees_by_sandbox[candidate] = info
        self._worktrees_by_branch[expected_branch] = info

    def capture_repair_base(self, sandbox_path: Path) -> str:
        info = self._info_for_sandbox(sandbox_path.resolve())
        changed = self._changed_tracked_paths(info)
        untracked = self._untracked_paths(info)
        if changed or untracked:
            raise RuntimeError(
                "GitHub worktree must be clean before a repair loop starts: "
                + ", ".join((changed + untracked)[:5])
            )
        return self._git(["rev-parse", "HEAD"], cwd=info.worktree_root)

    def restore_repair_base(self, sandbox_path: Path, token: str) -> None:
        info = self._info_for_sandbox(sandbox_path.resolve())
        if not re.fullmatch(r"[0-9a-f]{40}", token):
            raise ValueError("Invalid Git repair-base commit.")
        ancestor = subprocess.run(
            ["git", "merge-base", "--is-ancestor", token, "HEAD"],
            cwd=info.worktree_root,
            capture_output=True,
            text=True,
        )
        if ancestor.returncode != 0:
            raise ValueError("Git repair base is not an ancestor of the current worktree head.")
        self._git(["reset", "--hard", token], cwd=info.worktree_root)
        self._remove_untracked_paths(info)

    def discard_repair_base(self, sandbox_path: Path, token: str) -> None:
        del sandbox_path, token

    def _changed_tracked_paths(self, info: WorktreeInfo) -> list[str]:
        output = self._git(
            ["diff", "--name-only", "HEAD"],
            cwd=info.worktree_root,
        )
        return [line for line in output.splitlines() if line and not _is_runtime_path(line)]

    def _untracked_paths(self, info: WorktreeInfo) -> list[str]:
        output = subprocess.run(
            ["git", "ls-files", "--others", "--exclude-standard", "-z"],
            cwd=info.worktree_root,
            capture_output=True,
            text=True,
            check=True,
        ).stdout
        return [path for path in output.split("\0") if path and not _is_runtime_path(path)]

    def _remove_untracked_paths(self, info: WorktreeInfo) -> None:
        root = info.worktree_root.resolve()
        parents: set[Path] = set()
        for raw_path in self._untracked_paths(info):
            relative = Path(raw_path)
            if relative.is_absolute() or ".." in relative.parts:
                raise ValueError("Git reported an unsafe untracked path during repair restore.")
            candidate = root / relative
            parent = candidate.parent.resolve()
            if parent != root and root not in parent.parents:
                raise ValueError("Untracked repair path escapes the GitHub worktree.")
            if candidate.is_symlink() or candidate.is_file():
                candidate.unlink()
            elif candidate.is_dir():
                candidate.rmdir()
            parents.update(path for path in candidate.parents if path != root and root in path.parents)
        for parent in sorted(parents, key=lambda path: len(path.parts), reverse=True):
            try:
                parent.rmdir()
            except OSError:
                pass

    def _target_matches_commit(self, info: WorktreeInfo, commit_sha: str) -> bool:
        proc = subprocess.run(
            ["git", "diff", "--quiet", commit_sha, "--", info.target_rel.as_posix()],
            cwd=info.worktree_root,
            capture_output=True,
            text=True,
        )
        if proc.returncode in {0, 1}:
            return proc.returncode == 0
        detail = proc.stderr.strip() or proc.stdout.strip()
        raise RuntimeError(f"git diff repair-base check failed: {detail}")

    def _reconcile_legacy_repair_state(self, info: WorktreeInfo) -> None:
        """Repair worktrees left dirty by the pre-transaction repair loop.

        The old loop restored target files by copying a snapshot but left HEAD
        at the last committed attempt. Recovery is safe only when every tracked
        change is inside the target and the resulting target tree exactly
        matches an ancestor commit; no content is guessed or rewritten.
        """
        changed = self._changed_tracked_paths(info)
        if not changed:
            return
        target = info.target_rel.as_posix().rstrip("/")
        if target != "." and any(
            path != target and not path.startswith(f"{target}/") for path in changed
        ):
            raise ValueError("GitHub worktree has tracked changes outside the target repository.")
        candidates = self._git(
            ["rev-list", "--first-parent", "--max-count=100", "HEAD"],
            cwd=info.worktree_root,
        ).splitlines()
        for candidate in candidates:
            if self._target_matches_commit(info, candidate):
                self._git(["reset", "--hard", candidate], cwd=info.worktree_root)
                return
        raise ValueError(
            "GitHub worktree changes do not match any recent ancestor; refusing repair recovery."
        )

    def apply_plan(
        self,
        sandbox_path: Path,
        intent: str,
        spec,
        plan,
        feedback: str | None = None,
    ) -> Impl:
        sandbox_path = sandbox_path.resolve()
        info = self._info_for_sandbox(sandbox_path)
        impl = super().apply_plan(sandbox_path, intent, spec, plan, feedback=feedback)
        self._git(["add", "--", info.target_rel.as_posix()], cwd=info.worktree_root)
        if self._has_staged_changes(info):
            message = f"ai-sdlc: {intent[:72]}"
            self._git(
                ["commit", "-m", message],
                cwd=info.worktree_root,
                env={
                    "GIT_AUTHOR_NAME": "AI SDLC Pipeline",
                    "GIT_AUTHOR_EMAIL": "ai-sdlc@example.invalid",
                    "GIT_COMMITTER_NAME": "AI SDLC Pipeline",
                    "GIT_COMMITTER_EMAIL": "ai-sdlc@example.invalid",
                },
            )
        commit_sha = self.compute_commit_sha(sandbox_path)
        return impl.model_copy(update={"branch": info.branch, "commit_sha": commit_sha})

    def apply_patch_proposal(
        self,
        sandbox_path: Path,
        proposal,
        intent: str,
        spec,
    ) -> Impl:
        sandbox_path = sandbox_path.resolve()
        info = self._info_for_sandbox(sandbox_path)
        impl = super().apply_patch_proposal(sandbox_path, proposal, intent, spec)
        if impl.commit_sha is None:
            # LocalRepoAdapter uses a missing commit SHA as the authoritative
            # signal that git apply failed. Do not replace it with the clean
            # worktree's base HEAD or the repair loop will run baseline tests,
            # mistake them for proof of the proposed patch, and push an empty
            # branch to GitHub.
            return impl.model_copy(update={"branch": info.branch})
        self._commit_if_needed(info, intent)
        commit_sha = self.compute_commit_sha(sandbox_path)
        return impl.model_copy(update={"branch": info.branch, "commit_sha": commit_sha})

    def _commit_if_needed(self, info: WorktreeInfo, intent: str) -> None:
        self._git(["add", "--", info.target_rel.as_posix()], cwd=info.worktree_root)
        if self._has_staged_changes(info):
            message = f"ai-sdlc: {intent[:72]}"
            self._git(
                ["commit", "-m", message],
                cwd=info.worktree_root,
                env={
                    "GIT_AUTHOR_NAME": "AI SDLC Pipeline",
                    "GIT_AUTHOR_EMAIL": "ai-sdlc@example.invalid",
                    "GIT_COMMITTER_NAME": "AI SDLC Pipeline",
                    "GIT_COMMITTER_EMAIL": "ai-sdlc@example.invalid",
                },
            )

    def merge_sandbox(self, sandbox_path: Path, target_repo: Path) -> list[str]:
        return []

    def compute_commit_sha(self, sandbox_path: Path) -> str:
        info = self._info_for_sandbox(sandbox_path.resolve())
        return self._git(["rev-parse", "HEAD"], cwd=info.worktree_root)

    def summarize_diff(self, sandbox_path: Path, target_repo: Path) -> str:
        info = self._info_for_sandbox(sandbox_path.resolve())
        return self._git(
            ["show", "--format=", "--patch", "--", info.target_rel.as_posix()],
            cwd=info.worktree_root,
        )

    def push_branch(self, branch: str, remote_url: str, token: str | None = None) -> None:
        info = self._worktrees_by_branch.get(branch)
        if info is None:
            raise RuntimeError(f"Unknown worktree branch: {branch}")
        env, cleanup_path = self._push_env(token)
        try:
            self._git(
                ["push", remote_url, f"{branch}:{branch}"],
                cwd=info.worktree_root,
                env=env,
            )
        finally:
            if cleanup_path is not None:
                cleanup_path.unlink(missing_ok=True)

    def _has_staged_changes(self, info: WorktreeInfo) -> bool:
        proc = subprocess.run(
            ["git", "diff", "--cached", "--quiet", "--", info.target_rel.as_posix()],
            cwd=info.worktree_root,
            capture_output=True,
            text=True,
        )
        if proc.returncode == 0:
            return False
        if proc.returncode == 1:
            return True
        detail = proc.stderr.strip() or proc.stdout.strip()
        raise RuntimeError(f"git diff --cached failed: {detail}")

    def _info_for_sandbox(self, sandbox_path: Path) -> WorktreeInfo:
        info = self._worktrees_by_sandbox.get(sandbox_path)
        if info is None:
            raise RuntimeError(f"Unknown worktree sandbox: {sandbox_path}")
        return info

    def _git(self, args: list[str], cwd: Path, env: dict[str, str] | None = None) -> str:
        return self._git_runner(args, cwd, env)

    def _run_git(self, args: list[str], cwd: Path, env: dict[str, str] | None = None) -> str:
        proc = subprocess.run(
            ["git", *args],
            cwd=cwd,
            capture_output=True,
            text=True,
            env={**os.environ, **(env or {})},
        )
        if proc.returncode != 0:
            detail = proc.stderr.strip() or proc.stdout.strip()
            raise RuntimeError(f"git {' '.join(args)} failed: {detail}")
        return proc.stdout.strip()

    def _push_env(self, token: str | None) -> tuple[dict[str, str], Path | None]:
        if not token:
            return {"GIT_TERMINAL_PROMPT": "0"}, None
        script = tempfile.NamedTemporaryFile("w", delete=False)
        script.write(
            "#!/bin/sh\n"
            "case \"$1\" in\n"
            "*Username*) echo x-access-token ;;\n"
            "*) echo \"$GITHUB_TOKEN\" ;;\n"
            "esac\n"
        )
        script.close()
        script_path = Path(script.name)
        script_path.chmod(0o700)
        return {
            "GIT_TERMINAL_PROMPT": "0",
            "GIT_ASKPASS": str(script_path),
            "GITHUB_TOKEN": token,
        }, script_path


class GitHubClient:
    def __init__(self, token: str | None, api_url: str = "https://api.github.com") -> None:
        self.token = token
        self.api_url = validate_outbound_http_url(
            api_url.rstrip("/"),
            allow_loopback_http=True,
        )

    def request(
        self,
        method: str,
        path: str,
        payload: dict[str, Any] | None = None,
        query: dict[str, str] | None = None,
    ) -> Any:
        if not self.token:
            raise ValueError("GITHUB_TOKEN is required for GitHub mode.")
        if not path.startswith("/") or path.startswith("//"):
            raise ValueError("GitHub API path must be an absolute path on the configured origin.")
        url = f"{self.api_url}{path}"
        if query:
            url = f"{url}?{urllib.parse.urlencode(query)}"
        url = validate_outbound_http_url(
            url,
            allowed_base=self.api_url,
            allow_loopback_http=True,
        )
        data = None if payload is None else json.dumps(payload).encode("utf-8")
        request = urllib.request.Request(
            url,
            data=data,
            method=method,
            headers={
                "Accept": "application/vnd.github+json",
                "Authorization": f"Bearer {self.token}",
                "Content-Type": "application/json",
                "User-Agent": "ai-sdlc-pipeline",
                "X-GitHub-Api-Version": "2022-11-28",
            },
        )
        attempts = 0
        while True:
            attempts += 1
            try:
                # The initial URL and every redirect remain under the configured API base.
                with open_validated_http_request(
                    request,
                    allowed_base=self.api_url,
                    timeout_seconds=30,
                    allow_loopback_http=True,
                ) as response:
                    body = response.read().decode("utf-8")
                break
            except urllib.error.HTTPError as exc:
                body = exc.read().decode("utf-8", errors="replace")
                if exc.code in {403, 429, 500, 502, 503, 504} and attempts < 3:
                    time.sleep(attempts)
                    continue
                raise RuntimeError(f"GitHub API {method} {path} failed: {exc.code} {body}") from exc
        if not body:
            return None
        return json.loads(body)

    def create_or_update_pull(
        self,
        repo: str,
        title: str,
        head_owner: str,
        head_ref: str,
        base_ref: str,
        body: str,
    ) -> dict[str, Any]:
        pulls = self.request(
            "GET",
            f"/repos/{repo}/pulls",
            query={"state": "open", "head": f"{head_owner}:{head_ref}", "base": base_ref},
        )
        if pulls:
            pull = pulls[0]
            return self.request("PATCH", f"/repos/{repo}/pulls/{pull['number']}", {"body": body})
        return self.request(
            "POST",
            f"/repos/{repo}/pulls",
            {"title": title, "head": head_ref, "base": base_ref, "body": body},
        )

    def post_issue_comment(self, repo: str, number: int, body: str) -> dict[str, Any]:
        return self.request("POST", f"/repos/{repo}/issues/{number}/comments", {"body": body})

    def get_pull(self, repo: str, number: int) -> dict[str, Any]:
        return self.request("GET", f"/repos/{repo}/pulls/{number}")

    def get_branch(self, repo: str, branch: str) -> dict[str, Any]:
        encoded = urllib.parse.quote(branch, safe="")
        return self.request("GET", f"/repos/{repo}/branches/{encoded}")

    def list_reviews(self, repo: str, number: int) -> list[dict[str, Any]]:
        return self._paginate(f"/repos/{repo}/pulls/{number}/reviews")

    def list_check_runs(self, repo: str, sha: str) -> list[dict[str, Any]]:
        payload = self.request("GET", f"/repos/{repo}/commits/{sha}/check-runs")
        return payload.get("check_runs", [])

    def get_branch_required_checks(self, repo: str, branch: str) -> list[str]:
        payload = self.request("GET", f"/repos/{repo}/branches/{branch}/protection/required_status_checks")
        contexts = payload.get("contexts", []) if isinstance(payload, dict) else []
        checks = payload.get("checks", []) if isinstance(payload, dict) else []
        names = [item for item in contexts if isinstance(item, str)]
        names.extend(item.get("context") for item in checks if item.get("context"))
        return sorted(set(names))

    def _paginate(self, path: str) -> list[dict[str, Any]]:
        page = 1
        items: list[dict[str, Any]] = []
        while True:
            payload = self.request("GET", path, query={"per_page": "100", "page": str(page)})
            if not payload:
                break
            if not isinstance(payload, list):
                raise RuntimeError(f"GitHub API {path} did not return a list")
            items.extend(payload)
            if len(payload) < 100:
                break
            page += 1
        return items


class GitHubReviewAdapter(ReviewAdapter):
    def __init__(
        self,
        settings: Settings,
        repo_adapter: GitWorktreeRepoAdapter,
        client: GitHubClient,
    ) -> None:
        self.settings = settings
        self.repo_adapter = repo_adapter
        self.client = client

    def create_ticket(self, evidence: EvidenceBundle) -> ReviewTicket:
        repo = self._repo()
        branch = evidence.impl.branch
        head_sha = evidence.impl.commit_sha
        if not head_sha:
            raise ValueError("Evidence must contain a real commit SHA before creating a PR.")
        remote_url = self.settings.github_remote_url or f"https://github.com/{repo}.git"
        self.repo_adapter.push_branch(branch, remote_url, self.settings.github_token)
        body = self._evidence_markdown(evidence)
        owner = repo.split("/", maxsplit=1)[0]
        pull = self.client.create_or_update_pull(
            repo=repo,
            title=f"AI SDLC: {evidence.intent[:72]}",
            head_owner=owner,
            head_ref=branch,
            base_ref=self.settings.base_ref,
            body=body,
        )
        self.client.post_issue_comment(repo, int(pull["number"]), body)
        return ReviewTicket(
            fingerprint=evidence.fingerprint,
            evidence_summary=f"{evidence.intent} | risk={evidence.risk_score:.2f}",
            provider="github",
            repo=repo,
            pr_number=int(pull["number"]),
            pr_url=pull.get("html_url"),
            base_ref=self.settings.base_ref,
            head_ref=branch,
            head_sha=head_sha,
        )

    def resolve_ticket(
        self,
        ticket: ReviewTicket,
        approved: bool,
        reason: str | None = None,
    ) -> ReviewTicket:
        if not approved:
            return ticket.model_copy(update={"approved": False, "reason": reason})
        if ticket.repo is None or ticket.pr_number is None or ticket.head_sha is None:
            raise ValueError("GitHub review ticket is missing PR metadata.")
        pull = self.client.get_pull(ticket.repo, ticket.pr_number)
        current_sha = pull.get("head", {}).get("sha")
        if current_sha != ticket.head_sha:
            raise ValueError("PR head SHA changed; evidence approval is stale.")
        reviews = self.client.list_reviews(ticket.repo, ticket.pr_number)
        ok, approval_reason = self._approval_state(reviews, ticket.head_sha)
        if not ok:
            raise ValueError(approval_reason)
        return ticket.model_copy(update={"approved": True, "reason": reason or approval_reason})

    def attach_assistant_report(
        self,
        ticket: ReviewTicket,
        report: ReviewAssistantReport,
    ) -> ReviewTicket:
        if report.evidence_fingerprint != ticket.fingerprint:
            raise ValueError("Review assistant report does not match the ticket fingerprint.")
        if ticket.repo is None or ticket.pr_number is None:
            raise ValueError("GitHub review ticket is missing PR metadata.")
        self.client.post_issue_comment(ticket.repo, ticket.pr_number, self._assistant_markdown(report))
        return ticket.model_copy(update={"assistant_report": report})

    def _repo(self) -> str:
        if not self.settings.github_repo:
            raise ValueError("PIPELINE_GITHUB_REPO or --github-repo is required for GitHub mode.")
        if "/" not in self.settings.github_repo:
            raise ValueError("GitHub repo must be in owner/name form.")
        return self.settings.github_repo

    def _approval_state(self, reviews: list[dict[str, Any]], head_sha: str) -> tuple[bool, str]:
        latest_by_user: dict[str, dict[str, Any]] = {}
        for review in reviews:
            if review.get("commit_id") != head_sha:
                continue
            user = review.get("user", {}).get("login")
            if not user:
                continue
            current = latest_by_user.get(user)
            if current is None or review.get("submitted_at", "") >= current.get("submitted_at", ""):
                latest_by_user[user] = review
        states = {review.get("state") for review in latest_by_user.values()}
        if "CHANGES_REQUESTED" in states:
            return False, "Current PR head has requested changes."
        if "APPROVED" not in states:
            return False, "Current PR head has no approving review."
        return True, "github-approved"

    def _evidence_markdown(self, evidence: EvidenceBundle) -> str:
        payload = evidence.model_dump(mode="json")
        evidence_json = json.dumps(payload, ensure_ascii=False, indent=2)
        lines = [
            "## AI SDLC Evidence Bundle",
            "",
            f"- Run: `{evidence.run_id}`",
            f"- Policy: `{evidence.policy_version}`",
            f"- Commit: `{evidence.impl.commit_sha}`",
            f"- Fingerprint: `{evidence.fingerprint}`",
            f"- Risk: `{evidence.risk_score:.2f}`",
            f"- Files: `{', '.join(evidence.impl.files_changed)}`",
            f"- Policy decision: `{'allowed' if not evidence.policy_decision or evidence.policy_decision.allowed else 'blocked'}`",
            "",
        ]
        if evidence.artifact_manifest:
            lines.append("### Artifacts")
            for artifact in evidence.artifact_manifest.artifacts[:20]:
                lines.append(f"- `{artifact.path}` sha256 `{artifact.sha256}`")
            lines.append("")
        limit = self.settings.pr_body_json_limit
        if len(evidence_json) <= limit:
            lines.extend(["<details><summary>Full evidence JSON</summary>", "", "```json", evidence_json, "```", "", "</details>"])
        else:
            lines.append(
                f"Full evidence JSON omitted because it is {len(evidence_json)} bytes; use the artifact manifest and ledger for the immutable bundle."
            )
        return "\n".join(lines)

    @staticmethod
    def _assistant_markdown(report: ReviewAssistantReport) -> str:
        lines = [
            "## AI Review Assistant (advisory)",
            "",
            f"- Evidence fingerprint: `{report.evidence_fingerprint}`",
            f"- Confidence: `{report.confidence:.2f}`",
            "",
            report.summary,
            "",
            "### Change summary",
            report.change_summary,
        ]
        if report.findings:
            lines.extend(["", "### Grounded findings"])
            for finding in report.findings:
                lines.append(
                    f"- **{finding.severity} / {finding.category}** "
                    f"`{finding.file}:{finding.line_start}-{finding.line_end}` — {finding.summary}"
                )
                if finding.suggested_question:
                    lines.append(f"  - Review question: {finding.suggested_question}")
        if report.review_questions:
            lines.extend(["", "### Questions for the human reviewer"])
            lines.extend(f"- {question}" for question in report.review_questions)
        lines.extend(
            [
                "",
                "This report is advisory only. It does not approve, reject, or override any policy, test, scan, or human review requirement.",
            ]
        )
        return redact_text("\n".join(lines))


class GitHubScannerAdapter(LocalScannerAdapter):
    def __init__(self, settings: Settings, client: GitHubClient) -> None:
        self.settings = settings
        self.client = client

    def run_ci_checks(
        self,
        sandbox_path: Path,
        impl: Impl,
        static_report: StaticReport,
        adequacy: AdequacyReport,
    ) -> CIReport:
        if not self.settings.github_repo:
            return CIReport(status="failed", details=["GitHub repo is not configured."])
        if not impl.commit_sha:
            return CIReport(status="failed", details=["Implementation has no commit SHA."])
        required_checks = list(self.settings.required_checks)
        if self.settings.github_use_branch_protection:
            try:
                required_checks = self.client.get_branch_required_checks(
                    self.settings.github_repo,
                    self.settings.base_ref,
                )
            except Exception as exc:
                return CIReport(status="failed", details=[f"Failed to read branch protection: {exc}"])
            if not required_checks:
                return CIReport(status="failed", details=["Branch protection has no required checks."])
        deadline = time.monotonic() + max(0, self.settings.ci_timeout_seconds)
        while True:
            check_runs = self.client.list_check_runs(self.settings.github_repo, impl.commit_sha)
            report, waiting = self._evaluate_check_runs(check_runs, impl.commit_sha, required_checks)
            if report.status == "passed" or not waiting or time.monotonic() >= deadline:
                if waiting and report.status != "passed":
                    report.details.append("Timed out waiting for required checks.")
                return report
            if self.settings.ci_poll_seconds <= 0:
                return report
            time.sleep(self.settings.ci_poll_seconds)

    def _evaluate_check_runs(
        self,
        check_runs: list[dict[str, Any]],
        head_sha: str,
        required_checks: list[str] | None = None,
    ) -> tuple[CIReport, bool]:
        latest = self._latest_by_name(check_runs)
        latest_for_head = self._latest_by_name(
            [run for run in check_runs if run.get("head_sha") in (None, head_sha)]
        )
        checks: dict[str, bool] = {}
        details: list[str] = []
        waiting = False
        serialized_runs = [
            {
                "id": run.get("id"),
                "name": run.get("name"),
                "head_sha": run.get("head_sha"),
                "status": run.get("status"),
                "conclusion": run.get("conclusion"),
                "details_url": run.get("details_url"),
            }
            for run in check_runs
        ]
        for name in required_checks or self.settings.required_checks:
            run = latest_for_head.get(name)
            if run is None:
                checks[name] = False
                stale_run = latest.get(name)
                stale_head_sha = stale_run.get("head_sha") if stale_run else None
                if stale_head_sha and stale_head_sha != head_sha:
                    details.append(f"Required check {name} is stale for head {stale_head_sha}.")
                else:
                    details.append(f"Missing required check: {name}")
                    waiting = True
                continue
            status = run.get("status")
            conclusion = run.get("conclusion")
            checks[name] = status == "completed" and conclusion == "success"
            if status != "completed":
                details.append(f"Required check still running: {name}")
                waiting = True
            elif conclusion != "success":
                details.append(f"Required check {name} concluded {conclusion}.")
        ci_status: Literal["passed", "failed"] = (
            "passed" if checks and all(checks.values()) else "failed"
        )
        return (
            CIReport(
                status=ci_status,
                checks=checks,
                details=details,
                head_sha=head_sha,
                check_runs=serialized_runs,
            ),
            waiting,
        )

    def _latest_by_name(self, check_runs: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
        latest: dict[str, dict[str, Any]] = {}
        for run in check_runs:
            name = run.get("name")
            if not name:
                continue
            current = latest.get(name)
            run_started = run.get("started_at") or run.get("created_at") or ""
            current_started = ""
            if current is not None:
                current_started = current.get("started_at") or current.get("created_at") or ""
            if current is None or run_started >= current_started:
                latest[name] = run
        return latest


@dataclass(frozen=True)
class GitHubAdapters(LocalAdapters):
    pass


def github_adapters(workspace_root: Path, ledger_path: Path, settings: Settings) -> GitHubAdapters:
    repo = GitWorktreeRepoAdapter(workspace_root=workspace_root, base_ref=settings.base_ref, settings=settings)
    client = GitHubClient(settings.github_token)
    llm, coding_agent = build_model_adapters(settings)
    return GitHubAdapters(
        llm=llm,
        repo=repo,
        scanner=GitHubScannerAdapter(settings=settings, client=client),
        review=GitHubReviewAdapter(settings=settings, repo_adapter=repo, client=client),
        release=LocalReleaseAdapter(),
        ledger=LocalLedgerStore(ledger_path),
        coding_agent=coding_agent,
    )
