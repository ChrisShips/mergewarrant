# Design QA — MergeWarrant Console control surface

## Comparison target

- **Source visual truth:** a generated design reference reviewed in session (not stored in the repository)
- **Console implementation:** `ai-sdlc-console-control-desktop.jpg` (session capture, not stored)
- **Console responsive capture:** `ai-sdlc-console-control-mobile.jpg` (session capture, not stored)
- **toy-service implementation:** `toy-service-desktop.jpg` (session capture, not stored)
- **toy-service responsive capture:** `toy-service-mobile.jpg` (session capture, not stored)
- **Desktop comparison viewport:** implementation `1440 × 1024` CSS px; source `1487 × 1058` px. Both are approximately `1.406:1`, so they were reviewed at the same aspect ratio without a device frame or density correction.
- **Responsive viewport:** `390 × 844` CSS px.
- **State:** latest real completed ledger run selected; Console actions intentionally unconfigured, toy-service seeded with 12 in-memory tasks.

## Source / implementation comparison

| Area | Source visual | Browser implementation | Result |
| --- | --- | --- | --- |
| Header and hierarchy | Compact command-center header and restrained navigation | Preserved; control-plane status remains visible without competing with run data | passed |
| Active-run overview | Health, active run and evidence as a three-part hero | Preserved with ledger-backed values and the same orbital atmosphere asset | passed |
| Delivery entry | Not present in the earlier read-only reference | Added as one shallow full-width strip above the overview; dark/violet/cyan tokens and density match the existing system | passed |
| Ten-stage path | Full-width evidence route with grouped labels | Unchanged; completed stages remain readable in one desktop frame | passed |
| Lower workspace | Audit list and review/quality decision panel | Preserved below the route; no fabricated status was introduced | passed |
| Responsive behavior | Earlier reference validated at 390px | Delivery copy/form stack, overview cards and lower panels stack; route alone scrolls horizontally | passed |

The control strip is an intentional product extension rather than an attempt to reproduce a missing source element. It uses the established panel border, mono eyebrow, low-elevation shadow, accent gradient and spacing rhythm, so the original information hierarchy remains dominant.

## toy-service visual verification

- Desktop uses a stable two-column task-creation/list workspace; the list can grow independently without shifting the creation form.
- At `390 × 844`, the live API list appears first, followed by the creation form. Document width was `375px` inside a `390px` viewport, so there is no page-level horizontal overflow.
- With 12 generated records, every task rendered from the real API response. The baseline array response showed “API 尚未提供分页元信息”, displayed “完整列表 · 12 条”, and kept page size, previous and next controls disabled.
- A temporary copy of the current toy-service was changed with the real offline pagination template and opened in the browser. The same page switched to “API 已返回分页元信息”, rendered `1–5 / 共 12 条`, then `6–10` and the `11–12` boundary page; previous/next enablement changed correctly and next was disabled on the final page. The generated API regression also covers an empty offset window.

## Interaction, accessibility and runtime checks

- Console document width was `1425px` at `1440px` and `375px` at `390px`; toy-service reported the same bounds. No page-level horizontal overflow.
- Selecting run `077a6890be06` updated the detail view; selecting `6648ac8c50f7` restored it.
- The PR button was disabled with a visible list of missing server configuration. The browser never received a repository path, mode, scenario, credential or approval value.
- Buttons and inputs expose descriptive accessible names; disabled pagination and PR actions are reflected semantically.
- Browser console errors: none on either app at desktop or mobile widths.
- Build verification: `npm --prefix console/web run build`.

## Findings

- No actionable P0, P1 or P2 visual, responsive, interaction or accessibility findings remain.
- **P3:** Full-page screenshots from the in-app browser can show stitching artifacts on very tall dynamic pages, so final evidence uses fixed-viewport captures; this does not occur in normal browsing.
- **P3:** A future in-progress GitHub run will add PR/review action content below the hero. Its layout is implemented and API-covered, but the final visual capture uses existing local ledger data because no GitHub credentials were exposed to this QA session.

---

## Run cleanup control (2026-08-23)

### Comparison target

- **Source visual truth:** none was issued for this control. The comparison baseline is the existing console design system already captured above — panel border, mono eyebrow, row density, accent/violet/cyan tokens and the `--fail` red reserved for failure states.
- **Console implementation:** live captures from the in-app browser during this QA session at `1440 × 1500` and `390 × 2700` CSS px. Both are full-page, no-scroll viewports: scrolled captures from this browser show the stitching artifact already recorded as P3 above, so the viewport was grown instead of scrolled. The captures were reviewed in session and not written to disk.
- **State:** a throwaway `CONSOLE_WORKSPACE` seeded with three runs (`awaiting_human` at review with a real git worktree, branch and PR ticket; `ready_to_merge`; `failed`), `CONSOLE_ACTIONS_ENABLED=1` and no model or GitHub credentials — the configuration in which cleanup must still work.

### Design-system comparison

| Area | Design-system rule | Browser implementation | Result |
| --- | --- | --- | --- |
| Row structure | Audit rows are one flat select target inside a bordered table | Row is now a container with the same border, hover and selected treatment; the select target keeps its four-column grid unchanged, and cleanup sits outside it (no button nested in a button) | passed |
| Resting state | Row controls stay quiet until needed | Cleanup is a muted trash glyph at row end; it only takes `--fail` red on hover | passed |
| Armed state | Destructive intent must read as destructive | Confirm renders in the established red-tinted destructive treatment beside a plain cancel; only the armed row changes, and its run id stays visible | passed |
| Result feedback | Console reports facts from the ledger, never fabricated status | An inline note under the list names exactly what the server reported removed, with unfinished items appended verbatim | passed |
| Responsive behavior | At 390px the row drops state and timestamp, keeping id, intent and progress | Unchanged; cleanup keeps its place at row end, and the armed state truncates the intent instead of overflowing | passed |

### Interaction, accessibility and runtime checks

- Document width was `1440px` at `1440px` and `390px` at `390px`; every `.run-row` had `scrollWidth === clientWidth`. No page-level or row-level horizontal overflow.
- Two-step confirmation: the first click arms one row, cancel disarms it and restores the trash control, and only confirm calls the API.
- Cleaning the selected run switched the detail view to the remaining run and removed the review/PR action panel with it; cleaning the last run returned the page to its empty state, `共 0 条记录` and a `—` ship rate.
- Polling after a cleanup requested only surviving runs: every `/api/` response in the session was `200`, with no 404 from a stale selection.
- Accessible names are per-run and explicit (`清理运行 <run_id> 的全部本地产物`); the trash control carries a title explaining the scope, and its disabled reason while a worker runs.
- Browser console errors: none.
- Build verification: `npm --prefix console/web run build`.

### Cleanup findings

- Verified against the filesystem and ledger after each run: rows in all four tables, the evidence directory and the sandbox/worktree directory were gone, `git worktree list` and `.git/worktrees` no longer held the run, the local `ai/<run_id>` branch was deleted, and the neighbouring runs plus the target checkout were untouched.
- No actionable P0, P1 or P2 visual, responsive, interaction or accessibility findings remain.
- **P3:** Arming a row widens its action cell, so that row's progress bar shrinks while the confirmation is showing. It is confined to the armed row and reverts on cancel or completion; reserving the confirm width on every row was rejected as a permanent cost for a transient state.

**final result: passed**

---

## Recovery command completeness (2026-08-23)

### Comparison target

- **Source visual truth:** the user-provided Chrome appshot in this task, where the blocked-run notice showed `ai-sdlc retry-stage --run-id 2cb9ea3fd35f --stage implement` without the CLI-required `--target-repo` option.
- **Console implementation:** the same real ledger run reloaded in the browser after the text-only fix, at the source appshot's `1126 × 768` viewport.
- **Scope:** no component, token, spacing or responsive rule changed; only the recovery command and its working-directory context were corrected.

### Source / implementation comparison

| Area | Source visual | Browser implementation | Result |
| --- | --- | --- | --- |
| Recovery command | Omits required target and fails Typer argument validation | Reads `在仓库根` and includes `--target-repo toy-service`, matching the Console's fixed target | passed |
| Historical evidence | Shows the original dependency import error recorded in the immutable failed run | Unchanged; the Console does not rewrite historical ledger facts after a code fix | passed |
| Layout | Amber notice wraps inside the content column | Corrected command wraps inside the same notice with no page-level horizontal overflow | passed |

### Runtime checks

- Browser DOM exposed the full corrected command, including the current run id, `implement` stage and `--target-repo toy-service`.
- The document width did not exceed the `1126px` viewport and browser console errors remained zero.
- Build verification: `npm --prefix console/web run build`.

**final result: passed**

---

## Blocked-run explanation (2026-08-23)

### Comparison target

- **Source visual truth:** none was issued. The baseline is the console's existing `.notice` treatment — amber border, `rgba(101, 68, 21, 0.22)` ground, 12px body — already used for gate messages above the audit list.
- **Console implementation:** live captures from the in-app browser during this QA session at `1440 × 1024` and `390 × 844` CSS px, reviewed in session and not written to disk.
- **State:** two backends were read in turn. First the real repository ledger, whose only run (`a4e754fb4410`) failed at implement before this change and therefore kept no feedback at all — the exact case that rendered without any explanation. Then a throwaway `CONSOLE_WORKSPACE` seeded with a `failed` run carrying the full multi-line repair-loop reason and a `ready_to_merge` run whose `last_feedback` is its review reason. No credentials were exposed to either session, so control actions stayed disabled.

### Design-system comparison

| Area | Design-system rule | Browser implementation | Result |
| --- | --- | --- | --- |
| Notice placement | One amber strip between the audit facts row and the lower grid | Unchanged position and tokens; only its contents grew | passed |
| Notice structure | Heading plus body at 12px | Inner span became a 4px grid so the heading, the recorded reason and the recovery hint stack instead of running together; the icon aligns to the first line | passed |
| Heading | Names the fact, not the feeling | `代码实现被拦截 · 修复预算耗尽` — the failed stage from the timeline plus the routing failure class, both already rendered in the stage card's tooltip | passed |
| Reason body | Tool output is shown verbatim, never summarised into a claim | `.notice-detail` keeps `white-space: pre-wrap`, so the two-line `git apply --check` diagnostic reads as it was recorded; when the ledger kept only a failure class the body says so instead of echoing the raw token | passed |
| Recovery hint | Console never implies an action it cannot perform | Dimmer third line states that a terminal run cannot be resumed here and gives the CLI `retry-stage` command for that run | passed |
| Shipped runs | A delivered run has no gate finding | `ready_to_merge` no longer renders its review reason as a notice; the review reason stays in the decision panel where it belongs | passed |
| Responsive behavior | 390px wraps without page overflow | Notice wraps to eight lines; document width stayed `390px` | passed |

### Interaction, accessibility and runtime checks

- Document width was `1425px` at `1440px` and `390px` at `390px`. No page-level horizontal overflow in either state.
- The notice is a `role="status"` region, so the reason is announced when a polled update turns a running run into a blocked one.
- Token accounting in the audit facts row now reads `total_tokens` when the record has it; summing every key double-counted input and output against the total (`34,200` where the same run previously read `68,400`).
- Browser console errors: none in a fresh tab against a stable backend. Nine `500` entries appeared earlier in the session and were traced to the Vite proxy polling while the QA backend was deliberately restarted between workspaces (`ECONNREFUSED` in the Vite log, zero 500s in either backend log).
- Build verification: `npm --prefix console/web run build`.

### Findings

- No actionable P0, P1 or P2 visual, responsive, interaction or accessibility findings remain.
- **P3:** A run that failed before this change still shows `Token 0` and `无模型记录`, because that accounting only exists in the run record this change starts writing. The per-call totals remain in the run's `llm-calls.json` evidence; older runs are not backfilled.

**final result: passed**

---

## Patch-apply failure class (2026-08-23)

### Comparison target

- **Source visual truth:** none was issued. The baseline is the console's own blocked-run notice shipped earlier the same day — same amber `.notice` strip, same heading-plus-body-plus-hint structure. This change adds no new element, no new token and no layout rule; it only adds two entries to `FAILURE_CLASS_LABELS`, so the comparison is against that existing treatment.
- **Console implementation:** live captures from the in-app browser at `1440 × 1024` and `390 × 844` CSS px, reviewed in session and not written to disk.
- **State:** a throwaway `CONSOLE_WORKSPACE` seeded with two blocked runs — one whose implement attempt carries `patch_apply_failed` plus the real multi-line feedback replayed from run `feb5bb1f6b61`, one carrying `no_coding_strategy`. The repository ledger was not used: its stored run predates this change and still holds the old class. No credentials were present, so control actions stayed disabled.

### Design-system comparison

| Area | Design-system rule | Browser implementation | Result |
| --- | --- | --- | --- |
| Notice placement and tokens | One amber strip between the audit facts row and the lower grid | Unchanged; only the heading suffix and body text differ | passed |
| Heading | Names the fact, not the feeling | `代码实现被拦截 · 补丁无法应用` and `代码实现被拦截 · 无可用改码策略`; both classes resolve to a label instead of falling through to the raw token | passed |
| Reason body | Tool output shown verbatim, never summarised into a claim | `.notice-detail` keeps `white-space: pre-wrap`, so the git error and each `DIAGNOSIS:` line stay on their own lines | passed |
| Honesty of the wording | Never report a failure the run did not have | Body opens `No patch applied after 3 repair attempt(s); no tests were executed`, replacing the old `1 tests failed; 0 errors` on a run where no test ever ran | passed |
| Stage card | Tooltip carries the routing class | `代码实现` card reads `门禁拦截` with `implement · patch_apply_failed` in its title | passed |
| Responsive behavior | 390px wraps without page overflow | Notice is 362px wide inside a 390px document; `document.scrollWidth` equals `window.innerWidth` at both viewports (1425/1440 and 390/390) | passed |

### Interaction, accessibility and runtime checks

- The notice keeps `role="status"`, so a polled update that turns a running run into a blocked one is announced with the new reason.
- Switching between the two seeded runs updates the heading, the class and the body together; neither run borrows the other's reason.
- Browser console errors: none at either viewport.
- Build verification: `npm --prefix console/web run build`.

### Findings

- No actionable P0, P1 or P2 visual, responsive, interaction or accessibility findings.
- **P3:** The diagnosis makes the notice taller — about 369px at 390px wide, against roughly a third of that for a bare failure class. It is the payload the operator needs, and it sits in a section that already scrolls, so truncation with a disclosure control was rejected as hiding the only actionable text on the page.
- **P3:** Runs blocked before this change keep the class they were recorded with (`repair_budget_exhausted`) and no diagnosis. The ledger is not rewritten; only new runs carry the finer class.

**final result: passed**

---

## Product-grade shell redesign (2026-08-24)

### Comparison target

- **Source visual truth:** none was issued for this change. The request was that the console read like a commercial product for a customer demo, so the comparison baseline is the console's own previous implementation — the centred nebula run hero, the two decorative orbit rings, the full-width delivery strip and the metrics footer captured in the sections above.
- **Console implementation:** live captures from the in-app browser during this QA session at `1440 × 1024`, `1440 × 1900`, `1120 × 1600`, `900 × 1700` and `390 × 2400` CSS px. Tall viewports were used instead of scrolled captures because scrolled full-page captures from this browser still show the stitching artifact recorded as P3 above. Captures were reviewed in session and not written to disk.
- **State:** two workspaces. (1) A throwaway `CONSOLE_WORKSPACE` seeded with five fabricated runs covering every state the shell has to render — `ready_to_merge` with a full ten-stage pass and a retried implement, `awaiting_human` at review with a PR ticket, `awaiting_human` at spec with open questions, `failed` at implement with `patch_apply_failed`, and `merged` with a retried static gate. (2) The repository's own `.pipeline/ledger.sqlite3`, whose single real run (`f140cbdf4bb3`, awaiting review, 13 real artifacts) was rendered through a second backend to confirm the new layout against data nobody fabricated. No credentials were present in either, so control actions stayed disabled and the rail reported the real missing variables.

### What changed

The information is the same ledger payload as before; the shell around it is new.

| Area | Before | After |
| --- | --- | --- |
| Layout | Single centred column: delivery strip, three-part hero, route, then a two-panel lower grid and a metrics footer | Fixed 306px navigation rail (brand, KPI tiles, control-plane facts, run ledger, trust footer) beside a workspace with its own sticky top bar |
| Run identity | Intent centred over a nebula photograph, 28px, with two decorative orbit rings carrying one number each | Left-aligned run header — outcome pill, run id, ledger outcome token, last update — over a six-cell metric strip (阶段/模型/耗时/Token/成本/沙箱) |
| Decorative asset | `control-orbit-atmosphere.png` shown at full strength behind the run hero and the page | Same asset kept as a fixed, heavily veiled app backdrop only; it no longer sits behind body copy |
| Evidence | A count in a glowing ring plus three summary lines | The count, every artifact file name the server lists, plus fingerprint, base ← head refs, head sha, `diff.patch` presence and review state |
| Quality gates | Three name-only chips | One row per gate with status, failure class, duration and attempt count, plus a human-review row that says who decides |
| Run ledger | A four-column table in the lower grid | Rail rows: id, outcome pill, two-line intent, progress bar, stage count, age; cleanup stays a two-step armed control |
| Composer | Marketing-style two-column strip | One focused input card with three starter intents, `⌘/Ctrl + ↵` submit, and the server's repo/base/sandbox facts inline |

### Design-system comparison

| Area | Rule this redesign holds itself to | Browser implementation | Result |
| --- | --- | --- | --- |
| Status colour | A colour means one thing everywhere: green passed, amber retried, red blocked, violet waiting-on-human, grey not reached | Verified across the pill, the rail row, the timeline marker and badge, the gate row and the progress track on all five seeded runs | passed |
| Decoration never carries state | No glow, ring or photograph may be the only thing saying what happened | The orbit rings are gone; the remaining animation is the waiting stage's ring, which repeats a state already written in text and is disabled under `prefers-reduced-motion` | passed |
| No fabricated status | Every value on screen comes from the ledger or the control payload | Unconfigured demo workspace renders 未配置/未记录 in the rail, `无模型记录`, `未记录` Token and cost on a run with no `run_record`, and the real workspace renders its real model-less in-flight run the same way | passed |
| Failure explains itself | A blocked run names the stage, the routing class and the recorded reason | `代码实现被拦截 · 补丁无法应用` with the verbatim git error and the CLI `retry-stage` hint, unchanged logic from the earlier section | passed |
| Human boundary reads as a boundary | The review gate must not look automatable | 人审边界 pill is neutral in every state (it labels the boundary, not the outcome); the review gate row says 由人类在 GitHub 上裁决，Console 不代替批准 | passed |
| Density | Engineering detail is shown, not summarised away | Metric strip, gate rows and the artifact chip list add real fields (prompt-era artifacts, head sha, base/head refs, per-gate attempts) that the old layout dropped | passed |
| Responsive | No page-level horizontal overflow at any width | `document.scrollWidth === clientWidth` at 1440 (1425/1425 with scrollbar), 900 and 390; every `.run-row` and `.card` reports `scrollWidth === clientWidth`; only the ten-stage frame scrolls, inside its own container | passed |

### Interaction, accessibility and runtime checks

- Selecting runs in the rail switched the header, metric strip, timeline, gate rows, evidence list and action card together; no panel kept a previous run's value.
- The starter-intent chips only prefill the textarea — clicking one set the composer value and hid the chip row; nothing was submitted. `⌘/Ctrl + ↵` submits only when the button itself is enabled.
- The create button stayed disabled throughout, with the server's missing variables listed in both the rail and under the composer. The browser was never sent a repository path, run mode, scenario, credential or approval value.
- Accessible names are unchanged and per-run: `查看运行 <id>：<intent>`, `清理运行 <id> 的全部本地产物`; the composer label is now visually hidden rather than removed, and the clarification textarea carries an explicit `aria-label`.
- `--text-3`, the muted label colour, was measured at 4.1:1 against the card surface — below the 4.5:1 floor for 10.5–11.5px text — and was raised to `#7c8aa0` (5.3:1). `--text-2` measures 8:1, and the status colours 5.9:1 (red) to 9.4:1 (green).
- Browser console errors: none, at any of the five viewports, on either workspace.
- Build verification: `npm --prefix console/web run build`. Server contract untouched: `python -m pytest console/server/tests` → 18 passed.

### Findings

- No actionable P0, P1 or P2 visual, responsive, interaction or accessibility findings.
- **P3:** Below 1080px the rail stacks above the workspace, so the ledger is read before the selected run. The run list is capped at 340px with its own scroll so a long ledger cannot push the run off-screen, but on a phone the first screen is still the overview rather than the run. The console is a desktop control plane opened by the macOS launcher, so reordering the shell for phones was not attempted.
- **P3:** The "运行需要你的动作" card no longer appears for a run whose only content would have been a PR link. The link did not disappear — it moved to the evidence card, which renders for every run — so a card titled "needs your action" no longer shows up when nothing is being asked of anyone.
- **P3:** A run that is merely parked at review still renders the amber notice, because the server replays `last_feedback` as a failure reason for any non-shipped run. That is the ledger's own text and the behaviour predates this change; the heading reads 门禁提示 rather than naming a failure the run did not have.

**final result: passed**

---

## Evidence-first demo redesign (2026-09-06)

### Comparison target

- **Source:** the user-provided Claude proposal, plus the Console's pre-change browser rendering captured at **1440 × 900** in this session. The proposal is a written design brief, not a pixel reference. The source baseline used the same real run `f140cbdf4bb3`: a full-height composer, compact run heading, artifact filename chips and a ten-stage route extending below the first viewport.
- **Result:** live browser rendering of the updated Console against the same real ledger and 13 existing artifacts. In the fresh final preview at **1440 × 900**, the route occupies **y=507.42–829.58px**, and all ten nodes fit. The document measures **1429px** inside a **1440px** viewport (scrollbar reserved), with no page-level horizontal overflow.
- **Evidence:** screenshots were reviewed directly in the browser session, including the before/after 1440 × 900 screens, the 390 × 844 run and drawer, the 1120 × 900 clarification layout, and presentation mode. Images were not written into the repository.
- **State coverage:** the real awaiting-review run, plus a separate throwaway workspace explicitly labelled `[QA fixture]` for ready-to-merge with an implement retry, blocked patch application with zero tests, and spec clarification. Temporarily moving only the QA database to a backup verified the missing-ledger empty state. No fixtures were inserted into the real ledger; no model, PR, merge, approval, deployment or cleanup action was triggered.

### Source / implementation comparison

| Area | Before / design brief | Verified implementation |
| --- | --- | --- |
| First screen | Composer dominates; the full pipeline is below the fold | Composer collapses to 48px; the intent, verdict, evidence passport, metrics and all ten stages are visible at 1440 × 900 |
| Hierarchy and materials | Mostly 12–13px text and similarly weighted panels | 28–36px intent, larger metrics and overview totals, recessed controls, restrained elevation, 18/12/8px radii, semantic four-step palettes |
| Typography and brand | System fallback and generic brand glyph | Two self-hosted variable WOFF2 fonts, Inter + JetBrains Mono, SVG brand mark/favicon; no font CDN requests |
| Evidence | Non-interactive filename chips | Stage, gate and file controls open a native modal drawer; separate spec/plan/implementation/static/adequacy/assembly/review/delivery views |
| Diff | No client-side viewer | Real patch endpoint, four file selectors, +10/−9 total, old/new line numbers; selecting the test file displays both real hunks at lines 83 and 121 |
| Acceptance traceability | Existing spec/plan mappings unused | Both real AC statements and their complete `tests/test_service.py::AppTests::...` identifiers survive unchanged in spec and plan views |
| Honest tool coverage | Static gate presented only as passed | All five unavailable tools shown as 未执行; redacted secret findings remain 已脱敏; gate result remains the ledger result |
| Adequacy | Bare phase result | 95% recorded value against 70% threshold, explicit missing report/possible estimate, coverage-before and mutation limitations |
| Approval | Small review row | Ledger-backed human verdict; a pending review-stage snapshot is not treated as a rejection; readonly mode disables all pipeline actions |
| PR and proof | Small PR link and file count | PR card, base/head/SHA, total changed lines, clickable CI check conclusions, manifest hashes, model-call and policy snapshots |
| Overview | Narrow rail only | Searchable/filterable run table and stage duration/retry/failure totals from real `/api/stats`; reached counts labelled 已进入 |
| Presentation | No dedicated controls | P enlarges heading to 42px and enlarges stage text, hides navigation/cleanup, pins the selected run; explicit exit control |
| Replay | None | Terminal-run dialog says 回放; 5×/10×/20×, playback progress, pause/restart; uses aggregated recorded durations and states its ordering limit |

### Interaction and accessibility

- Opened real spec, plan, implementation, static-gate and adequacy artifacts and verified their rendered facts. Diff file switching retained correct old/new line numbers and all source text.
- `Esc` closes the drawer. Native dialog focus starts on its close button and stays inside the modal; the implementation restores the previous control on close. At 390px the drawer is 390px wide; its content has `scrollWidth === clientWidth` (378px), with diff scrolling confined to its code pane.
- `⌘K` opened a focused searchable command panel; searching `账本` and pressing Enter opened the correct overview. Arrow selection scrolls the chosen option into view. The schema supports Ctrl on non-Mac platforms as well.
- Presentation mode hides the rail and shows an explicit pinned-run banner. At 1440 × 900 it has no document overflow and the complete route remains visible. Keyboard shortcuts do not run inside text inputs.
- Ready-to-merge replay reached the exact recorded 90-second endpoint, stopped automatically and offered replay again. The original run state and ledger were unchanged.
- Switching between QA ready/blocked/clarification runs updated the run ID, intent, outcome, metrics, stage states, artifacts and action area together. The blocked run showed the recorded `patch_apply_failed` reason and all-zero TestResults with the no-executed-tests explanation. The clarification action stayed disabled even after text was entered because the QA control was readonly.
- Moving only the QA database to a backup produced the real missing-ledger API behavior: zero records, empty state and disabled create action, with no old review/action panel retained.
- `prefers-reduced-motion` was inspected in CSS and in the numeric animation implementation: motion is suppressed when requested. No OS accessibility preference was changed for QA.
- Cleanup retains its existing two-step confirmation; this session did not delete any real run. Toast success/error lifecycle and action guards were checked in source; external write actions were not exercised.

### Responsive and runtime verification

| Viewport / context | Result |
| --- | --- |
| 1440 × 900, real run | Document 1429px; ten stages fully visible; fonts loaded |
| 1440 × 900, presentation | 42px title; no rail; no horizontal overflow; full route visible |
| 1280 × 900, QA runs | No page overflow; ready/retry/blocked/clarification facts render |
| 1120 × 900, QA clarification | Document 1109px; ten-column route fits; action form and quality card remain within workspace |
| 390 × 844, real run | Document 379px; single-column vertical route; rail height about 189px. The card claim in this row was wrong and is corrected in the follow-up below |
| 390 × 844, implementation drawer | Document/dialog 390px; content 378px without horizontal overflow; file labels and command wrap |

- Production build: `npm --prefix console/web run build` passed. Output: JavaScript ~352.5kB / ~102.4kB gzip, CSS ~55.1kB / ~11.4kB gzip, fonts ~88.7kB combined. The previous 1.4MB decorative PNG is no longer loaded.
- Frontend regression: `npm --prefix console/web test` — **7 passed**, covering redacted counters, plain/Git/multi-file diff, hunk line numbers, header-like source, added/deleted files, no-final-newline markers and artifact routing.
- Server regression: `ai-sdlc-pipeline/.venv/bin/python -m pytest console/server/tests` — **18 passed**. One pre-existing Starlette/httpx deprecation warning remains; no server code changed.
- Dependency audit after updating the compatible nanoid patch version: **0 vulnerabilities**.
- Browser runtime: no errors in the QA tab or the fresh final preview tab. The old development tab recorded one React Fast Refresh dependency-array-size warning while an effect was edited. The final code was verified from a clean load, including direct diff positioning and modal focus; no evidence API or render failure was observed.

### Scope and remaining limits

- One responsive defect escaped this pass and was found in acceptance review; it is recorded and resolved in the follow-up below. No other actionable visual, responsive or interaction defect remains.
- The stage API exposes aggregated attempts, not their entire routing chronology. The UI shows retry counts and implementation repair records; it does not invent a cross-gate return arc or claim to replay missing attempt order.
- Manifest, policy, calls and repair briefs are explicitly assembly snapshots. `review-assistant.json` has no standalone reader in the current API; its entry explains that limitation and opens recorded review facts.
- Live model runs, GitHub approvals and demo run seeding remain operational work. This change uses the existing real ledger and does not manufacture production-looking run history.

final result: passed

### Follow-up: PR card column collapse below 440px (2026-09-06)

Acceptance review re-measured every element, not just the document and the cards, and found a defect this pass had missed. The row above claimed each card had equal client and scroll width at 390px; `.pr-main` did not.

**Defect.** `.pr-card` is a wrapping flex row of icon, text column and button. `.pr-main` carried `flex: 1`, whose `0%` basis is what flex line-breaking measures, so the button never started a new line at any width and the text column absorbed every narrowing instead. Its own left margin — sized to align it under that column — then ate more of the same line.

**Measured before the fix** (real run `f140cbdf4bb3`, `.pr-main` client vs scroll width, children of `.pr-card` overflowing their box):

| Viewport | `.pr-main` width | Content width | Overflowing children |
| --- | --- | --- | --- |
| 1440 | 432px | 432px | 0 |
| 1080 | 372px | 372px | 0 |
| 560 | 240px | 240px | 0 |
| 440 | 140px | 140px | 0, but the column is already unreadable |
| 390 | 90px | 131px | 3 — `5077b55f6d91`, and the `tests` / `static` / `coverage` check pills, reaching x=190–227 against a column edge at x=186 |
| 360 | 60px | 131px | 4 |

The spill stayed inside the card and never reached the button, so it read as ragged misalignment in the button gutter rather than as broken layout — which is why a document-level and card-level check did not catch it.

**Fix.** `.pr-main` now uses `flex: 1 1 200px`. The basis is what line-breaking reads, so the button wraps to its own line once the text column would drop below a readable width, which is what its left margin already assumed. `min-width: 0` is kept so a long PR title still shrinks the column instead of overflowing it. One declaration changed; no markup, logic, contract or token changed.

**Measured after the fix:**

| Viewport | `.pr-main` width | Lines in card | Overflowing children | Change |
| --- | --- | --- | --- | --- |
| 1440 | 432px | 1 | 0 | unchanged |
| 1080 | 372px | 1 | 0 | unchanged |
| 560 | 240px | 1 | 0 | unchanged |
| 440 | 305px | 2 | 0 | button wraps |
| 390 | 255px | 2 | 0 | button wraps |
| 360 | 225px | 2 | 0 | button wraps |
| 320 | 242px | 3 | 0 | icon takes its own line; below the documented 320px floor and still clean |

At and above 560px the rendering is identical to before. At 390 × 844 a full-page sweep now reports **zero** elements whose scroll width exceeds their client width, excluding containers that scroll by design. `document.scrollWidth` stays within the viewport at every width measured (1429/1440, 1069/1080, 560/560, 440/440, 390/390, 360/360, 320/320).

The three `.stage` elements that report a 30px difference at 1440 were also re-checked and are not a defect: `.stage-connector` is absolutely positioned and deliberately crosses into the next node to draw the continuous track.

- Rebuild: `npm --prefix console/web run build` passed; CSS 55.11kB / 11.41kB gzip, JavaScript unchanged at 352.47kB.
- Frontend regression: `npm --prefix console/web test` — **7 passed**.
- Server regression: `ai-sdlc-pipeline/.venv/bin/python -m pytest console/server/tests` — **21 passed / 4 subtests passed** (the 18 recorded above plus the three later `test_stop_script.py` cases). No server code changed by this fix.
- Browser runtime: zero console errors at 390 and 1440 after the change.

---

## MergeWarrant rename and container scanners (2026-12-31)

- **Source:** the previous shell at **1440 × 900**. The change is limited to the brand text, the page title and the dependency-audit row of the static-gate drawer; no layout, token or component changed.
- **Result:** live rendering at **1440 × 900** against four real offline runs in a throwaway workspace (awaiting review, merged, and two honest failures). The longer brand name fits the rail on one line, all ten stages stay in the first screen, and the document has no horizontal overflow.
- **Static gate drawer:** container runs show **OSV-Scanner** with its own command and status; host runs keep **pip-audit**. Gitleaks still reads “结果已脱敏”, because artifact redaction masks every field whose name contains `secret`.
- **Evidence:** `docs/images/console.png` is the final 1440 × 900 capture. Browser console errors: none. Frontend tests and the production build passed.
- **Not covered:** widths other than 1440px were not re-measured for this text-only change.

final result: passed
