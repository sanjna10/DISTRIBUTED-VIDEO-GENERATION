"""Distributed pipeline as Celery tasks.

    start_job (llm)
      └─ chord( [tts_scene_i (tts) -> generate_scene_i (llm) -> render_scene_i (render)
                 <-> repair_scene_i (llm)] for each scene )
           └─ compose (compose)

render_scene also syncs narration to the animation (av.py) before uploading the clip.

The repair loop hops between queues with `self.replace()`: each task replaces
itself with the next step, so the chord keeps waiting on the same slot until
that scene either renders or runs out of repairs. Every scene task returns a
SceneReport dict; compose gets the list of all of them.
"""

import shutil
import tempfile
import time
from dataclasses import asdict
from pathlib import Path

import anthropic
from celery import chord
from celery.utils.log import get_task_logger

from . import av, config, llm, render, storage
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


@app.task(bind=True, name="mathvid.start_job", **LLM_RETRY)
def start_job(self, job_id: str, prompt: str):
    started = time.time()
    board = llm.plan_storyboard(prompt)
    storage.put_json(storage.job_key(job_id, "storyboard.json"), board.model_dump())
    log.info("[%s] %d scenes planned", job_id, len(board.scenes))

    header = [tts_scene.si(job_id, i, board.model_dump())
              for i in range(len(board.scenes))]
    # The chord callback inherits this task's id, so AsyncResult(job) resolves to compose's result.
    raise self.replace(chord(header, compose.s(job_id, prompt, started)))


@app.task(bind=True, name="mathvid.tts_scene", autoretry_for=(OSError,), retry_backoff=True,
          max_retries=3)
def tts_scene(self, job_id: str, index: int, board: dict):
    """Narrate first: the measured speech length becomes the scene's target duration."""
    report = asdict(SceneReport(index=index)) | {"started_at": time.time(), "audio_key": None}
    work = _scene_dir(job_id, index) / "audio"
    audio = narrate(board["scenes"][index]["narration"], work, report)
    if audio:
        report["audio_key"] = storage.put_file(
            storage.job_key(job_id, "audio", f"scene_{index:02d}{audio.suffix}"), audio)
    raise self.replace(generate_scene.si(job_id, index, board, report))


@app.task(bind=True, name="mathvid.generate_scene", **LLM_RETRY)
def generate_scene(self, job_id: str, index: int, board: dict, report: dict):
    board_obj = Storyboard(**board)
    try:
        code = llm.write_scene_code(board_obj, index, report["target_s"])
    except llm.LLMError as e:
        report["errors"].append(f"codegen: {e}")
        return _finish(report)
    raise self.replace(render_scene.si(job_id, index, code, 0, report))


@app.task(bind=True, name="mathvid.render_scene")
def render_scene(self, job_id: str, index: int, code: str, attempt: int, report: dict):
    scene_dir = _scene_dir(job_id, index)
    scene_dir.mkdir(parents=True, exist_ok=True)
    scene_file = scene_dir / f"attempt_{attempt}.py"
    scene_file.write_text(code)

    # Idempotent on redelivery (acks_late): the deterministic container name lets the
    # sandbox kill an orphaned render from a dead worker, and the output dir starts empty.
    media_dir = scene_dir / f"media_{attempt}"
    shutil.rmtree(media_dir, ignore_errors=True)
    container = f"mathvid-{job_id}-s{index:02d}-a{attempt}"
    result = render.render_scene(scene_file, media_dir, container_name=container)
    report["attempts"] = attempt + 1
    storage.put_text(storage.job_key(job_id, "code", f"scene_{index:02d}_attempt_{attempt}.py"),
                     scene_file.read_text())

    if result.ok:
        audio = None
        if report.get("audio_key"):
            audio = storage.get_file(report["audio_key"],
                                     scene_dir / "audio" / Path(report["audio_key"]).name)
        synced = scene_dir / f"scene_av_{attempt}.mp4"
        plan = av.sync_and_mux(result.video, audio, synced)
        key = storage.put_file(storage.job_key(job_id, "scenes", f"scene_{index:02d}.mp4"),
                               synced, "video/mp4")
        report.update(ok=True, clip_key=key, actual_s=round(plan.final_s, 2), sync=plan.as_dict(),
                      recovered_after_timeout=result.recovered_after_timeout,
                      worker=self.request.hostname)
        return _finish(report)

    report["errors"].append(result.error)
    report["validator_rejections"] += int(result.rejected)
    if attempt < config.MAX_REPAIRS:
        raise self.replace(repair_scene.si(job_id, index, code, result.error, attempt + 1, report))
    return _finish(report)


@app.task(bind=True, name="mathvid.repair_scene", **LLM_RETRY)
def repair_scene(self, job_id: str, index: int, code: str, error: str, attempt: int, report: dict):
    try:
        fixed = llm.repair_scene_code(code, error)
    except llm.LLMError as e:
        report["errors"].append(f"repair: {e}")
        return _finish(report)
    raise self.replace(render_scene.si(job_id, index, fixed, attempt, report))


def _finish(report: dict) -> dict:
    report["seconds_spent"] = round(time.time() - report.pop("started_at", time.time()), 1)
    return report


@app.task(bind=True, name="mathvid.compose")
def compose(self, reports: list[dict], job_id: str, prompt: str, started: float):
    reports = sorted(reports, key=lambda r: r["index"])
    ok = [r for r in reports if r["ok"]]
    metrics = {
        "job_id": job_id,
        "prompt": prompt,
        "scenes": len(reports),
        "scenes_ok": len(ok),
        "first_try_ok": sum(r["attempts"] == 1 for r in ok),
        "wall_clock_s": round(time.time() - started, 1),
        "render_workers": sorted({r.get("worker") for r in ok if r.get("worker")}),
        "reports": reports,
    }
    storage.put_json(storage.job_key(job_id, "metrics.json"), metrics)
    if not ok:
        return {"job_id": job_id, "ok": False, "metrics": metrics}

    tmp = Path(tempfile.mkdtemp(prefix=f"mathvid-{job_id}-"))
    try:
        clips = [storage.get_file(r["clip_key"], tmp / f"scene_{r['index']:02d}.mp4") for r in ok]
        final = render.concat_clips(clips, tmp / "final.mp4")
        key = storage.put_file(storage.job_key(job_id, "final.mp4"), final, "video/mp4")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    shutil.rmtree(config.WORK_DIR / job_id, ignore_errors=True)  # local scratch; MinIO has everything

    log.info("[%s] composed %d/%d scenes in %.0fs", job_id, len(ok), len(reports),
             metrics["wall_clock_s"])
    return {"job_id": job_id, "ok": True, "final_key": key,
            "url": storage.presigned_url(key), "metrics": metrics}
