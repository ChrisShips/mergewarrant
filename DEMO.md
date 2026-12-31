# MergeWarrant 演示手册

面向现场演示的操作脚本与讲解稿。架构见 [Architecture.md](ai-sdlc-pipeline/Architecture.md)，控制面细节见 [console/README.md](console/README.md)。

本手册中的每条命令与预期输出，都在 macOS + Python 3.12 + Node 25 的当前 checkout 上实跑验证过。
唯一例外：Claude 与百炼 Qwen3.8-Max 的**线上**调用没有可用密钥可验，其请求路径、鉴权头、请求体和用量解析
是对着本机 stub HTTP 服务核对的——演示前请自己先用真实 key 跑一次 L1 单跑确认额度和模型可用。

---

## 一、演示要证明什么

**一句话定位**：自然语言需求 → 经过可验证的 SDLC 阶段、沙箱、质量门、证据包和人工审批 → 产出可审计的本地合并或 GitHub PR `ready_to_merge`。

演示要立住的三个论点：

| 论点 | 用什么证明 |
| --- | --- |
| **不是"让模型写代码"，而是把模型关进流程里** | 十阶段状态机，每阶段 `generate → verify → gate`，门结果只有三种 |
| **每一步都留痕、可追溯、可失效** | SQLite ledger + SHA-256 artifact manifest + 证据指纹；指纹变了旧审批自动作废 |
| **失败是被诚实报告的，不是被绕过的** | 无模型凭据时通用需求直接 `failed`，不伪造成功；策略拒绝、门禁返工都有明确 failure_class |

**必须主动说出的边界**（不说会被追问穿）：这是**架构验证与演示**，不是生产级交付平台。`coverage_before` 恒为 0，mutation testing 未实现，模型生成测试与存量测试尚未分账，release 阶段只产出模拟的 staging/canary 计划。

---

## 二、演示前 5 分钟检查

以下命令都在仓库根目录运行。

```bash
echo "venv:  $([ -x ai-sdlc-pipeline/.venv/bin/python ] && echo OK || echo MISSING)" && \
echo "vite:  $([ -x console/web/node_modules/.bin/vite ] && echo OK || echo MISSING)" && \
echo "node:  $(node -v 2>/dev/null || echo MISSING)" && \
echo "gates: $(docker image inspect mergewarrant-gates:local >/dev/null 2>&1 && echo OK || echo MISSING)" && \
echo "docker:$(docker info >/dev/null 2>&1 && echo running || echo 'NOT running -> 默认配置下会拒绝启动运行')" && \
for p in 8787 5173 8000; do /usr/sbin/lsof -nP -iTCP:$p -sTCP:LISTEN >/dev/null 2>&1 && echo "port $p BUSY <-- 必须先释放" || echo "port $p free"; done && \
git status --short -- toy-service | head -3 && echo "(toy-service 上方无输出 = 干净，L2 演示的硬前提)"
```

首次安装（只做一次）：

```bash
cd ai-sdlc-pipeline && python3 -m venv .venv && source .venv/bin/activate && \
python -m pip install --upgrade pip && python -m pip install -e ".[dev]" && \
npm --prefix ../console/web install && \
docker build -t mergewarrant-gates:local docker/gates
```

---

## 三、一键启动：能，但要分清"进程起来"和"能下单"

双击仓库根的 `start-console.command`（或终端 `CONSOLE_NO_BROWSER=1 ./start-console.command`）。

**启动器实际做的事**（[start-console.command](start-console.command)）：

1. **预检**：macOS、三个端口合法且互不相同、`.venv` 存在且含 fastapi/uvicorn、node/npm 存在、`vite` 已安装、toy-service 入口存在、三个端口均未被占用 —— 任一不满足直接中止并给出修复提示，不会留下半启动状态。
2. **拉起三个进程**：Console API `8787`、toy-service `8000`、Vite `5173`。
3. **健康探测**：依次轮询 `/api/health`、`/health`、前端首页，最多 30 秒；任一进程提前退出即报错退出。
4. 三项就绪后才 `open` 浏览器；`Ctrl+C` 或关闭终端会同时清理三个进程（已验证：退出后三个端口全部释放）。

端口可用 `CONSOLE_BACKEND_PORT` / `CONSOLE_FRONTEND_PORT` / `CONSOLE_TOY_SERVICE_PORT` 覆盖，`CONSOLE_NO_BROWSER=1` 跳过开浏览器。

停止时也可在另一个终端运行仓库根的 `./stop.sh`（`./stop.sh --dry-run` 仅查看目标）。自定义端口须与启动时一致；脚本校验当前项目的进程身份后正常停止服务，保留账本与证据，重复停止可安全执行。无法确认归属的端口占用会跳过并报错，超时不强制终止。

> ⚠️ **关键区分**：启动器**不读取任何凭据**。零配置双击就能起来，但页面会显示"配置未完成"并列出缺失变量，"创建 GitHub PR" 按钮为禁用态。**进程一键启动 ≠ 写操作可用**，后者需要第四节的配置。

---

## 四、必要配置矩阵：按演示档位选

### L0 · 只读控制面（零配置）

双击启动即可。能演示：十阶段路径可视化、账本为空时的空态、控制面如实列出缺失配置、toy-service 无分页基线页面。**不能**创建运行。

### L1 · 本地离线闭环（零凭据，最稳的兜底剧本）

不需要任何 API key。无模型密钥时流水线自动回落到 `LocalLLMAdapter`，离线实现**只诚实支持分页演示**。

```bash
cd ai-sdlc-pipeline
PIPELINE_SANDBOX_MODE=process .venv/bin/ai-sdlc run \
  --intent "给任务列表接口加分页" \
  --target-repo ../toy-service \
  --scenario pagination \
  --auto-approve
```

实测：十阶段全过，`status: "merged"`，全程约 2 秒。

> 💡 **演示串联点**：CLI 的工作区根固定为仓库根（`cli.py` 的 `_workspace_root()` 取 `parents[3]`，与 cwd 无关），所以它写的是**和 Console 同一个** `.pipeline/ledger.sqlite3`。**先跑 L1，再刷新 Console 页面，这条 run 会直接出现在控制面里** —— 无需任何凭据就能展示完整证据链 UI。

### L2 · Console 一句话 → GitHub PR（主秀）

写操作默认关闭。以下 5 项**全部**齐备才会启用：

| 环境变量 | 作用 | 缺失后果 |
| --- | --- | --- |
| `CONSOLE_ACTIONS_ENABLED=1` | 写操作总开关 | 按钮禁用 |
| `GITHUB_TOKEN` | 建分支、推送、开 PR、读 checks/reviews | 按钮禁用 |
| 模型密钥（按供应商，见下表） | 生成 spec/计划/补丁/风险/返工建议 | 按钮禁用 |
| `PIPELINE_GITHUB_REPO=owner/repo` | PR 目标仓库 | 按钮禁用 |
| `PIPELINE_BASE_REF=main` | 基线分支，**必须显式设置** | 按钮禁用 |

#### 模型供应商三选一（`PIPELINE_CODING_AGENT`）

被选中的适配器**同时**充当 LLM adapter 和 coding agent，implement 阶段的补丁就是它生成的。Console 只
校验当前所选供应商的密钥——选了 `qwen_patch` 却只配了 `ZAI_API_KEY`，页面会明确列出缺 `DASHSCOPE_API_KEY`。

| 供应商 | `PIPELINE_CODING_AGENT` | 密钥 | 默认模型 | 端点 |
| --- | --- | --- | --- | --- |
| Z.ai GLM | `glm_patch`（默认） | `ZAI_API_KEY` 或 `ANTHROPIC_AUTH_TOKEN` | `glm-5.2` | `api.z.ai`，默认 anthropic 协议 |
| Anthropic Claude | `claude_patch` | `ANTHROPIC_API_KEY` | `claude-opus-5-6` | `api.anthropic.com`（官方 SDK） |
| 阿里云百炼 Qwen | `qwen_patch` | `DASHSCOPE_API_KEY`（或 `QWEN_API_KEY`） | `qwen3.8-max` | `dashscope.aliyuncs.com/compatible-mode/v1`（OpenAI 兼容） |

#### 使用 Claude

`.env.example` 默认选用 Claude，在 `.env.local` 里填 `ANTHROPIC_API_KEY` 即可。Claude 只读这一个密钥变量；
`ANTHROPIC_AUTH_TOKEN` 属于 GLM 配置，**不要**把 Claude 的凭据填进去，否则选 `glm_patch` 时会发给 Z.ai。
思考强度用 `PIPELINE_CLAUDE_EFFORT` 调整，其余选项见[流水线文档](ai-sdlc-pipeline/README.zh-CN.md)。

#### GitHub PR 完整启动

配置写在仓库根的 `.env.local`，该文件被 Git 忽略：

```bash
cp .env.example .env.local && chmod 600 .env.local
```

填入 `GITHUB_TOKEN`、`ANTHROPIC_API_KEY`、`PIPELINE_GITHUB_REPO` 和 `PIPELINE_GITHUB_REMOTE_URL`，再启动：

```bash
./start.sh
```

默认使用 Docker 沙箱，需要先构建门禁镜像。镜像缺失、Docker 未运行且本机工具不全时，创建运行会被直接拒绝并给出原因。

改用 Qwen 时，填 `DASHSCOPE_API_KEY`，并取消 `.env.local` 中 Qwen 配置块的注释。业务空间专属域名或
非北京地域只需替换 `PIPELINE_QWEN_BASE_URL`。当前只实现百炼的
**OpenAI 兼容模式**，没有实现 DashScope 原生协议。百炼的 `qwen3.8-max` 当前默认开启深度思考，
未指定时可能使用很大的推理预算；流水线是等待完整 JSON 的非流式调用，因此该配置块显式设置
`PIPELINE_QWEN_ENABLE_THINKING=0`。适配器对默认 `qwen3.8-max` 在变量未设置时也会安全地补上
`enable_thinking=false`；只有明确接受更长等待和额外 token 成本时才改为 `1`。

GitHub token 需要目标仓库的 Contents、Pull requests 写权限，以及 checks/reviews 读取权限；审批者
必须使用不同的 GitHub 身份。不要把任何真实 token 或 key 写进仓库或提交到 Git。若真实凭据曾被保存进文件或
Git 历史，即使随后改回占位符，也必须立即在供应商侧轮换；删除当前文件中的字符串不能撤销泄露。

**三个运行期前置条件**（服务端会在创建前校验，不满足直接拒绝）：

1. `toy-service` 工作树干净（无未提交改动）；
2. 本地 base 分支存在；
3. GitHub 可访问，且**远端 base SHA 与本地 base SHA 完全一致**。

**演示前必须确认的两件事**：

- 审批者身份**必须不同于** PR 创建身份 —— GitHub 不允许自我审批，这一步卡住会当场冷场；
- Docker 在跑，且门禁镜像已构建。默认配置要求扫描完整，缺一个工具就不会开始运行。要在没有 Docker 时演示，需显式设置 `PIPELINE_SANDBOX_MODE=process`，此时**没有网络隔离**，UI 会如实标注。

---

## 五、演示脚本

### 剧本 A · 零凭据 90 秒闭环（兜底，建议先跑）

1. 双击 `start-console.command`，展示空态：十阶段全灰 + "账本里还没有任何 run"。
   - **讲**："控制面此刻只读，它诚实地告诉我缺哪 5 项配置才能下单。"
2. 另开终端跑 L1 命令。
3. 回到浏览器刷新 —— 运行出现，十阶段全绿。
   - **讲**："CLI 和 Console 共用同一个 SQLite 账本。控制面从不写账本，只以 `mode=ro` 读；写操作只能通过独立 worker 进程调 `PipelineRunner`。读写分离是硬边界，不是约定。"
4. 点开运行详情：证据指纹、隔离级别、每阶段耗时、artifact 清单、diff。
5. 打开 `http://127.0.0.1:8000` 看 toy-service 页面从"缺分页元信息、翻页禁用"变为可翻页（`--auto-approve` 已写回靶仓库）。

### 剧本 B · 一句话 → 真实 GitHub PR（主秀）

1. 配好 L2 五项，同终端启动。左侧导航栏的「控制面」区变为"已就绪"，显示 repo、base 与**当前生效的模型**
   （如 `claude-opus-5-6` 或 `qwen3.8-max`——这个字段来自 `Settings.active_model`，不是写死的文案）。
2. 输入：`给任务列表接口增加 limit/offset 分页，并返回总数`，点"创建 GitHub PR"。
3. 边跑边讲阶段路径：spec 落验收标准→测试映射 → plan 保映射 → implement 在沙箱里出补丁 → static/adequacy 门 → assemble 打指纹 → **停在 review**。
4. 切到 GitHub：展示真实分支 `ai/<run_id>`、PR、PR body 里的证据摘要、advisory 评论（review 阅读辅助）。
   - **可选加分动作**：只改一行 `PIPELINE_CODING_AGENT`（如 `claude_patch` ↔ `qwen_patch`）重启，跑同一句需求。
     阶段顺序、门禁、指纹、审批规则一个字没变，变的只有 `llm-calls.json` 里的 `provider` / `model`。
     **讲**："模型是可替换的零件，流程才是产品。"
5. **换一个 GitHub 身份**审批当前 head。
6. 回控制面点"同步审批并继续" → 等 required checks → 终态 `ready_to_merge`。
   - **讲**："流程到此为止。合并不由模型做，也不由控制面做。"

### 剧本 C · 让它失败（差异化亮点，时间够就演）

**C1 · 诚实失败**：不配模型 key，跑一个非分页需求：

```bash
cd ai-sdlc-pipeline
PIPELINE_SANDBOX_MODE=process .venv/bin/ai-sdlc run \
  --intent "给任务增加标签和按标签过滤" --target-repo ../toy-service
```

实测输出 `status: failed`，`retry_class: no_coding_strategy`，反馈原文：`No offline coding strategy for this intent. Configure an LLM coding agent (PIPELINE_CODING_AGENT=claude_patch + ANTHROPIC_API_KEY, PIPELINE_CODING_AGENT=qwen_patch + DASHSCOPE_API_KEY, or PIPELINE_CODING_AGENT=glm_patch + ZAI_API_KEY) to generate patches.`
   同一次运行写进账本的 `RunRecord.model` 是 `local-offline`，**不是**某个模型名——离线跑就诚实记离线。
   - **讲**："没有可用模型时它失败，而不是假装成功。这是本项目最重要的设计取向。"

**C2 · spec 澄清**：模型提出未决问题或置信度 < 0.60 时，图会暂停在 `spec`，控制面出现澄清输入框。用 `resume-spec --clarification` 或控制面提交澄清让它**重新生成并重新验证** —— 澄清不是批准。

**C3 · 策略拒绝**：讲解默认策略只允许 `src/**`、`tests/**`，阻断 `.github/**`、`**/.env`、`**/*secret*`、`**/migrations/**`、`**/auth/**`、`**/security/**`、`**/payment/**` 等，并限制 ≤15 文件 / ≤4000 行（没有策略文件时的默认值；靶仓库可用 `ai-sdlc-policy.toml` 收紧）。补丁必须先过路径检查 → `git apply --check` → 策略决策，才谈得上跑测试。

---

## 六、代码架构说明

### 6.1 分层

```
┌──────────────────────────────────────────────────────────────┐
│  console/web (React+Vite)   ← 只读视图 + 4 个受限写操作        │
├──────────────────────────────────────────────────────────────┤
│  console/server (FastAPI)                                     │
│    ledger.py   SQLite mode=ro，只读事实视图                    │
│    control.py  token/同源校验、前置校验、单并发 worker 管理     │
│    worker.py   无 shell 的独立进程，唯一能调 PipelineRunner 的入口│
├──────────────────────────────────────────────────────────────┤
│  ai-sdlc-pipeline/src/pipeline                                │
│    runner.py   LangGraph 编排：路由/重试/检查点/下游失效        │
│    stages/     10 个阶段，各自 generate → verify               │
│    adapters/   local | structured→(claude|glm|qwen) | github     │
│    policy.py sandbox.py tools.py   安全关键：策略、隔离、执行    │
│    artifacts.py storage.py redaction.py  证据、持久化、脱敏     │
├──────────────────────────────────────────────────────────────┤
│  toy-service (FastAPI)  ← 可丢弃靶仓库，基线无分页              │
└──────────────────────────────────────────────────────────────┘
```

### 6.2 十阶段状态机

固定顺序（`runner.py` 的 `STAGE_SEQUENCE`）：

```
spec → plan → implement → static_gate → adequacy → assemble → review → ci → release → learn
```

每个阶段统一模板（`stages/base.py`）：

```python
def run(self, state):
    artifact = self.generate(state)      # 可以用模型
    result   = self.verify(artifact, state)  # 确定性校验，不用模型
    return result                        # StageResult[A]，带 Gate
```

门结果只有三种：`auto_pass` / `needs_human` / `rejected`。**阶段只负责产工件和确定性校验；路由、重试、失效全在 runner**，不塞进阶段实现。

LangGraph 图结构：`dispatch → <stage> → route`，`route` 再分发到下一阶段 / `retry_wait` / `rework_implement` / `waiting` / `failed` / `done`。

### 6.3 路由表（`_route_for_result`，追问高频命中）

| 情况 | 路由 | failure_class |
| --- | --- | --- |
| `auto_pass` | 前进 | — |
| `needs_human`（spec 澄清 / review） | 挂起等人 | `awaiting_*` |
| `review` 被拒 | 直接失败，**不重试** | `review_rejected` |
| 达到阶段重试上限 | 失败 | `retry_budget_exhausted` |
| 策略拒绝 | 重跑当前节点 | `policy_rejected` |
| `implement` 修复预算耗尽 | 失败 | `repair_budget_exhausted` |
| `static_gate` / `adequacy` 拒绝 | **回退到 implement 返工** | `quality_gate_rejected` |
| `ci` 瞬态失败（超时/限流/连接） | 重跑当前节点，**不调模型** | `transient_ci_failure` |
| `ci` 非瞬态失败 | 回退到 implement 返工 | `ci_quality_failure` |

回退时会 `_invalidate_from` 清除下游全部派生工件 —— 这是"旧审批不能复用"的机制基础。

### 6.4 工件链与证据指纹

```
仓库索引 + Spec（验收标准 → 命名测试；假设/未决问题/置信度）
  → Plan（必须保留每条验收标准的测试映射，且映射测试要作为 change_type="test" 的 task symbol 出现）
  → Impl / PatchProposal / TestResults
  → StaticReport + AdequacyReport
  → EvidenceBundle（policy、artifact manifest、LLM 调用记录、已验证 repair brief、fingerprint）
  → ReviewTicket（可选 assistant report）/ ReviewDecision
  → CIReport → ReleasePlan → LearningReport
```

**证据指纹**（`stages/assemble.py`）= SHA-256(实现 commit 或 trace) ⊕ 策略版本 ⊕ SHA-256(diff | 策略决策 | artifact manifest)。任何影响这三项输入的改动都会换指纹，**旧 `ReviewDecision` 随之失效**。GitHub 模式下审批还额外绑定 PR 当前 head SHA。

### 6.5 信任边界（这是整个项目的论点）

| 模型**可以**做 | 模型**不能**做 |
| --- | --- |
| 产出 spec 候选、计划、补丁、风险摘要 | 改写任何门禁结论 |
| 产出质量返工建议（QualityRepairBrief） | 批准或拒绝 review |
| 产出 review 阅读辅助（advisory） | 合并 PR、执行真实发布 |
| — | 绕过路径检查 / 策略 / 测试 |

模型与补丁**只在生成域/沙箱中工作**。受控模型辅助统一走 `assistance.py`：确定性失败先缩减 → 脱敏 → 唯一编号，才交给模型；返回的 repair brief 要校验阶段/尝试/指纹/evidence ID，review finding 要校验证据指纹且必须指向 diff 新增行。**生成、脱敏、grounding 任一步失败都记安全告警并回退到确定性反馈。**

### 6.6 沙箱与凭据边界

- 默认 `PIPELINE_SANDBOX_MODE=docker`：丢弃 capabilities、`no-new-privileges`、非 root、CPU/内存/PID 限制、环境变量白名单。
- 仅"隔离虚拟环境的依赖安装"允许联网；**测试与扫描始终 `--network none`**。
- 生成代码、扫描器、测试**不继承** API key、GitHub token 或宿主完整环境。
- Docker 不可用时降级为 `process`，**没有网络隔离**，但不会放松扫描完整性要求 —— 有效隔离级别会写进 `PipelineState`、证据包和运行记录，UI 如实展示，绝不当作等价安全边界。
- 所有产物、工具 stdout/stderr、LLM 调用记录先经 `redaction.py` 脱敏再落盘。

### 6.7 质量门实际在跑什么

- **static_gate**：ruff、mypy、semgrep、gitleaks 与依赖漏洞审计（Docker 用镜像内的 OSV-Scanner 离线快照，process 用 pip-audit）。Docker 模式缺任何一个工具都会拒绝运行；显式选择 process 时只记录为未执行。
- **adequacy**：测试结果 + 覆盖率，阈值 `0.70`。**诚实披露**：`coverage_before` 恒为 0，`mutation_score` 为 `None`；Docker 模式由 `pytest-cov` 实测；process 模式缺少 `pytest-cov` 时会启用**仅供演示的覆盖率估算**。
- **ci**：本地模式为确定性汇总；GitHub 模式等真实 Actions check runs。

### 6.8 Console 的读写分层

- `ConsoleLedger` 始终 `sqlite3.connect("file:...?mode=ro")` —— 查询视图**结构性地无法**写账本。唯一的写路径是运行清理，它只 `DELETE` 一条 run 的四张表行，不改写任何运行状态，且 worker 执行中拒绝。
- 所有 POST 需 `X-Console-Action-Token`（进程级随机，从 `GET /api/control` 取），并受本机 Host/Origin 白名单、`extra="forbid"`、长度上限约束；API 只监听 `127.0.0.1`。
- 写操作固定目标为 `<CONSOLE_WORKSPACE>/toy-service`，浏览器**不能**提交仓库路径、运行模式、scenario、凭据或 auto-approve。
- 每个 action 起一个**无 shell、单并发**的独立 worker 进程组；Console 退出时清理。等待 GitHub 人审的 run 不占 worker 名额。
- 控制面不提供本地批准、合并、部署按钮。

### 6.9 模型供应商这一层是怎么摆的

一个共用层 + 两个薄绑定，**新增供应商不该碰流程代码**：

```
adapters/structured.py   StructuredModelAdapter（LLMAdapter + CodingAgentAdapter）
                         ├─ 所有 prompt 文本
                         ├─ redact_obj 脱敏 → "只返回一个 JSON 对象"
                         ├─ Pydantic schema 校验（失败即 error，不放行）
                         ├─ 有界重试（max_retries）
                         └─ LLMCallRecord：provider / protocol / model / 延迟 / token
                              ↑ 各供应商只提供一个 ModelEndpoint
adapters/glm.py          GLMAdapter  → api.z.ai，anthropic 或 openai 协议
adapters/qwen.py         QwenAdapter → 百炼 compatible-mode，仅 openai 协议
adapters/claude.py       ClaudeAdapter → api.anthropic.com，官方 anthropic SDK，流式
adapters/local.py        build_model_adapters(settings) —— local 与 github-pr 共用同一段选择逻辑
```

`build_model_adapters()` 按 `Settings.coding_agent_provider` 返回 `(llm, coding_agent)`，且**同一个实例
兼任两职**。密钥缺失时返回 `(LocalLLMAdapter(), None)` —— coding agent 为 `None`，implement 阶段就走
诚实失败分支，而不是拿一个空适配器假装工作。

追问预案："换模型要改多少代码？" → 一个 endpoint 绑定（`qwen.py` 全文 53 行、代码 29 行）+ `Settings` 字段 + 选择分支一行。
阶段、路由、门禁、指纹、审批一行都不用动，这正是分层的验收标准。

### 6.10 一个真实的脱敏缺陷（可以主动讲，加分）

`redaction.py` 的模式里，`sk-`、`ghp_`、`zai_` 三个曾经把**整串密钥捕获进分组 1** 再拼上 `[REDACTED]`，
结果是密钥原样留在输出里、后面多一个"已脱敏"的标记——最坏的一种失败：看起来安全。现在的约定是：
模式可以用命名分组 `keep` 保留可读前缀（如 `Bearer `、`api_key=`），凡是**整串即密钥**的模式一律不
捕获，整段替换。百炼/DashScope 的 key 是 `sk-` 前缀，正好由这条修复覆盖。

### 6.11 关键文件速查

| 想讲什么 | 打开哪个文件 |
| --- | --- |
| 阶段顺序、路由、重试、失效 | [runner.py](ai-sdlc-pipeline/src/pipeline/runner.py)（`STAGE_SEQUENCE`、`_route_for_result`、`_invalidate_from`） |
| 阶段统一模板 | [stages/base.py](ai-sdlc-pipeline/src/pipeline/stages/base.py) |
| 证据指纹 | [stages/assemble.py](ai-sdlc-pipeline/src/pipeline/stages/assemble.py) |
| 模型辅助的脱敏与 grounding | [assistance.py](ai-sdlc-pipeline/src/pipeline/assistance.py) |
| 补丁校验顺序 | [patches.py](ai-sdlc-pipeline/src/pipeline/patches.py)、[policy.py](ai-sdlc-pipeline/src/pipeline/policy.py) |
| 托管模型共用层（prompt/脱敏/schema/重试/遥测） | [adapters/structured.py](ai-sdlc-pipeline/src/pipeline/adapters/structured.py) |
| 供应商 endpoint 绑定与选择 | [adapters/glm.py](ai-sdlc-pipeline/src/pipeline/adapters/glm.py)、[adapters/qwen.py](ai-sdlc-pipeline/src/pipeline/adapters/qwen.py)、[adapters/claude.py](ai-sdlc-pipeline/src/pipeline/adapters/claude.py)、[adapters/local.py](ai-sdlc-pipeline/src/pipeline/adapters/local.py) 的 `build_model_adapters` |
| 沙箱隔离 | [sandbox.py](ai-sdlc-pipeline/src/pipeline/sandbox.py)、[tools.py](ai-sdlc-pipeline/src/pipeline/tools.py) |
| GitHub worktree / PR / 跨进程恢复 | [adapters/github.py](ai-sdlc-pipeline/src/pipeline/adapters/github.py) |
| 控制面安全边界 | [console/server/control.py](console/server/control.py)、[console/server/main.py](console/server/main.py) |
| 只读事实视图 | [console/server/ledger.py](console/server/ledger.py) |

---

## 七、可能被追问的问题

**Q：模型生成的测试算不算通过证据？**
不算。当前实现在改动后的沙箱里统一执行测试，**模型生成测试与存量测试尚未分账**，所以生成测试不构成独立放行证据。生产门禁不能只依赖测试通过数或 0.70 整体覆盖率。

**Q：为什么 review 被拒不重试？**
人工拒绝意味着需要新的决策或新的意图，静默重试是不安全的。同理，`retry-stage` 会失效目标阶段及全部下游工件，而不是就地打补丁。

**Q：中断了怎么办？**
`resume` 恢复中断的非终态运行；停在 spec 澄清用 `resume-spec --clarification`，停在人审用 `resume-review`。**不要删账本来规避状态不一致**，也不要绕开这些命令直接调阶段"修复"持久化运行。

**Q：跨进程 resume 时 GitHub worktree 怎么保证安全？**
新进程会先验证预期 worktree 路径、目标相对路径、分支和已记录 commit SHA，再重建内部映射；遗失、越界或不匹配一律拒绝。

**Q：换一个模型供应商要动多少东西？**
一个 `ModelEndpoint` 绑定 + `Settings` 字段 + `build_model_adapters()` 里一行分支。共用的
`StructuredModelAdapter` 负责 prompt、脱敏、schema 校验、有界重试和调用遥测；阶段顺序、路由、门禁、
证据指纹和审批规则完全不变。当前已接入 Claude、Z.ai GLM 与阿里云百炼 Qwen3.8-Max；
Claude 的请求格式不同，所以 `claude.py` 还替换了发送请求的那一步。

**Q：Qwen3.8-Max 走的是哪个协议？**
百炼的 OpenAI 兼容端点（`/compatible-mode/v1/chat/completions`），**没有**实现 DashScope 原生协议。
默认 `https://dashscope.aliyuncs.com/compatible-mode/v1`，业务空间专属域名和非北京地域用
`PIPELINE_QWEN_BASE_URL` 覆盖。

**Q：bench 的数字能代表提效吗？**
不能。`bench/` 是 16 个**自设计任务** + 玩具靶仓库，衡量的是流水线闭环能力，对外口径必须是"自设计任务 + 玩具靶仓库"，不可称为生产提效证明。

---

## 八、演示后清理

```bash
git checkout -- toy-service && git clean -fdq toy-service && \
rm -rf .pipeline && \
git status --short
```

`.pipeline/`（账本、证据产物、沙箱）已在 [.gitignore](.gitignore) 中忽略，属于运行数据，删掉不影响任何源码。L1/L2 演示都会重新生成。

只想清掉某一条 run 时不必动整个 `.pipeline/`：在 Console 运行列表该行点清理并确认，会删掉它的账本行、证据产物、沙箱/worktree 和本地 `ai/<run_id>` 分支（`git worktree prune` 一并执行）。清理只需 `CONSOLE_ACTIONS_ENABLED=1`，不要求凭据，也不会动远端 PR/分支。

若跑过 L2，还需检查 GitHub 上遗留的 `ai/<run_id>` 分支和 PR；本地 worktree 用 `git worktree list` 复核（逐条清理过的 run 已经不会留在这里）。
