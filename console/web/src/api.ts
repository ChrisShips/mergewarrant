import type {
  ActionResponse,
  CleanupResult,
  ControlStatus,
  RunDetail,
  RunSummary,
  Stats,
} from "./types";

async function request<T>(path: string, options?: RequestInit): Promise<T> {
  const response = await fetch(path, options);
  if (!response.ok) {
    const raw = await response.text();
    let detail = raw;
    try {
      detail = String((JSON.parse(raw) as { detail?: unknown }).detail ?? raw);
    } catch {
      // Plain-text responses retain their original body.
    }
    throw new Error(`${response.status} ${detail.slice(0, 300)}`);
  }
  return (await response.json()) as T;
}

function post<T>(path: string, token: string, body?: unknown): Promise<T> {
  return request<T>(path, {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
      "X-Console-Action-Token": token,
    },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
}

export const api = {
  control: () => request<ControlStatus>("/api/control"),
  runs: () =>
    request<{ runs: RunSummary[] }>("/api/runs").then((data) => data.runs),
  run: (runId: string) => request<RunDetail>(`/api/runs/${runId}`),
  stats: () => request<Stats>("/api/stats"),
  stage: (runId: string, stage: string) =>
    request<{ payload: unknown }>(`/api/runs/${runId}/stages/${stage}`).then(
      (data) => data.payload,
    ),
  diff: async (runId: string): Promise<string> => {
    const response = await fetch(`/api/runs/${runId}/diff`);
    if (!response.ok)
      throw new Error(`${response.status} 无法读取补丁，请稍后重试。`);
    return response.text();
  },
  createRun: (intent: string, token: string) =>
    post<ActionResponse>("/api/runs", token, { intent }),
  clarify: (runId: string, clarification: string, token: string) =>
    post<ActionResponse>(`/api/runs/${runId}/clarifications`, token, {
      clarification,
    }),
  syncReview: (runId: string, token: string) =>
    post<ActionResponse>(`/api/runs/${runId}/sync-review`, token),
  resume: (runId: string, token: string) =>
    post<ActionResponse>(`/api/runs/${runId}/resume`, token),
  cleanup: (runId: string, token: string) =>
    post<CleanupResult>(`/api/runs/${runId}/cleanup`, token),
};
