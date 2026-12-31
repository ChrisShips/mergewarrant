# MergeWarrant

[English](README.md)

**没有凭据，就不合并。** MergeWarrant 是一套本地优先的 AI 原生交付流水线参考实现。它把一句话需求变成一个自带证据的改动：哪些测试覆盖了哪些验收标准、哪些扫描器真的跑过、策略如何判定、人批准的到底是哪一份 diff。

它是一套可以运行、阅读和拆解的架构，不是生产级交付平台。

![Console 中的一次运行：十个阶段、证据指纹和质量门](docs/images/console.png)

## 为什么做这个项目

编码代理已经很会写改动，更难的问题是：凭什么合并它？这个项目用几条硬规则来回答：

- **模型提议，确定性代码裁决。** 模型负责写需求规格、计划、补丁和建议；测试、扫描、策略和人工审批决定能否通过。
- **审批与证据绑定。** 每个证据包都有内容指纹。diff、策略或产物一变，之前的审批自动失效。
- **没跑的扫描不算通过。** 默认的 Docker 沙箱里，只要缺一个扫描器，运行就会在调用模型之前停下。
- **失败如实记录。** 没有模型 key、测试不过或补丁打不上时，运行以 `failed` 结束并写明原因，不会伪装成成功。

## 工作方式

```text
spec → plan → implement → static_gate → adequacy → assemble → review → ci → release → learn
```

每个阶段都遵循 `generate → verify → gate`。门的结果只有 `auto_pass`、`needs_human` 和 `rejected`；质量门拒绝后，会在固定预算内回到 `implement` 返工。每个阶段结束都会把状态写入 SQLite，中断的运行可以继续。

状态机、修复循环和信任边界见[架构说明](ai-sdlc-pipeline/Architecture.md)。

## 离线试用

需要 Python 3.11+ 和 Docker，不需要 API key。

```bash
# 1. 构建自带扫描器的镜像（只需一次，约 1 GB）
docker build -t mergewarrant-gates:local ai-sdlc-pipeline/docker/gates

# 2. 安装命令行工具
python3 -m venv ai-sdlc-pipeline/.venv
source ai-sdlc-pipeline/.venv/bin/activate
python -m pip install -e "./ai-sdlc-pipeline[dev]"

# 3. 对自带的 toy-service 跑一次流水线
ai-sdlc run --intent "给任务列表接口加分页" \
  --target-repo toy-service --scenario pagination --auto-approve
```

`--auto-approve` 会把结果写回 `toy-service`，用 `git checkout -- toy-service` 还原。

离线路径使用内置的分页模板，展示的是门禁和证据，不代表模型能力；其他需求都需要接入模型。没有 Docker 时可设置 `PIPELINE_SANDBOX_MODE=process`，但该模式没有网络隔离，缺少扫描器时只会记录，不会拦截。

## 接入真实模型

支持三家供应商：Claude、阿里云百炼的 Qwen 和 Z.ai 的 GLM。

```bash
export ANTHROPIC_API_KEY=...            # Qwen 用 DASHSCOPE_API_KEY，GLM 用 ZAI_API_KEY
export PIPELINE_CODING_AGENT=claude_patch   # 或 qwen_patch、glm_patch
ai-sdlc run --intent "任务列表接口支持按 completed 状态过滤" --target-repo toy-service
```

加上 `--mode github-pr` 后，流水线会在 git worktree 中工作、创建 PR、等待真实的 GitHub 审批和必需检查，最后停在 `ready_to_merge`，不会替你合并。全部选项见[流水线文档](ai-sdlc-pipeline/README.zh-CN.md)。

## Console

Console 是查看运行账本的本机网页，默认只读，写操作需要显式开启。启动脚本支持 macOS，手动启动命令见 [Console 文档](console/README.md)。

```bash
npm --prefix console/web ci
cp .env.example .env.local   # 填入自己的 key；该文件不会进入 Git
./start.sh
```

## 门禁检查什么

| 门 | 检查内容 | 默认 Docker 沙箱中的执行方式 |
| --- | --- | --- |
| 静态门 | Ruff、Mypy、Semgrep、OSV-Scanner、Gitleaks | 工具来自门禁镜像，断网运行 |
| 充分性 | 测试结果，行覆盖率不低于 70% | 由 `pytest-cov` 实测 |
| 策略 | 允许路径、禁止路径、改动规模 | 读取靶仓库的 `ai-sdlc-policy.toml` |
| 审批 | 人对某一个证据指纹的批准 | `--auto-approve` 仅供本地演示 |

Semgrep 规则是为本项目编写的一小组规则，漏洞库是构建镜像当天的快照；用 `--no-cache` 重新构建即可更新。

## 基准

<!-- bench:start -->
目前还没有公布结果。[`bench/`](bench/README.md) 包含 16 个自行设计的任务和运行脚本，结果会连同失败任务一起提交。
<!-- bench:end -->

## 已知限制

- 只能运行使用 pytest 或 unittest 的 Python 靶仓库测试。
- Console 只能驱动自带的 `toy-service`。
- 模型写的测试与原有测试尚未分开统计，不能当作独立证据；变异测试未实现，改动前覆盖率固定记为 0。
- 发布阶段只生成模拟的预发布和灰度计划。

## 目录

| 路径 | 内容 |
| --- | --- |
| [`ai-sdlc-pipeline/`](ai-sdlc-pipeline/README.zh-CN.md) | 命令行、编排、阶段、适配器、策略、沙箱和测试 |
| [`console/`](console/README.md) | FastAPI 账本接口和 React 界面 |
| [`toy-service/`](toy-service/README.md) | 可丢弃的 FastAPI 靶仓库 |
| [`bench/`](bench/README.md) | 基准任务和运行脚本 |

## 许可证

[MIT](LICENSE)
