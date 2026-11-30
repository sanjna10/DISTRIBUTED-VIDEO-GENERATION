"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useEffect, useState } from "react";
import { api, type Cluster, type JobRecord } from "@/lib/api";
import { getSocket } from "@/lib/socket";
import { Badge, fmtAgo, fmtSeconds, fmtUsd, Panel, StatusBadge } from "./ui";

const EXAMPLES = [
  "Why does the Pythagorean theorem hold?",
  "Explain the derivative as the slope of a tangent line",
  "Why is the sum 1 + 2 + ... + n equal to n(n+1)/2?",
  "What does Bayes' theorem say, with a medical test example?",
];

const QUEUE_HELP: Record<string, string> = {
  tts: "narration",
  llm: "storyboard, code, repair, critic",
  render: "sandboxed Manim renders",
  compose: "concat + subtitles",
};

export default function Dashboard() {
  const [jobs, setJobs] = useState<JobRecord[] | null>(null);
  const [cluster, setCluster] = useState<Cluster | null>(null);
  const [connected, setConnected] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    api.jobs().then(setJobs).catch((e) => setError(`API unreachable: ${e.message}`));
    api.cluster().then((c) => setCluster((prev) => prev ?? c)).catch(() => {});
    const socket = getSocket();
    const watch = () => {
      setConnected(true);
      socket.emit("watch_jobs", {}, (c: Cluster) => setCluster(c));
    };
    const onJob = (ev: Partial<JobRecord> & { job_id: string; ts: number }) =>
      setJobs((prev) => {
        const list = prev ?? [];
        const i = list.findIndex((j) => j.job_id === ev.job_id);
        const merged = { ...(i >= 0 ? list[i] : {}), ...ev, updated: ev.ts } as JobRecord;
        if (i >= 0) return list.map((j, k) => (k === i ? merged : j));
        return [{ created: ev.ts, ...merged }, ...list];
      });
    const onDisconnect = () => setConnected(false);
    socket.on("connect", watch);
    socket.on("disconnect", onDisconnect);
    socket.on("job", onJob);
    socket.on("cluster", setCluster);
    if (socket.connected) watch();
    return () => {
      socket.off("connect", watch);
      socket.off("disconnect", onDisconnect);
      socket.off("job", onJob);
      socket.off("cluster", setCluster);
    };
  }, []);

  return (
    <div className="grid gap-6 lg:grid-cols-[minmax(0,1fr)_320px]">
      <div className="flex min-w-0 flex-col gap-6">
        <NewJob />
        {error && <div className="rounded-lg bg-bad-soft px-4 py-3 text-sm text-bad">{error}</div>}
        <Panel title="Recent jobs" right={<Badge tone={connected ? "ok" : "warn"} live={connected}>{connected ? "live" : "offline"}</Badge>}>
          <JobList jobs={jobs} />
        </Panel>
      </div>
      <ClusterPanel cluster={cluster} />
    </div>
  );
}

function NewJob() {
  const router = useRouter();
  const [prompt, setPrompt] = useState("");
  const [critic, setCritic] = useState(true);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function submit(e: React.FormEvent) {
    e.preventDefault();
    if (prompt.trim().length < 3) return;
    setBusy(true);
    setError(null);
    try {
      const { job_id } = await api.submit(prompt.trim(), critic);
      router.push(`/jobs/${job_id}`);
    } catch (err) {
      setError((err as Error).message);
      setBusy(false);
    }
  }

  return (
    <Panel>
      <form onSubmit={submit} className="flex flex-col gap-3">
        <label htmlFor="prompt" className="text-lg font-semibold tracking-tight">
          What should the video explain?
        </label>
        <textarea
          id="prompt"
          value={prompt}
          onChange={(e) => setPrompt(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === "Enter" && (e.metaKey || e.ctrlKey)) submit(e);
          }}
          rows={3}
          maxLength={500}
          placeholder="e.g. Why does the Pythagorean theorem hold?"
          className="w-full resize-y rounded-lg border border-line bg-bg px-3 py-2 text-[15px] outline-none focus:border-accent"
        />
        <div className="flex flex-wrap gap-2">
          {EXAMPLES.map((ex) => (
            <button key={ex} type="button" onClick={() => setPrompt(ex)}
              className="rounded-full border border-line px-3 py-1 text-xs text-muted hover:border-accent hover:text-fg">
              {ex}
            </button>
          ))}
        </div>
        <div className="flex flex-wrap items-center justify-between gap-3 pt-1">
          <label className="flex items-center gap-2 text-sm text-muted">
            <input type="checkbox" checked={critic} onChange={(e) => setCritic(e.target.checked)}
              className="h-4 w-4 accent-[var(--accent)]" />
            Visual critic (reviews frames, fixes layout and math once)
          </label>
          <button type="submit" disabled={busy || prompt.trim().length < 3}
            className="rounded-lg bg-accent px-4 py-2 text-sm font-medium text-white disabled:opacity-50">
            {busy ? "Submitting…" : "Generate video"}
          </button>
        </div>
        {error && <p className="text-sm text-bad">{error}</p>}
      </form>
    </Panel>
  );
}

function JobList({ jobs }: { jobs: JobRecord[] | null }) {
  const [now, setNow] = useState(0);  // set after mount: Date.now() can't run during prerender
  useEffect(() => {
    const tick = () => setNow(Date.now() / 1000);
    tick();
    const t = setInterval(tick, 30_000);
    return () => clearInterval(t);
  }, []);

  if (jobs === null) return <p className="text-sm text-muted">Loading…</p>;
  if (jobs.length === 0) return <p className="text-sm text-muted">No jobs yet. Submit one above.</p>;
  return (
    <ul className="-my-2 divide-y divide-line">
      {jobs.map((j) => (
        <li key={j.job_id}>
          <Link href={`/jobs/${j.job_id}`} className="flex items-center gap-3 py-2.5 hover:opacity-80">
            <StatusBadge status={j.status} />
            <div className="min-w-0 flex-1">
              <div className="truncate text-sm font-medium">{j.title || j.prompt || j.job_id}</div>
              <div className="truncate text-xs text-muted">
                {j.title && j.prompt ? `${j.prompt} · ` : ""}
                <span className="font-mono">{j.job_id}</span> · {now ? fmtAgo(j.created, now) : ""}
              </div>
            </div>
            <div className="hidden shrink-0 text-right text-xs text-muted tabular-nums sm:block">
              {j.scenes ? <div>{j.scenes_ok === undefined ? j.scenes : `${j.scenes_ok}/${j.scenes}`} scenes</div> : null}
              {j.status === "done" && <div>{fmtSeconds(j.wall_clock_s)} · {fmtUsd(j.cost_usd)}</div>}
            </div>
          </Link>
        </li>
      ))}
    </ul>
  );
}

function ClusterPanel({ cluster }: { cluster: Cluster | null }) {
  return (
    <div className="flex flex-col gap-6">
      <Panel title="Queues">
        {!cluster ? <p className="text-sm text-muted">Connecting…</p> : (
          <ul className="flex flex-col gap-2.5">
            {Object.entries(cluster.queue_depth).map(([q, n]) => (
              <li key={q} className="flex items-center justify-between gap-2 text-sm">
                <div>
                  <span className="font-mono font-medium">{q}</span>
                  <span className="ml-2 text-xs text-muted">{QUEUE_HELP[q]}</span>
                </div>
                <span className={`tabular-nums ${n ? "font-semibold text-warn" : "text-muted"}`}>{n} waiting</span>
              </li>
            ))}
          </ul>
        )}
      </Panel>
      <Panel title="Workers" right={cluster && <span className="text-xs text-muted">{cluster.workers.length} online</span>}>
        {!cluster ? <p className="text-sm text-muted">Connecting…</p>
          : cluster.workers.length === 0 ? (
            <p className="text-sm text-muted">No workers online. Start them with <code className="font-mono">scripts/workers.sh</code>.</p>
          ) : (
            <ul className="flex flex-col gap-4">
              {cluster.workers.map((w) => <WorkerRow key={w.name} w={w} />)}
            </ul>
          )}
      </Panel>
    </div>
  );
}

function WorkerRow({ w }: { w: Cluster["workers"][number] }) {
  const slots = Math.max(w.concurrency ?? 1, w.active.length);
  return (
    <li>
      <div className="flex items-baseline justify-between gap-2">
        <span className="truncate text-sm" title={w.name}>
          <span className="font-mono font-medium">{w.name.split("@")[0]}</span>
          <span className="text-xs text-muted">@{w.name.split("@")[1]}</span>
        </span>
        <span className="shrink-0 text-xs text-muted tabular-nums">{w.active.length}/{slots} busy</span>
      </div>
      <div className="mt-1.5 flex flex-wrap gap-1" aria-label={`${w.active.length} of ${slots} slots busy`}>
        {Array.from({ length: slots }, (_, i) => {
          const t = w.active[i];
          return (
            <span key={i} title={t ? `${t.task} · job ${t.job_id}${t.index !== null ? ` · scene ${t.index + 1}` : ""}` : "idle"}
              className={`h-3 w-5 rounded-sm ${t ? "pulse bg-accent" : "bg-panel-2"}`} />
          );
        })}
      </div>
      {w.active.length > 0 && (
        <ul className="mt-1.5 space-y-0.5 text-xs text-muted">
          {w.active.map((t, i) => (
            <li key={i} className="truncate">
              {t.task}
              {t.job_id && <> · <Link href={`/jobs/${t.job_id}`} className="font-mono hover:text-fg">{t.job_id}</Link></>}
              {t.index !== null && ` · scene ${t.index + 1}`}
            </li>
          ))}
        </ul>
      )}
    </li>
  );
}
