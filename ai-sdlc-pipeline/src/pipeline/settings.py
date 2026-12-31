from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

# Built locally from ``ai-sdlc-pipeline/docker/gates``; never pulled from a registry.
DEFAULT_GATES_IMAGE = "mergewarrant-gates:local"


@dataclass(frozen=True)
class Settings:
    ledger_path: Path = Path(".pipeline") / "ledger.sqlite3"
    artifacts_dir: Path = Path(".pipeline") / "artifacts"
    policy_version: str = "v1"
    max_attempts: int = 3
    stage_max_attempts: dict[str, int] = field(default_factory=dict)
    retry_backoff_seconds: tuple[float, ...] = (0.0, 1.0, 5.0)
    retry_jitter_seconds: float = 0.0
    # ``None`` follows the sandbox: docker demands complete scans, while an
    # explicitly chosen process sandbox reports missing tools without rejecting.
    require_real_tools: bool | None = None
    coding_agent: str = "glm_patch"
    sandbox_mode: str = "docker"
    policy_path: Path = Path("ai-sdlc-policy.toml")
    test_command: str | None = None
    docker_image: str = DEFAULT_GATES_IMAGE
    semgrep_config: str | None = None
    docker_cpus: str = "2"
    docker_memory: str = "2g"
    docker_pids_limit: int = 256
    command_timeout_seconds: int = 300
    repair_budget: int = 3
    retrieval_max_bytes: int = 40000
    spec_context_max_bytes: int = 20000
    pip_index_url: str | None = None
    sandbox_build_deps: bool = True
    sandbox_keep: bool = False
    glm_protocol: str = "anthropic"
    glm_base_url: str | None = None
    glm_model: str = "glm-5.2"
    glm_api_key: str | None = None
    glm_max_tokens: int = 4096
    glm_temperature: float = 0.1
    glm_timeout_seconds: int = 60
    glm_max_retries: int = 2
    qwen_base_url: str | None = None
    qwen_model: str = "qwen3.8-max"
    qwen_api_key: str | None = None
    qwen_max_tokens: int = 8192
    qwen_temperature: float = 0.1
    qwen_timeout_seconds: int = 120
    qwen_max_retries: int = 2
    qwen_enable_thinking: bool | None = None
    claude_base_url: str | None = None
    claude_model: str = "claude-opus-5-6"
    claude_api_key: str | None = None
    claude_max_tokens: int = 64000
    # low | medium | high | xhigh | max; ``None`` omits the field.
    claude_effort: str | None = "medium"
    claude_timeout_seconds: int = 300
    claude_max_retries: int = 2
    claude_fallbacks: bool = True
    prompt_version: str = "v1"
    mode: str = "local"
    github_token: str | None = None
    github_repo: str | None = None
    base_ref: str = "main"
    github_remote_url: str | None = None
    github_use_branch_protection: bool = False
    pr_body_json_limit: int = 20000
    required_checks: list[str] = field(default_factory=lambda: ["quality", "secret-scan"])
    ci_timeout_seconds: int = 600
    ci_poll_seconds: int = 10

    @classmethod
    def from_env(cls) -> "Settings":
        required_checks = [
            item.strip()
            for item in os.getenv("PIPELINE_REQUIRED_CHECKS", "quality,secret-scan").split(",")
            if item.strip()
        ]
        stage_max_attempts = _parse_stage_attempts(os.getenv("PIPELINE_STAGE_MAX_ATTEMPTS", ""))
        retry_backoff_seconds = _parse_backoff(os.getenv("PIPELINE_RETRY_BACKOFF_SECONDS", "0,1,5"))
        return cls(
            ledger_path=Path(os.getenv("PIPELINE_LEDGER_PATH", ".pipeline/ledger.sqlite3")),
            artifacts_dir=Path(os.getenv("PIPELINE_ARTIFACTS_DIR", ".pipeline/artifacts")),
            policy_version=os.getenv("PIPELINE_POLICY_VERSION", "v1"),
            max_attempts=int(os.getenv("PIPELINE_MAX_ATTEMPTS", "3")),
            stage_max_attempts=stage_max_attempts,
            retry_backoff_seconds=retry_backoff_seconds,
            retry_jitter_seconds=float(os.getenv("PIPELINE_RETRY_JITTER_SECONDS", "0")),
            require_real_tools=_parse_optional_bool(os.getenv("PIPELINE_REQUIRE_REAL_TOOLS")),
            coding_agent=os.getenv("PIPELINE_CODING_AGENT", "glm_patch"),
            sandbox_mode=os.getenv("PIPELINE_SANDBOX_MODE", "docker"),
            policy_path=Path(os.getenv("PIPELINE_POLICY_PATH", "ai-sdlc-policy.toml")),
            test_command=os.getenv("PIPELINE_TEST_COMMAND") or None,
            docker_image=os.getenv("PIPELINE_DOCKER_IMAGE") or DEFAULT_GATES_IMAGE,
            semgrep_config=os.getenv("PIPELINE_SEMGREP_CONFIG") or None,
            docker_cpus=os.getenv("PIPELINE_DOCKER_CPUS", "2"),
            docker_memory=os.getenv("PIPELINE_DOCKER_MEMORY", "2g"),
            docker_pids_limit=int(os.getenv("PIPELINE_DOCKER_PIDS_LIMIT", "256")),
            command_timeout_seconds=int(os.getenv("PIPELINE_COMMAND_TIMEOUT_SECONDS", "300")),
            repair_budget=int(os.getenv("PIPELINE_REPAIR_BUDGET", "3")),
            retrieval_max_bytes=int(os.getenv("PIPELINE_RETRIEVAL_MAX_BYTES", "40000")),
            spec_context_max_bytes=int(os.getenv("PIPELINE_SPEC_CONTEXT_BYTES", "20000")),
            pip_index_url=os.getenv("PIPELINE_PIP_INDEX_URL") or None,
            sandbox_build_deps=os.getenv("PIPELINE_SANDBOX_BUILD_DEPS", "1") == "1",
            sandbox_keep=os.getenv("PIPELINE_SANDBOX_KEEP", "0") == "1",
            glm_protocol=os.getenv("PIPELINE_GLM_PROTOCOL", "anthropic"),
            glm_base_url=os.getenv("PIPELINE_GLM_BASE_URL") or None,
            glm_model=os.getenv("PIPELINE_GLM_MODEL", "glm-5.2"),
            glm_api_key=os.getenv("ZAI_API_KEY") or os.getenv("ANTHROPIC_AUTH_TOKEN"),
            glm_max_tokens=int(os.getenv("PIPELINE_GLM_MAX_TOKENS", "4096")),
            glm_temperature=float(os.getenv("PIPELINE_GLM_TEMPERATURE", "0.1")),
            glm_timeout_seconds=int(os.getenv("PIPELINE_GLM_TIMEOUT_SECONDS", "60")),
            glm_max_retries=int(os.getenv("PIPELINE_GLM_MAX_RETRIES", "2")),
            qwen_base_url=os.getenv("PIPELINE_QWEN_BASE_URL") or None,
            qwen_model=os.getenv("PIPELINE_QWEN_MODEL", "qwen3.8-max"),
            qwen_api_key=os.getenv("DASHSCOPE_API_KEY") or os.getenv("QWEN_API_KEY"),
            qwen_max_tokens=int(os.getenv("PIPELINE_QWEN_MAX_TOKENS", "8192")),
            qwen_temperature=float(os.getenv("PIPELINE_QWEN_TEMPERATURE", "0.1")),
            qwen_timeout_seconds=int(os.getenv("PIPELINE_QWEN_TIMEOUT_SECONDS", "120")),
            qwen_max_retries=int(os.getenv("PIPELINE_QWEN_MAX_RETRIES", "2")),
            qwen_enable_thinking=_parse_optional_bool(os.getenv("PIPELINE_QWEN_ENABLE_THINKING")),
            # ANTHROPIC_AUTH_TOKEN and ANTHROPIC_BASE_URL are deliberately not read
            # here: existing setups point them at Z.ai.
            claude_base_url=os.getenv("PIPELINE_CLAUDE_BASE_URL") or None,
            claude_model=os.getenv("PIPELINE_CLAUDE_MODEL") or "claude-opus-5-6",
            claude_api_key=os.getenv("ANTHROPIC_API_KEY") or None,
            claude_max_tokens=int(os.getenv("PIPELINE_CLAUDE_MAX_TOKENS", "64000")),
            claude_effort=os.getenv("PIPELINE_CLAUDE_EFFORT", "medium").strip() or None,
            claude_timeout_seconds=int(os.getenv("PIPELINE_CLAUDE_TIMEOUT_SECONDS", "300")),
            claude_max_retries=int(os.getenv("PIPELINE_CLAUDE_MAX_RETRIES", "2")),
            claude_fallbacks=os.getenv("PIPELINE_CLAUDE_FALLBACKS", "1") == "1",
            prompt_version=os.getenv("PIPELINE_PROMPT_VERSION", "v1"),
            mode=os.getenv("PIPELINE_MODE", "local"),
            github_token=os.getenv("GITHUB_TOKEN"),
            github_repo=os.getenv("PIPELINE_GITHUB_REPO"),
            base_ref=os.getenv("PIPELINE_BASE_REF", "main"),
            github_remote_url=os.getenv("PIPELINE_GITHUB_REMOTE_URL"),
            github_use_branch_protection=os.getenv("PIPELINE_GITHUB_USE_BRANCH_PROTECTION", "0") == "1",
            pr_body_json_limit=int(os.getenv("PIPELINE_PR_BODY_JSON_LIMIT", "20000")),
            required_checks=required_checks or ["quality", "secret-scan"],
            ci_timeout_seconds=int(os.getenv("PIPELINE_CI_TIMEOUT_SECONDS", "600")),
            ci_poll_seconds=int(os.getenv("PIPELINE_CI_POLL_SECONDS", "10")),
        )

    def max_attempts_for(self, stage: str) -> int:
        return max(1, self.stage_max_attempts.get(stage, self.max_attempts))

    def retry_delay_for(self, attempt: int) -> float:
        """Return a bounded deterministic backoff; jitter is applied by the runner."""
        if not self.retry_backoff_seconds:
            return 0.0
        index = max(0, min(len(self.retry_backoff_seconds) - 1, attempt - 1))
        return max(0.0, self.retry_backoff_seconds[index])

    @property
    def effective_glm_base_url(self) -> str:
        if self.glm_base_url:
            return self.glm_base_url.rstrip("/")
        if self.glm_protocol == "openai":
            return "https://api.z.ai/api/paas/v4"
        return "https://api.z.ai/api/anthropic"

    @property
    def effective_qwen_base_url(self) -> str:
        """Bailian OpenAI-compatible host; override for workspace or non-Beijing regions."""
        if self.qwen_base_url:
            return self.qwen_base_url.rstrip("/")
        return "https://dashscope.aliyuncs.com/compatible-mode/v1"

    @property
    def effective_claude_base_url(self) -> str:
        if self.claude_base_url:
            return self.claude_base_url.rstrip("/")
        return "https://api.anthropic.com"

    @property
    def coding_agent_provider(self) -> str | None:
        """Provider the implement stage will really use; ``None`` means offline-only."""
        if self.coding_agent == "glm_patch" and self.glm_api_key:
            return "glm"
        if self.coding_agent == "qwen_patch" and self.qwen_api_key:
            return "qwen"
        if self.coding_agent == "claude_patch" and self.claude_api_key:
            return "claude"
        return None

    @property
    def active_model(self) -> str:
        """Model id to record in evidence; honest about offline runs."""
        provider = self.coding_agent_provider
        if provider == "qwen":
            return self.qwen_model
        if provider == "glm":
            return self.glm_model
        if provider == "claude":
            return self.claude_model
        return "local-offline"

    @property
    def coding_agent_credential_hint(self) -> str:
        """Credential env var(s) the configured coding agent still needs."""
        if self.coding_agent == "qwen_patch":
            return "DASHSCOPE_API_KEY"
        if self.coding_agent == "claude_patch":
            return "ANTHROPIC_API_KEY"
        return "ZAI_API_KEY or ANTHROPIC_AUTH_TOKEN"

    @property
    def real_tools_required(self) -> bool:
        """Whether an incomplete scan must block the run.

        This follows the *configured* mode. Losing the Docker daemon downgrades
        isolation, but it must not also relax the gate.
        """
        if self.require_real_tools is not None:
            return self.require_real_tools
        return self.sandbox_mode == "docker"

    def effective_sandbox_isolation(self) -> str:
        """Resolve the isolation level actually in effect (docker may downgrade)."""
        if self.sandbox_mode != "docker":
            return "process"
        from .tools import docker_available

        return "docker" if docker_available() else "process"


def _parse_backoff(value: str) -> tuple[float, ...]:
    parsed: list[float] = []
    for item in value.split(","):
        item = item.strip()
        if not item:
            continue
        try:
            parsed.append(max(0.0, float(item)))
        except ValueError:
            continue
    return tuple(parsed) or (0.0,)


def _parse_optional_bool(value: str | None) -> bool | None:
    """Tri-state env flag: unset or unrecognized leaves the default decision open."""
    if value is None:
        return None
    normalized = value.strip().lower()
    if normalized in {"1", "true", "yes", "on"}:
        return True
    if normalized in {"0", "false", "no", "off"}:
        return False
    return None


def _parse_stage_attempts(value: str) -> dict[str, int]:
    """Parse ``plan=4,ci=5`` without making malformed env config fatal."""
    parsed: dict[str, int] = {}
    for item in value.split(","):
        name, separator, raw_attempts = item.partition("=")
        if not separator or not name.strip():
            continue
        try:
            parsed[name.strip()] = max(1, int(raw_attempts.strip()))
        except ValueError:
            continue
    return parsed
