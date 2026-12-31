import {
  CheckCircle,
  CircleNotch,
  ClockCounterClockwise,
  Hourglass,
  Trash,
  WarningCircle,
} from "@phosphor-icons/react";
import { useState } from "react";
import type { RunSummary } from "../types";

function relativeTime(iso: string | null): string {
  if (!iso) return "—";
  const then = new Date(iso).getTime();
  if (Number.isNaN(then)) return "—";
  const minutes = Math.round((Date.now() - then) / 60000);
  if (minutes < 1) return "刚刚";
  if (minutes < 60) return `${minutes} 分钟前`;
  const hours = Math.round(minutes / 60);
  if (hours < 24) return `${hours} 小时前`;
  return `${Math.round(hours / 24)} 天前`;
}

export function outcomeMeta(outcome: string): { label: string; tone: string } {
  if (outcome === "ready_to_merge") return { label: "可合并", tone: "success" };
  if (outcome === "merged") return { label: "已合并", tone: "success" };
  if (outcome === "running") return { label: "执行中", tone: "running" };
  if (outcome === "awaiting_human") return { label: "待人工", tone: "waiting" };
  if (["failed", "rejected", "reverted", "incident"].includes(outcome)) {
    return { label: "已拦截", tone: "failed" };
  }
  return { label: outcome, tone: "neutral" };
}

export function OutcomeIcon({
  tone,
  size = 12,
}: {
  tone: string;
  size?: number;
}) {
  if (tone === "success")
    return <CheckCircle size={size} weight="fill" aria-hidden="true" />;
  if (tone === "running") return <CircleNotch size={size} aria-hidden="true" />;
  if (tone === "waiting") return <Hourglass size={size} aria-hidden="true" />;
  if (tone === "failed")
    return <WarningCircle size={size} weight="fill" aria-hidden="true" />;
  return <ClockCounterClockwise size={size} aria-hidden="true" />;
}

export function RunList({
  runs,
  selected,
  canClean,
  workerBusy,
  onSelect,
  onCleanup,
}: {
  runs: RunSummary[];
  selected: string | null;
  canClean: boolean;
  workerBusy: boolean;
  onSelect: (runId: string) => void;
  onCleanup: (runId: string) => Promise<void>;
}) {
  // Cleanup is irreversible, so the trash control only arms a second, explicit
  // confirmation inside the row instead of deleting on the first click.
  const [armed, setArmed] = useState<string | null>(null);
  const [cleaning, setCleaning] = useState<string | null>(null);

  if (runs.length === 0) {
    return (
      <div className="rail-empty">
        账本里还没有任何 run。首条运行将在这里留下可追溯的记录。
      </div>
    );
  }

  async function confirmCleanup(runId: string) {
    setCleaning(runId);
    try {
      await onCleanup(runId);
    } finally {
      setCleaning(null);
      setArmed(null);
    }
  }

  return (
    <div className="run-list" role="list" aria-label="运行记录">
      {runs.map((run) => {
        const meta = outcomeMeta(run.outcome);
        const progress =
          run.stages_total > 0
            ? (run.stages_reached / run.stages_total) * 100
            : 0;
        const busy = cleaning === run.run_id;
        return (
          <div
            key={run.run_id}
            className={`run-row ${meta.tone}${selected === run.run_id ? " selected" : ""}`}
            role="listitem"
          >
            <button
              className="run-open"
              type="button"
              onClick={() => onSelect(run.run_id)}
              aria-current={selected === run.run_id ? "true" : undefined}
              aria-label={`查看运行 ${run.run_id}：${run.intent}`}
            >
              <span className="run-open-top">
                <span className="rid">{run.run_id}</span>
                <span className={`pill ${meta.tone}`}>
                  <OutcomeIcon tone={meta.tone} />
                  {meta.label}
                </span>
              </span>
              <span className="intent">{run.intent}</span>
              <span className="run-open-foot">
                <span className="minibar" aria-hidden="true">
                  <span style={{ width: `${progress}%` }} />
                </span>
                <span className="steps">
                  {run.stages_reached}/{run.stages_total}
                </span>
                <span className="when">{relativeTime(run.created_at)}</span>
              </span>
            </button>

            {canClean && (
              <span className="run-cleanup">
                {armed === run.run_id ? (
                  <>
                    <button
                      className="cleanup-confirm"
                      type="button"
                      disabled={busy || workerBusy}
                      onClick={() => void confirmCleanup(run.run_id)}
                    >
                      {busy ? (
                        <CircleNotch size={12} className="spin" />
                      ) : (
                        <Trash size={12} weight="fill" />
                      )}
                      {busy ? "清理中" : "确认清理"}
                    </button>
                    <button
                      className="cleanup-cancel"
                      type="button"
                      disabled={busy}
                      onClick={() => setArmed(null)}
                    >
                      取消
                    </button>
                  </>
                ) : (
                  <button
                    className="cleanup-arm"
                    type="button"
                    disabled={workerBusy || cleaning !== null}
                    title={
                      workerBusy
                        ? "worker 正在执行，暂不能清理"
                        : "删除该运行的账本记录、证据产物、沙箱/worktree 和本地分支"
                    }
                    aria-label={`清理运行 ${run.run_id} 的全部本地产物`}
                    onClick={() => setArmed(run.run_id)}
                  >
                    <Trash size={14} />
                  </button>
                )}
              </span>
            )}
          </div>
        );
      })}
    </div>
  );
}
