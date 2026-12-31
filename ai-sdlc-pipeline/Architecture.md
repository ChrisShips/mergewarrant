# MergeWarrant · 核心架构

本文只描述**已实现**的行为；与代码冲突时以 `ai-sdlc-pipeline/src/pipeline/` 下的代码为准。

定位：Python 3.11+ 的本地优先 AI 原生软件交付流水线参考实现——自然语言意图经可验证的 SDLC 阶段、沙箱、质量门、证据包与人工审批，产出可审计的本地合并或 GitHub PR `ready_to_merge`。它是**架构验证与演示**，不是生产级交付平台。

---

## 1. 核心架构图

```mermaid
flowchart TB
  IN["自然语言意图 · 一句话需求<br/>CLI ai-sdlc run · Console POST /api/runs"]

  RUNNER["控制平面 · PipelineRunner + LangGraph<br/>系统中唯一新建的有状态层<br/>条件路由 · 有界重试与退避<br/>人审暂停恢复 · 检查点崩溃恢复<br/>下游工件级联失效"]

  subgraph PIPE["SDLC 十阶段 · generate → verify → gate"]
    direction TB
    A1["①spec 验收标准 → 命名测试"]
    A2["②plan 保留 AC 测试映射"]
    A3["③implement 受控改码 + 修复环"]
    A4["④static_gate lint/类型/密钥/依赖"]
    A5["⑤adequacy 测试与覆盖率充分性"]
    A6["⑥assemble 证据包 + 内容指纹"]
    A7["⑦review ★人工审批 · 信任边界"]
    A8["⑧ci 真实 checks 或本地模拟"]
    A9["⑨release 模拟 staging/canary"]
    A10["⑩learn 运行复盘"]
    A1 --> A2 --> A3 --> A4 --> A5 --> A6 --> A7 --> A8 --> A9 --> A10
    A4 -. "rejected" .-> A3
    A5 -. "rejected" .-> A3
    A8 -. "非瞬态失败" .-> A3
  end

  subgraph BASE["横切治理底座 · 与阶段正交"]
    direction TB
    B1["sandbox.py · tools.py<br/>Docker 或 process 隔离<br/>测试与扫描恒断网"]
    B2["policy.py<br/>版本化策略引擎<br/>路径与爆炸半径上限"]
    B3["retrieval · patches · repair<br/>符号索引 + BM25<br/>补丁规范化与只读诊断"]
    B4["artifacts · redaction · storage<br/>脱敏后落盘 + SHA-256 清单<br/>SQLite 检查点与运行记录"]
    B5["assistance · observability<br/>模型辅助的 grounding 校验<br/>stage span 遥测"]
    B1 ~~~ B2 ~~~ B3 ~~~ B4 ~~~ B5
  end

  subgraph PORTS["端口 · adapters/base.py 契约边界"]
    direction TB
    P1["LLMAdapter · CodingAgentAdapter"]
    P2["RepoAdapter · ScannerAdapter"]
    P3["ReviewAdapter · ReleaseAdapter · LedgerStore"]
    P1 ~~~ P2 ~~~ P3
  end

  subgraph IMPL["后端实现 · 按 mode 与凭据选择"]
    direction TB
    I1["本地离线栈<br/>确定性 · 零外部依赖<br/>无密钥则不提供 coding agent"]
    I2["托管模型栈<br/>ClaudeAdapter / QwenAdapter / GLMAdapter<br/>结构化 JSON + schema 校验"]
    I3["GitHub 栈<br/>真实 worktree / PR / check runs"]
    I1 ~~~ I2 ~~~ I3
  end

  subgraph TERM["终态 · 每条运行都要解释自己"]
    direction TB
    T1["local: merged<br/>沙箱改动写回靶仓库"]
    T2["github-pr: ready_to_merge<br/>止于 PR，不代人合并"]
    T3["failed / rejected<br/>RunRecord 带 failure_reasons"]
    T1 ~~~ T2 ~~~ T3
  end

  CONSUME["只读消费面<br/>CLI status / inspect<br/>Console 只读 ledger 视图"]

  IN --> RUNNER
  RUNNER --> PIPE
  PIPE -. "调用能力" .-> BASE
  BASE -. "只依赖接口" .-> PORTS
  PORTS --> IMPL
  PIPE --> TERM
  B4 --> CONSUME

  classDef ctrl fill:#e8effb,stroke:#3d6ea5,color:#10202f
  classDef stage fill:#eef6ee,stroke:#4a8055,color:#12261a
  classDef human fill:#f1ebfa,stroke:#7a5aa8,color:#20132f
  classDef base fill:#fdf3e3,stroke:#b7863a,color:#2d1f0c
  classDef port fill:#f2f4f7,stroke:#6b7684,color:#1b2129
  classDef impl fill:#eaf5f7,stroke:#3f8496,color:#0e2429
  classDef term fill:#fbeeee,stroke:#a85252,color:#2d1212
  class RUNNER ctrl
  class A1,A2,A3,A4,A5,A6,A8,A9,A10 stage
  class A7 human
  class B1,B2,B3,B4,B5 base
  class P1,P2,P3 port
  class I1,I2,I3 impl
  class T1,T2,T3 term
  class IN,CONSUME port
```

**读图要点**

- **控制平面是唯一新建的有状态层**：阶段只负责生成工件与确定性验证；跨阶段路由、重试、失效一律属于 `runner.py`，不得下沉进阶段实现。
- **底座与阶段正交**：任何阶段要执行命令、改码、判策略、落证据，都必须经过横切底座，不能自己开洞。
- **端口是可替换性的边界**：`local` 与 `github-pr` 共用同一套阶段与门禁语义，差别只在端口背后的实现。
- **模型只在生成域**：它可产出 spec、计划、补丁、风险、质量返工建议与评审阅读辅助；测试、扫描、策略与人工审批是信任边界，模型不得改写门禁结论或审批状态，合并与真实发布也不由模型执行。

---

## 2. 编排状态机（`runner.py`）

```mermaid
flowchart TB
  S(["START"]) --> D["dispatch<br/>按 checkpoint 定位当前阶段"]
  RES["跨进程入口<br/>resume · resume-spec<br/>resume-review · retry-stage"] --> D
  D --> N["stage node<br/>generate → verify → gate"]
  N --> R{"route_after_stage"}

  R -->|"advance"| D
  R -->|"retry_current"| RW["retry_wait<br/>按 PIPELINE_RETRY_BACKOFF_SECONDS 退避"]
  RW --> D
  R -->|"rework_implement"| RK["rework_implement<br/>清除实现及全部下游派生工件"]
  RK --> D
  R -->|"wait_human"| W["waiting<br/>status = awaiting_human"]
  R -->|"rejected 且无预算"| F["failed"]
  R -->|"十阶段走完"| DN["done<br/>merged / ready_to_merge<br/>released / failed"]

  W --> E(["END"])
  F --> E
  DN --> E

  classDef ctrl fill:#e8effb,stroke:#3d6ea5,color:#10202f
  classDef warn fill:#fdf3e3,stroke:#b7863a,color:#2d1f0c
  classDef human fill:#f1ebfa,stroke:#7a5aa8,color:#20132f
  classDef bad fill:#fbeeee,stroke:#a85252,color:#2d1212
  classDef ok fill:#eef6ee,stroke:#4a8055,color:#12261a
  class D,N,R,RES ctrl
  class RW,RK warn
  class W human
  class F bad
  class DN ok
```

- 触发 `rework_implement` 的是 `static_gate`/`adequacy` 拒绝与**非瞬态** CI 失败；超时、限流、连接等瞬态 CI 失败在调用 repair-brief 模型前直接重试当前节点。
- 每个有状态节点后都会把 `PipelineState` 写进 SQLite checkpoint，因此崩溃或换进程后能从同一位置继续。
- `awaiting_human` 分两种：停在 `spec`（模型提出未决问题或置信度 < 0.60）用 `resume-spec --clarification`——澄清**不是**批准，它会重新生成并重新校验 spec；停在 `review` 用 `resume-review`。
- `retry-stage` 会失效目标阶段及其全部下游工件。不要绕开这些入口直接调用阶段去「修」一条已持久化的运行，也不要删除账本来规避状态不一致。

---

## 3. implement 内环：受控改码与修复事务

```mermaid
flowchart TB
  P["Plan 的任务与文件清单"]
  C["retrieval.CodeRetriever<br/>AST + 正则符号索引 · BM25<br/>带真实行号的 code context<br/>计划内文件是强制 grounding"]
  G["CodingAgentAdapter.propose_patch<br/>结构化 JSON → 完整 unified diff"]
  NM["规范化链 · 只碰结构不碰语义<br/>行尾 → 结尾换行 → hunk 计数 → 尾部上下文"]
  PATH["路径安全检查<br/>解析 Git 根并绑定靶仓库目录"]
  CK{"git apply --check"}
  DG["diagnose_unified_diff<br/>只读定位缺陷 · DIAGNOSIS 回灌"]
  AP["应用到沙箱 → PolicyEngine 决策"]
  T["沙箱内执行测试<br/>Docker 断网或 process 降级"]
  FB["build_structured_feedback<br/>按测试名/位置/诊断有界压缩"]
  L{"RepairLoop 预算<br/>PIPELINE_REPAIR_BUDGET 默认 3"}
  RS["restore_repair_base<br/>local 恢复业务树<br/>GitHub reset 到捕获祖先并清 untracked"]
  FK["Impl.failure.kind<br/>patch_apply_failed<br/>no_coding_strategy<br/>repair_budget_exhausted"]
  OK["Impl + TestResults + PatchProposal<br/>交给 static_gate"]

  P --> C --> G --> NM --> PATH --> CK
  CK -->|"拒绝"| DG
  CK -->|"通过"| AP --> T
  T -->|"失败"| FB
  T -->|"通过"| OK
  DG --> L
  FB --> L
  L -->|"仍有预算"| RS --> G
  L -->|"耗尽"| FK

  classDef ctrl fill:#e8effb,stroke:#3d6ea5,color:#10202f
  classDef base fill:#fdf3e3,stroke:#b7863a,color:#2d1f0c
  classDef ok fill:#eef6ee,stroke:#4a8055,color:#12261a
  classDef bad fill:#fbeeee,stroke:#a85252,color:#2d1212
  class P,C,G ctrl
  class NM,PATH,CK,AP,T,RS,L base
  class OK ok
  class DG,FB,FK bad
```

- **检索**：Python AST + 多语言正则符号索引与无依赖 BM25（ASCII 标识符之外额外索引 CJK 二元组）；`render_numbered_source()` 给每行加真实行号，计划内文件按 max-min 公平分配共享预算，装不下时必须在文件正文内标注被省略的行号区间，不允许静默截断。
- **规范化只碰 git 用来读取补丁的结构**：条件性归一 CRLF、补结尾换行、重算 hunk 行数、按沙箱原文补齐尾部上下文；路径、hunk 起始行与任何增删行一律不动。最终证据保存的是实际验证并应用的那份规范化 diff。
- **补丁从未应用成功 ≠ 测试真的跑失败**：前者 `TestResults` 必须保持全零，原因由 `Impl.failure` 承载，runner 的 failure class 直接取 `kind`；只有真跑过测试才记 `repair_budget_exhausted`。
- **修复是事务**：`RepoAdapter` 的 capture / restore / discard 让 local 目录快照与 GitHub commit reset 共享同一语义；`.venv`、`.pipeline-artifacts` 与工具 cache 不参与洁净度判定、哈希、检索与扫描。

---

## 4. 工件链与审批失效

```mermaid
flowchart TB
  R0["仓库符号索引 + BM25 检索"]
  SP["Spec<br/>验收标准 → 命名测试<br/>假设 / 未决问题 / 置信度"]
  PL["Plan<br/>逐条保留 AC 到测试的完整映射"]
  IM["Impl / PatchProposal / TestResults<br/>失败时带 ImplFailure"]
  ST["StaticReport + AdequacyReport<br/>未启动的工具进 unavailable_tools"]
  EV["EvidenceBundle → 内容指纹<br/>策略版本 · 产物清单 · LLM 调用<br/>已校验的 repair brief"]
  RT["ReviewTicket<br/>可选 advisory 阅读辅助<br/>须绑定当前指纹且指向 diff 新增行"]
  RD["ReviewDecision · 人工批准或拒绝"]
  CI["CIReport"]
  RL["ReleasePlan"]
  LN["LearningReport"]
  INV["旧审批立即失效<br/>实现提交 / 策略版本 / diff /<br/>策略决策 / 产物清单 / PR head 变化"]

  R0 --> SP --> PL --> IM --> ST --> EV --> RT --> RD --> CI --> RL --> LN
  EV -. "任一输入变化" .-> INV
  INV -. "必须重新走人审" .-> RT

  classDef art fill:#eef6ee,stroke:#4a8055,color:#12261a
  classDef human fill:#f1ebfa,stroke:#7a5aa8,color:#20132f
  classDef bad fill:#fbeeee,stroke:#a85252,color:#2d1212
  class R0,SP,PL,IM,ST,EV,CI,RL,LN art
  class RT,RD human
  class INV bad
```

---

## 5. 信任边界

| 关注点 | 模型可以做 | 由确定性代码或人负责 |
| --- | --- | --- |
| 需求 | 产出 Spec、假设、未决问题、置信度 | 是否放行：有未决问题或置信度 < 0.60 就停在 `spec` 等人 |
| 计划 | 产出任务与文件清单 | AC 到测试的映射由确定性校验强制原样保留，不得改写 |
| 改码 | 产出完整 unified diff | 补丁必须过路径、`git apply`、策略与测试，模型输出不得直接写入靶仓库 |
| 质量 | 产出 `QualityRepairBrief` 作为下一轮反馈与证据 | 门禁结论；生成/脱敏/grounding 任一失败即回退到确定性反馈 |
| 评审 | 产出 advisory 阅读辅助 | 批准或拒绝；指纹不匹配、PR head 变化或被要求修改时审批必须失效 |
| 发布 | 产出发布计划文本 | 合并与真实发布；`release` 目前只生成模拟 staging/canary 计划 |

**当前实现的诚实边界**：生成测试与存量测试尚未分账，因此生成测试不是独立放行证据；`coverage_before` 仍为 0，mutation testing 未实现；显式选择 `process` 沙箱且缺少 `pytest-cov` 时会启用仅供演示的覆盖率估算。Docker 模式默认使用自带全部扫描器的门禁镜像并要求扫描完整，缺工具时在调用模型前停止；镜像内的 Semgrep 规则只覆盖一小组高信号问题，漏洞库是构建当天的快照。显式选择 `process` 时缺失工具只记录、不拦截。生产门禁不能只依赖测试通过数或 0.70 整体覆盖率。

---

## 6. 端口 × 后端矩阵

| 端口 | local（默认） | github-pr | 托管模型（三选一） |
| --- | --- | --- | --- |
| `LLMAdapter` | `LocalLLMAdapter`（离线确定性） | 同左或托管模型 | `ClaudeAdapter` / `QwenAdapter` / `GLMAdapter` |
| `CodingAgentAdapter` | 无密钥时**缺席**，implement 诚实失败 | 同左 | `PIPELINE_CODING_AGENT` 选 `claude_patch` / `qwen_patch` / `glm_patch` |
| `RepoAdapter` | `LocalRepoAdapter`：复制靶仓库到 `.pipeline/runs/<run_id>/sandbox` | `GitWorktreeRepoAdapter`：真实 `ai/<run_id>` 分支与 worktree | — |
| `ScannerAdapter` | `LocalScannerAdapter` | `GitHubScannerAdapter` + 真实 check runs | — |
| `ReviewAdapter` | `LocalReviewAdapter`，可 `--auto-approve` | `GitHubReviewAdapter`，即使带 `--auto-approve` 也必须等真实人工 GitHub 审批 | — |
| `ReleaseAdapter` | `LocalReleaseAdapter`（本地流水线恒用它） | 同左 | 适配器虽有 `generate_release_plan`，本地流水线不使用 |
| `LedgerStore` | `SQLiteLedger` → `.pipeline/ledger.sqlite3` | 同左 | — |

模型选择逻辑集中在 `adapters/local.py` 的 `build_model_adapters()`，两种运行模式共用；所有托管供应商共用 `adapters/structured.py` 的 prompt、脱敏、schema 校验、有界重试与调用遥测，`glm.py` / `qwen.py` 只描述各自 endpoint，`claude.py` 另用官方 `anthropic` SDK 发送请求。未配置密钥时回落到离线栈，`RunRecord.model` 记为 `local-offline` 而非某个模型名。

---

## 7. 隔离与凭据边界

```mermaid
flowchart TB
  H1["宿主进程 · PipelineRunner<br/>持有模型密钥与 GITHUB_TOKEN"]
  H2["出站 HTTPS<br/>校验初始 URL 与每次重定向的<br/>scheme / origin / base path"]
  X1["沙箱：靶仓库副本或 worktree"]
  X2["依赖安装：唯一允许联网的步骤<br/>按清单指纹复用 .venv<br/>失败即 DependencyProvisionError"]
  X3["测试与扫描：恒为 network none<br/>非 root · 丢弃 capabilities<br/>不继承宿主完整环境"]
  O1["redaction.py 先脱敏"]
  O2["产物 + SHA-256 清单 + LLM 调用记录"]

  H1 --> H2
  H1 --> X1 --> X2 --> X3 --> O1 --> O2
  H2 -. "凭据永不进入沙箱环境变量" .-x X3

  classDef ctrl fill:#e8effb,stroke:#3d6ea5,color:#10202f
  classDef base fill:#fdf3e3,stroke:#b7863a,color:#2d1f0c
  classDef ok fill:#eef6ee,stroke:#4a8055,color:#12261a
  class H1,H2 ctrl
  class X1,X2,X3 base
  class O1,O2 ok
```

Docker 不可用时降级为 `process`，**没有网络隔离**；有效隔离级别必须记录在 `PipelineState`、证据包与运行记录中，不得当作等价安全边界。

---

## 8. 源码定位

| 区域 | 关键文件 |
| --- | --- |
| 编排与 CLI | `src/pipeline/runner.py`、`cli.py` |
| 契约与状态 | `src/pipeline/contracts.py`、`state.py` |
| 十阶段 | `src/pipeline/stages/`（`base.py` 提供统一 `generate → verify` 模板） |
| 端口与后端 | `src/pipeline/adapters/{base,local,structured,claude,glm,qwen,github}.py` |
| 受控改码 | `src/pipeline/{retrieval,patches,repair}.py` |
| 受控模型辅助 | `src/pipeline/assistance.py` |
| 策略与隔离 | `src/pipeline/{policy,sandbox,tools}.py` |
| 证据与持久化 | `src/pipeline/{artifacts,storage,redaction,observability}.py` |
| 配置与通用函数 | `src/pipeline/{settings,utils}.py` |
