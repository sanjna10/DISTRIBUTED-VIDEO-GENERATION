"""Distributed pipeline as Celery tasks.

    start_job (llm)
      └─ chord( [tts_scene_i (tts) -> generate_scene_i (llm) -> render_scene_i (render)
                 <-> repair_scene_i (llm)] for each scene )
           └─ compose (compose)

render_scene also syncs narration to the animation (av.py) before uploading the clip.

Every step emits a progress event (events.py) that the API streams to browsers.

The repair loop hops between queues with `self.replace()`: each task replaces
itself with the next step, so the chord keeps waiting on the same slot until
that scene either renders or runs out of repairs. Every scene task returns a
SceneReport dict; compose gets the list of all of them.
"""

import shutil
import tempfile
import time
import uuid
from dataclasses import asdict
from pathlib import Path

import anthropic
from celery import chord
from celery.utils.log import get_task_logger

from . import av, config, critic, events, llm, render, storage, subtitles
from .celery_app import app
from .pipeline import SceneReport, narrate
from .schemas import Storyboard

log = get_task_logger(__name__)

# Transient API failures are retried by Celery with exponential backoff, on top of
# the SDK's own retries. Refusals and max_tokens (LLMError) are not transient.
LLM_RETRY = dict(
    autoretry_for=(anthropic.APIConnectionError, anthropic.RateLimitError,
                   anthropic.InternalServerError),
    retry_backoff=True, retry_backoff_max=120, retry_jitter=True, max_retries=4,
)


def _scene_dir(job_id: str, index: int) -> Path:
    return config.WORK_DIR / job_id / f"scene_{index:02d}"


def submit_job(prompt: str, options: dict | None = None) -> str:
    """Queue a new job (used by the CLI and the API) and return its id."""
    job_id = uuid.uuid4().hex[:8]
    events.emit(job_id, "job", status="queued", prompt=prompt, options=options or {},
                created=time.time())
    start_job.apply_async((job_id, prompt, options), task_id=job_id)
    return job_id


def _scene_event(job_id: str, index: int, stage: str, status: str, **data) -> None:
    events.emit(job_id, "scene", index=index, stage=stage, status=status, **data)


def _track(report: dict) -> None:
    """Move token usage of the LLM calls this task just made into the scene report."""
    report.setdefault("usage", []).extend(llm.drain_usage())


@app.task(bind=True, name="mathvid.start_job", **LLM_RETRY)
def start_job(self, job_id: str, prompt: str, options: dict | None = None):
    """options: {"critic": bool} overrides MATHVID_CRITIC for this job (used for ablations)."""
    options = options or {}
    started = time.time()
    events.emit(job_id, "job", status="planning", prompt=prompt, worker=self.request.hostname)
    llm.drain_usage()
    try:
        board = llm.plan_storyboard(prompt)
    except llm.LLMError as e:
        events.emit(job_id, "job", status="failed", error=f"storyboard: {e}")
        raise
    plan_usage = llm.drain_usage()
    storage.put_json(storage.job_key(job_id, "storyboard.json"), board.model_dump())
    log.info("[%s] %d scenes planned", job_id, len(board.scenes))
    events.emit(job_id, "storyboard", topic=board.topic,
                scenes=[{"title": s.title, "narration": s.narration} for s in board.scenes])
    events.emit(job_id, "job", status="running", title=board.topic, scenes=len(board.scenes),
                critic=options.get("critic", config.CRITIC_ENABLED))

    header = [tts_scene.si(job_id, i, board.model_dump(), options)
              for i in range(len(board.scenes))]
    # The chord callback inherits this task's id, so AsyncResult(job) resolves to compose's result.
    raise self.replace(chord(header, compose.s(job_id, prompt, started, plan_usage, options)))


@app.task(bind=True, name="mathvid.tts_scene", autoretry_for=(OSError,), retry_backoff=True,
          max_retries=3)
def tts_scene(self, job_id: str, index: int, board: dict, options: dict | None = None):
    """Narrate first: the measured speech length becomes the scene's target duration."""
    report = asdict(SceneReport(index=index)) | {
        "started_at": time.time(), "audio_key": None, "usage": [],
        "critic_enabled": (options or {}).get("critic", config.CRITIC_ENABLED)}
    work = _scene_dir(job_id, index) / "audio"
    _scene_event(job_id, index, "tts", "running", worker=self.request.hostname)
    audio = narrate(board["scenes"][index]["narration"], work, report)
    if audio:
        report["audio_key"] = storage.put_file(
            storage.job_key(job_id, "audio", f"scene_{index:02d}{audio.suffix}"), audio)
    _scene_event(job_id, index, "tts", "done", provider=report["tts_provider"],
                 speech_s=report["speech_s"], target_s=report["target_s"],
                 audio_key=report["audio_key"], error=report["tts_error"] or None)
    raise self.replace(generate_scene.si(job_id, index, board, report))


@app.task(bind=True, name="mathvid.generate_scene", **LLM_RETRY)
def generate_scene(self, job_id: str, index: int, board: dict, report: dict):
    board_obj = Storyboard(**board)
    _scene_event(job_id, index, "codegen", "running", worker=self.request.hostname)
    llm.drain_usage()
    try:
        code = llm.write_scene_code(board_obj, index, report["target_s"])
    except llm.LLMError as e:
        report["errors"].append(f"codegen: {e}")
        return _finish(job_id, report)
    finally:
        _track(report)
    _scene_event(job_id, index, "codegen", "done", lines=code.count("\n") + 1)
    raise self.replace(render_scene.si(job_id, index, code, 0, report))


@app.task(bind=True, name="mathvid.render_scene")
def render_scene(self, job_id: str, index: int, code: str, attempt: int, report: dict,
                 visual: int = 0):
    """Render one candidate. `visual` > 0 marks a re-render after a visual repair."""
    scene_dir = _scene_dir(job_id, index)
    scene_dir.mkdir(parents=True, exist_ok=True)
    label = f"visual_{visual}" if visual else f"attempt_{attempt}"
    scene_file = scene_dir / f"{label}.py"
    scene_file.write_text(code)

    # Idempotent on redelivery (acks_late): the deterministic container name lets the
    # sandbox kill an orphaned render from a dead worker, and the output dir starts empty.
    media_dir = scene_dir / f"media_{label}"
    shutil.rmtree(media_dir, ignore_errors=True)
    container = f"mathvid-{job_id}-s{index:02d}-{label.replace('_', '')}"
    _scene_event(job_id, index, "render", "running", label=label, attempt=attempt,
                 visual=visual, worker=self.request.hostname)
    t0 = time.monotonic()
    result = render.render_scene(scene_file, media_dir, container_name=container)
    if not visual:
        report["attempts"] = attempt + 1
    code_key = storage.put_text(storage.job_key(job_id, "code", f"scene_{index:02d}_{label}.py"),
                                scene_file.read_text())

    if result.ok:
        raw_key = storage.put_file(storage.job_key(job_id, "raw", f"scene_{index:02d}_{label}.mp4"),
                                   result.video, "video/mp4")
        _scene_event(job_id, index, "render", "done", label=label, attempt=attempt,
                     visual=visual, raw_key=raw_key, code_key=code_key,
                     render_s=round(time.monotonic() - t0, 1), worker=self.request.hostname,
                     recovered_after_timeout=result.recovered_after_timeout)
        candidate = {"raw_key": raw_key, "code": code, "label": label,
                     "recovered_after_timeout": result.recovered_after_timeout,
                     "worker": self.request.hostname}
        if not report.get("critic_enabled", config.CRITIC_ENABLED):
            report["best"] = candidate
            raise self.replace(finalize_scene.si(job_id, index, report))
        sheet, times, layout = critic.prepare(result.video, media_dir, scene_dir / f"review_{label}")
        candidate.update(frame_times=times, layout=layout,
                         sheet_key=storage.put_bytes(
                             storage.job_key(job_id, "review", f"scene_{index:02d}_{label}.png"),
                             sheet, "image/png"))
        raise self.replace(critique_scene.si(job_id, index, report, candidate))

    _scene_event(job_id, index, "render", "failed", label=label, attempt=attempt, visual=visual,
                 code_key=code_key, rejected=result.rejected, error=result.error[-600:],
                 worker=self.request.hostname)
    if visual:
        # The visual repair broke the scene: fall back to the last good render.
        report["errors"].append(f"visual repair render: {result.error[-500:]}")
        raise self.replace(finalize_scene.si(job_id, index, report))

    report["errors"].append(result.error)
    report["validator_rejections"] += int(result.rejected)
    if attempt < config.MAX_REPAIRS:
        raise self.replace(repair_scene.si(job_id, index, code, result.error, attempt + 1, report))
    return _finish(job_id, report)


@app.task(bind=True, name="mathvid.critique_scene", **LLM_RETRY)
def critique_scene(self, job_id: str, index: int, report: dict, candidate: dict):
    """Judge a rendered candidate; keep the best one so far; repair once if needed."""
    scene = Storyboard(**storage.get_json(storage.job_key(job_id, "storyboard.json"))).scenes[index]
    sheet = storage.get_bytes(candidate["sheet_key"])
    _scene_event(job_id, index, "critic", "running", label=candidate["label"],
                 sheet_key=candidate["sheet_key"])
    llm.drain_usage()
    rev = critic.judge(scene, sheet, candidate["frame_times"], candidate["layout"])
    _track(report)
    report["reviews"].append(rev.summary() | {"candidate": candidate["label"]})
    candidate["score"] = rev.score
    _scene_event(job_id, index, "critic", "done", label=candidate["label"],
                 sheet_key=candidate["sheet_key"], **rev.summary())

    best = report.get("best")
    if best is not None and best["score"] <= rev.score:
        # The repaired version is no better: keep the original.
        raise self.replace(finalize_scene.si(job_id, index, report))
    if best is not None:
        report["visual_improved"] = True
    report["best"] = candidate

    if rev.needs_revision and report["visual_repairs"] < config.MAX_VISUAL_REPAIRS:
        _scene_event(job_id, index, "visual_repair", "running")
        try:
            fixed = llm.visual_repair_code(candidate["code"], rev.feedback())
        except llm.LLMError as e:
            report["errors"].append(f"visual repair: {e}")
        else:
            _track(report)
            report["visual_repairs"] += 1
            raise self.replace(render_scene.si(job_id, index, fixed, report["attempts"] - 1, report,
                                               visual=report["visual_repairs"]))
    raise self.replace(finalize_scene.si(job_id, index, report))


@app.task(bind=True, name="mathvid.finalize_scene")
def finalize_scene(self, job_id: str, index: int, report: dict):
    """Sync narration onto the best candidate and publish the scene clip."""
    best = report["best"]
    _scene_event(job_id, index, "sync", "running", kept=best["label"])
    scene_dir = _scene_dir(job_id, index)
    raw = storage.get_file(best["raw_key"], scene_dir / "final_raw.mp4")
    audio = None
    if report.get("audio_key"):
        audio = storage.get_file(report["audio_key"],
                                 scene_dir / "audio" / Path(report["audio_key"]).name)
    synced = scene_dir / "scene_av.mp4"
    plan = av.sync_and_mux(raw, audio, synced)
    key = storage.put_file(storage.job_key(job_id, "scenes", f"scene_{index:02d}.mp4"),
                           synced, "video/mp4")
    report.update(ok=True, clip_key=key, actual_s=round(plan.final_s, 2), sync=plan.as_dict(),
                  recovered_after_timeout=best["recovered_after_timeout"], worker=best["worker"],
                  kept=best["label"])
    report["best"] = {k: v for k, v in best.items() if k != "code"}  # keep results small
    _scene_event(job_id, index, "sync", "done", **plan.as_dict())
    return _finish(job_id, report)


@app.task(bind=True, name="mathvid.repair_scene", **LLM_RETRY)
def repair_scene(self, job_id: str, index: int, code: str, error: str, attempt: int, report: dict):
    _scene_event(job_id, index, "repair", "running", attempt=attempt,
                 worker=self.request.hostname)
    llm.drain_usage()
    try:
        fixed = llm.repair_scene_code(code, error)
    except llm.LLMError as e:
        report["errors"].append(f"repair: {e}")
        return _finish(job_id, report)
    finally:
        _track(report)
    raise self.replace(render_scene.si(job_id, index, fixed, attempt, report))


def _finish(job_id: str, report: dict) -> dict:
    report["seconds_spent"] = round(time.time() - report.pop("started_at", time.time()), 1)
    usage = llm.summarize_usage(report.get("usage", []))
    if report["ok"]:
        _scene_event(job_id, report["index"], "done", "done", clip_key=report["clip_key"],
                     actual_s=report["actual_s"], attempts=report["attempts"],
                     visual_repairs=report["visual_repairs"],
                     visual_improved=report["visual_improved"], kept=report.get("kept"),
                     seconds=report["seconds_spent"], cost_usd=usage["cost_usd"])
    else:
        _scene_event(job_id, report["index"], "failed", "failed",
                     error=(report["errors"] or ["unknown error"])[-1][-600:],
                     attempts=report["attempts"], seconds=report["seconds_spent"],
                     cost_usd=usage["cost_usd"])
    return report


@app.task(bind=True, name="mathvid.compose")
def compose(self, reports: list[dict], job_id: str, prompt: str, started: float,
            plan_usage: list | None = None, options: dict | None = None):
    reports = sorted(reports, key=lambda r: r["index"])
    ok = [r for r in reports if r["ok"]]
    events.emit(job_id, "job", status="composing", scenes_ok=len(ok))
    calls = list(plan_usage or []) + [c for r in reports for c in r.get("usage", [])]
    for r in reports:
        r["usage"] = llm.summarize_usage(r.get("usage", []))
    metrics = {
        "job_id": job_id,
        "prompt": prompt,
        "options": options or {},
        "usage": llm.summarize_usage(calls),
        "scenes": len(reports),
        "scenes_ok": len(ok),
        "all_scenes_ok": len(ok) == len(reports),
        "first_try_ok": sum(r["attempts"] == 1 for r in ok),
        "wall_clock_s": round(time.time() - started, 1),
        "render_workers": sorted({r.get("worker") for r in ok if r.get("worker")}),
        "reports": reports,
    }
    storage.put_json(storage.job_key(job_id, "metrics.json"), metrics)
    summary = {"cost_usd": metrics["usage"]["cost_usd"], "wall_clock_s": metrics["wall_clock_s"],
               "scenes": len(reports), "scenes_ok": len(ok), "first_try_ok": metrics["first_try_ok"],
               "render_workers": metrics["render_workers"]}
    if not ok:
        events.emit(job_id, "job", status="failed", error="no scene rendered", **summary)
        return {"job_id": job_id, "ok": False, "metrics": metrics}

    tmp = Path(tempfile.mkdtemp(prefix=f"mathvid-{job_id}-"))
    try:
        clips = [storage.get_file(r["clip_key"], tmp / f"scene_{r['index']:02d}.mp4") for r in ok]
        final = render.concat_clips(clips, tmp / "final.mp4")
        key = storage.put_file(storage.job_key(job_id, "final.mp4"), final, "video/mp4")
        board = storage.get_json(storage.job_key(job_id, "storyboard.json"))
        srt_key = storage.put_bytes(storage.job_key(job_id, "subtitles.srt"),
                                    subtitles.build_srt(board, ok).encode(), "application/x-subrip")
    except Exception as e:
        events.emit(job_id, "job", status="failed", error=f"compose: {e}", **summary)
        raise
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    shutil.rmtree(config.WORK_DIR / job_id, ignore_errors=True)  # local scratch; MinIO has everything

    log.info("[%s] composed %d/%d scenes in %.0fs", job_id, len(ok), len(reports),
             metrics["wall_clock_s"])
    events.emit(job_id, "job", status="done", final_key=key, srt_key=srt_key,
                duration_s=round(sum(r["actual_s"] for r in ok), 2), **summary)
    return {"job_id": job_id, "ok": True, "final_key": key,
            "url": storage.presigned_url(key), "metrics": metrics}
