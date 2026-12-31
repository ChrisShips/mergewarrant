import {
  ArrowClockwise,
  ArrowRight,
  FileText,
  LockSimple,
  X,
} from "@phosphor-icons/react";
import { useEffect, useState } from "react";
import { api } from "../api";
import { record, type EvidenceTarget } from "../evidence";
import { STAGES, type RunDetail } from "../types";
import { Modal } from "./Modal";
import {
  FAILURE_CLASS_LABELS,
  STAGE_LABELS,
  formatDuration,
  statusLabel,
} from "./StageTimeline";
import {
  AdequacyView,
  AssemblyView,
  DeliveryView,
  ImplementView,
  Note,
  PlanView,
  RawEvidence,
  ReviewView,
  SpecView,
  StaticView,
} from "./EvidenceViews";

export function EvidenceDrawer({
  run,
  target,
  onSelect,
  onClose,
}: {
  run: RunDetail;
  target: EvidenceTarget;
  onSelect: (target: EvidenceTarget) => void;
  onClose: () => void;
}) {
  const [result, setResult] = useState<{
    key: string;
    data: unknown;
    diff: string | null;
    diffError: string | null;
  } | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [retry, setRetry] = useState(0);
  const stage = run.stages.find((item) => item.name === target.stage);
  const hasArtifact = Boolean(stage?.has_artifact);
  const key = `${run.run_id}:${target.stage}:${run.updated_at}:${retry}`;
  useEffect(() => {
    let current = true;
    setError(null);
    if (!hasArtifact) {
      setResult(null);
      return;
    }
    void Promise.allSettled([
      api.stage(run.run_id, target.stage),
      target.stage === "implement" && run.has_diff
        ? api.diff(run.run_id)
        : Promise.resolve(null),
    ]).then(([artifact, diff]) => {
      if (!current) return;
      if (artifact.status === "rejected") {
        setError(String(artifact.reason));
        return;
      }
      setResult({
        key,
        data: artifact.value,
        diff: diff.status === "fulfilled" ? diff.value : null,
        diffError: diff.status === "rejected" ? String(diff.reason) : null,
      });
    });
    return () => {
      current = false;
    };
  }, [key, hasArtifact, run.has_diff, run.run_id, target.stage]);
  const loading = hasArtifact && result?.key !== key && !error;
  const data = record(result?.key === key ? result.data : null);
  useEffect(() => {
    if (
      target.section === "diff" &&
      !loading &&
      result?.key === key &&
      run.has_diff
    ) {
      document
        .getElementById("evidence-diff")
        ?.scrollIntoView({ block: "start" });
    }
  }, [target.section, loading, result?.key, key, run.has_diff]);

  return (
    <Modal className="evidence-drawer" titleId="drawer-title" onClose={onClose}>
      <div className="drawer-panel">
        <header className="drawer-head">
          <div>
            <span className="eyebrow">
              <LockSimple size={12} /> EVIDENCE EXPLORER
            </span>
            <h2 id="drawer-title">
              {STAGE_LABELS[target.stage] ?? "证据产物"}
            </h2>
            <span className="drawer-run mono">{run.run_id}</span>
          </div>
          <button
            type="button"
            className="icon-button"
            onClick={onClose}
            aria-label="关闭证据抽屉"
            autoFocus
          >
            <X size={20} />
          </button>
        </header>
        <nav className="drawer-nav" aria-label="切换证据阶段">
          {STAGES.map((name) => (
            <button
              type="button"
              key={name}
              aria-current={target.stage === name ? "page" : undefined}
              onClick={() => onSelect({ stage: name })}
            >
              {STAGE_LABELS[name]}
            </button>
          ))}
        </nav>
        <div
          className="drawer-scroll"
          key={`${target.stage}:${target.section ?? ""}`}
        >
          <div className="evidence-source">
            <FileText size={15} />
            <span className="mono">{target.stage}.json</span>
            <span>· {hasArtifact ? "脱敏阶段产物" : "尚未保存"}</span>
          </div>
          {target.artifact &&
            target.artifact !== `${target.stage}.json` &&
            target.artifact !== "diff.patch" && (
              <p className="section-caption">
                {target.artifact} →{" "}
                {target.stage === "assemble"
                  ? "读取证据包中的组装快照"
                  : "查看对应阶段事实"}
              </p>
            )}
          {stage && (
            <div className="drawer-stage-facts">
              <span className={`stage-text ${stage.status}`}>
                {statusLabel(stage.status)}
              </span>
              <span>{formatDuration(stage.duration_s)} 累计</span>
              <span>{stage.attempts} 次尝试</span>
            </div>
          )}
          {stage?.failure_class && (
            <Note tone={stage.status}>
              <strong>
                {FAILURE_CLASS_LABELS[stage.failure_class] ??
                  stage.failure_class}
              </strong>
              {stage.feedback && <p>{stage.feedback}</p>}
            </Note>
          )}
          {loading ? (
            <div
              className="drawer-skeleton"
              role="status"
              aria-label="正在读取阶段证据"
            >
              <div className="skeleton" />
              <div className="skeleton" />
              <div className="skeleton" />
            </div>
          ) : error ? (
            <div className="drawer-error" role="alert">
              <Note tone="failed">{error}</Note>
              <button
                className="btn secondary"
                onClick={() => setRetry((value) => value + 1)}
              >
                <ArrowClockwise size={16} />
                重新读取
              </button>
            </div>
          ) : !hasArtifact ? (
            <Note>
              {stage?.status === "not_reached"
                ? "该阶段尚未产生执行结果。"
                : "账本未保存此阶段的 JSON 产物。"}
              现有状态与反馈已显示在上方。
            </Note>
          ) : (
            <>
              {target.stage === "spec" && <SpecView data={data} />}
              {target.stage === "plan" && <PlanView data={data} />}
              {target.stage === "implement" && (
                <ImplementView
                  data={data}
                  diff={result?.diff ?? null}
                  diffError={result?.diffError ?? null}
                />
              )}
              {target.stage === "static_gate" && <StaticView data={data} />}
              {target.stage === "adequacy" && <AdequacyView data={data} />}
              {target.stage === "assemble" && (
                <AssemblyView data={data} section={target.section} />
              )}
              {target.stage === "review" && (
                <ReviewView run={run} section={target.section} />
              )}
              {["ci", "release", "learn"].includes(target.stage) && (
                <DeliveryView stage={target.stage} data={data} />
              )}
              <RawEvidence value={data} />
            </>
          )}
          {!hasArtifact && target.stage === "review" && run.review && (
            <ReviewView run={run} section={target.section} />
          )}
          <footer className="drawer-foot">
            <LockSimple size={13} /> 证据只读 · 门禁与审批由流水线决定
            <ArrowRight size={14} />
          </footer>
        </div>
      </div>
    </Modal>
  );
}
