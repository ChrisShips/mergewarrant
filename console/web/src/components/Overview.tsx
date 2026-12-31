import { ArrowRight, MagnifyingGlass, Plus } from "@phosphor-icons/react";
import { useState } from "react";
import { STAGES, type RunSummary, type Stats } from "../types";
import { AnimatedNumber } from "./AnimatedNumber";
import { OutcomeIcon, outcomeMeta } from "./RunList";
import { STAGE_LABELS, formatDuration } from "./StageTimeline";

export function Overview({
  runs,
  stats,
  onSelect,
  onNew,
}: {
  runs: RunSummary[];
  stats: Stats | null;
  onSelect: (id: string) => void;
  onNew: () => void;
}) {
  const [query, setQuery] = useState("");
  const [filter, setFilter] = useState("all");
  const filtered = runs.filter(
    (run) =>
      `${run.run_id} ${run.intent} ${run.model ?? ""}`
        .toLowerCase()
        .includes(query.toLowerCase()) &&
      (filter === "all" || outcomeMeta(run.outcome).tone === filter),
  );
  const maxDuration = Math.max(
    1,
    ...Object.values(stats?.stage_totals ?? {}).map(
      (stage) => stage.duration_s,
    ),
  );
  return (
    <section className="overview-view" aria-labelledby="overview-title">
      <header className="overview-head">
        <div>
          <span className="eyebrow">WORKSPACE INTELLIGENCE</span>
          <h1 id="overview-title">每一次交付，清晰可见。</h1>
          <p>真实的运行记录、验证结果与执行成本，沉淀在同一份账本。</p>
        </div>
        <button type="button" className="btn primary" onClick={onNew}>
          <Plus size={16} />
          新建交付
        </button>
      </header>
      <div className="overview-kpis">
        {[
          { label: "累计运行", value: stats?.total_runs },
          { label: "已交付", value: stats?.shipped, tone: "good-text" },
          { label: "已拦截", value: stats?.blocked, tone: "bad-text" },
        ].map((item) => (
          <div className="card" key={item.label}>
            <span>{item.label}</span>
            <strong className={item.tone}>
              {item.value == null ? "—" : <AnimatedNumber value={item.value} />}
            </strong>
          </div>
        ))}
        <div className="card">
          <span>交付占比</span>
          <strong>
            {stats?.ship_rate == null ? (
              "—"
            ) : (
              <AnimatedNumber
                value={stats.ship_rate * 100}
                format={(value) => `${Math.round(value)}%`}
              />
            )}
          </strong>
          <small>已合并或可合并 / 全部运行</small>
        </div>
      </div>
      <article className="card stage-chart">
        <div className="card-head">
          <div>
            <span className="eyebrow">STAGE PERFORMANCE</span>
            <h2>时间花在哪里</h2>
          </div>
          <span className="section-caption">全账本累计 · 非单次运行</span>
        </div>
        <div className="chart-rows">
          {STAGES.map((name) => {
            const stage = stats?.stage_totals[name];
            return (
              <div className="chart-row" key={name}>
                <span>{STAGE_LABELS[name]}</span>
                <div className="chart-track">
                  <span
                    style={{
                      width: `${((stage?.duration_s ?? 0) / maxDuration) * 100}%`,
                    }}
                  />
                </div>
                <code>{formatDuration(stage?.duration_s ?? 0)}</code>
                <small>
                  {stage?.retries ?? 0} 次重试 · {stage?.failures ?? 0} 条失败
                </small>
              </div>
            );
          })}
        </div>
      </article>
      <article className="card ledger-table-card">
        <div className="card-head">
          <h2>
            运行账本 <span className="muted">{runs.length}</span>
          </h2>
          <div className="ledger-filters">
            <label className="search-field">
              <MagnifyingGlass size={16} />
              <input
                aria-label="搜索运行账本"
                value={query}
                onChange={(event) => setQuery(event.target.value)}
                placeholder="搜索需求、ID 或模型"
              />
            </label>
            <select
              aria-label="按运行状态筛选"
              value={filter}
              onChange={(event) => setFilter(event.target.value)}
            >
              <option value="all">全部状态</option>
              <option value="success">已交付</option>
              <option value="waiting">待人工</option>
              <option value="running">执行中</option>
              <option value="failed">已拦截</option>
            </select>
          </div>
        </div>
        <div className="ledger-table-wrap">
          <table className="ledger-table">
            <thead>
              <tr>
                <th>需求 / 运行</th>
                <th>状态</th>
                <th>阶段进度</th>
                <th>耗时</th>
                <th>重试</th>
                <th>
                  <span className="sr-only">打开运行</span>
                </th>
              </tr>
            </thead>
            <tbody>
              {filtered.map((run) => {
                const meta = outcomeMeta(run.outcome);
                return (
                  <tr key={run.run_id}>
                    <td>
                      <button
                        onClick={() => onSelect(run.run_id)}
                        className="ledger-intent"
                      >
                        {run.intent}
                        <code>{run.run_id}</code>
                      </button>
                    </td>
                    <td>
                      <span className={`pill ${meta.tone}`}>
                        <OutcomeIcon tone={meta.tone} />
                        {meta.label}
                      </span>
                    </td>
                    <td>
                      <div
                        className={`stage-spark ${meta.tone}`}
                        aria-label={`${run.stages_reached}/${run.stages_total} 阶段已进入`}
                      >
                        {Array.from({ length: run.stages_total }, (_, i) => (
                          <span
                            className={i < run.stages_reached ? "reached" : ""}
                            key={i}
                          />
                        ))}
                      </div>
                      <small>
                        {run.stages_reached}/{run.stages_total} 已进入
                      </small>
                    </td>
                    <td className="mono">{formatDuration(run.duration_s)}</td>
                    <td className="mono">{run.retries}</td>
                    <td>
                      <button
                        className="icon-button"
                        onClick={() => onSelect(run.run_id)}
                        aria-label={`打开运行 ${run.run_id}`}
                      >
                        <ArrowRight size={17} />
                      </button>
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
        {filtered.length === 0 && (
          <div className="table-empty">
            {runs.length
              ? "没有匹配的运行。试试其他关键词或状态。"
              : "暂无运行记录。第一条真实运行将在这里留下完整轨迹。"}
          </div>
        )}
      </article>
    </section>
  );
}
