import {
  ArrowSquareOut,
  GitPullRequest,
  PaperPlaneTilt,
  Play,
  ShieldCheck,
  UserFocus,
} from "@phosphor-icons/react";
import { useState } from "react";
import type { RunDetail as Detail } from "../types";

/**
 * Everything on this card is a human decision the pipeline deliberately
 * refuses to make for itself: answering a spec question, confirming a real
 * GitHub approval, or restarting a run nobody is driving.
 */
export function RunActions({
  run,
  busy,
  onClarify,
  onSyncReview,
  onResume,
  enabled = true,
}: {
  run: Detail;
  busy: boolean;
  onClarify: (value: string) => Promise<boolean>;
  onSyncReview: () => Promise<unknown>;
  onResume: () => Promise<unknown>;
  enabled?: boolean;
}) {
  const [clarification, setClarification] = useState("");
  const awaitingSpec =
    run.outcome === "awaiting_human" && run.current_stage === "spec";
  const awaitingReview =
    run.outcome === "awaiting_human" && run.current_stage === "review";
  const interrupted =
    run.outcome === "running" &&
    run.runtime_action?.status !== "running" &&
    !busy;
  const runtimeError =
    run.runtime_action?.status === "failed" ? run.runtime_action.error : null;
  const hasContent =
    awaitingSpec || awaitingReview || interrupted || runtimeError;
  if (!hasContent) return null;

  return (
    <section className="card actions-card" aria-labelledby="run-actions-title">
      <div className="card-head">
        <div>
          <span className="eyebrow">
            <UserFocus size={12} weight="fill" />
            HUMAN CONTROL POINT
          </span>
          <h2 id="run-actions-title">运行需要你的动作</h2>
        </div>
        {run.review?.pr_url && (
          <a
            className="pr-link"
            href={run.review.pr_url}
            target="_blank"
            rel="noreferrer"
          >
            <GitPullRequest size={13} weight="fill" />
            PR #{run.review.pr_number}
            <ArrowSquareOut size={12} />
          </a>
        )}
      </div>

      {awaitingSpec && (
        <div className="action-block">
          <div className="action-copy">
            <strong>需求规约需要补充</strong>
            <p>
              模型提出了未决问题；澄清只会让它重新生成并再次验证，不等于批准。
            </p>
            <ul>
              {run.open_questions.map((question) => (
                <li key={question}>{question}</li>
              ))}
            </ul>
          </div>
          <form
            className="action-form"
            onSubmit={(event) => {
              event.preventDefault();
              if (enabled && !busy && clarification.trim())
                void onClarify(clarification).then((accepted) => {
                  if (accepted) setClarification("");
                });
            }}
          >
            <div className="input-shell">
              <textarea
                value={clarification}
                maxLength={4000}
                rows={3}
                aria-label="需求澄清"
                onChange={(event) => setClarification(event.target.value)}
                placeholder="补充范围、兼容性或验收要求"
              />
            </div>
            <button
              className="btn secondary"
              type="submit"
              disabled={!clarification.trim() || busy || !enabled}
            >
              <PaperPlaneTilt size={14} weight="fill" /> 提交澄清并继续
            </button>
          </form>
        </div>
      )}

      {awaitingReview && (
        <div className="action-block stacked">
          <div className="action-copy">
            <strong>PR 已创建，等待 GitHub 人工审批</strong>
            <p>
              先在 GitHub 审批当前 head，再回到这里同步；Console
              不会代替人类批准。
            </p>
          </div>
          <button
            className="btn secondary"
            type="button"
            disabled={busy || !enabled}
            onClick={() => void onSyncReview()}
          >
            <ShieldCheck size={14} weight="fill" /> 同步审批并继续 CI
          </button>
        </div>
      )}

      {interrupted && (
        <div className="action-block stacked">
          <div className="action-copy">
            <strong>检测到可恢复的运行</strong>
            <p>账本仍标记为 running，但当前没有 worker 负责它。</p>
          </div>
          <button
            className="btn secondary"
            type="button"
            disabled={!enabled || busy}
            onClick={() => void onResume()}
          >
            <Play size={14} weight="fill" /> 从检查点恢复
          </button>
        </div>
      )}

      {runtimeError && (
        <div className="action-block">
          <div className="worker-error">worker 失败：{runtimeError}</div>
        </div>
      )}
      {!enabled && (
        <p className="actions-disabled">
          当前为只读预览，完成服务端配置后可执行此操作。
        </p>
      )}
    </section>
  );
}
