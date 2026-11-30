"use client";

import Link from "next/link";
import { useEffect, useState } from "react";
import { fileUrl } from "@/lib/api";
import { type JobEvent, type JobState, useJob } from "@/lib/job";
import SceneCard from "./SceneCard";
import { Badge, fmtSeconds, fmtUsd, Panel, Stat, StatusBadge } from "./ui";
import VideoPlayer from "./VideoPlayer";

const PHASES = ["queued", "planning", "running", "composing", "done"] as const;
const PHASE_LABEL: Record<string, string> = {
  queued: "Queued", planning: "Storyboard", running: "Scenes", composing: "Compose", done: "Done",
};

export default function JobView({ jobId }: { jobId: string }) {
  const { state, connected, missing } = useJob(jobId);
  const now = useNow(state.endedTs === undefined);
  const end = state.endedTs ?? (now || undefined);
  const elapsed = state.startedTs && end ? Math.max(0, end - state.startedTs) : undefined;
  const done = state.scenes.filter((s) => s.status === "done").length;
  const failed = state.scenes.filter((s) => s.status === "failed").length;

  if (state.events.length === 0) {
    return (
      <Panel>
        <p className="text-sm text-muted">
          {missing ? <>No job <span className="font-mono">{jobId}</span>.</> : "Loading…"}
        </p>
        <Link href="/" className="mt-2 inline-block text-sm text-accent">← All jobs</Link>
      </Panel>
    );
  }

  return (
    <div className="flex flex-col gap-6">
      <div>
        <Link href="/" className="text-sm text-muted hover:text-fg">← All jobs</Link>
        <div className="mt-2 flex flex-wrap items-center gap-3">
          <h1 className="text-2xl font-semibold tracking-tight">{state.title ?? "Planning…"}</h1>
          <StatusBadge status={state.status} />
          {!connected && <Badge tone="warn">reconnecting</Badge>}
        </div>
        {state.prompt && <p className="mt-1 text-muted">“{state.prompt}”</p>}
      </div>

      <Panel>
        <PhaseBar state={state} />
        <div className="mt-5 grid grid-cols-2 gap-4 sm:grid-cols-5">
          <Stat label="Elapsed" value={fmtSeconds(elapsed)} />
          <Stat label="Scenes" value={state.scenes.length ? `${done}/${state.scenes.length}${failed ? ` · ${failed} failed` : ""}` : "–"} />
          <Stat label="Cost" value={fmtUsd(state.final?.cost_usd ?? sumCost(state))} />
          <Stat label="Video length" value={fmtSeconds(state.final?.duration_s)} />
          <Stat label="Critic" value={state.critic === undefined ? "–" : state.critic ? "on" : "off"} />
        </div>
        {state.error && <p className="mt-4 rounded-lg bg-bad-soft px-3 py-2 text-sm text-bad">{state.error}</p>}
      </Panel>

      {state.final?.final_key && (
        <Panel title="Final video" right={
          <div className="flex gap-3 text-sm">
            <a href={fileUrl(state.final.final_key)} className="text-accent" download>Download MP4</a>
            {state.final.srt_key && <a href={fileUrl(state.final.srt_key)} className="text-accent" download>Subtitles (SRT)</a>}
          </div>
        }>
          <VideoPlayer jobId={jobId} src={fileUrl(state.final.final_key)} />
          <p className="mt-3 text-xs text-muted">
            {state.final.scenes_ok}/{state.final.scenes} scenes · {state.final.first_try_ok} rendered first try ·
            rendered on {state.final.render_workers?.join(", ")}
          </p>
        </Panel>
      )}

      {state.scenes.length > 0 && (
        <section>
          <h2 className="mb-3 text-sm font-semibold">Scenes <span className="font-normal text-muted">· each runs as its own task chain, in parallel</span></h2>
          <div className="grid items-start gap-4 md:grid-cols-2">
            {state.scenes.map((s) => <SceneCard key={s.index} scene={s} />)}
          </div>
        </section>
      )}

      <EventLog events={state.events} />
    </div>
  );
}

function PhaseBar({ state }: { state: JobState }) {
  const failed = state.status === "failed";
  // On failure, show how far the job got, in red.
  const current = Math.max(-1, ...state.events
    .filter((e) => e.type === "job")
    .map((e) => PHASES.indexOf(e.status as (typeof PHASES)[number])));
  return (
    <ol className="grid grid-cols-5 gap-2">
      {PHASES.map((p, i) => {
        const reached = current >= i;
        const active = current === i && p !== "done" && !failed;
        const bar = !reached ? "bg-panel-2" : failed ? "bg-bad" : active ? "pulse bg-accent" : "bg-accent";
        return (
          <li key={p}>
            <div className={`h-1.5 rounded-full ${bar}`} />
            <div className={`mt-1.5 text-xs ${reached ? "text-fg" : "text-muted"}`}>
              {PHASE_LABEL[p]}
              {p === "running" && state.scenes.length > 0 && (
                <span className="text-muted"> · {state.scenes.filter((s) => s.status === "done").length}/{state.scenes.length}</span>
              )}
            </div>
          </li>
        );
      })}
    </ol>
  );
}

function EventLog({ events }: { events: JobEvent[] }) {
  const [open, setOpen] = useState(false);
  const shown = open ? events : events.slice(-8);
  const t0 = events[0]?.ts ?? 0;
  return (
    <Panel title={`Event log · ${events.length} events`} right={
      events.length > 8 && (
        <button onClick={() => setOpen(!open)} className="text-xs text-accent">{open ? "Show latest" : "Show all"}</button>
      )
    }>
      <ol className="space-y-1 font-mono text-xs">
        {shown.map((e) => (
          <li key={e.seq} className="flex gap-3">
            <span className="w-14 shrink-0 text-right text-muted tabular-nums">+{(e.ts - t0).toFixed(1)}s</span>
            <span className="min-w-0 truncate">{describe(e)}</span>
          </li>
        ))}
      </ol>
    </Panel>
  );
}

function describe(e: JobEvent): string {
  if (e.type === "job") return `job ${e.status}${e.error ? `: ${e.error}` : ""}`;
  if (e.type === "storyboard") return `storyboard: ${(e.scenes as unknown[]).length} scenes, "${e.topic}"`;
  const scene = `scene ${(e.index as number) + 1}`;
  const extra = [
    e.label, e.worker && `on ${e.worker}`, e.render_s && `${e.render_s}s`,
    e.score !== undefined && `score ${e.score}`, typeof e.speech_s === "number" && e.speech_s > 0 && `speech ${e.speech_s.toFixed(1)}s`,
    e.method, e.error && String(e.error).split("\n").filter(Boolean).pop(),
  ].filter(Boolean).join(" · ");
  return `${scene} ${e.stage} ${e.status}${extra ? ` · ${extra}` : ""}`;
}

function sumCost(state: JobState) {
  const costs = state.scenes.map((s) => s.cost_usd).filter((c): c is number => c !== undefined);
  return costs.length ? costs.reduce((a, b) => a + b, 0) : undefined;
}

function useNow(ticking: boolean) {
  const [now, setNow] = useState(0);
  useEffect(() => {
    const tick = () => setNow(Date.now() / 1000);
    tick();
    if (!ticking) return;
    const t = setInterval(tick, 1000);
    return () => clearInterval(t);
  }, [ticking]);
  return now;
}
