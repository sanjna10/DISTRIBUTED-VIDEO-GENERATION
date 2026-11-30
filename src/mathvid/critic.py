"""Visual critic: review a rendered scene and decide whether it needs a visual repair.

Two signals:
  layout probe  exact overlaps / off-screen objects from Manim bounding boxes (probe.py)
  vision model  keyframes + plan -> wrong math, wrong geometry, unreadable, plan mismatch

Frames are taken at the end of animations (probe checkpoints), when the picture is
settled, and tiled into one numbered contact sheet so a single image covers the scene.
"""

import io
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

from PIL import Image, ImageDraw

from . import av, config, llm, probe, prompts
from .schemas import Critique, Scene

FRAME_WIDTH = 640
SHEET_COLUMNS = 3


@dataclass
class Review:
    layout: list[dict] = field(default_factory=list)
    critique: Critique | None = None
    frame_times: list[float] = field(default_factory=list)
    critic_error: str = ""

    @property
    def blocking(self) -> list:
        return [i for i in (self.critique.issues if self.critique else [])
                if i.severity in ("blocker", "major")]

    @property
    def needs_revision(self) -> bool:
        # Probe findings are ground truth even if the vision model missed them.
        return bool(self.layout) or bool(self.blocking)

    @property
    def score(self) -> int:
        """Lower is better; used to keep the better of the original and the repaired render."""
        issues = self.critique.issues if self.critique else []
        return (10 * sum(i.severity == "blocker" for i in issues)
                + 3 * sum(i.severity == "major" for i in issues)
                + 2 * len(self.layout))

    def feedback(self) -> str:
        parts = []
        if self.layout:
            parts.append("Layout probe (exact bounding boxes):\n" + probe.describe(self.layout))
        if self.blocking:
            parts.append("Visual review:\n" + "\n".join(
                f"- [{i.severity}/{i.category}] frame {i.frame} "
                f"(t={self.frame_times[i.frame - 1]:.1f}s): {i.description} Fix: {i.fix}"
                if 0 < i.frame <= len(self.frame_times) else
                f"- [{i.severity}/{i.category}] {i.description} Fix: {i.fix}"
                for i in self.blocking))
        return "\n\n".join(parts)

    def summary(self) -> dict:
        issues = self.critique.issues if self.critique else []
        return {
            "score": self.score,
            "needs_revision": self.needs_revision,
            "layout_issues": len(self.layout),
            "blockers": sum(i.severity == "blocker" for i in issues),
            "majors": sum(i.severity == "major" for i in issues),
            "minors": sum(i.severity == "minor" for i in issues),
            "issues": [i.model_dump() for i in issues],
            "layout": self.layout,
            "critic_error": self.critic_error,
        }


def pick_frame_times(checkpoints: list[float], duration: float, n: int) -> list[float]:
    """Up to n settled moments, spread across the scene; always include the final state."""
    end = max(0.0, duration - 0.25)  # the last frame starts up to 1/fps before the end
    times = sorted({min(max(0.0, t - 0.05), end) for t in checkpoints}) or \
        [duration * (i + 1) / (n + 1) for i in range(n)]
    need_end = times[-1] < end - 0.5
    slots = n - 1 if need_end else n  # reserve a slot for the final state
    if len(times) > slots:
        step = (len(times) - 1) / (slots - 1) if slots > 1 else 0
        times = [times[round(i * step)] for i in range(slots)]
    return times + [end] if need_end else times


def contact_sheet(video: Path, times: list[float], out: Path) -> bytes:
    """Tile frames into one numbered PNG. `times` is trimmed in place to frames that exist."""
    frames, kept = [], []
    for t in times:
        png = out.parent / f"frame_{len(frames) + 1:02d}.png"
        png.unlink(missing_ok=True)
        subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-ss", f"{t:.3f}", "-i", str(video),
                        "-frames:v", "1", "-vf", f"scale={FRAME_WIDTH}:-2", str(png)], check=True)
        if png.exists():
            frames.append(Image.open(png).convert("RGB"))
            kept.append(t)
    if not frames:
        raise RuntimeError(f"could not extract any frames from {video}")
    times[:] = kept
    w, h = frames[0].size
    rows = (len(frames) + SHEET_COLUMNS - 1) // SHEET_COLUMNS
    sheet = Image.new("RGB", (w * min(len(frames), SHEET_COLUMNS), h * rows), (40, 40, 40))
    for i, f in enumerate(frames):
        x, y = (i % SHEET_COLUMNS) * w, (i // SHEET_COLUMNS) * h
        sheet.paste(f, (x, y))
        draw = ImageDraw.Draw(sheet)
        draw.rectangle([x, y, x + 34, y + 24], fill=(255, 255, 255))
        draw.text((x + 8, y + 5), str(i + 1), fill=(0, 0, 0))
        draw.rectangle([x, y, x + w - 1, y + h - 1], outline=(90, 90, 90))
    buf = io.BytesIO()
    sheet.save(buf, format="PNG")
    out.write_bytes(buf.getvalue())
    return buf.getvalue()


def prepare(video: Path, media_dir: Path, work_dir: Path) -> tuple[bytes, list[float], list[dict]]:
    """CPU half (runs where the video is): contact sheet, frame times, probe findings."""
    work_dir.mkdir(parents=True, exist_ok=True)
    layout = probe.read_report(media_dir)
    times = pick_frame_times(probe.read_checkpoints(media_dir), av.duration(video),
                             config.CRITIC_FRAMES)
    sheet = contact_sheet(video, times, work_dir / "sheet.png")
    return sheet, times, layout


def judge(scene: Scene, sheet: bytes, frame_times: list[float], layout: list[dict]) -> Review:
    """LLM half (runs on the llm queue in distributed mode)."""
    result = Review(layout=layout, frame_times=frame_times)
    text = prompts.critic_user(scene.title, scene.narration, scene.visual_plan,
                               frame_times, probe.describe(layout))
    try:
        result.critique = llm.critique_frames(sheet, text)
    except llm.LLMError as e:
        # The probe alone can still drive a repair if the vision call fails.
        result.critic_error = str(e)
    return result


def review(scene: Scene, video: Path, media_dir: Path, work_dir: Path) -> Review:
    return judge(scene, *prepare(video, media_dir, work_dir))
