export const API_URL = process.env.NEXT_PUBLIC_API_URL ?? "http://localhost:8000";

/** Artifact in MinIO: text is served inline by the API, media redirects to a presigned URL. */
export const fileUrl = (key: string) => `${API_URL}/api/files/${key}`;

export type JobStatus = "queued" | "planning" | "running" | "composing" | "done" | "failed";

export interface JobRecord {
  job_id: string;
  status: JobStatus;
  prompt?: string;
  title?: string;
  created?: number;
  updated?: number;
  scenes?: number;
  scenes_ok?: number;
  cost_usd?: number;
  wall_clock_s?: number;
  duration_s?: number;
  final_key?: string;
  srt_key?: string;
  error?: string;
  critic?: boolean;
}

export interface Cue {
  start: number;
  end: number;
  text: string;
}

export interface WorkerInfo {
  name: string;
  queues: string[];
  concurrency: number | null;
  active: { task: string; job_id: string | null; index: number | null }[];
}

export interface Cluster {
  ts: number;
  workers: WorkerInfo[];
  queue_depth: Record<string, number>;
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const res = await fetch(`${API_URL}${path}`, {
    ...init,
    headers: { "content-type": "application/json", ...init?.headers },
  });
  if (!res.ok) {
    const body = await res.json().catch(() => ({}));
    throw new Error(typeof body.detail === "string" ? body.detail : `HTTP ${res.status}`);
  }
  return res.json();
}

export const api = {
  submit: (prompt: string, critic: boolean) =>
    request<{ job_id: string }>("/api/jobs", {
      method: "POST",
      body: JSON.stringify({ prompt, critic }),
    }),
  jobs: () => request<JobRecord[]>("/api/jobs"),
  job: <E>(jobId: string) => request<JobRecord & { events: E[] }>(`/api/jobs/${jobId}`),
  cluster: () => request<Cluster>("/api/cluster"),
  cues: (jobId: string) => request<Cue[]>(`/api/jobs/${jobId}/cues`),
  text: async (key: string) => {
    const res = await fetch(fileUrl(key));
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    return res.text();
  },
};
