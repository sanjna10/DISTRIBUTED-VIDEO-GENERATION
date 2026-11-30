"use client";

import { useEffect, useMemo, useState } from "react";
import { api, type JobStatus } from "./api";
import { getSocket } from "./socket";

/** One progress event, as emitted by the workers (src/mathvid/events.py). */
export interface JobEvent {
  seq: number;
  ts: number;
  job_id: string;
  type: "job" | "storyboard" | "scene";
  [key: string]: unknown;
}

export type Stage = "tts" | "codegen" | "render" | "critic" | "sync";
export type StepStatus = "pending" | "running" | "done" | "failed" | "repairing" | "skipped";

export interface Issue {
  severity: "blocker" | "major" | "minor";
  category: string;
  frame: number;
  description: string;
  fix: string;
}

export interface Review {
  label: string;
  score: number;
  needs_revision: boolean;
  sheet_key: string;
  blockers: number;
  majors: number;
  minors: number;
  layout_issues: number;
  issues: Issue[];
  layout: Record<string, unknown>[];
  critic_error: string | null;
}

export interface RenderAttempt {
  label: string;
  status: "running" | "done" | "failed";
  worker?: string;
  code_key?: string;
  raw_key?: string;
  render_s?: number;
  error?: string;
  rejected?: boolean;
  visual: number;
}

export interface SceneState {
  index: number;
  title: string;
  narration: string;
  steps: Record<Stage, StepStatus>;
  activity: string;
  status: "pending" | "running" | "done" | "failed";
  tts?: { provider: string; speech_s: number; target_s: number; error?: string };
  renders: RenderAttempt[];
  reviews: Review[];
  sync?: { method: string; video_s: number; speech_s: number; final_s: number; factor: number };
  clip_key?: string;
  actual_s?: number;
  attempts?: number;
  visual_improved?: boolean;
  kept?: string;
  cost_usd?: number;
  seconds?: number;
  error?: string;
  updated: number;
}

export interface JobState {
  status: JobStatus | "unknown";
  prompt?: string;
  title?: string;
  error?: string;
  critic?: boolean;
  scenes: SceneState[];
  startedTs?: number;
  endedTs?: number;
  final?: {
    final_key: string;
    srt_key?: string;
    cost_usd?: number;
    wall_clock_s?: number;
    duration_s?: number;
    scenes_ok?: number;
    scenes?: number;
    first_try_ok?: number;
    render_workers?: string[];
  };
  scenesOk?: number;
  events: JobEvent[];
}

const STEP_OF: Record<string, Stage> = {
  tts: "tts", codegen: "codegen", render: "render", repair: "render",
  critic: "critic", visual_repair: "critic", sync: "sync",
};

const ACTIVITY: Record<string, string> = {
  "tts:running": "Narrating",
  "tts:done": "Narration ready",
  "codegen:running": "Writing Manim code",
  "codegen:done": "Code written",
  "render:running": "Rendering in sandbox",
  "render:done": "Rendered",
  "render:failed": "Render failed",
  "repair:running": "Repairing code from the error",
  "critic:running": "Visual critic reviewing frames",
  "critic:done": "Reviewed",
  "visual_repair:running": "Fixing visual issues",
  "sync:running": "Syncing narration",
  "sync:done": "Synced",
};

function newScene(index: number, title = `Scene ${index + 1}`, narration = ""): SceneState {
  return {
    index, title, narration, activity: "Waiting", status: "pending", renders: [], reviews: [],
    steps: { tts: "pending", codegen: "pending", render: "pending", critic: "pending", sync: "pending" },
    updated: 0,
  };
}

/** Fold the event log into the current state of the job. Pure: same events -> same state. */
export function reduce(events: JobEvent[]): JobState {
  const s: JobState = { status: "unknown", scenes: [], events };
  for (const e of events) {
    s.startedTs ??= e.ts;
    if (e.type === "job") {
      s.status = e.status as JobStatus;
      if (e.prompt) s.prompt = e.prompt as string;
      if (e.title) s.title = e.title as string;
      if (typeof e.critic === "boolean") s.critic = e.critic;
      if (typeof e.scenes === "number" && s.scenes.length === 0)
        s.scenes = Array.from({ length: e.scenes }, (_, i) => newScene(i));
      if (typeof e.scenes_ok === "number") s.scenesOk = e.scenes_ok;
      if (e.status === "failed") {
        s.error = e.error as string;
        s.endedTs = e.ts;
      }
      if (e.status === "done") {
        s.endedTs = e.ts;
        s.final = e as unknown as JobState["final"];
      }
    } else if (e.type === "storyboard") {
      const scenes = e.scenes as { title: string; narration: string }[];
      s.title ??= e.topic as string;
      s.scenes = scenes.map((sc, i) => ({ ...(s.scenes[i] ?? newScene(i)), title: sc.title, narration: sc.narration }));
    } else if (e.type === "scene") {
      applySceneEvent(s, e);
    }
  }
  if (s.status === "done" || s.status === "failed") {
    for (const sc of s.scenes) {
      if (sc.steps.critic === "pending" && sc.status === "done") sc.steps.critic = "skipped";
    }
  }
  return s;
}

function applySceneEvent(s: JobState, e: JobEvent) {
  const i = e.index as number;
  while (s.scenes.length <= i) s.scenes.push(newScene(s.scenes.length));
  const sc = s.scenes[i];
  const stage = e.stage as string;
  const status = e.status as string;
  sc.updated = e.ts;
  sc.activity = ACTIVITY[`${stage}:${status}`] ?? sc.activity;
  if (sc.status === "pending") sc.status = "running";

  if (stage === "done") {
    Object.assign(sc, {
      status: "done", activity: "Done", clip_key: e.clip_key, actual_s: e.actual_s, attempts: e.attempts,
      visual_improved: e.visual_improved, kept: e.kept, cost_usd: e.cost_usd, seconds: e.seconds,
    });
    for (const k of Object.keys(sc.steps) as Stage[]) if (sc.steps[k] === "running") sc.steps[k] = "done";
    return;
  }
  if (stage === "failed") {
    Object.assign(sc, { status: "failed", activity: "Failed", error: e.error, attempts: e.attempts,
      cost_usd: e.cost_usd, seconds: e.seconds });
    for (const k of Object.keys(sc.steps) as Stage[]) if (sc.steps[k] === "running" || sc.steps[k] === "repairing") sc.steps[k] = "failed";
    return;
  }

  const step = STEP_OF[stage];
  if (!step) return;
  if (stage === "repair") sc.steps.render = "repairing";
  else if (stage === "visual_repair") sc.steps.critic = "repairing";
  else sc.steps[step] = status as StepStatus;
  // A visual fix is re-rendered: the critic step is done for now, rendering runs again.
  if (stage === "render" && status === "running" && e.visual) sc.steps.critic = "done";
  if (stage === "render" && status === "failed" && e.visual) sc.steps.render = "done";

  if (stage === "tts" && status === "done") {
    sc.tts = { provider: e.provider as string, speech_s: e.speech_s as number,
      target_s: e.target_s as number, error: (e.error as string) ?? undefined };
  }
  if (stage === "render") {
    const label = e.label as string;
    const attempt: RenderAttempt = {
      label, status: status as RenderAttempt["status"], worker: e.worker as string,
      code_key: e.code_key as string, raw_key: e.raw_key as string, render_s: e.render_s as number,
      error: e.error as string, rejected: e.rejected as boolean, visual: (e.visual as number) ?? 0,
    };
    const existing = sc.renders.findIndex((r) => r.label === label);
    if (existing >= 0) sc.renders[existing] = { ...sc.renders[existing], ...stripUndefined(attempt) };
    else sc.renders.push(attempt);
  }
  if (stage === "critic" && status === "done") sc.reviews.push(e as unknown as Review);
  if (stage === "sync" && status === "done") sc.sync = e as unknown as SceneState["sync"];
}

function stripUndefined<T extends object>(o: T): Partial<T> {
  return Object.fromEntries(Object.entries(o).filter(([, v]) => v !== undefined)) as Partial<T>;
}

/** Live job state: replays the history on (re)connect, then applies pushed events. */
export function useJob(jobId: string) {
  const [bySeq, setBySeq] = useState<Map<number, JobEvent>>(new Map());
  const [connected, setConnected] = useState(false);
  const [missing, setMissing] = useState(false);

  useEffect(() => {
    const socket = getSocket();
    const add = (evs: JobEvent[]) =>
      setBySeq((prev) => {
        const next = new Map(prev);
        for (const ev of evs) if (ev.job_id === jobId) next.set(ev.seq, ev);
        return next;
      });
    const join = () => {
      setConnected(true);
      socket.emit("join", { job_id: jobId }, (history: JobEvent[]) => add(history ?? []));
    };
    const onEvent = (ev: JobEvent) => add([ev]);
    const onDisconnect = () => setConnected(false);

    // REST first so the page renders even before (or without) the socket; the socket
    // then replays and streams. Both paths merge by seq, so overlap is harmless.
    api.job<JobEvent>(jobId).then((j) => add(j.events)).catch(() => setMissing(true));
    socket.on("connect", join);
    socket.on("disconnect", onDisconnect);
    socket.on("event", onEvent);
    if (socket.connected) join();
    return () => {
      socket.emit("leave", { job_id: jobId });
      socket.off("connect", join);
      socket.off("disconnect", onDisconnect);
      socket.off("event", onEvent);
    };
  }, [jobId]);

  const state = useMemo(
    () => reduce([...bySeq.values()].sort((a, b) => a.seq - b.seq)),
    [bySeq],
  );
  return { state, connected, missing };
}
