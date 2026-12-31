# bench：台架跑分

批量把 `tasks.json` 里的任务丢进 ai-sdlc 流水线（靶子：`toy-service`），汇总**流水线自身**的指标：

- **pass@1**：全自动（`--auto-approve`）走到 `merged` 的比例
- **修复轮数**：实现环修复闭环的迭代次数（`impl.iterations`）
- **端到端耗时** P50/P90
- **token 开销与估算成本**（`llm_calls` 汇总）
- **失败分类**：按 `retry_class` / `last_gate` 归类——"失败被正确分类"本身就是可观测性的证据

## 跑法

```bash
# 前置：已构建门禁镜像，且 ai-sdlc-pipeline 已 pip install -e .（默认用它的 .venv）
docker build -t mergewarrant-gates:local ai-sdlc-pipeline/docker/gates

export DASHSCOPE_API_KEY=...            # 需要真实模型；没有 key 时多数任务会如实失败（no_coding_strategy）
export PIPELINE_CODING_AGENT=qwen_patch
# 或：export ZAI_API_KEY=... && export PIPELINE_CODING_AGENT=glm_patch
# 或：export ANTHROPIC_API_KEY=... && export PIPELINE_CODING_AGENT=claude_patch

python bench/run_bench.py --limit 1     # 先试跑 1 个确认链路
python bench/run_bench.py --jobs 4      # 全量 16 个，4 个并行
python bench/run_bench.py --price-in 4 --price-out 16   # 传入单价（¥/百万 token）则输出成本
```

产出：`bench/results/summary.md`、`results.csv` 明细和 `logs/` 单任务原始输出（日志不进入 Git）。

## 两条纪律

1. **每个任务都在一次性副本上运行。** 副本取自靶子仓库的 HEAD 版本，不读取也不修改工作树里的 `toy-service`；未提交的改动不会进入基准。
2. **台架数据 ≠ 生产数据。** 对外引用永远带口径：任务自设计、仓库玩具规模；它证明闭环真实在转、成本量级可控，不证明生产提效。
