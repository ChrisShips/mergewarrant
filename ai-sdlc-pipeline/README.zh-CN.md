# MergeWarrant 流水线

这是 [MergeWarrant](../README.zh-CN.md) 的命令行与编排核心：一套本地优先的 AI 原生交付流水线参考实现。设计说明见 [Architecture.md](Architecture.md)。

当前项目的目标不是直接成为生产级平台，而是先把核心架构跑通：把每个 SDLC 环节都建模成
`生成 -> 验证 -> 放行` 的单元格，并让一句自然语言需求可以经过完整本地流水线，产出带证据包、
带指纹绑定审批边界的本地合并结果。

默认路径完全离线运行。已配置的 `github-pr` 模式会使用真实 git worktree、GitHub PR、GitHub
review 和 GitHub Actions check run，但仍停在 merge 前，由人类在 GitHub 中合并。LLM 调用可以
可选走 Claude、GLM/Z.ai 或百炼 Qwen adapter；发布平台、Milvus、可观测后端等其他外部系统仍通过 adapter 接口和本地实现来表示。

## 核心架构

> 一条主线贯穿全局：整条流水线只是同一个**验证门控单元（生成 → 验证 → 放行）**在 SDLC 上的自相似平铺。
> 真正的工程量不在提示词，而在**造确定性验证器、划不可逆信任边界、编排多细胞的自愈控制流**。
> 下面三张图分别从「宏观分层」「单元细胞与控制流」「信任边界与治理」三个侧面刻画该形状。

### 图 1 · 宏观分层架构

```mermaid
flowchart TB
    NL["自然语言意图 · 一句话需求"]

    subgraph CP["控制平面：编排状态机（系统中唯一新建的一层）"]
        ORCH["有向状态机编排器<br/>条件路由 · 有界重试与退避 · 质量门回退实现<br/>人审暂停/恢复 · 检查点崩溃恢复 · 下游产物级联失效"]
    end

    subgraph PIPE["SDLC 流水线：十个『生成→验证→放行』验证门控单元（贯穿横切骨架）"]
        direction LR
        S1["①规约"]
        S2["②计划"]
        S3["③实现"]
        S4["④静态门"]
        S5["⑤充分性"]
        S6["⑥证据组装"]
        S7["⑦人审 ★信任边界"]
        S8["⑧CI"]
        S9["⑨发布"]
        S10["⑩学习"]
        S1 --> S2 --> S3 --> S4 --> S5 --> S6 --> S7 --> S8 --> S9 --> S10
        S4 -. 未过·回退 .-> S3
        S5 -. 未过·回退 .-> S3
        S8 -. 未过·回退 .-> S3
    end

    subgraph PORTS["端口与适配器：可替换后端的契约边界"]
        direction LR
        P1["LLM"]
        P2["编码代理"]
        P3["仓库 / 沙箱"]
        P4["扫描器"]
        P5["评审"]
        P6["发布"]
        P7["账本"]
    end

    subgraph BE["后端实现（运行时选择）"]
        direction LR
        B1["本地离线栈<br/>确定性 · 零外部依赖"]
        B2["GitHub + 模型栈<br/>真实 PR/CI · 结构化模型输出"]
    end

    subgraph SPINE["横切骨架：治理与安全底座"]
        direction LR
        X1["受控沙箱<br/>隔离·最小权限·默认断网·凭证不入"]
        X2["版本化策略引擎<br/>路径管控·爆炸半径上限"]
        X3["证据包 + 内容指纹<br/>审批绑定·改动即失效"]
        X4["代码检索<br/>多语言符号索引 + 相关性排序"]
        X5["持久化账本<br/>检查点·运行记录·产物清单(哈希)"]
        X6["可观测 + 脱敏<br/>trace/metrics · 落盘前脱敏"]
    end

    NL --> ORCH
    ORCH ==>|"逐单元驱动 / 回收门控结果"| PIPE
    PIPE ==> PORTS
    PORTS ==> BE

    classDef entry fill:#1e293b,stroke:#0f172a,color:#f8fafc;
    classDef control fill:#312e81,stroke:#1e1b4b,color:#e0e7ff;
    classDef cell fill:#0f3d3e,stroke:#134e4a,color:#ccfbf1;
    classDef boundary fill:#7c2d12,stroke:#431407,color:#fed7aa,stroke-width:3px;
    classDef port fill:#1e3a5f,stroke:#0c2237,color:#dbeafe;
    classDef backend fill:#374151,stroke:#1f2937,color:#f3f4f6;
    classDef spine fill:#3f3f46,stroke:#27272a,color:#e4e4e7;

    class NL entry;
    class ORCH control;
    class S1,S2,S3,S4,S5,S6,S8,S9,S10 cell;
    class S7 boundary;
    class P1,P2,P3,P4,P5,P6,P7 port;
    class B1,B2 backend;
    class X1,X2,X3,X4,X5,X6 spine;
```

**深度看点**：编排状态机是唯一新增的一层，只负责*路由*，SDLC 业务逻辑留在各单元内（声明式工作流）；端口/适配器把「本地离线确定性栈」与「GitHub + 模型栈」做成可运行时切换的同构后端；横切骨架（沙箱 / 策略 / 指纹 / 检索 / 账本 / 可观测）贯穿全部单元，与具体单元解耦。

### 图 2 · 单元细胞与自愈控制流

```mermaid
flowchart TB
    subgraph CELL["每个 SDLC 环节 = 一个同构『细胞』"]
        G["生成域<br/>AI / 本地生成器出候选<br/>概率 · 可错 · 碰不到真实动作"]
        V["验证域<br/>确定性验证器判定<br/>测试 / 静态 / 充分性 / 策略 / 人"]
        GATE{"放行门"}
        G --> V --> GATE
    end

    GATE -->|"自动通过"| ADV["推进下一细胞"]
    GATE -->|"需要人"| HUMAN["暂停 → 等待人审 → 恢复"]
    GATE -->|"打回"| ROUTE{"编排器路由（带反馈）"}

    ROUTE -->|"瞬时 / 可重试"| RETRY["有界重试 + 退避<br/>反馈回灌生成域"]
    ROUTE -->|"质量门未过"| REWORK["回退『实现』单元<br/>级联失效下游产物"]
    ROUTE -->|"预算耗尽 / 人审否决"| FAIL["终止：失败<br/>不可静默放行"]
    RETRY -.-> G
    REWORK -.-> IMPL

    subgraph IMPLZOOM["『实现』单元放大：受控自治的有界修复闭环"]
        IMPL["实现单元入口"]
        SBX["在受控沙箱内执行<br/>隔离 · 最小权限 · 默认断网"]
        RET["检索相关代码<br/>符号索引 + 排序（字节预算内）"]
        PATCH["编码代理产出补丁候选"]
        APPLY["预检并应用补丁<br/>失败 → 结构化错误反馈"]
        TEST["沙箱内执行测试"]
        FB{"全绿？"}
        IMPL --> SBX --> RET --> PATCH --> APPLY --> TEST --> FB
        FB -->|"否：失败用例 + 轨迹回灌"| RET
        FB -->|"是"| OUT["产出实现 + 修复轨迹"]
    end

    CKPT["每步前后落检查点<br/>崩溃可从最近检查点恢复"]
    CKPT -. 贯穿 .-> CELL
    CKPT -. 贯穿 .-> IMPLZOOM

    classDef gen fill:#0f3d3e,stroke:#134e4a,color:#ccfbf1;
    classDef ver fill:#1e3a5f,stroke:#0c2237,color:#dbeafe;
    classDef gate fill:#312e81,stroke:#1e1b4b,color:#e0e7ff;
    classDef good fill:#14532d,stroke:#052e16,color:#dcfce7;
    classDef bad fill:#7f1d1d,stroke:#450a0a,color:#fecaca;
    classDef infra fill:#3f3f46,stroke:#27272a,color:#e4e4e7;

    class G gen;
    class V ver;
    class GATE,ROUTE,FB gate;
    class ADV,HUMAN,OUT good;
    class RETRY,REWORK,SBX,RET,PATCH,APPLY,TEST,IMPL,CKPT infra;
    class FAIL bad;
```

**深度看点**：每个环节同构为一个细胞，其自治程度由验证器质量决定；放行门的三个出口被编排器路由成「推进 / 有界重试退避 / 质量门回退实现 / 人审 / 预算耗尽即失败」——错误绝不静默放行。实现单元是最复杂的细胞：在受控沙箱内做「检索 → 出补丁 → 预检应用 → 跑测试 → 结构化失败反馈回灌」的有界修复闭环，每步前后持久化检查点以支持崩溃恢复。

### 图 3 · 信任边界与证据治理流

```mermaid
flowchart LR
    subgraph PRE["信任边界之前：全部在沙箱内 · 可回滚 · AI 活在此侧"]
        VR["各确定性验证器报告<br/>测试 · 静态 · 充分性 · 策略"]
        EB["证据包组装<br/>意图 / 规约 / 计划 / diff / 各验证报告 / 风险分"]
        FP["内容指纹<br/>对提交与策略版本内容寻址"]
        VR --> EB --> FP
    end

    HUMAN["⑦ 人审 ★唯一不可逆信任边界<br/>审证据与风险分，而非通读代码<br/>批准绑定到指纹"]

    subgraph POST["边界之后：真实、不可逆动作（人 / 确定性系统执行）"]
        MERGE["合并<br/>本地合并标记 / GitHub 由人合并"]
        CI["CI 全绿门<br/>与人同一套门禁 · 无快车道"]
        REL["发布<br/>受控 · 可模拟 · 危险动作 gated"]
        MERGE --> CI --> REL
    end

    LEDGER["持久化账本<br/>检查点 · 运行记录 · 评审 · 产物清单"]
    GOLDEN["闭环学习<br/>仅『合并且存活』案例可沉淀为正样本"]

    FP --> HUMAN
    HUMAN -->|"批准（指纹匹配）"| MERGE
    HUMAN -->|"指纹失配 → 旧批准作废"| STALE["拒绝陈旧批准<br/>需重新评审"]
    HUMAN -->|"否决"| REJ["终止"]
    REL --> GOLDEN
    PRE -. 留痕 .-> LEDGER
    POST -. 留痕 .-> LEDGER

    classDef pre fill:#0f3d3e,stroke:#134e4a,color:#ccfbf1;
    classDef boundary fill:#7c2d12,stroke:#431407,color:#fed7aa,stroke-width:3px;
    classDef post fill:#1e3a5f,stroke:#0c2237,color:#dbeafe;
    classDef infra fill:#3f3f46,stroke:#27272a,color:#e4e4e7;
    classDef bad fill:#7f1d1d,stroke:#450a0a,color:#fecaca;

    class VR,EB,FP pre;
    class HUMAN boundary;
    class MERGE,CI,REL post;
    class LEDGER,GOLDEN infra;
    class STALE,REJ bad;
```

**深度看点**：全流程只有一处把概率产物变成不可逆动作——人审合并；此前一切在沙箱内、可回滚。人审看的是**证据包 + 风险分**而非通读代码，批准**绑定内容指纹**，提交或策略一变指纹即失效、旧批准作废（防 TOCTOU）。CI 与人类同一套门禁、无快车道；仅「合并且存活」的案例才回流为正样本，让流水线自我增强。

> 说明：图示刻画的是**架构形状与信任边界**。真正的工程量在于各确定性验证器的实现、路由失败分类与级联失效逻辑、沙箱隔离加固、指纹合成与陈旧检测等——这些由本仓库代码承载，不在图中展开。

## 快速开始

```bash
cd ai-sdlc-pipeline
# macOS/Homebrew Python 遵循 PEP 668，先在项目内创建虚拟环境
python3 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
python -m pip install -e .
export PIPELINE_SANDBOX_MODE=process
ai-sdlc run --intent "给任务列表接口加分页" --target-repo ../toy-service --scenario pagination --auto-approve
ai-sdlc status --run-id <run-id> --target-repo ../toy-service
ai-sdlc inspect --run-id <run-id> --target-repo ../toy-service
```

`--auto-approve` 会在演示成功后把分页改动写回 `../toy-service`；请仅对可丢弃的靶仓库运行。后续终端会话先执行 `source .venv/bin/activate`，再运行 `ai-sdlc` 命令。这里显式使用 `process` sandbox 是为本地演示复用该虚拟环境；它没有 Docker 的网络隔离，不应用于不受信任的代码。

对失败节点做单独重试（保留仍然有效的上游产物）：

```bash
ai-sdlc retry-stage \
  --run-id <run-id> \
  --stage plan \
  --reason "仓库索引已更新" \
  --target-repo ../toy-service
```

续跑中途被中断的 run（例如进程被杀），从最近一次 checkpoint 继续：

```bash
ai-sdlc resume --run-id <run-id> --target-repo ../toy-service
```

当生成的 specification 有未决问题，或置信度低于自动放行阈值时，run 会在 `spec` 暂停。用澄清
信息重新生成并验证候选；这**不是**批准动作：

```bash
ai-sdlc resume-spec \
  --run-id <run-id> \
  --clarification "保留现有分页 envelope 和 CRUD 语义。" \
  --target-repo ../toy-service
```

GitHub PR demo 模式：

```bash
export GITHUB_TOKEN=...
ai-sdlc run \
  --intent "给任务列表接口加分页" \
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

可选托管模型 patch-agent 模式。目前支持两个供应商，由 `PIPELINE_CODING_AGENT` 选择；被选中的
供应商同时充当 LLM adapter 和 coding agent。

Claude（Anthropic API）：

```bash
export ANTHROPIC_API_KEY=...
export PIPELINE_CODING_AGENT=claude_patch
export PIPELINE_CLAUDE_MODEL=claude-opus-5-6   # 默认
export PIPELINE_CLAUDE_EFFORT=medium           # 默认；可选 low、medium、high、xhigh、max

ai-sdlc run \
  --intent "任务列表接口支持按 completed 状态过滤" \
  --target-repo ../toy-service
```

Claude adapter 使用官方 `anthropic` SDK，以流式方式接收响应。Claude 不接受 `temperature`，思考强度由
`PIPELINE_CLAUDE_EFFORT` 控制（设为空则不发送该字段）；思考始终开启，并按输出 token 计费。其他选项：
`PIPELINE_CLAUDE_MAX_TOKENS`（默认 `64000`）、`PIPELINE_CLAUDE_TIMEOUT_SECONDS`（`300`）、
`PIPELINE_CLAUDE_MAX_RETRIES`（`2`）和 `PIPELINE_CLAUDE_BASE_URL`。请求被安全分类器拒绝时，API 可能改由另一个
Claude 模型回答，调用记录会写明实际作答的模型；设置 `PIPELINE_CLAUDE_FALLBACKS=0` 可关闭。密钥只读
`ANTHROPIC_API_KEY`：`ANTHROPIC_AUTH_TOKEN` 属于下面的 GLM 配置，填在那里会被发给 Z.ai。Claude Opus 5.6
要求 Anthropic 组织保留数据 30 天。

GLM/Z.ai：

```bash
export ZAI_API_KEY=...
export PIPELINE_CODING_AGENT=glm_patch
export PIPELINE_GLM_PROTOCOL=anthropic   # 默认；如果走 /chat/completions，可设为 openai
export PIPELINE_GLM_MODEL=glm-5.2
export PIPELINE_SANDBOX_MODE=process

ai-sdlc run \
  --intent "给任务列表接口加分页" \
  --target-repo ../toy-service \
  --auto-approve
```

阿里云百炼（Model Studio / DashScope）的 Qwen3.8-Max：

```bash
export DASHSCOPE_API_KEY=...             # 也接受 QWEN_API_KEY
export PIPELINE_CODING_AGENT=qwen_patch
export PIPELINE_QWEN_MODEL=qwen3.8-max   # 默认
export PIPELINE_QWEN_ENABLE_THINKING=0   # 有界的非流式 JSON 调用
export PIPELINE_SANDBOX_MODE=process

ai-sdlc run \
  --intent "给任务列表接口加分页" \
  --target-repo ../toy-service \
  --auto-approve
```

Qwen adapter 只走百炼的 OpenAI 兼容端点（默认
`https://dashscope.aliyuncs.com/compatible-mode/v1`），未实现 DashScope 原生协议。业务空间专属域名
或非北京地域用 `PIPELINE_QWEN_BASE_URL` 覆盖，例如
`https://<WorkspaceId>.cn-beijing.maas.aliyuncs.com/compatible-mode/v1`。其它开关：
`PIPELINE_QWEN_MAX_TOKENS`（默认 `8192`）、`PIPELINE_QWEN_TEMPERATURE`（`0.1`）、
`PIPELINE_QWEN_TIMEOUT_SECONDS`（`120`）、`PIPELINE_QWEN_MAX_RETRIES`（`2`），以及
`PIPELINE_QWEN_ENABLE_THINKING`。百炼当前会为 `qwen3.8-max` 默认开启深度思考；流水线等待完整的
非流式 JSON 响应，因此适配器会把该模型未设置的值安全归一为 `false`。只有明确接受额外延迟和
token 成本时才设为 `1`；其它模型 ID 仍保留三态行为，变量未设置时不发送该字段。

仓库根的 Console 可从一句需求驱动同一条托管模型 + `github-pr` 路径，同时把目标固定为
`../toy-service`。设置 `CONSOLE_ACTIONS_ENABLED=1`、`GITHUB_TOKEN`、所选供应商对应的模型密钥
（`glm_patch` 用 `ZAI_API_KEY`/`ANTHROPIC_AUTH_TOKEN`，`qwen_patch` 用 `DASHSCOPE_API_KEY`，`claude_patch` 用 `ANTHROPIC_API_KEY`）、
`PIPELINE_GITHUB_REPO=owner/repo` 和显式 `PIPELINE_BASE_REF` 后，运行
`../start-console.command`。服务端会先检查目标工作树干净，并要求本地与 GitHub base SHA
完全一致，再创建 checkpoint/worktree。人工审批仍在 GitHub 完成；Console 只同步当前 head
审批和 required checks，不会合并。

GitHub run 被中断后可由全新进程恢复。继续前，仓库适配器会验证预期 worktree 路径、目标相对
路径、分支和已记录 commit SHA，再重建内部映射；worktree 遗失、越界或不匹配时会诚实拒绝，
不会静默重建。每次 repair proposal 都从同一个已捕获的干净 HEAD 开始，上一轮即使已经提交但测试
失败，也会在下一轮前回退。旧版若留下“文件已复制回去、HEAD 仍停在尝试提交”的状态，只有目标树
与近期某个祖先精确一致时才自动校正；有歧义或夹杂无关改动时 fail closed。

没有所选供应商的密钥时，默认本地路径仍完全离线，使用内置 local adapters（run record 也会诚实地把
模型记为 `local-offline`）。配置模型 key 后，流水线会用经过 schema validation 的模型输出生成
spec 候选、plan、patch proposal、
risk summary、质量门失败后的 repair brief、review 阅读辅助和 learning report。spec 的每条验收标准必须
映射到测试；plan 还必须把每个测试名绑定到已识别测试路径下的 test task symbol。存在未决问题或置信度
低于 `0.60` 时，必须用 `resume-spec` 澄清。repair brief 只能辅助返工，不能改变 static/adequacy/CI
结论；对应实现尝试失效时会被清空，瞬态 CI 失败也不会请求模型建议。review 辅助只能帮助人读证据，
不能批准或拒绝变更。所有模型 payload
在发送前都会脱敏。patch proposal 必须是合法 unified diff；系统会检查路径安全，用 `git apply --check`
预检并应用补丁，再进入 policy gate 和后续门禁。每轮都必须针对同一份原始 code context 重新生成完整
diff：后一个 hunk 不能把前一个 hunk 的新增行当作原始上下文，同文件的重叠修改必须合并。只读诊断会
明确指出这种“postimage 被当成 preimage”的错误，但不会改写补丁或放宽门禁。两个托管 adapter 虽都
提供模拟 release-plan 方法，但当前流水线的 release 阶段仍固定使用确定性的 local release adapter。

常用运行时开关：

```bash
export PIPELINE_TEST_COMMAND="python -m pytest"
export PIPELINE_REQUIRE_REAL_TOOLS=1                   # 未设置时：docker 开启，显式 process 关闭
export PIPELINE_SANDBOX_MODE=docker
export PIPELINE_DOCKER_IMAGE=mergewarrant-gates:local  # 默认值；由 docker/gates 构建
export PIPELINE_SEMGREP_CONFIG=/opt/gates/semgrep.yml  # docker 默认值；process 模式为 auto
export PIPELINE_POLICY_PATH=ai-sdlc-policy.toml
export PIPELINE_ARTIFACTS_DIR=.pipeline/artifacts
export PIPELINE_GITHUB_USE_BRANCH_PROTECTION=1
export PIPELINE_PR_BODY_JSON_LIMIT=20000
export PIPELINE_REPAIR_BUDGET=3                        # implement 阶段有界修复迭代次数
export PIPELINE_MAX_ATTEMPTS=3                          # 默认的节点级图重试预算
export PIPELINE_STAGE_MAX_ATTEMPTS="plan=4,ci=5"       # 可选的按节点重试上限
export PIPELINE_RETRY_BACKOFF_SECONDS="0,1,5"          # 有界重试退避序列（秒）
export PIPELINE_RETRY_JITTER_SECONDS=0.25               # 每次退避额外加入的可选抖动
export PIPELINE_RETRIEVAL_MAX_BYTES=40000             # 每次尝试的渲染后代码上下文预算（计划内文件不会被静默截断）
export PIPELINE_SPEC_CONTEXT_BYTES=20000              # spec 阶段的代码上下文字节预算（0 表示关闭）
export PIPELINE_PIP_INDEX_URL=https://pypi.org/simple # sandbox 依赖安装使用的包索引
export PIPELINE_SANDBOX_BUILD_DEPS=1                  # 在隔离 venv 中安装目标仓库依赖（docker）
export PIPELINE_SANDBOX_KEEP=0                        # 终态后是否保留 sandbox 工作树
```

`PIPELINE_SANDBOX_MODE=docker` 是默认值，也是真正的隔离边界：工具命令在 Docker 中运行，drop
capabilities、启用 `no-new-privileges`、只保留安全环境变量（凭证不会传入容器）、非 root 用户，
并限制 CPU/内存/进程数。目标仓库依赖会在一个 build 步骤里安装到隔离的 `.venv`，而该步骤是唯一
允许联网的环节；PEP 621 项目还会随 editable 包安装首个已声明的 `test`、`tests`、`testing` 或
`dev` 可选依赖组。依赖清单和安装命令会形成指纹，只有安装成功且指纹仍匹配的环境才会复用；`.venv`
与流水线运行产物不参与仓库复制、哈希或源码扫描。测试和扫描始终以 `--network none` 运行。Docker 不可用时会降级到 process mode，
该模式**没有网络隔离**——实际隔离级别会作为 `sandbox_isolation` 记录进 evidence bundle 和 run
record。快速开始之所以用 process mode，只是因为它复用你安装 editable package 的 Python 环境。

可选仓库策略文件：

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

## 当前能构建什么

- 十个流水线阶段：`spec`、`plan`、`implement`、`static_gate`、`adequacy`、`assemble`、`review`、`ci`、`release`、`learn`。
- 使用 LangGraph 状态机做编排：显式条件路由、每个节点后的 SQLite checkpoint、有界重试/退避、质量门禁回退 `implement`、spec 澄清暂停/恢复，以及人工 review 暂停/恢复。
- 结构化 spec 候选包含假设、未决问题、置信度、可观察的验收标准；每条验收标准必须映射到测试，并绑定到 test-path-grounded plan task。
- 人审边界前的 evidence bundle 和 fingerprint-bound review；AI review assistant 只能附加与 diff 新增行绑定的发现和问题，不能批准或拒绝；同一 evidence fingerprint 重试 review 时复用已有 ticket/report。
- 可选托管模型 adapter（Claude、GLM/Z.ai、百炼 Qwen3.8-Max）：通过 Anthropic-compatible 或 OpenAI-compatible 协议生成结构化产物、确定性质量门失败后的 repair diagnosis、review 阅读辅助和 unified-diff patch proposal。
- patch proposal 的策略检查：allowed/blocked path、changed-file 限制、changed-line 限制、required checks、required reviewers。
- redacted artifact store：保存阶段产物、diff、可追溯 repair brief、review assistant report、LLM call record、tool log，并把 artifact manifest 落到 SQLite。
- process/Docker 两种工具执行路径，用于测试、静态门禁和 coverage 门禁，并支持 `PIPELINE_REQUIRE_REAL_TOOLS=1`。
- 可选 GitHub PR 模式：创建真实 branch/commit/PR，把 approval 绑定到 PR head SHA，轮询 required GitHub Actions checks 或 branch-protection required checks，并在 `ready_to_merge` 停止。
- 用 SQLite 保存 checkpoint、review、run record、artifact manifest。
- 本地 adapter：仓库操作、扫描器、review、CI、release、learning。
- 在 `toy-service` 上跑通分页 demo：自然语言意图进入，sandbox 里生成改动，跑测试，通过门禁，模拟 review/CI/release/learn，最终得到本地 `merged` 状态。

## 能力边界

离线（无 LLM key）时，通用代码生成在物理上不可能——没有模型。本项目交付的是让 AI coding agent
真正可用的**基础设施**：有界的结构化修复闭环、多语言检索、依赖隔离的 sandbox。行为是明确的：

- 分页场景在离线下确定性地端到端跑通（demo + 回归测试）。
- 其它任意意图在无 key 时会在 implement 阶段**诚实拒绝**（`no coding strategy available`），而不是假装通过。
- 真正的通用代码生成需要配置 coding agent（`PIPELINE_CODING_AGENT=claude_patch` + `ANTHROPIC_API_KEY`、
  `qwen_patch` + `DASHSCOPE_API_KEY`，或 `glm_patch` + `ZAI_API_KEY`），它会驱动同一套修复闭环。

## 当前状态

这个仓库已经完成了“本地优先端到端参考实现”，但还没有完成完整工业级生产系统。

当前 demo 路径：

```text
spec -> plan -> implement -> static_gate -> adequacy -> assemble -> review -> ci -> release -> learn
```

它证明了设计文档里的核心形状：

- 每个阶段都有结构化产物。
- 每个阶段都有 verifier 和 gate。
- AI 或本地生成器只生成候选，不直接跨越真实信任边界。
- review approval 绑定 evidence fingerprint。
- sandbox 测试和静态门禁在合并前执行。
- 运行状态和证据能落到 ledger。

## 已完成或本地可用

| 模块 | 状态 | 当前实现 |
|---|---:|---|
| 阶段契约 | 已完成 | 已有 `Spec`、`Plan`、`Impl`、`StaticReport`、`AdequacyReport`、`EvidenceBundle`、review decision、CI report、release plan、learning report、run record 等 Pydantic 模型。 |
| 编排器 | 本地完成 | CLI 真实执行 LangGraph 状态机：根据结果推进、带退避重试当前节点、把 static/adequacy/CI 质量失败路由回 `implement`、在 spec 澄清或人审处暂停，并从 SQLite checkpoint 恢复。 |
| Spec 阶段 | 本地完成 | 通过配置的 LLM adapter（或确定性 local fallback）结合仓库索引和 scenario 生成结构化候选。确定性校验要求验收标准 ID 唯一、可观察、testable 且有命名测试；未决问题或置信度低于 `0.60` 时在 `spec` 暂停，等待 `resume-spec`。 |
| Plan 阶段 | 本地完成 | 生成结构化任务图，验证引用的 file/symbol 是否真实存在于目标仓库索引；复制的测试名只容忍大小写/空白差异，并要求每个映射测试作为已识别测试路径下的 test-task symbol 出现。 |
| 仓库索引 | 本地完成 | 使用 Python `ast` 扫描 Python 文件里的 class/function，形成轻量符号索引。 |
| 托管模型 adapter | P0 可用 | `StructuredModelAdapter` 统一承担 prompt、脱敏、schema validation、有限重试和调用遥测；`GLMAdapter`（Anthropic-/OpenAI-compatible Z.ai）与 `QwenAdapter`（百炼 OpenAI 兼容端点上的 Qwen3.8-Max）只负责描述各自 endpoint，`ClaudeAdapter` 另用官方 `anthropic` SDK 发送请求。三者都能生成结构化 spec、plan、patch proposal、risk summary、可追溯 repair brief、review-assistant report、learning report。它们虽有模拟 release-plan 方法，但当前 local release 阶段未接入。 |
| Coding-agent patch flow | P0 可用 | `CodingAgentAdapter` 针对原始检索文件产出完整 unified diff；repo adapter 检查 patch path、执行 `git apply --check`、应用补丁、捕获 patch proposal，并把有界诊断交给 retry。系统能识别后一个 hunk 错把前一个 hunk 新增内容当成原始上下文的情况，但不会修改补丁。 |
| Implement 阶段 | demo 可用；P0 agent path | 复制目标仓库到 sandbox 或创建 git worktree，并捕获单一干净 repair base，每个后续尝试前都先恢复。本地恢复保留 `.venv` 等隔离运行目录；GitHub 恢复同时回退 HEAD/已跟踪树并删除本轮产生的、未被忽略的 untracked 文件。最后一个真正跑过测试的尝试会保留作证据，apply/no-strategy 失败则恢复基线。 |
| Sandbox 测试门 | P0 可用 | 通过 `ToolRunner` 在 process 或 Docker 模式运行测试，把日志写到 `.pipeline-artifacts`；存在 JUnit XML 时解析报告，标准 `unittest` 输出也会准确解析 passed/failed/errors/skipped，并记录耗时和报告路径。修复 prompt 只接收有界的失败测试名、位置和诊断，不重复注入整份原始输出。 |
| Static gate | P0 混合实现 | 固定执行本地 AST/syntax/dangerous-pattern/secret/import 检查；还会运行 `ruff`、`mypy`、`semgrep`、`gitleaks` 和依赖漏洞审计。Docker 模式的工具来自门禁镜像（`docker/gates`），断网运行，并用 OSV-Scanner 按镜像内的漏洞库快照审计实际安装的包；宿主机上使用 `pip-audit`。Docker 模式要求工具齐全，缺一个就在调用模型前停止；显式选择 `process` 时只作记录，除非设置 `PIPELINE_REQUIRE_REAL_TOOLS=1`。目标显式配置 Ruff `select` 时完全尊重，否则注入稳定的 `E4,E7,E9,F` 正确性基线，避免 Ruff 升级暗中启用新的风格规则族。Semgrep 与 pip-audit 的 JSON 会解析为真实 finding；pip-audit 审计 sandbox 项目并使用可写的 artifact cache，不再误扫流水线宿主环境。工具运行错误在默认模式记录为 unavailable，而不会伪装成漏洞；强制真实工具时仍会拒绝。sandbox 生成的 JUnit/coverage XML 改用 `defusedxml`；带凭据的供应商请求会同时校验初始 URL 与每次重定向，在转发凭据前拒绝非 HTTP handler、外部明文 HTTP、内嵌凭据、歧义/穿越路径和越出配置 origin/base path 的目标（loopback HTTP 仅保留给测试）。被拒后模型可生成带证据引用的 repair brief，但确定性结论不变。 |
| Adequacy gate | P0 混合实现 | 用 `pytest-cov` 生成并解析 coverage XML。Docker 模式会把它装进沙箱虚拟环境；显式 `process` 模式缺少它时回退到仅供演示的估算。coverage 必须同时不低于原水平并达到配置阈值。Mutation testing 还没有实现。带证据引用的模型 repair brief 可指导返工，但不能让门禁通过。 |
| Policy gate | P0 可用 | 针对 patch proposal 执行版本化策略：allowed paths、blocked paths、changed-file limits、changed-line limits、required checks、required reviewers。策略结果会存 artifact 并进入 evidence。 |
| Artifact store | P0 可用 | 为阶段产物、diff、policy decision、带证据引用的 repair brief、review-assistant report、LLM calls、tool logs 写入脱敏 JSON/text artifact，并把带 SHA-256 的 artifact manifest 保存到 SQLite；返工成功后的质量快照会用当前列表替换过时 repair-brief 内容。 |
| Evidence bundle | 本地完成 | 组装 intent、spec、plan、diff、测试结果、静态扫描结果、adequacy、risk score、trace id、policy decision、当前实现尝试的已验证 repair brief、artifact manifest、LLM call records、fingerprint。fingerprint 包含 commit、policy version 和 evidence material。 |
| Fingerprint-bound review | 本地完成 | approval 绑定 evidence fingerprint；resume review 时会拒绝 stale fingerprint。可选 assistant report 必须绑定该 fingerprint，且 finding 只能引用 diff 的新增行；它不能修改 approval state。同 fingerprint 重试 review 会复用 ticket/report，避免重复评论。 |
| CI 阶段 | 本地模拟；GitHub demo 使用真实 checks | 本地模式聚合 sandbox tests、static checks、adequacy checks；GitHub 模式轮询 required check runs，也可读取 branch-protection required checks。超时、限流和连接类失败会在调用 repair-brief 模型前直接重试 CI。 |
| Release 阶段 | 模拟实现 | 生成 local-staging/canary 形态的 release plan；不会真实发布。 |
| Learn 阶段 | 部分完成 | 生成 learning report 和 `promoted_to_golden` 标志；还没有真实 golden set 生命周期。 |
| SQLite ledger | 本地完成 | 每个图节点后保存 checkpoint，同时保存 review、run record、artifact manifest 和不可变的每次执行历史。 |
| CLI | 本地完成 | 提供 `run`、`resume`、`resume-spec`、`resume-review`、`retry-stage`、`status`、`inspect`。 |
| GitHub PR demo 模式 | demo 可用 | 使用 `ai/<run_id>` git worktree，事务性回退失败的 repair commit，再创建真实最终 commit 和 PR，发布 evidence summary 和 artifact hashes，校验 current-head approval，轮询 required checks，最终停在 `ready_to_merge`。仓库自带 workflow 使用基于 Node 24 的 Gitleaks Action v3，只授予 token `contents: read` 与 `pull-requests: read`，其中后者是 Gitleaks 读取 PR commits 所需权限。 |

## 未完成项

| 模块 | 距离生产级还缺什么 |
|---|---|
| 生产级 LLM 集成 | 已有 Claude、GLM/Z.ai 与百炼 Qwen adapter 及共用的 provider 抽象，但生产级还需要更完整的成本策略、prompt 生命周期治理、更强修复循环和更广的模型/供应商测试覆盖。 |
| 通用 coding agent | implement 阶段现在由有界的结构化修复闭环驱动：每轮从同一个 adapter-owned 基线开始，检索相关代码、针对原始树生成完整补丁、应用、跑测试，并把失败用例/traceback/apply 错误作为反馈喂入下一轮（`PIPELINE_REPAIR_BUDGET`）。仍缺：更丰富的工具使用规划、跨文件重构、更广的模型/供应商覆盖。 |
| 容器/VM sandbox 隔离 | Docker 已是默认隔离边界，具备默认拒网、build 阶段把依赖装入隔离 venv、隔离级别写入证据、可选 sandbox 清理。仍缺：完整的短生命周期 VM/远程构建环境，以及基于 lockfile 的可复现安装。 |
| 语义代码检索 | 已有零依赖的多语言符号索引（Python 用 `ast`，其它语言用正则）加 BM25 检索，在字节预算内喂给 coding agent。仍缺：面向大型仓库的 embedding/向量或 tree-sitter 语义检索。 |
| 真实静态工具链 | 已在工具可用时调用 `ruff`、`mypy`、`semgrep`、`pip-audit`、`gitleaks`；生产级还缺固定工具版本、可靠安装、标准化解析器、license scanning、package-confusion checks 和 per-repo config。 |
| 真实测试充分性 | 已能在 `pytest-cov` 可用时解析 coverage XML；还缺 `mutmut` 变异测试、changed-line coverage 和按风险等级变化的阈值。 |
| GitHub PR 工作流加固 | demo 已能创建/复用 PR、发布 evidence summary、检查 current-head approval、记录 PR metadata、分页读取 review、对瞬时 API 错误做重试；生产化仍缺 CODEOWNERS/policy 集成、更强审计和运行重试策略。 |
| 真实 CI/CD 加固 | GitHub 模式已轮询 required GitHub Actions check runs，也可读取 branch-protection checks；还不负责管理 branch protection、部署、release promotion 或自动合并。 |
| 真实发布管理 | 没有真实 canary、渐进发布、SLO health check、自动回滚建议或环境 promotion。 |
| 可观测后端 | 没有部署 OpenTelemetry collector、Prometheus、dashboard、trace explorer、DORA 报表。 |
| Golden set 生命周期 | 没有只把 merged 且未 revert 的案例去重后沉淀到 durable golden set。 |
| 多 ticket 验证 | 还没有拿一组真实任务衡量成功率、lead time、返工率、失败模式。 |
| 策略治理 | 已有本地 policy engine 处理 patch shape 和路径限制；生产级还需要中央策略分发、基于角色的审批、审计留存、例外机制和组织级治理。 |

## 工业级生产化最佳实践

要把这套系统推到工业级生产环境，应该把当前项目当作 control-plane 骨架，然后逐个把 local adapter 换成 hardened production adapter。

核心原则不变：

> AI 可以生成候选，但只有确定性 verifier 和明确 gate 可以让产物跨越信任边界。

### 1. 把 adapter 边界做成真实生产边界

- `LLMAdapter`：接真实模型；使用结构化输出、严格 schema、prompt version、model version、重试上限、token/cost 记录、输出验证。
- `RepoAdapter`：使用 git worktree、短生命周期 clone 或远程执行环境；不要直接改目标仓库；每次运行按 `run_id`、branch、content fingerprint 幂等。
- `ScannerAdapter`：调用真实工具，固定工具版本，并解析机器可读输出。
- `ReviewAdapter`：创建 GitHub/GitLab PR，自动贴 evidence bundle，approval 绑定 commit SHA + policy version。
- `ReleaseAdapter`：接真实发布系统；发布和回滚仍应是 gated action，除非明确批准低风险自动化。
- `LedgerStore`：从 SQLite 升级到 Postgres 或其他 durable store，补 migrations、备份、审计、retention policy。

### 2. 加固 sandbox

生产 sandbox 应该满足：

- 每次运行使用短生命周期 git worktree、容器、VM 或远程执行环境。
- generated code 拿不到宿主机 ambient credentials。
- 默认禁止网络；需要依赖安装时只允许访问内部镜像或 allowlist。
- 限制 CPU、内存、磁盘、进程数、网络、wall-clock time。
- 基于 lockfile 可复现安装依赖。
- 捕获所有 artifact：diff、stdout/stderr、测试报告、覆盖率、scanner 报告、日志、环境元数据。
- 自动清理执行环境，但保留 evidence artifact。

### 3. 用真实 verifier 替代 heuristic

- Spec gate：每条验收标准必须能映射到测试、契约检查或明确的人审项。
- Plan gate：做 symbol grounding、codeowner 检查、依赖影响分析、blast-radius 评分、changed-file/changed-line 限制。
- Implement gate：在 sandbox 里跑目标仓库真实测试；允许 bounded iterative repair。
- Static gate：接 `ruff`、`mypy` 或仓库自己的 type checker、`semgrep`、dependency audit、secret scan、license scan、package-confusion scan。
- Adequacy gate：跑真实 coverage delta 和 mutation testing；阈值按风险等级变化。
- Review gate：高风险代码、策略变更、生产配置、认证授权、数据库迁移、发布动作必须人审。

### 4. 把 human review 当作不可逆信任边界

- PR 上必须附完整 evidence bundle。
- approval 绑定 `commit_sha + policy_version + evidence_fingerprint`。
- commit 改了、policy 改了、scanner/test 结果变了，approval 必须失效。
- 高风险改动要求 codeowner/security/DB owner/release manager 等更强审批。
- 未经组织明确批准，AI 不应点击 merge 或 deploy。

### 5. CI/CD 不给 AI 快车道

- AI 生成的改动必须走普通 PR。
- 使用和人类开发者相同的 branch protection。
- 记录 CI check run id。
- required check 缺失、过期、取消、异常 skipped 或失败都必须阻断。
- 发布最好作为 merge 后独立 gate，除非仓库已有成熟安全的自动发布体系。

### 6. 从第一天开始建设可观测

每个阶段都应该发结构化 telemetry：

- Trace 字段：`run_id`、`stage`、`attempt`、`gate`、`model`、`prompt_version`、`policy_version`、`commit_sha`、`latency_ms`、`token_count`、`cost`、`artifact_ids`。
- Metrics：阶段通过率/拒绝率、重试次数、lead time、review latency、CI failure rate、revert rate、incident rate、cost per successful change、manual intervention rate。
- Logs：持久化前必须脱敏 secret 和个人数据。
- Dashboard：看流水线 ROI 和瓶颈，不只看模型准确率。

### 7. 谨慎做 eval 和 learning loop

- 只把 merged、经过观察窗口、未 revert 的案例提升为正样本。
- 按 intent、diff fingerprint、受影响 symbol 去重。
- 失败样本也要存：测试失败、review rejected、CI failed、rollback、incident。
- prompt/model eval 与生产日志分开管理。
- 不要把 secret、客户隐私数据、未审查生成代码放进训练或 few-shot。

### 8. 增加 policy 和风险控制

- 根据 spec、plan、 touched files、依赖、权限、生产暴露面做风险分类。
- 按风险等级限制 changed files 和 changed lines。
- 数据库迁移、认证授权、安全策略、支付代码、发布配置、基础设施代码、secret handling 必须 block 或升级审批。
- 每个仓库支持自己的 allowed stages、required tools、thresholds、reviewers、deployment permissions。
- policy 必须 versioned；policy version 变化应让旧 approval 失效。

### 9. 分阶段上线

推荐 rollout 顺序：

1. 保持当前本地 demo 稳定，并扩展分页之外的场景。
2. 把硬编码 implementation 换成真实 coding-agent adapter，但只允许在 sandbox 里执行。
3. 接入真实静态工具、覆盖率和测试报告。
4. 创建真实 PR，但 merge/release 仍由人执行。
5. 跑 5-20 个真实低风险 ticket，记录成功率、返工率、lead time、失败模式。
6. 加 dashboard 和 eval ledger。
7. 低风险场景数据稳定后，再进入中风险仓库。
8. 只有在组织明确批准后，才考虑对极小、低风险、全验证通过的改动自动合并。

### 10. 生产级 Definition of Done

可以称为 production-ready 之前，至少需要满足：

- 在隔离、限权、可审计 sandbox 中运行。
- 接入真实 LLM/coding-agent，并有 schema validation 和 bounded retries。
- 接入真实测试、静态、依赖、secret、license、coverage、mutation gates。
- 创建真实 PR，approval 绑定 immutable commit/evidence fingerprint。
- 使用和人类开发一样的 CI/CD 与 branch protection。
- 持久化 run records、evidence bundles、audit logs。
- 有 trace、metrics、dashboard 支撑治理。
- 有清晰 rollback 和 incident response 流程。
- 已用真实 ticket 衡量 lead time、成功率、返工率、revert rate、失败模式。
- 通过安全评审：凭证隔离、数据留存、prompt/log 脱敏、供应链风险。
