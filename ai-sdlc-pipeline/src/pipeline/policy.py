from __future__ import annotations

import fnmatch
import re
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

from .contracts import PatchProposal, PolicyDecision
from .utils import read_text


DEFAULT_ALLOWED_PATHS = ["src/**", "tests/**"]
DEFAULT_BLOCKED_PATHS = [
    ".github/**",
    "**/.env",
    "**/*secret*",
    "**/*password*",
    "**/migrations/**",
    "**/infra/**",
    "**/terraform/**",
    "**/auth/**",
    "**/security/**",
    "**/payment/**",
]


@dataclass(frozen=True)
class PolicyConfig:
    version: str
    allowed_paths: list[str] = field(default_factory=lambda: list(DEFAULT_ALLOWED_PATHS))
    blocked_paths: list[str] = field(default_factory=lambda: list(DEFAULT_BLOCKED_PATHS))
    max_changed_files: int = 15
    max_changed_lines: int = 4000
    required_checks: list[str] = field(default_factory=lambda: ["tests", "static", "coverage"])
    required_reviewers: list[str] = field(default_factory=list)

    @classmethod
    def load(cls, repo_path: Path, policy_path: Path, default_version: str) -> "PolicyConfig":
        candidates = []
        if policy_path.is_absolute():
            candidates.append(policy_path)
        else:
            candidates.append(repo_path / policy_path)
        for candidate in candidates:
            if candidate.exists():
                data = tomllib.loads(read_text(candidate))
                policy = data.get("policy", data)
                return cls(
                    version=str(policy.get("version", default_version)),
                    allowed_paths=list(policy.get("allowed_paths", DEFAULT_ALLOWED_PATHS)),
                    blocked_paths=list(policy.get("blocked_paths", DEFAULT_BLOCKED_PATHS)),
                    max_changed_files=int(policy.get("max_changed_files", 8)),
                    max_changed_lines=int(policy.get("max_changed_lines", 400)),
                    required_checks=list(policy.get("required_checks", ["tests", "static", "coverage"])),
                    required_reviewers=list(policy.get("required_reviewers", [])),
                )
        return cls(version=default_version)


class PolicyEngine:
    def __init__(self, config: PolicyConfig) -> None:
        self.config = config

    def evaluate_patch(self, proposal: PatchProposal) -> PolicyDecision:
        changed_files = sorted(set(proposal.files_changed or extract_changed_files(proposal.unified_diff)))
        changed_lines = count_changed_lines(proposal.unified_diff)
        violations: list[str] = []

        if not changed_files:
            violations.append("patch is empty")
        if len(changed_files) > self.config.max_changed_files:
            violations.append(
                f"changed files {len(changed_files)} exceeds limit {self.config.max_changed_files}"
            )
        if changed_lines > self.config.max_changed_lines:
            violations.append(
                f"changed lines {changed_lines} exceeds limit {self.config.max_changed_lines}"
            )

        for file_name in changed_files:
            if not _is_safe_relative(file_name):
                violations.append(f"unsafe path: {file_name}")
                continue
            if not _matches_any(file_name, self.config.allowed_paths):
                violations.append(f"path not allowed: {file_name}")
            if _matches_any(file_name, self.config.blocked_paths):
                violations.append(f"path blocked: {file_name}")

        risk: Literal["low", "medium", "high"] = (
            "high"
            if any("blocked" in item or "unsafe" in item for item in violations)
            else "low"
        )
        if changed_lines > self.config.max_changed_lines // 2 or len(changed_files) > self.config.max_changed_files // 2:
            risk = "medium" if risk == "low" else risk
        return PolicyDecision(
            allowed=not violations,
            policy_version=self.config.version,
            risk_level=risk,
            violations=violations,
            required_checks=self.config.required_checks,
            required_reviewers=self.config.required_reviewers,
            changed_files=changed_files,
            changed_lines=changed_lines,
        )


def extract_changed_files(diff_text: str) -> list[str]:
    files: list[str] = []
    for line in diff_text.splitlines():
        if line.startswith("+++ "):
            path = normalize_diff_path(line[4:])
            if path is not None:
                files.append(path)
    return sorted(set(files))


def count_changed_lines(diff_text: str) -> int:
    total = 0
    for line in diff_text.splitlines():
        if line.startswith(("+++", "---")):
            continue
        if line.startswith(("+", "-")):
            total += 1
    return total


def normalize_diff_path(path: str) -> str | None:
    """Normalize a git diff header path, excluding deleted-file markers."""

    path = path.strip().split("\t", maxsplit=1)[0]
    if path == "/dev/null":
        return None
    if path.startswith(("a/", "b/")):
        return path[2:]
    return path


def _matches_any(path: str, patterns: list[str]) -> bool:
    return any(fnmatch.fnmatch(path, pattern) for pattern in patterns)


def _is_safe_relative(path: str) -> bool:
    normalized = Path(path)
    if not path or normalized.is_absolute() or ":" in path or ".." in normalized.parts:
        return False
    if re.search(r"[\x00-\x1f]", path):
        return False
    return True
