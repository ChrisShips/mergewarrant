import {
  ArrowRight,
  ArrowSquareOut,
  ArrowClockwise,
  CheckCircle,
  Code,
  Cube,
  FileText,
  Fingerprint,
  GitBranch,
  GitCommit,
  GitPullRequest,
  Hourglass,
  Play,
  Robot,
  ShieldCheck,
  Timer,
  WarningCircle,
} from "@phosphor-icons/react";
import { useEffect, useState, type ReactNode } from "react";
import { api } from "../api";
import {
  artifactTarget,
  label,
  numeric,
  record,
  rows,
  strings,
  type Evidence,
  type EvidenceTarget,
} from "../evidence";
import type { ControlStatus, RunDetail as Detail, Stage } from "../types";
import { AnimatedNumber } from "./AnimatedNumber";
import {
  FAILURE_CLASS_LABELS,
  STAGE_LABELS,
  StageTimeline,
  formatDuration,
  statusLabel,
} from "./StageTimeline";
import { OutcomeIcon, outcomeMeta } from "./RunList";

function Metric({
  label: name,
  icon,
  children,
}: {
  label: string;
  icon: ReactNode;
  children: ReactNode;
}) {
  return (
    <div className="metric">
      <span className="metric-key">
        {icon}
        {name}
      </span>
      <strong className="metric-value">{children}</strong>
    </div>
  );
}
function relativeUpdate(iso: string | null) {
  if (!iso || Number.isNaN(new Date(iso).getTime())) return "未记录更新时间";
  const minutes = Math.max(
    0,
    Math.round((Date.now() - new Date(iso).getTime()) / 60000),
  );
  if (minutes < 1) return "刚刚更新";
  if (minutes < 60) return `${minutes} 分钟前更新`;
  if (minutes < 1440) return `${Math.round(minutes / 60)} 小时前更新`;
  return `${Math.round(minutes / 1440)} 天前更新`;
}
function gateTone(stage: Stage) {
  return {
    passed: "success",
    retried: "retried",
    failed: "failed",
    waiting: "waiting",
    not_reached: "neutral",
  }[stage.status];
}

export function RunDetail({
  run,
  control,
  onEvidence,
  onReplay,
  children,
}: {
  run: Detail;
  control: ControlStatus | null;
  onEvidence: (target: EvidenceTarget) => void;
  onReplay: () => void;
  children?: ReactNode;
}) {
  const [snapshot, setSnapshot] = useState<{
    key: string;
    data: Evidence;
    ci: Evidence;
  } | null>(null);
  const [summaryError, setSummaryError] = useState(false);
  const [retry, setRetry] = useState(0);
  const hasBundle = run.stages.some(
    (stage) => stage.name === "assemble" && stage.has_artifact,
  );
  const bundleKey = `${run.run_id}:${run.updated_at}`;
  const hasCI = run.stages.some(
    (stage) => stage.name === "ci" && stage.has_artifact,
  );
  useEffect(() => {
    let current = true;
    setSummaryError(false);
    void Promise.allSettled([
      hasBundle ? api.stage(run.run_id, "assemble") : Promise.resolve(null),
      hasCI ? api.stage(run.run_id, "ci") : Promise.resolve(null),
    ]).then(([bundle, ci]) => {
      if (!current) return;
      setSnapshot({
        key: bundleKey,
        data: record(bundle.status === "fulfilled" ? bundle.value : null),
        ci: record(ci.status === "fulfilled" ? ci.value : null),
      });
      setSummaryError(bundle.status === "rejected" || ci.status === "rejected");
    });
    return () => {
      current = false;
    };
  }, [bundleKey, hasBundle, hasCI, run.run_id, retry]);
  const bundle = snapshot?.key === bundleKey && hasBundle ? snapshot.data : {};
  const ci = snapshot?.key === bundleKey && hasCI ? snapshot.ci : {};
  const checks = record(ci.checks);
  const policy = record(bundle.policy_decision);
  const implementation = record(bundle.impl);
  const calls = rows(bundle.llm_calls);
  const models = [
    ...new Set(
      calls
        .map((call) => label(call.model))
        .filter((value) => value !== "未记录"),
    ),
  ];
  const model = run.model ?? (models.length ? models.join(" / ") : "未记录");
  const tokenValues = Object.values(record(run.token_usage)).filter(
    (value): value is number => numeric(value) !== null,
  );
  const tokens =
    numeric(record(run.token_usage).total_tokens) ??
    (tokenValues.length
      ? tokenValues.reduce((sum, value) => sum + value, 0)
      : null);
  const meta = outcomeMeta(run.outcome);
  const completed = run.stages.filter((stage) =>
    ["passed", "retried"].includes(stage.status),
  ).length;
  const gates = run.stages.filter((stage) =>
    ["static_gate", "adequacy", "ci"].includes(stage.name),
  );
  const failedStage = run.stages.find((stage) => stage.status === "failed");
  const blocked = ["failed", "rejected", "reverted", "incident"].includes(
    run.outcome,
  );
  const failureReasons =
    run.failure_reasons.join("；") ||
    failedStage?.feedback ||
    failedStage?.failure_class ||
    "账本未记录更具体的失败原因。";
  const live =
    run.outcome === "running" && control?.active_worker?.run_id === run.run_id;
  const terminal = [
    "merged",
    "ready_to_merge",
    "failed",
    "rejected",
    "reverted",
    "incident",
  ].includes(run.outcome);
  const fingerprint =
    run.review?.fingerprint ??
    (typeof bundle.fingerprint === "string" ? bundle.fingerprint : null);
  const unavailable = strings(record(bundle.static_report).unavailable_tools);
  const reviewTone =
    run.review?.approved === true
      ? "success"
      : run.review?.approved === false
        ? "failed"
        : run.review
          ? "waiting"
          : "neutral";
  const verdict =
    run.outcome === "ready_to_merge"
      ? "验证完成，等待人类合并"
      : run.outcome === "merged"
        ? "改动已交付到本地靶仓库"
        : blocked
          ? "运行已停止，查看拦截原因"
          : run.outcome === "awaiting_human"
            ? run.current_stage === "spec"
              ? "补充需求后，继续生成与验证"
              : "证据已就绪，等待人工审批"
            : live
              ? `正在${STAGE_LABELS[run.current_stage ?? ""] ?? "执行流水线"}`
              : "运行已暂停，可从检查点恢复";

  return (
    <section className="run-view" aria-labelledby="run-title">
      <article className={`run-hero ${meta.tone}`}>
        <div className="hero-main">
          <div className="run-head-tags">
            <span className={`pill ${meta.tone}`}>
              <OutcomeIcon tone={meta.tone} size={14} />
              {meta.label}
            </span>
            <code>{run.run_id}</code>
            <span className="sep">/</span>
            <span>{relativeUpdate(run.updated_at ?? run.created_at)}</span>
          </div>
          <h1 id="run-title">{run.intent}</h1>
          <div className="hero-verdict">
            <span className={`status-point ${meta.tone}`} />
            <span>{verdict}</span>
          </div>
          <div className="hero-links">
            <button
              className="text-button"
              onClick={() =>
                onEvidence({ stage: "implement", section: "diff" })
              }
            >
              <Code size={16} />
              查看代码变更
              <ArrowRight size={14} />
            </button>
            {run.review?.pr_url && (
              <a
                className="text-button"
                href={run.review.pr_url}
                target="_blank"
                rel="noreferrer"
              >
                <GitPullRequest size={16} />
                PR #{run.review.pr_number}
                <ArrowSquareOut size={14} />
              </a>
            )}
          </div>
        </div>
        <button
          className="evidence-seal"
          type="button"
          onClick={() => onEvidence({ stage: "assemble" })}
          aria-label="打开证据指纹与产物清单"
        >
          <span className="seal-head">
            <Fingerprint size={27} />
            <span>
              EVIDENCE
              <br />
              PASSPORT
            </span>
            <ArrowRight size={16} />
          </span>
          <strong>
            {fingerprint
              ? `${fingerprint.slice(0, 8)} · ${fingerprint.slice(8, 16)}`
              : "等待证据指纹"}
          </strong>
          <span className="seal-facts">
            <span>
              <b>{run.artifacts.length}</b> 产物
            </span>
            <span>Policy {label(bundle.policy_version, "—")}</span>
          </span>
          <span className="seal-footer">
            <Cube size={13} />
            {run.sandbox_isolation ?? "未记录"} · 隔离环境
          </span>
        </button>
      </article>
      <div className="metric-strip">
        <Metric
          label={run.model ? "运行模型" : "模型 · 组装快照"}
          icon={<Robot size={14} />}
        >
          <span title={model}>{model}</span>
        </Metric>
        <Metric label="累计阶段耗时" icon={<Timer size={14} />}>
          <AnimatedNumber value={run.duration_s} format={formatDuration} />
        </Metric>
        <Metric label="Token 用量" icon={<Code size={14} />}>
          {tokens === null ? "未记录" : <AnimatedNumber value={tokens} />}
        </Metric>
        <Metric label="重试次数" icon={<ArrowClockwise size={14} />}>
          <AnimatedNumber
            value={run.stages.reduce(
              (sum, stage) => sum + Math.max(0, stage.attempts - 1),
              0,
            )}
          />
        </Metric>
      </div>
      <article className="card route-card" aria-labelledby="route-title">
        <div className="card-head">
          <div>
            <span className="eyebrow">DELIVERY PIPELINE</span>
            <h2 id="route-title">每一步，都有依据。</h2>
          </div>
          <div className="route-tools">
            <span className="route-count">
              <b>{completed}</b> / {run.stages.length} 阶段通过
            </span>
            {terminal && run.duration_s > 0 && (
              <button type="button" className="btn subtle" onClick={onReplay}>
                <Play size={14} />
                回放
              </button>
            )}
          </div>
        </div>
        <StageTimeline
          stages={run.stages}
          activeName={live ? run.current_stage : null}
          onSelect={(stage) => onEvidence({ stage: stage.name })}
        />
        <div className="route-foot">
          <span>
            <span className={`status-point ${live ? "running" : "neutral"}`} />
            {live ? "实时同步 · 每 2 秒更新" : "账本记录 · 点击阶段查看证据"}
          </span>
          <span className="mono">generate → verify → gate</span>
        </div>
      </article>
      {blocked && (
        <div className="alert bad" role="status">
          <WarningCircle size={20} />
          <div className="alert-body">
            <strong>
              {failedStage ? STAGE_LABELS[failedStage.name] : "运行"}被拦截
              {failedStage?.failure_class
                ? ` · ${FAILURE_CLASS_LABELS[failedStage.failure_class] ?? failedStage.failure_class}`
                : ""}
            </strong>
            <span className="alert-detail">{failureReasons}</span>
            <details>
              <summary>查看恢复方式</summary>
              <p>
                终态运行不能在 Console 恢复。在仓库根用 CLI
                重跑该阶段，或清理后重新提交需求。
              </p>
              <code className="command-block">
                ai-sdlc retry-stage --run-id {run.run_id} --stage{" "}
                {failedStage?.name ?? "implement"} --target-repo toy-service
              </code>
            </details>
          </div>
        </div>
      )}
      {children}
      {summaryError && (
        <div className="inline-error" role="status">
          证据摘要读取失败。
          <button
            className="text-button"
            onClick={() => setRetry((value) => value + 1)}
          >
            重新读取
          </button>
        </div>
      )}
      <div className="detail-grid">
        <article className="card" aria-labelledby="gate-title">
          <div className="card-head">
            <div>
              <span className="eyebrow">QUALITY & TRUST</span>
              <h2 id="gate-title">质量与裁决</h2>
            </div>
            <ShieldCheck className="muted" size={22} />
          </div>
          <div className="gate-list">
            {gates.map((stage) => (
              <button
                type="button"
                className={`gate-row ${gateTone(stage)}`}
                key={stage.name}
                onClick={() => onEvidence({ stage: stage.name })}
              >
                <span className="gate-icon">
                  <OutcomeIcon tone={gateTone(stage)} size={20} />
                </span>
                <span className="gate-name">
                  <strong>{STAGE_LABELS[stage.name]}</strong>
                  <span>
                    {stage.name === "static_gate" && unavailable.length
                      ? `${unavailable.length} 个工具未执行 · 查看扫描范围`
                      : stage.name === "adequacy" &&
                          hasBundle &&
                          snapshot?.key === bundleKey &&
                          !record(bundle.adequacy).coverage_report_path
                        ? "未保存真实覆盖率报告 · 查看边界"
                        : stage.failure_class
                          ? (FAILURE_CLASS_LABELS[stage.failure_class] ??
                            stage.failure_class)
                          : `${stage.attempts} 次尝试 · ${formatDuration(stage.duration_s)}`}
                  </span>
                </span>
                <span className="gate-status">{statusLabel(stage.status)}</span>
                <ArrowRight size={15} />
              </button>
            ))}
            <button
              type="button"
              className={`gate-row ${reviewTone}`}
              onClick={() => onEvidence({ stage: "review" })}
            >
              <span className="gate-icon">
                <Hourglass size={20} />
              </span>
              <span className="gate-name">
                <strong>人工评审</strong>
                <span>裁决绑定当前证据与 PR head</span>
              </span>
              <span className="gate-status">
                {run.review?.approved === true
                  ? "已批准"
                  : run.review?.approved === false
                    ? "已打回"
                    : run.review
                      ? "待裁决"
                      : "未提交"}
              </span>
              <ArrowRight size={15} />
            </button>
          </div>
          <div className="card-bottom-note">
            <ShieldCheck size={13} /> 模型建议无法改写门禁或批准状态
          </div>
        </article>
        <article className="card" aria-labelledby="evidence-title">
          <div className="card-head">
            <div>
              <span className="eyebrow">AUDIT TRAIL</span>
              <h2 id="evidence-title">可追溯的证据链</h2>
            </div>
            <span className="evidence-count">
              <AnimatedNumber value={run.artifacts.length} />
            </span>
          </div>
          <div className="card-body">
            <div className="evidence-shortcuts">
              <button onClick={() => onEvidence({ stage: "spec" })}>
                <FileText size={20} />
                <span>规格与验收</span>
                <ArrowRight size={14} />
              </button>
              <button
                onClick={() =>
                  onEvidence({ stage: "implement", section: "diff" })
                }
              >
                <Code size={20} />
                <span>代码与测试</span>
                <ArrowRight size={14} />
              </button>
              <button
                onClick={() =>
                  onEvidence({ stage: "assemble", section: "calls" })
                }
              >
                <Robot size={20} />
                <span>模型调用</span>
                <ArrowRight size={14} />
              </button>
            </div>
            <div className="evidence-files">
              {run.artifacts.map((name) => (
                <button
                  type="button"
                  className="evidence-file"
                  key={name}
                  onClick={() => onEvidence(artifactTarget(name))}
                >
                  {name}
                </button>
              ))}
            </div>
            {run.artifacts.length === 0 && (
              <p className="muted">阶段产物生成后会在这里出现。</p>
            )}
            <div className="evidence-bottom">
              <span>脱敏产物 · 本地落盘</span>
              <button
                className="text-button"
                onClick={() =>
                  onEvidence({ stage: "assemble", section: "manifest" })
                }
              >
                查看清单
                <ArrowRight size={13} />
              </button>
            </div>
          </div>
        </article>
      </div>
      <div className="delivery-grid">
        <article className="card pr-card">
          <div className="pr-icon">
            <GitPullRequest size={28} />
          </div>
          <div className="pr-main">
            <span className="eyebrow">GITHUB DELIVERY</span>
            <h2>
              {run.review?.pr_number
                ? `Pull Request #${run.review.pr_number}`
                : "等待 Pull Request"}
            </h2>
            <p>{run.intent}</p>
            {run.review?.head_ref && (
              <div className="branch-line">
                <GitBranch size={14} />
                <code>{run.review.base_ref ?? "?"}</code>
                <span>←</span>
                <code>{run.review.head_ref}</code>
              </div>
            )}
            <div className="pr-meta">
              <span>
                <GitCommit size={14} />
                {run.review?.head_sha?.slice(0, 12) ?? "未记录 head"}
              </span>
              <span>
                {strings(implementation.files_changed).length || "—"} 个变更文件
              </span>
              <span>{label(policy.changed_lines, "—")} 行增删</span>
            </div>
            <div className="pr-checks">
              {[
                ...new Set([
                  ...strings(policy.required_checks),
                  ...Object.keys(checks),
                ]),
              ].map((check) => (
                <button
                  type="button"
                  className={`pill ${checks[check] === true ? "success" : checks[check] === false ? "failed" : "neutral"}`}
                  key={check}
                  onClick={() => onEvidence({ stage: "ci" })}
                >
                  <ShieldCheck size={12} />
                  {check} ·{" "}
                  {checks[check] === true
                    ? "通过"
                    : checks[check] === false
                      ? "未通过"
                      : run.stages.find((stage) => stage.name === "ci")
                            ?.status === "not_reached"
                        ? "等待 CI"
                        : "未记录结论"}
                </button>
              ))}
            </div>
          </div>
          {run.review?.pr_url && (
            <a
              className="btn secondary"
              href={run.review.pr_url}
              target="_blank"
              rel="noreferrer"
            >
              打开 PR
              <ArrowSquareOut size={15} />
            </a>
          )}
        </article>
        <article className="card target-card">
          <Cube size={26} />
          <span className="eyebrow">LIVE APPLICATION</span>
          <h2>toy-service</h2>
          <p>打开当前 checkout 的任务页面，查看实际 API 与分页表现。</p>
          <span className="section-caption">
            PR 沙箱中的改动在合并前不会出现在当前页面。
          </span>
          {control?.toy_service_url && (
            <a
              className="text-button"
              href={control.toy_service_url}
              target="_blank"
              rel="noreferrer"
            >
              打开靶服务
              <ArrowSquareOut size={15} />
            </a>
          )}
        </article>
      </div>
      <footer className="run-footer">
        <span>
          <CheckCircle size={13} />
          所有状态来自本地账本与脱敏证据
        </span>
        <span>
          Prompt {run.prompt_version ?? label(calls[0]?.prompt_version, "—")} ·
          成本 {run.cost_usd == null ? "未记录" : `$${run.cost_usd.toFixed(4)}`}
        </span>
      </footer>
    </section>
  );
}
