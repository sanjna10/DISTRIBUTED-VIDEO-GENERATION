"""Render one Manim scene file to MP4, and stitch clips together with FFmpeg."""

import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

from . import config, probe, sandbox, validator

SCENE_CLASS = "GeneratedScene"
ERROR_TAIL_CHARS = 3000


@dataclass
class RenderResult:
    ok: bool
    video: Path | None
    error: str
    rejected: bool = False  # True when the static validator blocked it before running
    recovered_after_timeout: bool = False  # video was complete; only process exit hung


def render_scene(scene_file: Path, media_dir: Path, container_name: str | None = None) -> RenderResult:
    # Layer 1: static validation. Rejected code never runs; its violations go to the repair loop.
    source = scene_file.read_text()
    check = validator.validate(source)
    if not check.ok:
        return RenderResult(False, None, check.report(), rejected=True)
    scene_file.write_text(probe.instrument(validator.harden(source)))

    # Layer 2: execution, sandboxed by default.
    try:
        if config.SANDBOX == "docker":
            proc = sandbox.run_in_sandbox(scene_file, media_dir, config.RENDER_TIMEOUT,
                                          container_name)
        else:
            cmd = [
                sys.executable, "-m", "manim", "render",
                f"-q{config.QUALITY}", "--disable_caching",
                "--media_dir", str(media_dir),
                str(scene_file), SCENE_CLASS,
            ]
            proc = subprocess.run(cmd, capture_output=True, text=True,
                                  timeout=config.RENDER_TIMEOUT)
    except subprocess.TimeoutExpired as e:
        # A hang on exit after the video was fully written is an infrastructure problem,
        # not a code bug: keep the video instead of sending working code to an LLM repair.
        video = _final_video(scene_file, media_dir)
        if video and _is_valid_video(video):
            return RenderResult(True, video, "", recovered_after_timeout=True)
        partial = e.stderr.decode(errors="replace") if isinstance(e.stderr, bytes) else (e.stderr or "")
        return RenderResult(False, None, f"render timed out after {config.RENDER_TIMEOUT}s. "
                                         f"Output so far:\n{partial[-ERROR_TAIL_CHARS:]}")

    if proc.returncode != 0:
        return RenderResult(False, None, (proc.stderr or proc.stdout)[-ERROR_TAIL_CHARS:])

    video = _final_video(scene_file, media_dir)
    if not video:
        return RenderResult(False, None, "manim exited 0 but produced no video")
    return RenderResult(True, video, "")


def _final_video(scene_file: Path, media_dir: Path) -> Path | None:
    videos = sorted((media_dir / "videos" / scene_file.stem).rglob(f"{SCENE_CLASS}.mp4"))
    videos = [v for v in videos if "partial_movie_files" not in v.parts]
    return videos[0] if videos else None


def _is_valid_video(video: Path) -> bool:
    try:
        return duration_of(video) > 0
    except (subprocess.CalledProcessError, ValueError):
        return False


def concat_clips(clips: list[Path], out: Path) -> Path:
    list_file = out.with_suffix(".txt")
    list_file.write_text("".join(f"file '{c.resolve()}'\n" for c in clips))
    subprocess.run(
        ["ffmpeg", "-y", "-loglevel", "error", "-f", "concat", "-safe", "0",
         "-i", str(list_file), "-c", "copy", str(out)],
        check=True,
    )
    return out


def duration_of(video: Path) -> float:
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration",
         "-of", "default=noprint_wrappers=1:nokey=1", str(video)],
        capture_output=True, text=True, check=True,
    )
    return float(out.stdout.strip())
