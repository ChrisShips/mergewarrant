# MergeWarrant

[中文说明](README.zh-CN.md)

**No merge without a warrant.** MergeWarrant is a local-first reference implementation of an
AI-native delivery pipeline. It turns a one-sentence request into a change that carries its own
evidence: which tests cover which acceptance criteria, which scanners really ran, what policy
decided, and which exact diff a human approved.

It is an architecture you can run, read and take apart. It is not a production delivery platform.

![The Console showing one run: ten stages, evidence fingerprint and quality gates](docs/images/console.png)

## Why it exists

Coding agents are good at producing changes. The harder question is why anyone should merge one.
This project explores that question with a few firm rules:

- **The model proposes, deterministic code decides.** Models write specs, plans, patches and advice.
  Tests, scanners, policy and a human approval decide what passes.
- **Approval is bound to evidence.** Each evidence bundle has a content fingerprint. Change the diff,
  the policy or an artifact, and the earlier approval no longer applies.
- **A scan that did not run is not a pass.** In the default Docker sandbox, a missing scanner stops
  the run before any model call is made.
- **Failures stay honest.** A run without a model key, a passing test or a clean patch ends as
  `failed` with a reason. It is never simulated into a success.

## How it works

```text
spec → plan → implement → static_gate → adequacy → assemble → review → ci → release → learn
```

Every stage follows `generate → verify → gate`. A gate returns `auto_pass`, `needs_human` or
`rejected`, and rejected quality gates send the work back to `implement` within a fixed budget.
State is checkpointed in SQLite after every stage, so a killed run can resume.

See [the architecture](ai-sdlc-pipeline/Architecture.md) for the state machine, repair loop and
trust boundaries.

## Try it offline

You need Python 3.11+ and Docker. No API key is required.

```bash
# 1. Build the image that holds the scanners (one time, about 1 GB)
docker build -t mergewarrant-gates:local ai-sdlc-pipeline/docker/gates

# 2. Install the CLI
python3 -m venv ai-sdlc-pipeline/.venv
source ai-sdlc-pipeline/.venv/bin/activate
python -m pip install -e "./ai-sdlc-pipeline[dev]"

# 3. Run the pipeline against the bundled toy service
ai-sdlc run --intent "Add pagination to list tasks" \
  --target-repo toy-service --scenario pagination --auto-approve
```

`--auto-approve` writes the result back to `toy-service`. Undo it with `git checkout -- toy-service`.

The offline path uses a built-in pagination template, so it demonstrates the gates and evidence, not
model quality. Any other request needs a model. Without Docker, set `PIPELINE_SANDBOX_MODE=process`;
that mode has no network isolation and reports missing scanners without blocking on them.

## Use a real model

Three providers are supported: Claude, Qwen on Alibaba Bailian, and GLM on Z.ai.

```bash
export ANTHROPIC_API_KEY=...            # Qwen: DASHSCOPE_API_KEY, GLM: ZAI_API_KEY
export PIPELINE_CODING_AGENT=claude_patch   # or qwen_patch, glm_patch
ai-sdlc run --intent "Filter tasks by completed status" --target-repo toy-service
```

With `--mode github-pr`, the pipeline works in a git worktree, opens a pull request, waits for a real
GitHub review and required checks, then stops at `ready_to_merge`. It never merges for you.
All options are in the [pipeline README](ai-sdlc-pipeline/README.md).

## Console

The Console is a local web UI over the run ledger. It is read-only unless you enable write actions.
The launch script supports macOS; the [Console README](console/README.md) has the manual commands.

```bash
npm --prefix console/web ci
cp .env.example .env.local   # add your own keys; this file is ignored by Git
./start.sh
```

## What the gates check

| Gate | Checks | In the default Docker sandbox |
| --- | --- | --- |
| Static | Ruff, Mypy, Semgrep, OSV-Scanner, Gitleaks | Tools come from the gate image and run with no network |
| Adequacy | Test results and line coverage of at least 70% | Measured with `pytest-cov` |
| Policy | Allowed paths, blocked paths, change size | Read from `ai-sdlc-policy.toml` in the target repository |
| Review | Human approval of one evidence fingerprint | `--auto-approve` is for local demos only |

The Semgrep rules are a small set written for this project, and the vulnerability database is a
snapshot from the day you build the image. Rebuild with `--no-cache` to refresh it.

## Benchmark

<!-- bench:start -->
No results are published yet. [`bench/`](bench/README.md) contains 16 self-designed tasks and the
runner; results will be committed with their failures included.
<!-- bench:end -->

## Known limits

- Tests can only be run for Python targets that use pytest or unittest.
- The Console can only drive the bundled `toy-service`.
- Tests written by the model are not yet separated from existing tests, so they are not independent
  evidence. Mutation testing is not implemented and prior coverage is recorded as 0.
- The release stage only produces a simulated staging and canary plan.

## Repository layout

| Path | Contents |
| --- | --- |
| [`ai-sdlc-pipeline/`](ai-sdlc-pipeline/README.md) | CLI, orchestration, stages, adapters, policy, sandbox and tests |
| [`console/`](console/README.md) | FastAPI ledger API and React UI |
| [`toy-service/`](toy-service/README.md) | Disposable FastAPI service used as the target |
| [`bench/`](bench/README.md) | Benchmark tasks and runner |

## License

[MIT](LICENSE)
