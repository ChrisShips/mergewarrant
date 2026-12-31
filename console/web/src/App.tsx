import {
  ArrowRight,
  Cube,
  Lightning,
  MagnifyingGlass,
  Presentation,
  WarningCircle,
} from "@phosphor-icons/react";
import { useCallback, useEffect, useRef, useState } from "react";
import { api } from "./api";
import { Composer } from "./components/Composer";
import { CommandPalette, type Command } from "./components/CommandPalette";
import { EvidenceDrawer } from "./components/EvidenceDrawer";
import { Overview } from "./components/Overview";
import { Rail } from "./components/Rail";
import { RunActions } from "./components/RunActions";
import { RunDetail } from "./components/RunDetail";
import { RunReplay } from "./components/RunReplay";
import { StageTimeline, STAGE_LABELS } from "./components/StageTimeline";
import { Toasts, type ToastMessage } from "./components/Toasts";
import type { EvidenceTarget } from "./evidence";
import {
  STAGES,
  type CleanupResult,
  type ControlStatus,
  type RunDetail as Detail,
  type RunSummary,
  type Stats,
} from "./types";

const CLEANUP_LABELS: Record<string, string> = {
  worktree: "git worktree 注册",
  sandbox: "沙箱目录",
  artifacts: "证据产物",
  "ledger:checkpoints": "账本 checkpoint",
  "ledger:run_records": "运行记录",
  "ledger:reviews": "评审记录",
  "ledger:artifacts": "产物清单",
};
function describeCleanup(result: CleanupResult) {
  const removed = result.removed.map((item) =>
    item.startsWith("branch:")
      ? `本地分支 ${item.slice(7)}`
      : (CLEANUP_LABELS[item] ?? item),
  );
  const summary = removed.length
    ? `已删除 ${removed.join("、")}`
    : "没有找到残留产物";
  return result.warnings.length
    ? `${summary}；未完成：${result.warnings.join("；")}`
    : summary;
}
function EmptyState() {
  return (
    <section className="card empty-state">
      <div className="empty-copy">
        <span className="eyebrow">
          <Lightning size={14} />
          INTENT → EVIDENCE → DELIVERY
        </span>
        <h2>下一次交付，从一句话开始。</h2>
        <p>
          描述你想改变什么。流水线负责生成规格、实现补丁与验证，人类掌握最终裁决。
        </p>
      </div>
      <div className="empty-steps">
        {[
          { title: "定义目标", body: "把自然语言需求映射到可验证的验收标准。" },
          {
            title: "验证实现",
            body: "在隔离环境里执行测试，留下每一道门禁的证据。",
          },
          {
            title: "人工裁决",
            body: "在 GitHub 审阅真实 PR，由人决定是否合并。",
          },
        ].map((item, index) => (
          <div className="empty-step" key={item.title}>
            <span>0{index + 1}</span>
            <strong>{item.title}</strong>
            <p>{item.body}</p>
          </div>
        ))}
      </div>
      <div className="empty-route">
        <p className="section-caption">流程示意 · 尚无执行记录</p>
        <StageTimeline
          stages={STAGES.map((name) => ({
            name,
            status: "not_reached",
            attempts: 0,
            duration_s: 0,
            failure_class: null,
            feedback: null,
            has_artifact: false,
          }))}
        />
      </div>
    </section>
  );
}
function Skeleton() {
  return (
    <div
      className="workspace-skeleton"
      role="status"
      aria-label="正在读取本地账本"
    >
      <div className="skeleton skeleton-hero" />
      <div className="skeleton skeleton-metrics" />
      <div className="skeleton skeleton-route" />
      <div className="skeleton-grid">
        <div className="skeleton" />
        <div className="skeleton" />
      </div>
    </div>
  );
}

export default function App() {
  const [runs, setRuns] = useState<RunSummary[]>([]);
  const [stats, setStats] = useState<Stats | null>(null);
  const [control, setControl] = useState<ControlStatus | null>(null);
  const [selected, setSelected] = useState<string | null>(null);
  const [detail, setDetail] = useState<Detail | null>(null);
  const [intent, setIntent] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [detailError, setDetailError] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [expanded, setExpanded] = useState(false);
  const [view, setView] = useState<"run" | "overview">("run");
  const [presentation, setPresentation] = useState(false);
  const [commandsOpen, setCommandsOpen] = useState(false);
  const [evidence, setEvidence] = useState<EvidenceTarget | null>(null);
  const [replay, setReplay] = useState(false);
  const [pending, setPending] = useState(false);
  const [revision, setRevision] = useState(0);
  const [toasts, setToasts] = useState<ToastMessage[]>([]);
  const overviewSequence = useRef(0);
  const actionPending = useRef(false);
  const toastId = useRef(0);
  const alive = useRef(true);

  const closeToast = useCallback(
    (id: number) =>
      setToasts((messages) => messages.filter((item) => item.id !== id)),
    [],
  );
  const notify = useCallback(
    (text: string, tone: ToastMessage["tone"] = "success") => {
      setToasts((messages) => [
        ...messages.slice(-2),
        { id: ++toastId.current, text, tone },
      ]);
    },
    [],
  );
  const refresh = useCallback(async (preferred?: string) => {
    const sequence = ++overviewSequence.current;
    try {
      const [list, totals, config] = await Promise.all([
        api.runs(),
        api.stats(),
        api.control(),
      ]);
      if (!alive.current || sequence !== overviewSequence.current) return;
      setRuns(list);
      setStats(totals);
      setControl(config);
      setError(null);
      setSelected(
        (current) =>
          [preferred, current, list[0]?.run_id].find(
            (id) => id && list.some((run) => run.run_id === id),
          ) ?? null,
      );
    } catch (err) {
      if (alive.current && sequence === overviewSequence.current)
        setError((err as Error).message);
    } finally {
      if (alive.current && sequence === overviewSequence.current)
        setLoading(false);
    }
  }, []);
  useEffect(() => {
    alive.current = true;
    void refresh();
    return () => {
      alive.current = false;
      overviewSequence.current++;
    };
  }, [refresh]);
  useEffect(() => {
    const timer = window.setInterval(
      () => void refresh(),
      control?.active_worker ? 2000 : 5000,
    );
    return () => window.clearInterval(timer);
  }, [refresh, control?.active_worker?.pid]);
  useEffect(() => {
    if (!selected) {
      setDetail(null);
      setDetailError(null);
      return;
    }
    let current = true,
      fetching = false;
    async function loadDetail() {
      if (fetching) return;
      fetching = true;
      try {
        const payload = await api.run(selected!);
        if (current) {
          setDetail(payload);
          setDetailError(null);
        }
      } catch (err) {
        if (current) setDetailError((err as Error).message);
      } finally {
        fetching = false;
      }
    }
    void loadDetail();
    const timer = window.setInterval(
      () => void loadDetail(),
      control?.active_worker ? 2000 : 5000,
    );
    return () => {
      current = false;
      window.clearInterval(timer);
    };
  }, [selected, revision, control?.active_worker?.pid]);

  function selectRun(id: string) {
    setSelected(id);
    setView("run");
    setEvidence(null);
    setReplay(false);
  }
  function newIntent() {
    setView("run");
    setExpanded(true);
    setPresentation(false);
    window.requestAnimationFrame(() => {
      document.getElementById("intent")?.focus();
    });
  }
  function openEvidence(target: EvidenceTarget) {
    setReplay(false);
    setEvidence(target);
  }
  useEffect(() => {
    setEvidence(null);
    setReplay(false);
  }, [selected]);

  useEffect(() => {
    function keydown(event: KeyboardEvent) {
      const editable = (event.target as HTMLElement)?.closest(
        "input, textarea, select, [contenteditable=true]",
      );
      if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === "k") {
        event.preventDefault();
        setEvidence(null);
        setReplay(false);
        setCommandsOpen((value) => !value);
        return;
      }
      if (
        editable ||
        event.altKey ||
        event.repeat ||
        commandsOpen ||
        evidence ||
        replay
      )
        return;
      if ((event.metaKey || event.ctrlKey) && event.key === "Enter") {
        event.preventDefault();
        newIntent();
        return;
      }
      if (event.metaKey || event.ctrlKey) return;
      if (event.key.toLowerCase() === "p" && selected) {
        event.preventDefault();
        setPresentation((value) => !value);
        setView("run");
        return;
      }
      if (
        !presentation &&
        ["j", "k"].includes(event.key.toLowerCase()) &&
        runs.length
      ) {
        event.preventDefault();
        const index = runs.findIndex((run) => run.run_id === selected);
        selectRun(
          runs[
            Math.max(
              0,
              Math.min(
                runs.length - 1,
                index + (event.key.toLowerCase() === "j" ? 1 : -1),
              ),
            )
          ].run_id,
        );
      }
      if (
        event.key === "Enter" &&
        (event.target === document.body ||
          event.target === document.documentElement) &&
        detail?.run_id === selected
      ) {
        event.preventDefault();
        openEvidence({ stage: detail.current_stage ?? "spec" });
      }
    }
    window.addEventListener("keydown", keydown);
    return () => window.removeEventListener("keydown", keydown);
  }, [commandsOpen, evidence, replay, selected, runs, presentation, detail]);

  async function execute(
    action: () => Promise<{ run_id: string }>,
    creating = false,
  ) {
    if (
      actionPending.current ||
      !control?.configured ||
      !control.action_token ||
      control.active_worker
    )
      return false;
    actionPending.current = true;
    setPending(true);
    try {
      const response = await action();
      if (creating) {
        setIntent("");
        setExpanded(false);
      }
      selectRun(response.run_id);
      await refresh(response.run_id);
      setRevision((value) => value + 1);
      notify(
        `服务端已接收运行 ${response.run_id} 的操作，执行结果将由账本同步。`,
      );
      return true;
    } catch (err) {
      notify((err as Error).message, "failed");
      return false;
    } finally {
      actionPending.current = false;
      setPending(false);
    }
  }
  async function cleanupRun(id: string) {
    if (actionPending.current) return;
    actionPending.current = true;
    setPending(true);
    try {
      const result = await api.cleanup(id, control?.action_token ?? "");
      notify(
        `已清理 ${result.run_id}：${describeCleanup(result)}`,
        result.warnings.length ? "retried" : "success",
      );
      await refresh();
    } catch (err) {
      notify((err as Error).message, "failed");
    } finally {
      actionPending.current = false;
      setPending(false);
    }
  }
  const current = detail?.run_id === selected ? detail : null;
  const token = control?.action_token ?? "";
  const commands: Command[] = [
    {
      id: "new",
      label: "新建交付需求",
      hint: "⌘ / Ctrl + ↵",
      action: newIntent,
    },
    {
      id: "presentation",
      label: presentation ? "退出演示模式" : "进入演示模式",
      hint: "P · 放大内容，固定当前运行",
      action: () => {
        setPresentation((value) => !value);
        setView("run");
      },
    },
    ...(!presentation
      ? [
          {
            id: "overview",
            label: "打开账本总览",
            hint: "运行列表与阶段耗时",
            action: () => setView("overview"),
          },
        ]
      : []),
    ...(current
      ? STAGES.map((stage) => ({
          id: stage,
          label: `查看${STAGE_LABELS[stage]}证据`,
          hint: stage,
          action: () => {
            setView("run");
            openEvidence({ stage });
          },
        }))
      : []),
    ...(!presentation
      ? runs.map((run) => ({
          id: `run-${run.run_id}`,
          label: run.intent,
          hint: run.run_id,
          action: () => selectRun(run.run_id),
        }))
      : []),
  ];
  return (
    <div className={`shell${presentation ? " presentation-mode" : ""}`}>
      <Rail
        stats={stats}
        control={control}
        runs={runs}
        selected={selected}
        view={view}
        onView={setView}
        onNew={newIntent}
        onSelect={selectRun}
        onCleanup={cleanupRun}
      />
      <div className="workspace">
        <header className="topbar">
          <div className="crumbs">
            <span className="root">
              {view === "overview" ? "账本总览" : "交付工作区"}
            </span>
            {current && view === "run" && (
              <>
                <span className="sep">/</span>
                <span className="here">toy-service</span>
              </>
            )}
          </div>
          <div className="topbar-tools">
            <span
              className={`chip worker-chip ${control?.active_worker ? "busy live" : "idle"}`}
            >
              <span className="dot" />
              {control?.active_worker ? "流水线执行中" : "Worker 空闲"}
            </span>
            <span className="topbar-divider" />
            <button
              className={`icon-button${presentation ? " active" : ""}`}
              type="button"
              aria-label={presentation ? "退出演示模式" : "进入演示模式"}
              aria-pressed={presentation}
              disabled={!current}
              onClick={() => {
                setPresentation((value) => !value);
                setView("run");
              }}
              title="演示模式 · P"
            >
              <Presentation size={19} />
            </button>
            <button
              className="command-trigger"
              type="button"
              onClick={() => setCommandsOpen(true)}
              aria-label="打开快捷命令"
            >
              <MagnifyingGlass size={16} />
              <kbd>⌘ K</kbd>
            </button>
          </div>
        </header>
        <main className="workspace-body">
          {presentation && (
            <div className="presentation-banner">
              <Presentation size={16} />
              <span>演示模式 · 已固定运行 {selected}</span>
              <button
                className="text-button"
                onClick={() => setPresentation(false)}
              >
                退出 <kbd>P</kbd>
              </button>
            </div>
          )}
          {(error || detailError) && (
            <div className="alert bad" role="alert">
              <WarningCircle size={20} />
              <div className="alert-body">
                <strong>读取账本失败</strong>
                <span>{error ?? detailError}</span>
                <button
                  className="text-button"
                  onClick={() => {
                    void refresh();
                    setRevision((value) => value + 1);
                  }}
                >
                  重新读取
                  <ArrowRight size={14} />
                </button>
              </div>
            </div>
          )}
          {view === "overview" ? (
            <Overview
              runs={runs}
              stats={stats}
              onSelect={selectRun}
              onNew={newIntent}
            />
          ) : (
            <>
              {!presentation && (
                <Composer
                  control={control}
                  intent={intent}
                  onIntentChange={setIntent}
                  onSubmit={() =>
                    execute(() => api.createRun(intent.trim(), token), true)
                  }
                  actionError={null}
                  submitting={pending}
                  collapsed={Boolean(selected && !expanded)}
                  onExpand={() => {
                    setExpanded(true);
                    window.requestAnimationFrame(() =>
                      document.getElementById("intent")?.focus(),
                    );
                  }}
                  onCollapse={selected ? () => setExpanded(false) : undefined}
                />
              )}
              {loading || (selected && !current && !detailError) ? (
                <Skeleton />
              ) : current ? (
                <RunDetail
                  key={current.run_id}
                  run={current}
                  control={control}
                  onEvidence={openEvidence}
                  onReplay={() => setReplay(true)}
                >
                  <RunActions
                    key={current.run_id}
                    run={current}
                    busy={Boolean(control?.active_worker) || pending}
                    enabled={Boolean(control?.configured && token)}
                    onClarify={(value) =>
                      execute(() => api.clarify(current.run_id, value, token))
                    }
                    onSyncReview={() =>
                      execute(() => api.syncReview(current.run_id, token))
                    }
                    onResume={() =>
                      execute(() => api.resume(current.run_id, token))
                    }
                  />
                </RunDetail>
              ) : !selected ? (
                <EmptyState />
              ) : null}
            </>
          )}
          <div className="workspace-foot">
            <span>
              <Cube size={12} />
              LOCAL-FIRST DELIVERY
            </span>
            <span>
              <kbd>⌘ K</kbd> 命令 <kbd>J K</kbd> 切换运行 <kbd>P</kbd> 演示
            </span>
          </div>
        </main>
      </div>
      {evidence && current && (
        <EvidenceDrawer
          key={current.run_id}
          run={current}
          target={evidence}
          onSelect={setEvidence}
          onClose={() => setEvidence(null)}
        />
      )}
      {commandsOpen && (
        <CommandPalette
          commands={commands}
          onClose={() => setCommandsOpen(false)}
        />
      )}
      {replay && current && (
        <RunReplay run={current} onClose={() => setReplay(false)} />
      )}
      <Toasts messages={toasts} onClose={closeToast} />
    </div>
  );
}
