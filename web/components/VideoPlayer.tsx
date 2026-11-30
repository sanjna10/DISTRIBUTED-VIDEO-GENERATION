"use client";

import { useEffect, useState } from "react";
import { api, type Cue } from "@/lib/api";

/** The final video with captions drawn from the narration cues (same timing as the SRT). */
export default function VideoPlayer({ jobId, src }: { jobId: string; src: string }) {
  const [cues, setCues] = useState<Cue[]>([]);
  const [time, setTime] = useState(0);
  const [captions, setCaptions] = useState(true);

  useEffect(() => {
    api.cues(jobId).then(setCues).catch(() => setCues([]));
  }, [jobId]);

  const cue = cues.find((c) => time >= c.start && time < c.end);

  return (
    <div>
      <div className="relative overflow-hidden rounded-lg bg-black">
        <video src={src} controls className="aspect-video w-full" onTimeUpdate={(e) => setTime(e.currentTarget.currentTime)} />
        {captions && cue && (
          <div className="pointer-events-none absolute inset-x-0 bottom-14 flex justify-center px-6">
            <span className="rounded bg-black/75 px-3 py-1 text-center text-sm text-white sm:text-base">{cue.text}</span>
          </div>
        )}
      </div>
      {cues.length > 0 && (
        <label className="mt-2 flex items-center gap-2 text-xs text-muted">
          <input type="checkbox" checked={captions} onChange={(e) => setCaptions(e.target.checked)} className="accent-[var(--accent)]" />
          Captions
        </label>
      )}
    </div>
  );
}
