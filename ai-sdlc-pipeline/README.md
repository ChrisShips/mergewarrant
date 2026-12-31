# MergeWarrant pipeline

中文文档: [README.zh-CN.md](README.zh-CN.md)

The CLI and orchestration core of [MergeWarrant](../README.md), a local-first reference
implementation of an AI-native delivery pipeline. [Architecture.md](Architecture.md) (Chinese)
describes the design.

The default path runs fully offline. A configured `github-pr` mode now uses a real git worktree,
GitHub PRs, GitHub reviews, and GitHub Actions check runs while still stopping before merge. LLM
calls can optionally go through the GLM/Z.ai adapter; release platforms, Milvus, and observability
backends remain represented by adapter interfaces and local implementations.

## Quick Start

```bash
cd ai-sdlc-pipeline
# macOS/Homebrew Python follows PEP 668, so install into a project virtual environment.
python3 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
python -m pip install -e .
export PIPELINE_SANDBOX_MODE=process
ai-sdlc run --intent "给任务列表接口加分页" --target-repo ../toy-service --scenario pagination --auto-approve
ai-sdlc status --run-id <run-id> --target-repo ../toy-service
ai-sdlc inspect --run-id <run-id> --target-repo ../toy-service
```

`--auto-approve` writes the successful pagination change back to `../toy-service`, so use only a disposable target repository. In later terminal sessions, run `source .venv/bin/activate` before invoking `ai-sdlc`. The quick start uses the `process` sandbox to reuse this virtual environment; it does not provide Docker's network isolation and is unsuitable for untrusted code.

Retry a failed stage without rerunning its valid upstream artifacts:

```bash
ai-sdlc retry-stage \
  --run-id <run-id> \
  --stage plan \
  --reason "repository index changed" \
  --target-repo ../toy-service
```

Resume a run that was interrupted mid-flight (e.g. the process was killed); it continues from the last persisted checkpoint:

```bash
ai-sdlc resume --run-id <run-id> --target-repo ../toy-service
```

When a generated specification has unresolved questions or confidence below the auto-pass
threshold, the run pauses at `spec`. Supply a clarification to regenerate and re-verify the
candidate; this is **not** an approval:

```bash
ai-sdlc resume-spec \
  --run-id <run-id> \
  --clarification "Keep the existing page envelope and CRUD semantics." \
  --target-repo ../toy-service
```

GitHub PR demo mode:

```bash
export GITHUB_TOKEN=...
ai-sdlc run \
  --intent "Add pagination to list tasks" \
  --target-repo ../toy-service \
  --mode github-pr \
  --github-repo owner/repo \
  --base-ref main

ai-sdlc resume-review \
  --run-id <run-id> \
  --approved true \
  --target-repo ../toy-service \
  --mode github-pr \
  --github-repo owner/repo
```

Optional hosted patch-agent modes. Two providers are supported and are selected by
`PIPELINE_CODING_AGENT`; the selected provider serves as both the LLM adapter and the coding agent.

Claude (Anthropic API):

```bash
export ANTHROPIC_API_KEY=...
export PIPELINE_CODING_AGENT=claude_patch
export PIPELINE_CLAUDE_MODEL=claude-opus-5-6   # default
export PIPELINE_CLAUDE_EFFORT=medium           # default; low, medium, high, xhigh or max

ai-sdlc run \
  --intent "Filter tasks by completed status" \
  --target-repo ../toy-service
```

The Claude adapter uses the official `anthropic` SDK and streams each response. Claude rejects
`temperature`, so reasoning depth is set with `PIPELINE_CLAUDE_EFFORT` (empty omits the field).
Thinking is always on and billed as output. Other knobs: `PIPELINE_CLAUDE_MAX_TOKENS` (default
`64000`), `PIPELINE_CLAUDE_TIMEOUT_SECONDS` (`300`), `PIPELINE_CLAUDE_MAX_RETRIES` (`2`) and
`PIPELINE_CLAUDE_BASE_URL`. When a safety classifier declines a request, the API may answer with
another Claude model; the call record names the model that answered, and
`PIPELINE_CLAUDE_FALLBACKS=0` turns this off. Only `ANTHROPIC_API_KEY` is read:
`ANTHROPIC_AUTH_TOKEN` belongs to the GLM setup below and would be sent to Z.ai. Claude Opus 5.6
requires 30-day data retention on your Anthropic organization.

GLM / Z.ai:

```bash
export ZAI_API_KEY=...
export PIPELINE_CODING_AGENT=glm_patch
export PIPELINE_GLM_PROTOCOL=anthropic   # default; use openai for /chat/completions
export PIPELINE_GLM_MODEL=glm-5.2
export PIPELINE_SANDBOX_MODE=process

ai-sdlc run \
  --intent "Add pagination to list tasks" \
  --target-repo ../toy-service \
  --auto-approve
```

Qwen3.8-Max on Alibaba Bailian (Model Studio / DashScope):

```bash
export DASHSCOPE_API_KEY=...             # QWEN_API_KEY also accepted
export PIPELINE_CODING_AGENT=qwen_patch
export PIPELINE_QWEN_MODEL=qwen3.8-max   # default
export PIPELINE_QWEN_ENABLE_THINKING=0   # bounded non-streaming JSON calls
export PIPELINE_SANDBOX_MODE=process

ai-sdlc run \
  --intent "Add pagination to list tasks" \
  --target-repo ../toy-service \
  --auto-approve
```

The Qwen adapter talks to Bailian's OpenAI-compatible endpoint only
(`https://dashscope.aliyuncs.com/compatible-mode/v1` by default); the DashScope-native protocol is
not implemented. Override `PIPELINE_QWEN_BASE_URL` for a workspace-scoped or non-Beijing host, e.g.
`https://<WorkspaceId>.cn-beijing.maas.aliyuncs.com/compatible-mode/v1`. Other knobs:
`PIPELINE_QWEN_MAX_TOKENS` (default `8192`), `PIPELINE_QWEN_TEMPERATURE` (`0.1`),
`PIPELINE_QWEN_TIMEOUT_SECONDS` (`120`), `PIPELINE_QWEN_MAX_RETRIES` (`2`), and
`PIPELINE_QWEN_ENABLE_THINKING`. Bailian currently enables deep thinking by default for
`qwen3.8-max`; because this pipeline waits for one complete non-streaming JSON response, the adapter
normalizes an unset value to `false` for that model. Set it to `1` only when the additional latency
and token cost are intentional. Other model ids retain the tri-state behavior and omit the field
when the setting is unset.

The repository-root Console can drive the same hosted-model + `github-pr` path from one sentence
while keeping the target fixed to `../toy-service`. Set `CONSOLE_ACTIONS_ENABLED=1`, `GITHUB_TOKEN`,
the credential for the configured provider (`ZAI_API_KEY`/`ANTHROPIC_AUTH_TOKEN` for `glm_patch`,
`DASHSCOPE_API_KEY` for `qwen_patch`, `ANTHROPIC_API_KEY` for `claude_patch`), `PIPELINE_GITHUB_REPO=owner/repo`, and an explicit
`PIPELINE_BASE_REF`, then launch
`../start-console.command`. The server verifies a clean target plus identical local/remote base
SHAs before it creates a checkpoint and worktree. Human approval still happens on GitHub; the
Console only synchronizes that current-head approval and required checks, and never merges.

Interrupted GitHub runs can be resumed by a fresh process. Before continuing, the repository
adapter reconstructs its internal mapping only after validating the expected worktree path,
target-relative path, branch, and recorded commit SHA. A missing, escaped, or mismatched worktree
is rejected rather than silently recreated. Repair attempts are transactional: each proposal starts
from one captured clean HEAD, and a failed committed attempt is reset before the next proposal. A
legacy worktree whose files were copied back while HEAD remained on an attempt commit is reconciled
only when its target tree exactly matches a recent ancestor; ambiguous or unrelated changes fail closed.

Without a credential for the configured provider, the default local path remains fully offline and
uses the built-in local adapters (run records then honestly report the model as `local-offline`).
With a provider key, the pipeline uses schema-validated model output
for spec candidates, plans, patch proposals, risk summaries, quality-gate repair briefs, review
reading aids, and learning reports. A spec must map every acceptance criterion to a test; unresolved
questions or confidence below `0.60` pause for `resume-spec`. The plan must bind each mapped test to
a test task symbol under a recognized test path. Repair briefs are advisory and cannot change a
static/adequacy/CI verdict; they are cleared when their implementation attempt is invalidated, and
transient CI failures skip model advice. Review aids are advisory and cannot approve or reject a change.
All model payloads are redacted before being sent. The patch proposal must be a valid unified diff;
it is path-checked, applied with `git apply --check`, and evaluated by policy before later gates
run. Every retry regenerates the complete diff against the same original code context: a later hunk
cannot use text introduced by an earlier hunk, and overlapping same-file edits must be combined. The
read-only patch diagnosis names this postimage-as-preimage error without rewriting or relaxing the
patch gate. Both hosted adapters also expose a simulated release-plan method, but the current
pipeline release stage remains bound to the deterministic local release adapter.

Useful runtime knobs:

```bash
export PIPELINE_TEST_COMMAND="python -m pytest"
export PIPELINE_REQUIRE_REAL_TOOLS=1                   # unset: on for docker, off for an explicit process sandbox
export PIPELINE_SANDBOX_MODE=docker
export PIPELINE_DOCKER_IMAGE=mergewarrant-gates:local  # default; build it from docker/gates
export PIPELINE_SEMGREP_CONFIG=/opt/gates/semgrep.yml  # docker default; process mode uses "auto"
export PIPELINE_POLICY_PATH=ai-sdlc-policy.toml
export PIPELINE_ARTIFACTS_DIR=.pipeline/artifacts
export PIPELINE_GITHUB_USE_BRANCH_PROTECTION=1
export PIPELINE_PR_BODY_JSON_LIMIT=20000
export PIPELINE_REPAIR_BUDGET=3                        # bounded implement repair iterations
export PIPELINE_MAX_ATTEMPTS=3                          # default graph retry budget per stage
export PIPELINE_STAGE_MAX_ATTEMPTS="plan=4,ci=5"       # optional per-stage overrides
export PIPELINE_RETRY_BACKOFF_SECONDS="0,1,5"          # bounded retry backoff schedule
export PIPELINE_RETRY_JITTER_SECONDS=0.25               # optional jitter added to each delay
export PIPELINE_RETRIEVAL_MAX_BYTES=40000             # rendered code-context budget per attempt (plan files are never silently cut)
export PIPELINE_SPEC_CONTEXT_BYTES=20000              # spec-stage code context budget (0 disables it)
export PIPELINE_PIP_INDEX_URL=https://pypi.org/simple # package index for sandbox dependency install
export PIPELINE_SANDBOX_BUILD_DEPS=1                  # install target-repo deps into an isolated venv (docker)
export PIPELINE_SANDBOX_KEEP=0                        # keep the sandbox working tree after terminal states
```

`PIPELINE_SANDBOX_MODE=docker` is the default and the real isolation boundary: tool commands run
through Docker with dropped capabilities, `no-new-privileges`, a safe environment allowlist
(credentials are never forwarded), a non-root user, and CPU/memory/process limits. Target-repo
dependencies are installed into an isolated `.venv` during a build step that is the only step
granted network access. For PEP 621 projects, the first declared `test`, `tests`, `testing`, or
`dev` optional dependency group is installed with the editable package; the manifest and install
command are fingerprinted so only a successfully provisioned, still-current environment is reused.
Virtualenvs and pipeline runtime artifacts are excluded from repository copying, hashing, and source
scans. Tests and scanners always run with `--network none`. If Docker is
unavailable the adapters downgrade to process mode, which has **no network isolation** — the
effective level is recorded as `sandbox_isolation` in the evidence bundle and run record. The
quick start sets process mode only because it reuses the Python environment where the editable
package was installed.

Optional repository policy file:

```toml
[policy]
version = "v1"
allowed_paths = ["src/**", "tests/**"]
blocked_paths = [".github/**", "**/.env", "**/migrations/**", "**/auth/**", "**/security/**"]
max_changed_files = 8
max_changed_lines = 400
required_checks = ["tests", "static", "coverage"]
required_reviewers = []
```

## What It Builds

- Ten pipeline stages: spec, plan, implement, static gate, adequacy, assemble, review, ci, release, learn.
- LangGraph orchestration with typed conditional routes, per-node SQLite checkpoints, bounded retry/backoff,
  quality-gate rework to `implement`, specification-clarification pause/resume, and human-review pause/resume.
- A structured spec candidate with assumptions, open questions, confidence, observable acceptance criteria,
  and an acceptance-criterion-to-test mapping bound to explicit, test-path-grounded plan tasks.
- Fingerprint-bound human review before the simulated merge boundary; an AI review assistant can add only
  diff-line-grounded findings and questions, never an approval or rejection; retrying review reuses an
  existing ticket/report when the evidence fingerprint is unchanged.
- Optional GLM/Z.ai adapter for structured generation, repair diagnostics after rejected deterministic gates,
  review reading aids, and unified-diff patch proposals, with Anthropic-compatible and OpenAI-compatible request modes.
- Policy evaluation for model-generated patch proposals, including allowed/blocked path patterns,
  changed-file limits, changed-line limits, required checks, and required reviewers.
- Redacted artifact storage for stage outputs, diffs, grounded repair briefs, review-assistant reports,
  LLM call records, and a ledger-backed artifact manifest.
- Process/Docker tool execution for tests and gates, plus optional real-tool enforcement.
- Optional GitHub PR mode that creates a real branch/commit/PR, binds approval to the PR head SHA,
  polls required GitHub Actions checks or branch-protection checks, restores validated worktrees
  across processes, and stops at `ready_to_merge`.
- SQLite ledger with run records and evidence bundles.
- Local adapters for repository edits, scanners, review, CI, release, and learning.

## Capability Boundary

Offline (no LLM key) general-purpose code generation is impossible — there is no model. This
project ships the *infrastructure* that makes an AI coding agent usable: a bounded, structured
repair loop, multi-language retrieval, and a dependency-isolated sandbox. Behaviour is explicit:

- The pagination scenario runs deterministically end-to-end offline (demo + regression coverage).
- Any other intent without a key is **honestly rejected** at the implement stage
  (`no coding strategy available`) instead of faking a passing run.
- Real general-purpose code generation requires a coding agent
  (`PIPELINE_CODING_AGENT=claude_patch` + `ANTHROPIC_API_KEY`, `qwen_patch` + `DASHSCOPE_API_KEY`, or
  `glm_patch` + `ZAI_API_KEY`), which then drives the same repair loop.

## Current Status

This repository is a local-first reference implementation, not a production-ready platform yet.
It proves the core architecture from the design document: each SDLC stage is modeled as a
`generate -> verify -> gate` cell, and a natural-language intent can flow through a full local
pipeline into an evidence-backed, fingerprint-bound merge decision.

The current implementation can run the following demo path against `../toy-service`:

```bash
cd ai-sdlc-pipeline
export PIPELINE_SANDBOX_MODE=process
ai-sdlc run --intent "Add pagination to list tasks" --target-repo ../toy-service --scenario pagination --auto-approve
```

That path executes:

```text
spec -> plan -> implement -> static_gate -> adequacy -> assemble -> review -> ci -> release -> learn
```

and produces a local `merged` result when all gates pass.

### Completed Or Working Locally

| Area | Status | What exists now |
|---|---:|---|
| Stage contracts | Done | Pydantic models for `Spec`, `Plan`, `Impl`, `StaticReport`, `AdequacyReport`, `EvidenceBundle`, review decisions, CI reports, release plans, learning reports, and run records. |
| Pipeline orchestration | Done locally | The CLI executes a LangGraph state machine. It conditionally advances, retries the current node with bounded backoff, sends static/adequacy/CI quality failures back to `implement`, pauses for a spec clarification or human review, and resumes from SQLite checkpoints. |
| Spec stage | Done locally | Uses the configured LLM adapter (or deterministic local fallback) to generate a structured candidate grounded in the repository index and scenario. It deterministically requires unique, observable, testable acceptance criteria with named tests; open questions or confidence below `0.60` pause at `spec` for `resume-spec`. |
| Plan stage | Done locally | Generates a structured task plan, verifies referenced files/symbols against the target repository index, tolerates only case/whitespace differences in copied test names, and requires every mapped test to appear as a test-task symbol under a recognized test path. |
| Repository index | Done locally | Uses Python `ast` to index classes/functions in Python files. This is a lightweight local symbol index. |
| Hosted model adapters | P0 working | `StructuredModelAdapter` owns prompts, redaction, schema validation, bounded retries, and call telemetry; `GLMAdapter` (Anthropic- or OpenAI-compatible Z.ai) and `QwenAdapter` (Qwen3.8-Max on Bailian's OpenAI-compatible endpoint) only supply the endpoint, while `ClaudeAdapter` also sends requests through the official `anthropic` SDK. Each can generate structured specs, plans, patch proposals, risk summaries, grounded repair briefs, review-assistant reports, and learning reports. Their simulated release-plan method is not wired into the current local release stage. |
| Coding-agent patch flow | P0 working | `CodingAgentAdapter` proposes a complete unified diff against the original retrieved files; the repo adapter validates patch paths, runs `git apply --check`, applies the patch, captures the proposal, and feeds bounded diagnostics back into retries. It detects a later hunk that incorrectly treats an earlier hunk's addition as original context without modifying the patch. |
| Implement stage | Done locally for demo; P0 agent path | Creates a sandbox copy or git worktree, captures one clean repair base, and restores it before every later attempt. Local restore preserves isolated runtime directories such as `.venv`; GitHub restore resets both HEAD and the tracked tree and removes attempt-created, non-ignored untracked files. The final test-bearing attempt is retained for evidence, while an apply/no-strategy failure restores the base. |
| Sandbox test gate | P0 working | Runs tests through `ToolRunner` in process mode or Docker mode, captures logs under `.pipeline-artifacts`, parses JUnit XML when present, parses standard `unittest` counts accurately, and records duration/report paths. Repair prompts receive bounded failure names, locations, and diagnostics rather than duplicated raw output. |
| Static gate | P0 hybrid implementation | Always runs local AST/syntax/dangerous-pattern/secret/import checks. It also runs `ruff`, `mypy`, `semgrep`, `gitleaks`, and a dependency audit. In Docker the tools come from the gate image (`docker/gates`), run without network access, and audit the installed packages with OSV-Scanner against the snapshot in the image; on the host the audit uses `pip-audit`. Docker mode requires every tool: a missing one stops the run before any model call. An explicit `process` sandbox only records it, unless `PIPELINE_REQUIRE_REAL_TOOLS=1`. A target's explicit Ruff `select` is honored; targets without one receive the stable `E4,E7,E9,F` correctness baseline so a Ruff upgrade cannot silently enable new style families. Semgrep and pip-audit JSON is parsed into actual findings; pip-audit targets the sandbox project and uses its writable artifact cache instead of auditing the pipeline host environment. An operational error is recorded as unavailable rather than mislabeled as a vulnerability unless real tools are required. Sandbox-produced JUnit/coverage XML is parsed with `defusedxml`; credential-bearing provider requests validate both the initial URL and every redirect, rejecting non-HTTP handlers, external plain HTTP, embedded credentials and ambiguous or traversing paths, and destinations outside the configured origin/base path before forwarding credentials (loopback HTTP remains available for tests). On rejection, a model may produce a cited repair brief, but the deterministic verdict is unchanged. |
| Adequacy gate | P0 hybrid implementation | Uses `pytest-cov` and coverage XML. Docker mode installs `pytest-cov` into the sandbox virtualenv; an explicit `process` sandbox without it falls back to a demo-only estimate. It requires coverage to meet both its prior level and the configured threshold. Mutation testing is still not implemented. A cited model repair brief may guide rework but cannot pass the gate. |
| Policy gate | P0 working | Evaluates patch proposals against versioned policy: allowed paths, blocked paths, changed-file limits, changed-line limits, required checks, and required reviewers. Policy decisions are stored as artifacts and included in evidence. |
| Artifact store | P0 working | Writes redacted JSON/text artifacts for stage outputs, diffs, policy decisions, grounded repair briefs, review-assistant reports, LLM calls, and tool logs, with SHA-256 records in an artifact manifest persisted to SQLite. A successful post-rework quality snapshot replaces stale repair-brief content with the current list. |
| Evidence bundle | Done locally | Assembles intent, spec, plan, diff, test results, static report, adequacy report, risk score, trace id, policy decision, current-attempt grounded repair briefs, artifact manifest, LLM call records, and fingerprint. The fingerprint includes commit, policy version, and evidence material. |
| Fingerprint-bound review | Done locally | Review approval is bound to the evidence fingerprint, and stale fingerprints are rejected on resume. The optional assistant report must bind to that fingerprint and cite only added diff lines; it cannot set approval state. Retrying review reuses a same-fingerprint ticket/report instead of posting duplicates. |
| CI stage | Local simulated; GitHub demo real checks | Local mode aggregates sandbox tests, static checks, and adequacy checks. GitHub mode polls required check runs and can optionally read branch-protection required checks. Timeout/rate-limit/connection failures retry CI before any repair-brief model call. |
| Release stage | Simulated | Creates a local staging/canary-shaped release plan with health checks. It does not deploy anything. |
| Learning stage | Partial local implementation | Generates a learning report and a `promoted_to_golden` flag. It does not maintain a real golden set yet. |
| SQLite ledger | Done locally | Persists a checkpoint after every graph node, review records, run records, artifact manifests, and the immutable per-attempt execution history. |
| CLI | Done locally | Provides `run`, `resume`, `resume-spec`, `resume-review`, `retry-stage`, `status`, and `inspect` commands. |
| GitHub PR demo mode | Demo-ready | Uses a git worktree on `ai/<run_id>`, transactionally rewinds failed repair commits, creates a real final commit and PR, posts an evidence summary and artifact hashes, verifies current-head approval, polls required checks, and finishes as `ready_to_merge`. The bundled workflow uses the Node 24-based Gitleaks Action v3 and grants its token only `contents: read` and `pull-requests: read`, including the PR access required by Gitleaks. |

### Not Complete Yet

| Area | Missing production capability |
|---|---|
| Production LLM integration | A GLM/Z.ai adapter exists, but production still needs provider abstraction beyond this P0 adapter, cost policy, prompt lifecycle governance, stronger repair loops, and wider model/provider test coverage. |
| General-purpose coding agent | A bounded structured repair loop now drives the implement stage: each attempt starts from the same adapter-owned base, retrieves relevant code, proposes a complete patch against that original tree, applies it, runs tests, and feeds failed-test/traceback/apply-error feedback into the next attempt (`PIPELINE_REPAIR_BUDGET`). Remaining: richer tool-use planning, cross-file refactors, and wider model/provider coverage. |
| Container/VM sandbox isolation | Docker is the default boundary with default-deny network, build-phase dependency install into an isolated venv, recorded isolation level, and optional sandbox cleanup. Remaining: full ephemeral VM/remote build environments and lockfile-pinned reproducible installs. |
| Semantic code retrieval | A dependency-free multi-language symbol index (Python via `ast`, others via regex) plus BM25 retrieval now feeds the coding agent within a byte budget. Remaining: embedding/vector or tree-sitter semantic retrieval for large repositories. |
| Real static toolchain | `ruff`, `mypy`, `semgrep`, `pip-audit`, and `gitleaks` ship in a pinned gate image, but production still needs a maintained ruleset, a scheduled vulnerability-snapshot refresh, normalized parsers, license scanning, package-confusion checks, and per-repo config. |
| Real test adequacy | `pytest-cov` XML parsing exists when available, but mutation testing with `mutmut`, changed-line coverage, and risk-based thresholds are still missing. |
| GitHub PR workflow hardening | The demo creates/reuses PRs, posts evidence summaries, checks current-head approval, records PR metadata, paginates review reads, and retries transient API failures. Production hardening still needs CODEOWNERS/policy integration, richer audit handling, and operational retry strategy. |
| Real CI/CD hardening | GitHub mode polls required GitHub Actions check runs and can read branch-protection checks. It still does not manage branch protection, deployment, release promotion, or merge automation. |
| Real release management | No canary deployment, progressive rollout, SLO health checks, automated rollback proposal, or environment promotion exists yet. |
| Observability backend | There is no deployed OpenTelemetry collector, Prometheus metrics, dashboard, trace explorer, or DORA reporting. |
| Golden set lifecycle | There is no deduplicated eval ledger that only promotes merged and non-reverted changes into a durable golden set. |
| Multi-ticket validation | The system has not yet been run against a portfolio of real tickets to measure success rate, lead time, rework, and failure modes. |
| Policy governance | A local policy engine exists for patch shape and path limits, but production still needs central policy distribution, role-aware approvals, audit retention, exceptions, and organization-wide governance. |

## Production Readiness Guidance

To make this system industrial-grade, treat the current project as the control-plane skeleton and
replace each local adapter with a hardened production adapter. The guiding rule is the same as the
design document: AI may generate candidates, but only deterministic verifiers and explicit gates
can move work across trust boundaries.

### 1. Make Adapter Boundaries Real

Keep the current adapter shape, but replace local implementations incrementally:

- `LLMAdapter`: use structured model output with strict schemas, retries, model/version tagging,
  prompt versioning, token/cost accounting, and deterministic validation before accepting output.
- `RepoAdapter`: use git worktrees or short-lived clones, never edit the target repository directly,
  and make every run idempotent by run id, branch name, and content fingerprint.
- `ScannerAdapter`: call real tools with pinned versions and parse machine-readable output.
- `ReviewAdapter`: create GitHub/GitLab PRs, post the evidence bundle, and bind approval to the exact
  commit SHA plus policy version.
- `ReleaseAdapter`: integrate with the real deployment platform, but keep release/rollback as gated
  human-confirmed actions unless the blast radius is explicitly approved for automation.
- `LedgerStore`: move from SQLite to Postgres or another durable store with migrations, retention
  policies, backups, and audit controls.

### 2. Harden The Sandbox

The sandbox is the most important production boundary. A production sandbox should have:

- Ephemeral git worktree, container, VM, or remote execution environment per run.
- No ambient credentials available to generated code.
- Read-only source checkout until the implementation step writes through controlled APIs.
- CPU, memory, disk, process, network, and wall-clock limits.
- Default-deny network access, with allowlisted package indexes or internal mirrors only when needed.
- Reproducible dependency installation from lock files.
- Full artifact capture: diff, stdout/stderr, test reports, coverage reports, scanner reports, logs,
  and environment metadata.
- Automatic cleanup with retention of evidence artifacts.

### 3. Replace Heuristics With Verifiers

For production gates, do not rely on soft heuristics where deterministic checks are possible:

- Spec gate: validate that every acceptance criterion maps to a runnable test, contract check, or
  explicit human-review item.
- Plan gate: combine symbol grounding, ownership/codeowner checks, dependency impact analysis,
  blast-radius scoring, and changed-file limits.
- Implement gate: run the target repository's real test suite in the sandbox; support iterative
  repair with bounded attempts.
- Static gate: run `ruff`, `mypy` or the repo's type checker, `semgrep`, dependency audit,
  secret scanning, license scanning, and package-confusion checks.
- Adequacy gate: run real coverage deltas and mutation testing on touched code paths, with thresholds
  that vary by risk class.
- Review gate: require human approval for irreversible actions, high-risk diffs, policy changes,
  production config changes, auth/security code, migrations, and release operations.

### 4. Treat Human Review As A Trust Boundary

Human review should be evidence-driven, not a vague "AI says it is fine" step:

- Attach the full evidence bundle to the PR.
- Bind approval to `commit_sha + policy_version + evidence_fingerprint`.
- Invalidate approval if the commit changes, policy changes, or new scanner/test results appear.
- Require stronger approval for higher risk: codeowners, security reviewers, DB owners, or release
  managers.
- Keep AI from clicking merge or deploy buttons unless the organization has explicitly approved that
  class of low-risk automation.

### 5. Use The Same CI/CD As Humans

There should be no fast lane for AI-created changes:

- Open a normal PR.
- Require the same branch protection rules as human-authored changes.
- Poll CI checks and store check run ids in the ledger.
- Block merge if any required check is missing, stale, cancelled, skipped unexpectedly, or failed.
- Make deployment a separate gate after merge unless the repository already has safe automatic deploys.

### 6. Build Observability From The Beginning

Every stage should emit structured telemetry:

- Trace fields: `run_id`, `stage`, `attempt`, `gate`, `model`, `prompt_version`, `policy_version`,
  `commit_sha`, `latency_ms`, `token_count`, `cost`, and `artifact_ids`.
- Metrics: pass/reject rates by stage, retries, lead time, review latency, CI failure rate, revert
  rate, incident rate, cost per successful change, and manual intervention rate.
- Logs: redact secrets and personal data before writing persistent logs.
- Dashboards: show DORA-like outcomes and stage-level bottlenecks, not just model accuracy.

### 7. Maintain An Eval And Learning Loop Carefully

The learning loop should promote only trustworthy examples:

- Promote only changes that were merged, survived a defined observation window, and were not reverted.
- Deduplicate by intent, diff fingerprint, and affected symbols.
- Store negative examples too: failed tests, review rejections, CI failures, rollbacks, and incidents.
- Keep prompt/model evaluation separate from production logs.
- Never train or few-shot on secrets, private customer data, or unreviewed generated code.

### 8. Add Policy And Risk Controls

Industrial usage needs explicit policy:

- Risk classify each run from spec, plan, files touched, dependencies, permissions, and production
  surface area.
- Enforce changed-file and changed-line limits by risk class.
- Block or escalate database migrations, auth code, security policy changes, payment code, release
  config, infrastructure code, and secrets handling.
- Add per-repository configuration for allowed stages, required tools, thresholds, reviewers, and
  deployment permissions.
- Keep policy versioned; changing policy should invalidate old approvals.

### 9. Roll Out In Phases

A pragmatic rollout path:

1. Keep the current local demo stable and expand scenarios beyond pagination.
2. Replace hardcoded implementation with a real coding-agent adapter in sandbox only.
3. Wire real static tools and real coverage reports.
4. Open real PRs but keep merge and release human-only.
5. Run 5-20 real low-risk tickets and record success rate, rework, lead time, and failure modes.
6. Add dashboards and an eval ledger.
7. Move to medium-risk repositories only after low-risk performance is measured.
8. Consider limited automatic merge only for tiny, low-risk, fully verified changes with explicit
   organizational approval.

### 10. Production Definition Of Done

Before calling this production-ready, the system should satisfy:

- Runs in isolated, resource-limited, auditable sandboxes.
- Uses real LLM/coding-agent adapters with schema validation and bounded retries.
- Uses real test, static, dependency, secret, license, coverage, and mutation gates.
- Creates real PRs and binds human approval to immutable commit/evidence fingerprints.
- Uses the same CI/CD and branch protection as human changes.
- Stores durable run records, evidence bundles, and audit logs.
- Emits traces, metrics, and dashboards for operational governance.
- Has documented rollback and incident response procedures.
- Has run against real tickets with measured lead time, success rate, rework rate, revert rate, and
  failure modes.
- Has security review for credential isolation, data retention, prompt/log redaction, and supply-chain
  risk.
