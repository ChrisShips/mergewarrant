// Mirrors the payloads built in console/server/ledger.py, which in turn follow
// the RunRecord / StageAttempt contracts in pipeline.contracts.

export type StageStatus =
  | "passed"
  | "retried"
  | "failed"
  | "waiting"
  | "not_reached";

export const STAGES = [
  "spec",
  "plan",
  "implement",
  "static_gate",
  "adequacy",
  "assemble",
  "review",
  "ci",
  "release",
  "learn",
] as const;

export interface Stage {
  name: string;
  status: StageStatus;
  attempts: number;
  duration_s: number;
  failure_class: string | null;
  feedback: string | null;
  has_artifact: boolean;
}

export interface RunSummary {
  run_id: string;
  intent: string;
  outcome: string;
  model: string | null;
  created_at: string | null;
  duration_s: number;
  stages_reached: number;
  stages_total: number;
  retries: number;
  failure_reasons: string[];
  sandbox_isolation: string | null;
  has_record: boolean;
}

export interface Review {
  fingerprint: string;
  approved: boolean | null;
  reason: string | null;
  updated_at: string;
  provider: string | null;
  repo: string | null;
  pr_number: number | null;
  pr_url: string | null;
  base_ref: string | null;
  head_ref: string | null;
  head_sha: string | null;
}

export interface RuntimeAction {
  run_id: string;
  action: string;
  status: "running" | "succeeded" | "failed";
  pid: number | null;
  started_at: string;
  finished_at: string | null;
  error: string | null;
}

export interface RunDetail extends RunSummary {
  current_stage: string | null;
  updated_at: string | null;
  prompt_version: string | null;
  cost_usd: number | null;
  token_usage: Record<string, number>;
  last_feedback: string | null;
  open_questions: string[];
  stages: Stage[];
  review: Review | null;
  artifacts: string[];
  has_diff: boolean;
  runtime_action: RuntimeAction | null;
}

export interface Stats {
  total_runs: number;
  shipped: number;
  blocked: number;
  ship_rate: number | null;
  stage_totals: Record<
    string,
    { duration_s: number; retries: number; failures: number }
  >;
  cost_tracked: boolean;
}

export interface ControlStatus {
  action_token: string;
  actions_enabled: boolean;
  configured: boolean;
  missing: string[];
  target: string;
  github_repo: string | null;
  base_ref: string | null;
  model: string | null;
  sandbox_isolation: string;
  required_checks: string[];
  toy_service_url: string;
  active_worker: RuntimeAction | null;
}

export interface ActionResponse {
  run_id: string;
  action: string;
  status: string;
}

// Mirrors console/server/cleanup.py: ``removed`` lists what a cleanup actually
// deleted, ``warnings`` what it could not (a git ref another worktree still
// holds, for example).
export interface CleanupResult {
  run_id: string;
  removed: string[];
  warnings: string[];
}
