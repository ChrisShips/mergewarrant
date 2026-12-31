# MergeWarrant Console

本机 AI-SDLC 控制面：继续以只读方式展示 `.pipeline/` 中的运行、十阶段路径和证据，同时可在显式启用后，把一句自然语言需求固定送入 `toy-service` 的 GitHub PR 流程。

控制面不是审批器或合并器。用户仍需由另一 GitHub 身份审批 PR 当前 head；Console 的“同步审批并继续”只会让流水线重新读取 GitHub review 与 Actions checks，最终停在 `ready_to_merge`。

## 一键启动

macOS 可双击仓库根的 `start-console.command`。启动器会预检并托管三个进程：

- Console API：`127.0.0.1:8787`
- Vite：`127.0.0.1:5173`
- 当前工作区的 toy-service：`127.0.0.1:8000`

三项都健康后才打开浏览器；关闭终端或按 `Ctrl+C` 会清理全部进程。要求已安装 `ai-sdlc-pipeline/.venv` 和 `console/web/node_modules`。首次安装在仓库根运行：

```bash
python3 -m venv ai-sdlc-pipeline/.venv
ai-sdlc-pipeline/.venv/bin/python -m pip install --upgrade pip
ai-sdlc-pipeline/.venv/bin/python -m pip install -e "./ai-sdlc-pipeline[dev]"
npm --prefix console/web install
```

`dev` extra 包含 Console 运行所需的 FastAPI 与 Uvicorn。可用 `CONSOLE_BACKEND_PORT`、`CONSOLE_FRONTEND_PORT`、`CONSOLE_TOY_SERVICE_PORT` 覆盖端口；自动化运行可设置 `CONSOLE_NO_BROWSER=1`。

`start.sh` 会先读取仓库根的 `.env.local`（由 `.env.example` 复制而来，不进入 Git）再调用启动器；缺少该文件时直接报错。使用 `start.sh` 或 `start-console.command` 启动后，也可在另一个终端运行仓库根的停止脚本：

```bash
./stop.sh --dry-run   # 仅查看识别到的进程
./stop.sh             # 正常停止三个服务
```

`stop.sh` 默认检查 `8787` / `5173` / `8000`；若启动时改过端口，停止时传入相同的三个端口环境变量。它同时核对进程所属用户、工作目录与服务命令，无法确认为当前项目的端口占用会跳过并返回非零状态。能识别启动器时通知其正常退出并清理子进程；单独启动的服务直接接收 `TERM`，API 保留原有 worker 退出清理。最多等待约 20 秒，不强制终止；服务已停时重复执行成功。停止不删除账本、证据、沙箱或分支，不读取 `.env.local`。

手动开发（均在仓库根运行）：

```bash
ai-sdlc-pipeline/.venv/bin/python -m uvicorn console.server.main:app --port 8787
npm --prefix console/web run dev
ai-sdlc-pipeline/.venv/bin/python -m uvicorn toy_service.api:create_app \
  --factory --app-dir toy-service/src --port 8000
```

`CONSOLE_WORKSPACE` 默认是仓库根；写操作目标始终被固定为 `<CONSOLE_WORKSPACE>/toy-service`，浏览器不能提交其他路径、仓库、运行模式、scenario、凭据或自动批准参数。

## 启用“一句话到 PR”

默认只读。只有以下环境变量完整时写操作才启用（模型密钥按 `PIPELINE_CODING_AGENT` 选择的供应商校验，缺失项会原样列在 `/api/control` 的 `missing` 里）：

```bash
export CONSOLE_ACTIONS_ENABLED=1
export GITHUB_TOKEN=...
export ZAI_API_KEY=...                    # 或 ANTHROPIC_AUTH_TOKEN
# 若改用百炼 Qwen3.8-Max，则换成：
# export PIPELINE_CODING_AGENT=qwen_patch
# export DASHSCOPE_API_KEY=...
# 若改用 Claude，则换成：
# export PIPELINE_CODING_AGENT=claude_patch
# export ANTHROPIC_API_KEY=...
export PIPELINE_GITHUB_REPO=owner/repo
export PIPELINE_BASE_REF=master           # 必须显式设置；按目标仓库实际分支调整

# 可选
export PIPELINE_GITHUB_REMOTE_URL=https://github.com/owner/repo.git
export PIPELINE_REQUIRED_CHECKS=quality,secret-scan
export PIPELINE_SANDBOX_MODE=docker
```

启动前，服务端会确认 toy-service 工作树干净、本地 base 存在、GitHub 仓库可访问，并要求 GitHub base SHA 与本地 base SHA 完全一致。当前 checkout 的其他远端不会被当作 GitHub 推送目标。

完整交互为：输入需求 → 创建 checkpoint/worktree → 模型生成并验证 → 创建 PR → 必要时补充 spec 澄清 → 在 GitHub 审批当前 head → 点击“同步审批并继续” → 等待 required checks → `ready_to_merge`。Console 不提供本地批准、自动合并或部署按钮。

## API

只读展示入口：

- `GET /api/runs`、`GET /api/runs/{id}`、`GET /api/stats`：账本列表、详情与聚合统计。
- `GET /api/runs/{id}/stages/{stage}`：脱敏阶段 JSON；未保存产物返回 404。
- `GET /api/runs/{id}/diff`：脱敏 unified diff 纯文本。

控制入口：

- `GET /api/control`：进程级随机操作令牌、脱敏配置状态、repo/base、隔离级别、toy-service 地址和当前 worker；不返回密钥。
- `POST /api/runs`：`{"intent":"..."}`，创建 run 后异步执行。
- `POST /api/runs/{id}/clarifications`：`{"clarification":"..."}`，仅恢复停在 `spec` 的 run。
- `POST /api/runs/{id}/sync-review`：重新验证 GitHub 当前-head 审批；不接收 `approved`。
- `POST /api/runs/{id}/resume`：恢复 Console/worker 中断后仍为 `running` 的 run。
- `POST /api/runs/{id}/cleanup`：删除该 run 的全部本地产物，同步返回 `{run_id, removed, warnings}`。

所有 POST 必须带 `X-Console-Action-Token`。请求模型禁止额外字段并限制长度；Host 与 Origin 只接受本机 Console/Vite。API 仅监听 `127.0.0.1`。

## 读写分层

`ConsoleLedger` 始终用 SQLite `mode=ro` 组合查询视图；账本还不存在时（全新 checkout 或清空 `.pipeline/` 后）读取返回空视图而不是报错，页面因此仍能加载并创建首个 run。独立 `ConsoleControl` 只能通过 `PipelineRunner` 创建、澄清、恢复和继续运行，不更新任何账本行。唯一例外是清理：它只做删除，不改写任何运行状态，见下节。

每个 action 使用当前虚拟环境启动无 shell 的独立 worker 进程组。同一时刻只允许一个执行中的 worker；等待 GitHub 人审的 run 不占 worker。Console 退出时终止 worker，worker 错误先脱敏再显示，而事实状态仍以 ledger 为准。新进程恢复 GitHub run 时，repo adapter 会重新验证并接管既有 worktree/分支/commit 映射。

## 运行清理

运行列表每行有一个清理动作，需要二次确认。它删除这条 run 的**全部本地产物**：四张账本表（`checkpoints`、`run_records`、`reviews`、`artifacts`）里属于它的行、`.pipeline/artifacts/<run_id>/` 证据、`.pipeline/runs/<run_id>/` 沙箱或 worktree，以及本地 `ai/<run_id>` 分支——git worktree 先按注册注销再删目录，随后 `git worktree prune`，避免留下悬空注册。

边界与前置条件：

- **不动远端**：PR、远端分支和 GitHub 上的任何状态都不受影响，清理后 PR 仍可查阅与审批。
- **不动靶仓库**：只写 `.pipeline/` 与本地 `ai/<run_id>` ref，主 checkout 的工作树不变。
- 只需 `CONSOLE_ACTIONS_ENABLED=1`，**不要求**模型或 GitHub 凭据——凭据缺失导致的半截 run 同样清得掉。
- worker 执行中一律拒绝（409），保证同一时刻只有一个写者；目标 run 的 checkpoint 若指向其他仓库则拒绝（403）。
- 删除顺序是先文件系统后账本行：目录删不掉时抛错并保留账本行，运行仍留在列表里可以重试，不会出现“列表干净、磁盘还堆着产物”。
- 清理不可撤销，也不重建：被删的 run 无法 resume 或 retry。

## 展示内容

- 运行列表包括 run record 或 checkpoint，因此早期中断的运行不会消失。
- 阶段路径优先使用真实 `execution_history`，包含重试、失败类别与时长。
- 运行详情展示隔离级别、证据指纹、token/成本、artifact 文件清单、`diff.patch` 是否存在、每道质量门的耗时与尝试次数、spec 未决问题、最新反馈、checkpoint 时间、worker 状态，以及 PR URL/编号/base/head/SHA。
- 路径与 home 目录会在屏幕层再次清理；凭据不会进入 API payload。

前端包括「交付工作区」与「账本总览」。选中运行后，需求输入折叠为一行，首屏展示需求标题、指纹卡、指标和十阶段轨道；点击节点、质量门或文件名打开只读证据抽屉。抽屉把规格验收、测试映射、补丁、扫描和组装产物分别渲染，支持逐文件 diff 与真实行号。窗口宽度 ≤1080px 时阶段轨道改为竖向。

产物读取保持现有接口：manifest、策略、模型调用和返工建议读取 assemble 的组装快照；未暴露的 review-assistant 正文会明确说明。人工裁决以 reviews 账本为准，工具未执行与门禁放行分别展示；没有真实覆盖率报告路径时说明可能使用演示估算。未记录或脱敏数值不会变成 0，生成测试尚未独立分账的限制直接显示。

账本总览提供需求/ID/模型搜索、状态筛选、阶段累计耗时与重试/失败计数。执行中每 2 秒轮询，空闲每 5 秒；旧运行的异步响应不会覆盖新选择。清理仍需逐行二次确认，成功/失败/部分完成结果用通知展示。

演示快捷键：

| 快捷键 | 行为 |
| --- | --- |
| `⌘/Ctrl + K` | 搜索命令、运行与阶段证据；方向键选择、Enter 执行 |
| `⌘/Ctrl + ↵` | 展开需求输入；在输入框中按相同条件提交 |
| `J / K` | 切换运行；输入控件中不触发 |
| `P` | 演示模式：放大关键内容、隐藏导航/清理、固定当前运行 |
| `Esc` | 关闭抽屉或命令面板，并恢复焦点 |

有记录耗时的终态运行可点击「回放」，按真实阶段累计耗时以 5×/10×/20× 播放，支持暂停、拖动与重播。回放明确标注为历史记录，不重建缺失的重试顺序，不执行流水线操作。演示数据不会由前端生成。

Inter Variable、JetBrains Mono 与 SVG 品牌资源随前端自托管，页面不请求字体 CDN；动效尊重减少动态效果设置。所有设计令牌在 `web/src/styles.css` 的 `:root`，视觉验收见 `web/design-qa.md`。

验证命令（在仓库根运行）：

```bash
npm --prefix console/web test
npm --prefix console/web run build
ai-sdlc-pipeline/.venv/bin/python -m pytest console/server/tests
```

前端测试用现有 TypeScript 编译器与 Node 原生测试执行器覆盖 diff 文件头/行号/新增删除/无结尾换行及脱敏数值，无额外测试运行时依赖。

## 边界

这是单用户、本机演示控制面，不是企业身份系统。GitHub token 需要内容写入、PR 写入和 checks/reviews 读取权限，审批者必须不同于 PR 创建身份。Console 不自动合并、不修改主 checkout，也不提供 PR worktree 或云端预览；toy-service 页面始终展示当前检出版本，服务重启后内存数据会清空。
