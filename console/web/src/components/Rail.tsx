import {
  ArrowSquareOut,
  CaretDown,
  CheckCircle,
  Cube,
  GitBranch,
  SquaresFour,
  LockSimple,
  Plus,
  Robot,
  ShieldCheck,
  Stack,
  WarningCircle,
} from "@phosphor-icons/react";
import { RunList } from "./RunList";
import type { ControlStatus, RunSummary, Stats } from "../types";

export function BrandMark() {
  return (
    <svg viewBox="0 0 32 32" fill="none" aria-hidden="true">
      <path
        d="M6 8h7v7H6zM19 17h7v7h-7z"
        stroke="currentColor"
        strokeWidth="2"
      />
      <path
        d="M13 11.5h5a5 5 0 0 1 5 5V17M19 20.5h-5a5 5 0 0 1-5-5V15"
        stroke="currentColor"
        strokeWidth="2"
        strokeLinecap="round"
      />
      <circle cx="23" cy="8" r="2" fill="currentColor" />
      <circle cx="9" cy="24" r="2" fill="currentColor" />
    </svg>
  );
}
export function Rail({
  stats,
  control,
  runs,
  selected,
  view,
  onView,
  onNew,
  onSelect,
  onCleanup,
}: {
  stats: Stats | null;
  control: ControlStatus | null;
  runs: RunSummary[];
  selected: string | null;
  view: "run" | "overview";
  onView: (view: "run" | "overview") => void;
  onNew: () => void;
  onSelect: (id: string) => void;
  onCleanup: (id: string) => Promise<void>;
}) {
  const configured = Boolean(control?.configured);
  return (
    <aside className="rail">
      <div className="brand">
        <span className="brand-mark">
          <BrandMark />
        </span>
        <span className="brand-text">
          <strong>
            MergeWarrant<span> / Console</span>
          </strong>
          <small>From intent to evidence</small>
        </span>
      </div>
      <div className="rail-scroll">
        <nav className="rail-nav" aria-label="主导航">
          <button
            className={view === "run" ? "active" : ""}
            onClick={() => onView("run")}
          >
            <Stack size={18} />
            <span>交付工作区</span>
          </button>
          <button
            className={view === "overview" ? "active" : ""}
            onClick={() => onView("overview")}
          >
            <SquaresFour size={18} />
            <span>账本总览</span>
            <small>{stats?.total_runs ?? "—"}</small>
          </button>
        </nav>
        <section className="rail-section rail-kpis" aria-label="账本汇总">
          <div>
            <span>总运行</span>
            <strong>{stats?.total_runs ?? "—"}</strong>
          </div>
          <div>
            <span>已交付</span>
            <strong className="good-text">{stats?.shipped ?? "—"}</strong>
          </div>
          <div>
            <span>被拦截</span>
            <strong className="bad-text">{stats?.blocked ?? "—"}</strong>
          </div>
        </section>
        <section className="rail-section runs-section" aria-label="运行记录">
          <div className="rail-label">
            <span>运行记录</span>
            <button
              className="icon-button"
              type="button"
              aria-label="新建交付"
              onClick={onNew}
            >
              <Plus size={16} />
            </button>
          </div>
          <RunList
            runs={runs}
            selected={view === "run" ? selected : null}
            canClean={Boolean(control?.actions_enabled && control.action_token)}
            workerBusy={Boolean(control?.active_worker)}
            onSelect={onSelect}
            onCleanup={onCleanup}
          />
        </section>
        <section
          className="rail-section environment-section"
          aria-label="控制面配置"
        >
          <details>
            <summary>
              <span
                className={`environment-dot ${configured ? "success" : "neutral"}`}
              />
              <span>{configured ? "控制面已就绪" : "只读预览"}</span>
              <CaretDown size={14} />
            </summary>
            <div className="fact-list">
              <div className="fact">
                <span>
                  <GitBranch size={13} />
                  仓库
                </span>
                <code>{control?.github_repo ?? "未配置"}</code>
              </div>
              <div className="fact">
                <span>Base</span>
                <code>{control?.base_ref ?? "未配置"}</code>
              </div>
              <div className="fact">
                <span>
                  <Robot size={13} />
                  模型
                </span>
                <code>{control?.model ?? "未配置"}</code>
              </div>
              <div className="fact">
                <span>
                  <Cube size={13} />
                  沙箱
                </span>
                <code>{control?.sandbox_isolation ?? "—"}</code>
              </div>
              <div className="fact">
                <span>
                  <ShieldCheck size={13} />
                  Checks
                </span>
                <code>{control?.required_checks.join(", ") || "未配置"}</code>
              </div>
            </div>
            {control && (
              <div
                className={`rail-status ${configured ? "ready" : "blocked"}`}
              >
                {configured ? (
                  <CheckCircle size={16} />
                ) : (
                  <WarningCircle size={16} />
                )}
                <span>
                  {configured
                    ? "凭据与仓库已就绪，可创建真实 PR"
                    : `缺少：${control.missing.join(" · ")}`}
                </span>
              </div>
            )}
          </details>
          {control?.toy_service_url && (
            <a
              className="rail-target"
              href={control.toy_service_url}
              target="_blank"
              rel="noreferrer"
            >
              <Cube size={16} />
              <span>toy-service</span>
              <ArrowSquareOut size={13} />
            </a>
          )}
        </section>
      </div>
      <div className="rail-foot">
        <LockSimple size={14} />
        <span>本地账本 · 人工掌握交付权</span>
      </div>
    </aside>
  );
}
