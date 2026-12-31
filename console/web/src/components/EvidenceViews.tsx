import {
  ArrowRight,
  Check,
  CheckCircle,
  Code,
  Fingerprint,
  Minus,
  WarningCircle,
} from "@phosphor-icons/react";
import { useMemo, useState, type ReactNode } from "react";
import {
  boundedPercent,
  label,
  numeric,
  parseDiff,
  percent,
  record,
  rows,
  strings,
  type Evidence,
} from "../evidence";
import type { RunDetail } from "../types";
import { formatDuration } from "./StageTimeline";

export function EvidenceSection({
  title,
  children,
  id,
}: {
  title: string;
  children: ReactNode;
  id?: string;
}) {
  return (
    <section className="evidence-section" id={id}>
      <h3>{title}</h3>
      {children}
    </section>
  );
}
export function Note({
  children,
  tone = "neutral",
}: {
  children: ReactNode;
  tone?: string;
}) {
  return (
    <div className={`evidence-note ${tone}`}>
      <WarningCircle size={17} />
      <div>{children}</div>
    </div>
  );
}
function TextList({
  value,
  empty = "无记录",
}: {
  value: unknown;
  empty?: string;
}) {
  const values = strings(value);
  return values.length ? (
    <ul className="text-list">
      {values.map((text, index) => (
        <li key={index}>{text}</li>
      ))}
    </ul>
  ) : (
    <p className="muted">{value === "[REDACTED]" ? "已脱敏" : empty}</p>
  );
}
function Fact({ name, value }: { name: string; value: ReactNode }) {
  return (
    <div className="evidence-fact">
      <span>{name}</span>
      <strong>{value}</strong>
    </div>
  );
}
export function RawEvidence({ value }: { value: unknown }) {
  return (
    <details className="raw-evidence">
      <summary>
        <Code size={15} />
        查看脱敏 JSON
      </summary>
      <pre>{JSON.stringify(value, null, 2)}</pre>
    </details>
  );
}

export function SpecView({ data }: { data: Evidence }) {
  return (
    <>
      {strings(data.open_questions).length > 0 && (
        <Note tone="waiting">
          <strong>需求需要澄清</strong>
          <TextList value={data.open_questions} />
        </Note>
      )}
      <EvidenceSection title="验收标准 → 命名测试">
        <p className="section-caption">
          每条需求都对应一个可执行、可定位的测试。
        </p>
        <div className="acceptance-list">
          {rows(data.acceptance_criteria).map((criterion, index) => (
            <article className="acceptance" key={index}>
              <div className="acceptance-head">
                <span className="mono">
                  AC {String(index + 1).padStart(2, "0")}
                </span>
                <span
                  className={`pill ${criterion.testable === true ? "success" : "neutral"}`}
                >
                  {criterion.testable === true ? (
                    <Check size={12} />
                  ) : (
                    <Minus size={12} />
                  )}
                  {criterion.testable === true ? "可验证" : "未标记可验证"}
                </span>
              </div>
              <p>{label(criterion.statement)}</p>
              <code className="criterion-id">{label(criterion.id)}</code>
              <div className="test-mapping">
                <ArrowRight size={15} />
                <code>{label(criterion.maps_to_test)}</code>
              </div>
            </article>
          ))}
        </div>
      </EvidenceSection>
      <div className="evidence-two-col">
        <EvidenceSection title="前提假设">
          <TextList value={data.assumptions} empty="未提出额外假设" />
        </EvidenceSection>
        <EvidenceSection title="约束条件">
          <TextList value={data.constraints} empty="未记录额外约束" />
        </EvidenceSection>
      </div>
      <EvidenceSection title="范围之外">
        <TextList value={data.out_of_scope} />
      </EvidenceSection>
      <EvidenceSection title="模型置信度">
        <div className="measure-head">
          <span>模型自评 · 不代表门禁结论</span>
          <strong>{percent(data.confidence)}</strong>
        </div>
        <div className="measure">
          <span style={{ width: `${boundedPercent(data.confidence)}%` }} />
        </div>
        <Fact name="风险级别" value={label(data.risk_level)} />
      </EvidenceSection>
    </>
  );
}

export function PlanView({ data }: { data: Evidence }) {
  return (
    <>
      <EvidenceSection title="验收覆盖映射">
        <p className="section-caption">保留规格中的完整测试标识。</p>
        <div className="coverage-map">
          {Object.entries(record(data.acceptance_criteria_coverage)).map(
            ([id, test]) => (
              <div className="mapping-row" key={id}>
                <code>{id}</code>
                <ArrowRight size={18} />
                <code>{label(test)}</code>
              </div>
            ),
          )}
        </div>
      </EvidenceSection>
      <EvidenceSection title="执行任务">
        <div className="task-list">
          {rows(data.tasks).map((task, index) => (
            <article className="task-item" key={index}>
              <span className="task-number">
                {String(index + 1).padStart(2, "0")}
              </span>
              <div>
                <div className="task-heading">
                  <code>{label(task.file)}</code>
                  <span
                    className={`pill ${task.change_type === "test" ? "success" : "neutral"}`}
                  >
                    {label(task.change_type)}
                  </span>
                </div>
                {task.symbol != null && (
                  <code className="muted">{label(task.symbol)}</code>
                )}
                <p>{label(task.why)}</p>
              </div>
            </article>
          ))}
        </div>
        <Fact name="影响范围" value={label(data.blast_radius)} />
      </EvidenceSection>
      <EvidenceSection title="验证计划">
        <TextList value={data.test_plan} />
      </EvidenceSection>
    </>
  );
}

export function DiffView({ diff }: { diff: string }) {
  const files = useMemo(() => parseDiff(diff), [diff]);
  const [index, setIndex] = useState(0);
  const current = files[Math.min(index, files.length - 1)];
  if (!current) return <Note>没有可显示的 diff。</Note>;
  return (
    <div className="diff-view">
      <div className="diff-files" aria-label="补丁文件">
        {files.map((file, position) => (
          <button
            type="button"
            key={`${file.name}-${position}`}
            aria-pressed={current === file}
            onClick={() => setIndex(position)}
          >
            <code>{file.name}</code>
            <span className="diff-counts">
              <b>+{file.added}</b>
              <em>−{file.removed}</em>
            </span>
          </button>
        ))}
      </div>
      <div
        className="diff-code"
        tabIndex={0}
        role="region"
        aria-label={`${current.name} 的 unified diff`}
      >
        <div className="diff-lines">
          {current.lines.map((line, number) => (
            <div className={`diff-line ${line.kind}`} key={number}>
              <span className="line-no" aria-hidden="true">
                {line.old}
              </span>
              <span className="line-no" aria-hidden="true">
                {line.next}
              </span>
              <code>{line.text || " "}</code>
            </div>
          ))}
        </div>
      </div>
    </div>
  );
}

export function ImplementView({
  data,
  diff,
  diffError,
}: {
  data: Evidence;
  diff: string | null;
  diffError: string | null;
}) {
  const tests = record(data.test_results);
  const passed = numeric(tests.passed),
    failed = numeric(tests.failed),
    errors = numeric(tests.errors),
    skipped = numeric(tests.skipped);
  const executed = [passed, failed, errors, skipped].some(
    (count) => count !== null && count > 0,
  );
  const total = (passed ?? 0) + (failed ?? 0) + (errors ?? 0) + (skipped ?? 0);
  return (
    <>
      {data.failure != null && (
        <Note tone="failed">
          <strong>{label(record(data.failure).kind)}</strong>
          <RawEvidence value={data.failure} />
        </Note>
      )}
      <EvidenceSection title="测试结果">
        <div className={`test-score${executed ? "" : " unexecuted"}`}>
          <strong>
            {label(tests.passed)}
            <small> 通过</small>
          </strong>
          <span>
            {label(tests.failed)} 失败 · {label(tests.errors)} 错误 ·{" "}
            {label(tests.skipped)} 跳过
          </span>
        </div>
        {executed ? (
          <div className="test-bar" aria-label={`${passed ?? 0}/${total} 通过`}>
            <span style={{ width: `${((passed ?? 0) / total) * 100}%` }} />
          </div>
        ) : (
          <Note>没有记录已执行的测试，不能据此认定测试通过。</Note>
        )}
        <div className="evidence-facts">
          <Fact
            name="测试耗时"
            value={formatDuration(numeric(tests.duration_s) ?? 0)}
          />
          <Fact name="added 字段" value={label(tests.added)} />
        </div>
        <code className="command-block">
          {label(tests.command, "未记录测试命令")}
        </code>
        <p className="section-caption">
          当前实现统一执行生成测试与存量测试；added
          尚未独立分账，不作为新增测试证明。
        </p>
      </EvidenceSection>
      <EvidenceSection title="代码变更" id="evidence-diff">
        {diffError ? (
          <Note tone="failed">{diffError}</Note>
        ) : diff !== null ? (
          <DiffView diff={diff} />
        ) : (
          <Note>尚未保存 diff.patch。</Note>
        )}
      </EvidenceSection>
      <EvidenceSection title="实现迭代记录">
        <div className="repair-list">
          {rows(data.repair_history).map((attempt, index) => (
            <article
              className={`repair-item ${attempt.passed === true ? "passed" : "retried"}`}
              key={index}
            >
              <span className="repair-dot">{label(attempt.iteration)}</span>
              <div>
                <strong>{label(attempt.action)}</strong>
                <span className="pill neutral">
                  {attempt.passed === true ? "本轮通过" : "本轮未通过"}
                </span>
                {attempt.feedback != null && <p>{label(attempt.feedback)}</p>}
                {strings(attempt.failures).length > 0 && (
                  <TextList value={attempt.failures} />
                )}
              </div>
            </article>
          ))}
        </div>
        {rows(data.repair_history).length === 0 && (
          <p className="muted">没有记录修复尝试。</p>
        )}
      </EvidenceSection>
    </>
  );
}

export function StaticView({ data }: { data: Evidence }) {
  const unavailable = strings(data.unavailable_tools);
  const reports = rows(data.tool_reports);
  // Containers audit dependencies offline with OSV; the host uses pip-audit.
  const usesOsv =
    reports.some((item) => label(item.name).toLowerCase() === "osv-scanner") ||
    unavailable.some((item) => item.toLowerCase().startsWith("osv-scanner"));
  const tools = [
    { name: "Ruff", key: "ruff", field: "lint_ok", description: "代码规范" },
    { name: "Mypy", key: "mypy", field: "type_ok", description: "类型检查" },
    {
      name: "Semgrep",
      key: "semgrep",
      field: "sast_findings",
      description: "静态安全",
    },
    {
      name: usesOsv ? "OSV-Scanner" : "pip-audit",
      key: usesOsv ? "osv-scanner" : "pip-audit",
      field: "sca_findings",
      description: "依赖漏洞",
    },
    {
      name: "Gitleaks",
      key: "gitleaks",
      field: "secret_findings",
      description: "密钥扫描",
    },
  ];
  return (
    <>
      <EvidenceSection title="扫描执行事实">
        <p className="section-caption">门禁放行与工具实际执行分别展示。</p>
        <div className="scan-list">
          {tools.map((tool) => {
            const report = reports.find(
              (item) => label(item.name).toLowerCase() === tool.key,
            );
            const unavailableReason = unavailable.find((item) =>
              item.toLowerCase().includes(tool.key),
            );
            const absent = Boolean(
              unavailableReason || report?.available === false,
            );
            const redacted = data[tool.field] === "[REDACTED]";
            const findings = strings(data[tool.field]);
            const known = Boolean(report && report.available === true);
            const failed =
              !absent &&
              (report?.passed === false ||
                data[tool.field] === false ||
                findings.length > 0);
            const status = absent
              ? "未执行"
              : failed
                ? "发现问题"
                : redacted
                  ? "结果已脱敏"
                  : known
                    ? "通过"
                    : "缺少执行明细";
            const tone =
              absent || redacted || (!known && !failed)
                ? "neutral"
                : failed
                  ? "failed"
                  : "success";
            return (
              <article className="scan-item" key={tool.key}>
                <span className={`scan-icon ${tone}`}>
                  {tone === "success" ? (
                    <CheckCircle size={20} />
                  ) : tone === "failed" ? (
                    <WarningCircle size={20} />
                  ) : (
                    <Minus size={20} />
                  )}
                </span>
                <div>
                  <strong>
                    {tool.name}
                    <small>{tool.description}</small>
                  </strong>
                  <p>
                    {unavailableReason ??
                      (report ? label(report.command) : "工件中无工具执行报告")}
                  </p>
                </div>
                <span className={`pill ${tone}`}>{status}</span>
              </article>
            );
          })}
        </div>
      </EvidenceSection>
      {unavailable.length > 0 && (
        <Note>
          {unavailable.length}{" "}
          个工具被记录为不可用。当前策略允许不完整扫描时，静态门仍可能放行。
        </Note>
      )}
      <EvidenceSection title="记录的 Findings">
        {[
          "sast_findings",
          "sca_findings",
          "secret_findings",
          "license_findings",
        ].map((field) => (
          <div key={field}>
            <h4 className="mono">{field}</h4>
            <TextList value={data[field]} empty="记录为空" />
          </div>
        ))}
      </EvidenceSection>
      {reports.length > 0 && (
        <EvidenceSection title="工具报告">
          {reports.map((report, index) => (
            <RawEvidence key={index} value={report} />
          ))}
        </EvidenceSection>
      )}
    </>
  );
}

export function AdequacyView({ data }: { data: Evidence }) {
  return (
    <>
      <EvidenceSection title="覆盖率">
        <div className="coverage-score">
          <strong>{percent(data.coverage_after)}</strong>
          <span>
            记录值<small>门槛 {percent(data.threshold)}</small>
          </span>
        </div>
        <div
          className="coverage-meter"
          aria-label={`覆盖率 ${percent(data.coverage_after)}，门槛 ${percent(data.threshold)}`}
        >
          <span style={{ width: `${boundedPercent(data.coverage_after)}%` }} />
          <i style={{ left: `${boundedPercent(data.threshold)}%` }} />
        </div>
        <div className="evidence-facts">
          <Fact name="变更前覆盖率" value={percent(data.coverage_before)} />
          <Fact
            name="Mutation score"
            value={
              data.mutation_score == null
                ? "未实现 / 未记录"
                : percent(data.mutation_score)
            }
          />
        </div>
      </EvidenceSection>
      {!data.coverage_report_path && (
        <Note tone="retried">
          未保存真实覆盖率报告路径；此值可能来自演示估算，不能作为真实覆盖率证明。
        </Note>
      )}
      <Note>
        当前 coverage_before 仍以 0 作为基线，mutation testing
        尚未实现。测试通过数与整体覆盖率不能单独证明生产可用性。
      </Note>
      {data.coverage_report_path != null && (
        <code className="command-block">
          {label(data.coverage_report_path)}
        </code>
      )}
    </>
  );
}

export function AssemblyView({
  data,
  section,
}: {
  data: Evidence;
  section?: string;
}) {
  const policy = record(data.policy_decision);
  const manifest = rows(record(data.artifact_manifest).artifacts);
  return (
    <>
      {!section && (
        <EvidenceSection title="证据指纹">
          <div className="fingerprint-certificate">
            <Fingerprint size={34} />
            <span className="eyebrow">EVIDENCE FINGERPRINT</span>
            <code>{label(data.fingerprint)}</code>
            <p>绑定实现提交、策略、diff 与产物清单；输入变化会使旧审批失效。</p>
            <div className="certificate-meta">
              <span>Policy {label(data.policy_version)}</span>
              <span>{label(data.sandbox_isolation)} sandbox</span>
            </div>
          </div>
        </EvidenceSection>
      )}
      {(!section || section === "manifest") && (
        <EvidenceSection title="组装时的产物清单" id="evidence-manifest">
          <p className="section-caption">
            这是 assemble.json 内的 manifest
            快照；组装之后生成的文件可能不在此清单内。
          </p>
          <div className="manifest-table">
            {manifest.map((artifact, index) => (
              <div className="manifest-row" key={index}>
                <div>
                  <strong>{label(artifact.name)}</strong>
                  <span>
                    {label(artifact.kind)} · {label(artifact.size_bytes)} B
                  </span>
                </div>
                <code title={label(artifact.sha256)}>
                  {label(artifact.sha256)}
                </code>
              </div>
            ))}
          </div>
        </EvidenceSection>
      )}
      {(!section || section === "policy") && (
        <EvidenceSection title="策略判定" id="evidence-policy">
          <div className="evidence-facts">
            <Fact name="策略版本" value={label(policy.policy_version)} />
            <Fact
              name="判定"
              value={
                policy.allowed === true
                  ? "允许"
                  : policy.allowed === false
                    ? "拒绝"
                    : "未记录"
              }
            />
            <Fact name="风险" value={label(policy.risk_level)} />
            <Fact
              name="变更行数（增 + 删）"
              value={label(policy.changed_lines)}
            />
          </div>
          <TextList value={policy.changed_files} />
          <h4>违规记录</h4>
          <TextList value={policy.violations} empty="无违规记录" />
        </EvidenceSection>
      )}
      {(!section || section === "calls") && (
        <EvidenceSection title="模型调用记录" id="evidence-calls">
          <div className="call-list">
            {rows(data.llm_calls).map((call, index) => (
              <article className="call-item" key={index}>
                <div className="call-head">
                  <strong>{label(call.schema_name)}</strong>
                  <span
                    className={`pill ${call.schema_valid === true ? "success" : "failed"}`}
                  >
                    {call.schema_valid === true ? "Schema 有效" : "Schema 无效"}
                  </span>
                </div>
                <p className="mono">
                  {label(call.provider)} / {label(call.model)}
                </p>
                <div className="call-meta">
                  <span>{formatDuration(numeric(call.latency_s) ?? 0)}</span>
                  <span>Prompt {label(call.prompt_version)}</span>
                  <span>{label(call.attempts)} 次调用</span>
                  <span>Token {label(call.total_tokens)}</span>
                </div>
                {call.error != null && <p>{label(call.error)}</p>}
              </article>
            ))}
          </div>
          {rows(data.llm_calls).length === 0 && (
            <p className="muted">没有模型调用记录。</p>
          )}
        </EvidenceSection>
      )}
      {(!section || section === "repairs") && (
        <EvidenceSection title="质量返工建议" id="evidence-repairs">
          <p className="section-caption">
            经 grounding 校验的模型建议，没有改变门禁结论的权限。
          </p>
          {rows(data.repair_briefs).map((brief, index) => (
            <article className="acceptance" key={index}>
              <strong>
                {label(brief.stage)} · 第 {label(brief.attempt)} 次
              </strong>
              <p>{label(brief.summary)}</p>
              <TextList value={brief.recommended_actions} />
              <RawEvidence value={brief} />
            </article>
          ))}
          {rows(data.repair_briefs).length === 0 && (
            <p className="muted">当前组装快照没有返工建议。</p>
          )}
        </EvidenceSection>
      )}
    </>
  );
}

export function ReviewView({
  run,
  section,
}: {
  run: RunDetail;
  section?: string;
}) {
  const review = run.review;
  return (
    <>
      {section === "advisory" && (
        <Note>
          review-assistant.json
          已列入产物目录；现有阶段接口不提供该文件正文。下方展示账本中的评审事实。
        </Note>
      )}
      <EvidenceSection title="人工评审裁决">
        <div
          className={`review-verdict ${review?.approved === true ? "passed" : review?.approved === false ? "failed" : "waiting"}`}
        >
          {!review
            ? "尚无评审记录"
            : review.approved === null
              ? "等待人类裁决"
              : review.approved
                ? "人工已批准"
                : "人工已打回"}
        </div>
        <p className="section-caption">
          裁决以 reviews 账本为准；阶段快照中的 pending-human-review
          不代表人工拒绝。
        </p>
        <Fact name="评审原因" value={review?.reason ?? "未记录"} />
        <Fact
          name="绑定的 head"
          value={<code>{review?.head_sha ?? "未记录"}</code>}
        />
        <code className="command-block">
          {review?.fingerprint ?? "未记录指纹"}
        </code>
      </EvidenceSection>
      <Note>
        模型只能辅助阅读。PR head 或证据指纹变化后，原有审批必须失效。
      </Note>
    </>
  );
}

export function DeliveryView({
  stage,
  data,
}: {
  stage: string;
  data: Evidence;
}) {
  if (stage === "ci")
    return (
      <EvidenceSection title="持续集成">
        <Fact name="CI 状态" value={label(data.status)} />
        <Fact name="检查 head" value={<code>{label(data.head_sha)}</code>} />
        {Object.entries(record(data.checks)).map(([name, pass]) => (
          <Fact
            key={name}
            name={name}
            value={
              pass === true ? "通过" : pass === false ? "未通过" : label(pass)
            }
          />
        ))}
        <TextList value={data.details} />
      </EvidenceSection>
    );
  if (stage === "release")
    return (
      <>
        <Note>
          发布阶段仅生成模拟 staging / canary 计划，没有执行真实部署。
        </Note>
        <EvidenceSection title="发布计划">
          <Fact name="环境" value={label(data.environment)} />
          <Fact name="Canary" value={`${label(data.canary_percent)}%`} />
          <TextList value={data.health_checks} />
          <p>{label(data.rollback_plan)}</p>
        </EvidenceSection>
      </>
    );
  return (
    <EvidenceSection title="学习复盘">
      <p>{label(data.summary)}</p>
      <Fact
        name="晋升 Golden"
        value={data.promoted_to_golden === true ? "是" : "否"}
      />
    </EvidenceSection>
  );
}
