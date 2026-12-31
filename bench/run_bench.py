#!/usr/bin/env python3
"""台架跑分：批量把任务丢进 ai-sdlc 流水线，汇总流水线自身指标。

产出 pass@1、平均修复轮数、端到端耗时分位、token 开销与失败分类。
台架数据 ≠ 生产数据：对外引用时必须声明台架口径（任务自设计、靶子为玩具仓库）。

用法（在仓库根目录）：
    docker build -t mergewarrant-gates:local ai-sdlc-pipeline/docker/gates
    export DASHSCOPE_API_KEY=... PIPELINE_CODING_AGENT=qwen_patch   # 或 ZAI_API_KEY + glm_patch、ANTHROPIC_API_KEY + claude_patch
    python bench/run_bench.py --limit 1          # 先试跑 1 个
    python bench/run_bench.py --jobs 4           # 全量，4 个任务并行

每个任务都在靶子仓库 HEAD 版本的一次性副本上运行，不读取也不修改工作树里的靶子仓库。
"""
from __future__ import annotations

import argparse
import csv
import io
import json
import math
import os
import statistics
import subprocess
import sys
import tarfile
import tempfile
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_TARGET = REPO_ROOT / "toy-service"
DEFAULT_BIN = REPO_ROOT / "ai-sdlc-pipeline" / ".venv" / "bin" / "ai-sdlc"


def git(*args: str) -> bytes:
    return subprocess.run(["git", *args], cwd=REPO_ROOT, check=True, capture_output=True).stdout


def export_target(target: Path, destination: Path) -> Path:
    """Write the committed version of ``target`` into a throwaway directory."""
    rel = target.resolve().relative_to(REPO_ROOT).as_posix()  # 仓库外的靶子直接抛错
    with tarfile.open(fileobj=io.BytesIO(git("archive", "--format=tar", "HEAD", "--", rel))) as tar:
        tar.extractall(destination, filter="data")
    return destination / rel


def sum_tokens(llm_calls: list | None) -> tuple[int, int, int]:
    tokens_in = tokens_out = 0
    calls = llm_calls or []
    for call in calls:
        if not isinstance(call, dict):
            continue
        for key, value in call.items():
            if not isinstance(value, (int, float)):
                continue
            k = key.lower()
            if "token" in k and ("input" in k or "prompt" in k):
                tokens_in += int(value)
            elif "token" in k and ("output" in k or "completion" in k):
                tokens_out += int(value)
    return tokens_in, tokens_out, len(calls)


def stopped_at(state: dict) -> str | None:
    """Name the last stage that did not pass; ``current_stage`` is just "failed" by then."""
    if state.get("status") == "merged":
        return None
    for attempt in reversed(state.get("execution_history") or []):
        if attempt.get("outcome") != "passed":
            return attempt.get("stage")
    return state.get("current_stage")


def percentile(values: list[float], p: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    idx = min(len(ordered) - 1, max(0, math.ceil(p / 100 * len(ordered)) - 1))
    return ordered[idx]


def run_task(task: dict, args: argparse.Namespace, env: dict, log_dir: Path) -> dict:
    with tempfile.TemporaryDirectory(prefix=f"bench-{task['id']}-") as tmp:
        target = export_target(args.target, Path(tmp).resolve())
        return _run_task(task, target, args, env, log_dir)


def _run_task(
    task: dict, target: Path, args: argparse.Namespace, env: dict, log_dir: Path
) -> dict:
    cmd = [
        str(args.bin), "run",
        "--intent", task["intent"],
        "--target-repo", str(target),
        "--auto-approve",
    ]
    if args.repair_budget is not None:
        cmd += ["--repair-budget", str(args.repair_budget)]

    row: dict = {"task_id": task["id"], "intent": task["intent"]}
    start = time.monotonic()
    try:
        proc = subprocess.run(
            cmd, cwd=REPO_ROOT / "ai-sdlc-pipeline", env=env,
            capture_output=True, text=True, timeout=args.timeout,
        )
        stdout, stderr = proc.stdout, proc.stderr
    except subprocess.TimeoutExpired as exc:
        stdout = (exc.stdout or b"").decode() if isinstance(exc.stdout, bytes) else (exc.stdout or "")
        stderr = (exc.stderr or b"").decode() if isinstance(exc.stderr, bytes) else (exc.stderr or "")
        row.update(status="timeout", ok=False)
    row["wall_s"] = round(time.monotonic() - start, 1)

    (log_dir / f"{task['id']}.stdout.txt").write_text(stdout or "")
    if stderr:
        (log_dir / f"{task['id']}.stderr.txt").write_text(stderr)

    if row.get("status") == "timeout":
        return row

    try:
        state = json.loads(stdout)
    except (json.JSONDecodeError, TypeError):
        # The CLI refused to start a run (missing gate tools, bad configuration).
        row.update(status="no_run", ok=False)
        return row

    impl = state.get("impl") or {}
    tokens_in, tokens_out, llm_n = sum_tokens(state.get("llm_calls"))
    timing = state.get("per_stage_timing") or {}
    models = {c.get("model") for c in state.get("llm_calls") or [] if isinstance(c, dict)}
    row.update(
        run_id=state.get("run_id"),
        model="/".join(sorted(m for m in models if m)) or "local-offline",
        isolation=state.get("sandbox_isolation"),
        failed_stage=stopped_at(state),
        status=state.get("status"),
        ok=state.get("status") == "merged",
        retry_class=state.get("retry_class"),
        last_gate=state.get("last_gate"),
        attempts=json.dumps(state.get("attempts") or {}, ensure_ascii=False),
        repair_iterations=impl.get("iterations") or len(impl.get("repair_history") or []),
        files_changed=len(impl.get("files_changed") or []),
        pipeline_s=round(sum(v for v in timing.values() if isinstance(v, (int, float))), 1),
        tokens_in=tokens_in,
        tokens_out=tokens_out,
        llm_calls=llm_n,
    )
    return row


def summarize(rows: list[dict], args: argparse.Namespace) -> str:
    n = len(rows)
    passed = [r for r in rows if r.get("ok")]
    walls = [r["wall_s"] for r in rows if "wall_s" in r]
    repairs = [r["repair_iterations"] for r in rows if isinstance(r.get("repair_iterations"), int)]
    t_in = sum(r.get("tokens_in", 0) for r in rows)
    t_out = sum(r.get("tokens_out", 0) for r in rows)
    failures = Counter(
        f"{r.get('failed_stage') or '-'}/"
        f"{r.get('retry_class') or r.get('last_gate') or r.get('status') or 'unknown'}"
        for r in rows if not r.get("ok")
    )
    models = sorted({r["model"] for r in rows if r.get("model")})
    isolation = sorted({r["isolation"] for r in rows if r.get("isolation")})

    lines = [
        "# 台架跑分摘要（bench ≠ 生产，引用必须带此声明）",
        "",
        f"- 日期 {date.today().isoformat()}；代码版本 {git('rev-parse', '--short', 'HEAD').decode().strip()}；"
        f"模型 {', '.join(models) or '无'}；沙箱 {', '.join(isolation) or '无'}；并行 {args.jobs}",
        f"- 任务数 N = {n}",
        f"- 一次通过率 pass@1 = {len(passed)}/{n} = {len(passed) / n * 100:.0f}%" if n else "- 无数据",
        f"- 修复轮数：均值 {statistics.mean(repairs):.1f} / 中位 {statistics.median(repairs):.0f}" if repairs else "- 修复轮数：无数据",
        f"- 端到端耗时：P50 {percentile(walls, 50):.0f}s / P90 {percentile(walls, 90):.0f}s" if walls else None,
        f"- token 开销：输入 {t_in:,} / 输出 {t_out:,}（均值 {(t_in + t_out) / n / 1000:.1f}k/任务）" if n else None,
    ]
    if args.price_in or args.price_out:
        cost = t_in / 1e6 * args.price_in + t_out / 1e6 * args.price_out
        lines.append(f"- 估算成本：约 ¥{cost:.2f}（¥{cost / n:.2f}/任务，按 --price-in/--price-out 每百万 token 单价）")
    if failures:
        lines.append(f"- 失败分类：{dict(failures)}")
    lines += [
        "",
        "口径：pass@1 = 全自动（--auto-approve）走到 merged 的比例；任务清单见 tasks.json；",
        "靶子仓库为玩具规模，任务为自设计。此数据证明闭环真实在转、失败被正确分类、成本量级可控，",
        "不证明生产提效。并行大于 1 时，端到端耗时包含任务之间争用 CPU 和模型限流的影响。",
        "",
        "| 任务 | 需求 | 结果 | 停在 | 修复轮数 | 耗时 (s) |",
        "| --- | --- | --- | --- | --- | --- |",
        *(
            f"| {r['task_id']} | {r['intent']} | {r.get('status')} | {r.get('failed_stage') or '—'} "
            f"| {r.get('repair_iterations', '—')} | {r.get('wall_s', '—')} |"
            for r in rows
        ),
    ]
    return "\n".join(line for line in lines if line is not None)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tasks", type=Path, default=REPO_ROOT / "bench" / "tasks.json")
    parser.add_argument("--out", type=Path, default=REPO_ROOT / "bench" / "results")
    parser.add_argument("--target", type=Path, default=DEFAULT_TARGET)
    parser.add_argument("--bin", type=Path, default=DEFAULT_BIN if DEFAULT_BIN.exists() else Path("ai-sdlc"))
    parser.add_argument("--limit", type=int, default=None, help="只跑前 N 个任务（先试跑用）")
    parser.add_argument("--jobs", type=int, default=1, help="并行任务数")
    parser.add_argument("--timeout", type=int, default=1800, help="单任务超时秒数")
    parser.add_argument("--repair-budget", type=int, default=None)
    parser.add_argument("--sandbox-mode", default=os.environ.get("PIPELINE_SANDBOX_MODE", "docker"))
    parser.add_argument("--price-in", type=float, default=0.0, help="输入 token 单价（¥/百万）")
    parser.add_argument("--price-out", type=float, default=0.0, help="输出 token 单价（¥/百万）")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    tasks = json.loads(args.tasks.read_text())
    if args.limit:
        tasks = tasks[: args.limit]

    env = dict(os.environ)
    env["PIPELINE_SANDBOX_MODE"] = args.sandbox_mode

    if args.dry_run:
        for task in tasks:
            print(f"[dry-run] {task['id']}: {task['intent']}")
        return 0

    args.out.mkdir(parents=True, exist_ok=True)
    log_dir = args.out / "logs"
    log_dir.mkdir(exist_ok=True)

    rows: list[dict] = []
    pool = ThreadPoolExecutor(max_workers=max(1, args.jobs))
    try:
        futures = {pool.submit(run_task, task, args, env, log_dir): task for task in tasks}
        for i, future in enumerate(as_completed(futures), 1):
            row = future.result()
            rows.append(row)
            print(f"[{i}/{len(tasks)}] {row['task_id']} -> {row.get('status')} "
                  f"wall={row.get('wall_s')}s repairs={row.get('repair_iterations')} "
                  f"run_id={row.get('run_id')}", flush=True)
    except KeyboardInterrupt:
        print("\n中断：以下汇总只含已完成的任务。", flush=True)
    finally:
        pool.shutdown(wait=True, cancel_futures=True)
    rows.sort(key=lambda row: row["task_id"])

    if rows:
        fieldnames = sorted({k for r in rows for k in r})
        with (args.out / "results.csv").open("w", newline="") as fh:
            writer = csv.DictWriter(fh, fieldnames=fieldnames)
            writer.writeheader()
            writer.writerows(rows)
        summary = summarize(rows, args)
        (args.out / "summary.md").write_text(summary + "\n")
        print("\n" + summary)
        print(f"\n明细：{args.out / 'results.csv'}；单任务日志：{log_dir}/")
    return 0


if __name__ == "__main__":
    sys.exit(main())
