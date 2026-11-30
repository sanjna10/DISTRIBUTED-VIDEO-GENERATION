"""Prompt -> storyboard -> per-scene code -> render (with repair) -> final MP4.

Step 1 runs everything sequentially in one process. Later steps turn
`produce_scene` into Celery tasks without changing what it does.
"""

import json
import time
import uuid
from dataclasses import asdict, dataclass, field
from pathlib import Path

from . import av, config, critic, llm, render, tts
from .schemas import Storyboard


@dataclass
class SceneReport:
    index: int
    attempts: int = 0
    validator_rejections: int = 0
    recovered_after_timeout: bool = False
    ok: bool = False
    errors: list[str] = field(default_factory=list)
    target_s: float = 0.0
    actual_s: float = 0.0
    seconds_spent: float = 0.0
    tts_provider: str = ""
    tts_error: str = ""
    speech_s: float = 0.0
    sync: dict = field(default_factory=dict)
    visual_repairs: int = 0
    visual_improved: bool = False
    reviews: list[dict] = field(default_factory=list)


def visual_pass(scene, code: str, video: Path, media_dir: Path, scene_dir: Path,
                report: "SceneReport") -> Path:
    """Review the render; if it needs it, repair once and keep whichever version scores better.

    A visual repair can never make the scene worse: if the repaired code fails to render
    or reviews no better, the original render is kept. The repaired render is reviewed
    from scratch, without being told what was fixed: a judge shown the fix list anchors
    on it and misses new errors the fix introduced (measured: 6/6 wrong picks, Haiku and
    Sonnet, on a repair that turned three angle wedges into three 180-degree arcs).
    """
    if not config.CRITIC_ENABLED:
        return video
    rev = critic.review(scene, video, media_dir, scene_dir / "review_0")
    report.reviews.append(rev.summary())
    best = video
    for n in range(1, config.MAX_VISUAL_REPAIRS + 1):
        if not rev.needs_revision:
            break
        try:
            code = llm.visual_repair_code(code, rev.feedback())
        except llm.LLMError as e:
            report.errors.append(f"visual repair: {e}")
            break
        report.visual_repairs += 1
        scene_file = scene_dir / f"visual_{n}.py"
        scene_file.write_text(code)
        media = scene_dir / f"media_visual_{n}"
        result = render.render_scene(scene_file, media)
        if not result.ok:
            report.errors.append(f"visual repair render: {result.error[-500:]}")
            break
        new_rev = critic.review(scene, result.video, media, scene_dir / f"review_{n}")
        report.reviews.append(new_rev.summary())
        if new_rev.score >= rev.score:
            break  # not better: keep the original
        best, rev = result.video, new_rev
        report.visual_improved = True
    return best


def target_duration(narration: str) -> float:
    """Fallback scene length when there is no audio to measure."""
    return max(4.0, len(narration.split()) / config.WORDS_PER_SECOND)


def narrate(narration: str, out_dir: Path, report: SceneReport | dict) -> Path | None:
    """Synthesize narration first, so the measured speech length drives the scene length.

    A TTS failure degrades to a silent scene sized from the word count, rather than
    failing the scene.
    """
    set_ = report.__setitem__ if isinstance(report, dict) else report.__setattr__
    set_("tts_provider", tts.provider())
    try:
        audio = tts.synthesize(narration, out_dir)
    except tts.TTSError as e:
        set_("tts_error", str(e))
        audio = None
    if audio:
        speech_s = av.duration(audio)
        set_("speech_s", round(speech_s, 2))
        set_("target_s", round(config.AUDIO_LEAD_S + speech_s + config.AUDIO_TAIL_S, 2))
    else:
        set_("target_s", target_duration(narration))
    return audio


def produce_scene(board: Storyboard, index: int, job_dir: Path) -> tuple[Path | None, SceneReport]:
    started = time.monotonic()
    report = SceneReport(index=index)
    scene_dir = job_dir / f"scene_{index:02d}"
    scene_dir.mkdir(parents=True, exist_ok=True)

    audio = narrate(board.scenes[index].narration, scene_dir / "audio", report)

    try:
        code = llm.write_scene_code(board, index, report.target_s)
    except llm.LLMError as e:
        report.errors.append(f"codegen: {e}")
        report.seconds_spent = time.monotonic() - started
        return None, report

    for attempt in range(config.MAX_REPAIRS + 1):
        report.attempts = attempt + 1
        scene_file = scene_dir / f"attempt_{attempt}.py"
        scene_file.write_text(code)

        result = render.render_scene(scene_file, scene_dir / "media")
        if result.ok:
            video = visual_pass(board.scenes[index], code, result.video, scene_dir / "media",
                                scene_dir, report)
            synced = scene_dir / "scene_av.mp4"
            plan = av.sync_and_mux(video, audio, synced)
            report.ok = True
            report.recovered_after_timeout = result.recovered_after_timeout
            report.sync = plan.as_dict()
            report.actual_s = round(plan.final_s, 2)
            report.seconds_spent = time.monotonic() - started
            return synced, report

        report.errors.append(result.error)
        report.validator_rejections += result.rejected
        if attempt < config.MAX_REPAIRS:
            try:
                code = llm.repair_scene_code(code, result.error)
            except llm.LLMError as e:
                report.errors.append(f"repair: {e}")
                break

    report.seconds_spent = time.monotonic() - started
    return None, report


def make_video(prompt: str, log=print) -> Path:
    job_id = uuid.uuid4().hex[:8]
    job_dir = config.OUTPUT_DIR / job_id
    job_dir.mkdir(parents=True, exist_ok=True)
    started = time.monotonic()

    log(f"[{job_id}] planning storyboard...")
    board = llm.plan_storyboard(prompt)
    (job_dir / "storyboard.json").write_text(board.model_dump_json(indent=2))
    log(f"[{job_id}] {len(board.scenes)} scenes: " + " | ".join(s.title for s in board.scenes))

    clips, reports = [], []
    for i in range(len(board.scenes)):
        log(f"[{job_id}] scene {i + 1}/{len(board.scenes)}: generating + rendering...")
        clip, report = produce_scene(board, i, job_dir)
        reports.append(report)
        status = "ok" if report.ok else "FAILED"
        log(f"[{job_id}]   {status} after {report.attempts} attempt(s), {report.seconds_spent:.0f}s")
        if clip:
            clips.append(clip)

    metrics = {
        "job_id": job_id,
        "prompt": prompt,
        "scenes": len(board.scenes),
        "scenes_ok": sum(r.ok for r in reports),
        "first_try_ok": sum(r.ok and r.attempts == 1 for r in reports),
        "wall_clock_s": round(time.monotonic() - started, 1),
        "reports": [asdict(r) for r in reports],
    }
    (job_dir / "metrics.json").write_text(json.dumps(metrics, indent=2))

    if not clips:
        raise RuntimeError(f"every scene failed; see {job_dir / 'metrics.json'}")

    final = render.concat_clips(clips, job_dir / "final.mp4")
    log(f"[{job_id}] done in {metrics['wall_clock_s']}s -> {final}")
    return final
