"use client";

import { useEffect, useState } from "react";
import { api, fileUrl } from "@/lib/api";
import type { Review, SceneState, Stage, StepStatus } from "@/lib/job";
import { Badge, fmtSeconds, fmtUsd } from "./ui";

const STEPS: { key: Stage; label: string }[] = [
  { key: "tts", label: "Narrate" },
  { key: "codegen", label: "Code" },
  { key: "render", label: "Render" },
  { key: "critic", label: "Critic" },
  { key: "sync", label: "A/V sync" },
];

const STEP_STYLE: Record<StepStatus, string> = {
  pending: "border-line text-muted",
  running: "border-accent text-accent pulse",
  repairing: "border-warn text-warn pulse",
  done: "border-ok bg-ok-soft text-ok",
  failed: "border-bad bg-bad-soft text-bad",
  skipped: "border-line text-muted line-through",
};

const ICON: Record<StepStatus, string> = {
  pending: "○", running: "●", repairing: "↻", done: "✓", failed: "✕", skipped: "–",
};

export default function SceneCard({ scene }: { scene: SceneState }) {
  const [tab, setTab] = useState<"clip" | "critic" | "code" | "narration" | null>(null);
  const tone = scene.status === "done" ? "ok" : scene.status === "failed" ? "bad" : scene.status === "running" ? "accent" : "neutral";
  const lastCode = [...scene.renders].reverse().find((r) => r.code_key)?.code_key;

  return (
    <article className="flex flex-col rounded-xl border border-line bg-panel">
      <header className="flex items-start justify-between gap-3 px-4 pt-3.5">
        <div className="min-w-0">
          <div className="text-xs text-muted">Scene {scene.index + 1}</div>
          <h3 className="truncate font-medium">{scene.title}</h3>
        </div>
        <Badge tone={tone} live={scene.status === "running"}>{scene.activity}</Badge>
      </header>

      <ol className="mt-3 grid grid-cols-5 gap-1.5 px-4">
        {STEPS.map(({ key, label }) => {
          const st = scene.steps[key];
          return (
            <li key={key} title={`${label}: ${st}`}
              className={`flex flex-col items-center rounded-md border px-1 py-1 text-[11px] leading-tight ${STEP_STYLE[st]}`}>
              <span aria-hidden>{ICON[st]}</span>
              <span className="truncate">{label}</span>
            </li>
          );
        })}
      </ol>

      <dl className="mt-3 grid grid-cols-3 gap-2 px-4 text-xs">
        <Meta label="Speech" value={scene.tts ? `${fmtSeconds(scene.tts.speech_s)} · ${scene.tts.provider}` : "–"} />
        <Meta label="Renders" value={scene.renders.length ? `${scene.renders.length}${scene.renders.some((r) => r.status === "failed") ? ` (${scene.renders.filter((r) => r.status === "failed").length} failed)` : ""}` : "–"} />
        <Meta label="Worker" value={scene.renders.at(-1)?.worker?.split("@")[0] ?? "–"} />
        <Meta label="Critic" value={scene.reviews.length ? scene.reviews.map((r) => r.score).join(" → ") : scene.steps.critic === "skipped" ? "off" : "–"} />
        <Meta label="Clip" value={scene.actual_s ? `${fmtSeconds(scene.actual_s)}${scene.sync ? ` · ${scene.sync.method}` : ""}` : "–"} />
        <Meta label="Time · cost" value={scene.seconds ? `${fmtSeconds(scene.seconds)} · ${fmtUsd(scene.cost_usd)}` : "–"} />
      </dl>

      {scene.error && (
        <pre className="mx-4 mt-3 max-h-28 overflow-auto whitespace-pre-wrap rounded-md bg-bad-soft p-2 font-mono text-[11px] text-bad">
          {lastLines(scene.error)}
        </pre>
      )}

      <div className="mt-3 flex gap-1 border-t border-line px-3 py-2 text-xs">
        <TabButton active={tab === "clip"} disabled={!scene.clip_key} onClick={() => setTab(tab === "clip" ? null : "clip")}>Clip</TabButton>
        <TabButton active={tab === "critic"} disabled={!scene.reviews.length} onClick={() => setTab(tab === "critic" ? null : "critic")}>
          Critic{scene.visual_improved ? " · improved" : ""}
        </TabButton>
        <TabButton active={tab === "code"} disabled={!lastCode} onClick={() => setTab(tab === "code" ? null : "code")}>Code</TabButton>
        <TabButton active={tab === "narration"} disabled={!scene.narration} onClick={() => setTab(tab === "narration" ? null : "narration")} className="ml-auto">
          Narration
        </TabButton>
      </div>

      {tab === "clip" && scene.clip_key && (
        <div className="px-4 pb-4">
          <video src={fileUrl(scene.clip_key)} controls className="aspect-video w-full rounded-md bg-black" />
        </div>
      )}
      {tab === "critic" && <CriticTab reviews={scene.reviews} kept={scene.kept} />}
      {tab === "code" && <CodeTab scene={scene} />}
      {tab === "narration" && <p className="px-4 pb-4 text-sm leading-relaxed text-muted">{scene.narration}</p>}
    </article>
  );
}

function Meta({ label, value }: { label: string; value: string }) {
  return (
    <div className="min-w-0">
      <dt className="text-muted">{label}</dt>
      <dd className="truncate tabular-nums">{value}</dd>
    </div>
  );
}

function TabButton({ active, disabled, onClick, children, className = "" }:
  { active: boolean; disabled: boolean; onClick: () => void; children: React.ReactNode; className?: string }) {
  return (
    <button onClick={onClick} disabled={disabled}
      className={`rounded-md px-2 py-1 ${active ? "bg-accent-soft text-accent" : "text-muted hover:text-fg"} disabled:opacity-40 disabled:hover:text-muted ${className}`}>
      {children}
    </button>
  );
}

function CriticTab({ reviews, kept }: { reviews: Review[]; kept?: string }) {
  return (
    <div className="space-y-4 px-4 pb-4">
      {reviews.map((r) => (
        <div key={r.label}>
          <div className="mb-1.5 flex flex-wrap items-center gap-2 text-xs">
            <span className="font-mono">{r.label}</span>
            <Badge tone={r.needs_revision ? "warn" : "ok"}>score {r.score}{r.needs_revision ? " · needs revision" : " · pass"}</Badge>
            {kept === r.label && <Badge tone="accent">kept</Badge>}
          </div>
          {/* eslint-disable-next-line @next/next/no-img-element -- presigned MinIO URL, not optimizable */}
          <img src={fileUrl(r.sheet_key)} alt={`Keyframes reviewed for ${r.label}`} className="w-full rounded-md border border-line" />
          {(r.issues.length > 0 || r.layout_issues > 0) && (
            <ul className="mt-2 space-y-1 text-xs">
              {r.layout_issues > 0 && <li className="text-warn">Layout probe: {r.layout_issues} overlap/off-screen finding{r.layout_issues > 1 ? "s" : ""}</li>}
              {r.issues.map((i, k) => (
                <li key={k}>
                  <span className={i.severity === "blocker" ? "text-bad" : i.severity === "major" ? "text-warn" : "text-muted"}>
                    {i.severity} · {i.category}
                  </span>{" "}
                  frame {i.frame}: {i.description}
                </li>
              ))}
            </ul>
          )}
          {r.critic_error && <p className="mt-1 text-xs text-bad">critic error: {r.critic_error}</p>}
        </div>
      ))}
    </div>
  );
}

function CodeTab({ scene }: { scene: SceneState }) {
  const versions = scene.renders.filter((r) => r.code_key);
  const [label, setLabel] = useState(versions.at(-1)?.label);
  const [code, setCode] = useState<Record<string, string>>({});
  const current = versions.find((v) => v.label === label) ?? versions.at(-1);
  const key = current?.code_key;
  const l = current?.label;

  useEffect(() => {
    if (!key || !l) return;
    let cancelled = false;
    api.text(key)
      .then((t) => !cancelled && setCode((c) => ({ ...c, [l]: t })))
      .catch((e) => !cancelled && setCode((c) => ({ ...c, [l]: String(e) })));
    return () => { cancelled = true; };
  }, [key, l]);

  return (
    <div className="px-4 pb-4">
      <div className="mb-2 flex flex-wrap gap-1 text-xs">
        {versions.map((v) => (
          <button key={v.label} onClick={() => setLabel(v.label)}
            className={`rounded-md border px-2 py-0.5 font-mono ${v.label === current?.label ? "border-accent text-accent" : "border-line text-muted"}`}>
            {v.label} {v.status === "failed" ? "✕" : v.status === "done" ? "✓" : "…"}
          </button>
        ))}
      </div>
      {current?.status === "failed" && current.error && (
        <pre className="mb-2 max-h-28 overflow-auto whitespace-pre-wrap rounded-md bg-bad-soft p-2 font-mono text-[11px] text-bad">{lastLines(current.error)}</pre>
      )}
      <pre className="max-h-96 overflow-auto rounded-md bg-panel-2 p-3 font-mono text-[11px] leading-relaxed">
        {current ? code[current.label] ?? "Loading…" : ""}
      </pre>
    </div>
  );
}

function lastLines(text: string, n = 6) {
  return text.trim().split("\n").slice(-n).join("\n");
}
