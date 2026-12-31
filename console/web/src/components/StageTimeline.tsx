import {
  ArrowClockwise,
  CheckCircle,
  Hourglass,
  WarningCircle,
  CircleNotch,
} from "@phosphor-icons/react";
import type { Stage } from "../types";

export const STAGE_LABELS: Record<string, string> = {
  spec: "需求规格",
  plan: "执行计划",
  implement: "代码实现",
  static_gate: "静态门禁",
  adequacy: "充分性",
  assemble: "证据组装",
  review: "人工评审",
  ci: "持续集成",
  release: "发布计划",
  learn: "学习复盘",
};

// Failure classes come from ``_route_for_result`` in pipeline.runner. They are
// the routing decision behind a blocked stage, so an operator reading the
// console sees the same reason the graph acted on.
export const FAILURE_CLASS_LABELS: Record<string, string> = {
  repair_budget_exhausted: "修复预算耗尽",
  patch_apply_failed: "补丁无法应用",
  no_coding_strategy: "无可用改码策略",
  retry_budget_exhausted: "重试预算耗尽",
  quality_gate_rejected: "质量门禁拒绝",
  ci_quality_failure: "CI 未通过",
  transient_ci_failure: "CI 瞬态失败",
  policy_rejected: "策略拒绝",
  review_rejected: "人工评审打回",
  verifier_rejected: "阶段校验未通过",
  transient_exception: "瞬态异常",
  fatal_exception: "执行异常",
  spec_clarification: "等待需求澄清",
  human_review: "等待人工评审",
};

const GROUPS = [
  { label: "定义", start: 1, span: 2 },
  { label: "构建与验证", start: 3, span: 3 },
  { label: "证据与评审", start: 6, span: 2 },
  { label: "交付", start: 8, span: 2 },
  { label: "学习", start: 10, span: 1 },
];

export function formatDuration(seconds: number): string {
  if (seconds <= 0) return "—";
  if (seconds < 1) return `${Math.round(seconds * 1000)}ms`;
  if (seconds < 60) return `${seconds.toFixed(1)}s`;
  const minutes = Math.floor(seconds / 60);
  return `${minutes}m ${Math.round(seconds % 60)}s`;
}

function stageDuration(seconds: number, status: Stage["status"]): string {
  if (status === "not_reached") return "—";
  return formatDuration(seconds);
}

export function statusLabel(status: Stage["status"]): string {
  if (status === "passed") return "通过";
  if (status === "retried") return "重试后通过";
  if (status === "failed") return "门禁拦截";
  if (status === "waiting") return "等待人工";
  return "未执行";
}

// The badge repeats the stage colour as a shape, so status survives a
// colour-blind read of the timeline.
function StatusBadge({ status }: { status: Stage["status"] }) {
  if (status === "passed")
    return <CheckCircle size={23} weight="fill" aria-hidden="true" />;
  if (status === "retried")
    return <ArrowClockwise size={21} weight="bold" aria-hidden="true" />;
  if (status === "failed")
    return <WarningCircle size={23} weight="fill" aria-hidden="true" />;
  if (status === "waiting")
    return <Hourglass size={21} weight="fill" aria-hidden="true" />;
  return null;
}

export function StageTimeline({
  stages,
  onSelect,
  selected,
  activeName,
}: {
  stages: Stage[];
  onSelect?: (stage: Stage) => void;
  selected?: string | null;
  activeName?: string | null;
}) {
  return (
    <div className="pipeline-scroll">
      <div className="pipeline-frame">
        <div className="pipeline-groups" aria-hidden="true">
          {GROUPS.map((group) => (
            <span
              key={group.label}
              style={{ gridColumn: `${group.start} / span ${group.span}` }}
            >
              {group.label}
            </span>
          ))}
        </div>
        <div className="timeline">
          {stages.map((stage, index) => (
            <button
              type="button"
              key={stage.name}
              className={`stage ${stage.status}${activeName === stage.name ? " executing" : ""}${selected === stage.name ? " selected" : ""}`}
              title={[stage.name, stage.failure_class, stage.feedback]
                .filter(Boolean)
                .join(" · ")}
              onClick={() => onSelect?.(stage)}
              disabled={!onSelect}
              aria-label={`${STAGE_LABELS[stage.name]} · ${activeName === stage.name ? "执行中，尚无新的阶段结论" : statusLabel(stage.status)} · 查看证据`}
            >
              {index < stages.length - 1 && (
                <span className="stage-connector" aria-hidden="true" />
              )}
              <div
                className="stage-marker"
                key={`${stage.status}:${activeName === stage.name}`}
                aria-hidden="true"
              >
                {activeName === stage.name ? (
                  <CircleNotch size={23} className="spin" />
                ) : stage.status === "not_reached" ? (
                  String(index + 1).padStart(2, "0")
                ) : (
                  <StatusBadge status={stage.status} />
                )}
                {stage.attempts > 1 && (
                  <span className="stage-retry-badge">{stage.attempts}</span>
                )}
              </div>
              <strong>{STAGE_LABELS[stage.name] ?? stage.name}</strong>
              <span className="stage-duration">
                {stageDuration(stage.duration_s, stage.status)}
              </span>
              <span className="stage-status">
                {activeName === stage.name
                  ? "执行中"
                  : statusLabel(stage.status)}
              </span>
              <span className="stage-hover">
                <strong>{STAGE_LABELS[stage.name]}</strong>
                <span>
                  {stage.feedback ??
                    (stage.has_artifact
                      ? "查看此阶段的真实证据"
                      : "尚未保存阶段产物")}
                </span>
                {stage.attempts > 0 && (
                  <small>
                    {stage.attempts} 次尝试 · {formatDuration(stage.duration_s)}{" "}
                    累计
                  </small>
                )}
              </span>
            </button>
          ))}
        </div>
      </div>
    </div>
  );
}
