import {
  CircleNotch,
  Lightning,
  PaperPlaneTilt,
  ShieldCheck,
  Plus,
  CaretUp,
  ArrowRight,
} from "@phosphor-icons/react";
import type { ControlStatus } from "../types";

// Starter intents for the fixed toy-service target. They only prefill the
// textarea; nothing is submitted until the operator presses the button.
const EXAMPLES = [
  "给任务列表接口增加 limit/offset 分页，并返回总数",
  "任务列表接口支持按状态过滤（open / done）",
  "把任务列表的默认每页条数从 5 调整为 10",
];

/**
 * The single write action the console offers: one natural-language intent in,
 * one governed pipeline run out. Repository, model and credentials are read
 * server-side and are never accepted from the browser.
 */
export function Composer({
  control,
  intent,
  onIntentChange,
  onSubmit,
  actionError,
  collapsed = false,
  submitting = false,
  onExpand,
  onCollapse,
}: {
  control: ControlStatus | null;
  intent: string;
  onIntentChange: (value: string) => void;
  onSubmit: () => Promise<unknown>;
  actionError: string | null;
  collapsed?: boolean;
  submitting?: boolean;
  onExpand?: () => void;
  onCollapse?: () => void;
}) {
  const busy = Boolean(control?.active_worker) || submitting;
  const canSubmit = Boolean(
    control?.configured && control.action_token && intent.trim() && !busy,
  );

  if (collapsed)
    return (
      <button
        type="button"
        className="composer-collapsed"
        onClick={onExpand}
        aria-label="展开新建交付需求"
      >
        <span className="composer-plus">
          <Plus size={16} />
        </span>
        <strong>新建交付</strong>
        <span className="composer-placeholder">
          {intent.trim() || "描述下一项改动，从一句需求开始。"}
        </span>
        <span className="composer-shortcut">
          <kbd>⌘ ↵</kbd>
          <ArrowRight size={15} />
        </span>
      </button>
    );

  return (
    <section className="card composer" aria-labelledby="composer-title">
      <div className="composer-head">
        <div>
          <span className="eyebrow">
            <Lightning size={12} weight="fill" />
            自然语言 → GitHub PR
          </span>
          <h2 id="composer-title">描述你想交付的改动</h2>
          <p>流水线会生成规格、补丁与证据，通过质量门后创建可审批的真实 PR。</p>
        </div>
        <span className="chip">
          <ShieldCheck size={13} />
          目标固定 toy-service
        </span>
        {onCollapse && (
          <button
            className="icon-button"
            type="button"
            onClick={onCollapse}
            aria-label="收起需求输入"
          >
            <CaretUp size={19} />
          </button>
        )}
      </div>

      <form
        onSubmit={(event) => {
          event.preventDefault();
          if (canSubmit) void onSubmit();
        }}
      >
        <label className="sr-only" htmlFor="intent">
          一句话需求
        </label>
        <div className="input-shell">
          <textarea
            id="intent"
            value={intent}
            maxLength={2000}
            rows={2}
            onChange={(event) => onIntentChange(event.target.value)}
            onKeyDown={(event) => {
              if (
                (event.metaKey || event.ctrlKey) &&
                event.key === "Enter" &&
                canSubmit
              ) {
                event.preventDefault();
                void onSubmit();
              }
            }}
            placeholder="例如：给任务列表接口增加 limit/offset 分页，并返回总数"
          />
          <div className="input-foot">
            <span className="input-hint">
              {control?.github_repo ?? "未配置仓库"}
              <span className="sep">·</span>
              base {control?.base_ref ?? "—"}
              <span className="sep">·</span>
              沙箱 {control?.sandbox_isolation ?? "—"}
            </span>
            <span className="kbd-hint" aria-hidden="true">
              ⌘ + ↵
            </span>
            <button className="btn primary" type="submit" disabled={!canSubmit}>
              {busy ? (
                <CircleNotch size={15} className="spin" />
              ) : (
                <PaperPlaneTilt size={15} weight="fill" />
              )}
              {busy ? "流水线执行中" : "创建 GitHub PR"}
            </button>
          </div>
        </div>

        {!intent.trim() && (
          <div className="examples" aria-label="示例需求">
            {EXAMPLES.map((example) => (
              <button
                className="example"
                type="button"
                key={example}
                onClick={() => onIntentChange(example)}
              >
                {example}
              </button>
            ))}
          </div>
        )}

        {control && !control.configured && (
          <p className="inline-warn">
            服务端配置未完成，缺少：{control.missing.join(" · ")}
          </p>
        )}
        {control?.active_worker && (
          <p className="inline-note">
            worker 正在执行 {control.active_worker.action} ·{" "}
            {control.active_worker.run_id}
          </p>
        )}
        {actionError && <p className="inline-error">{actionError}</p>}
      </form>
    </section>
  );
}
