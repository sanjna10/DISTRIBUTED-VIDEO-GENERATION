"""TheoremExplainBench-style evaluation of a finished video (Ku et al., arXiv 2502.19400).

Five dimensions, overall = geometric mean (as in the paper):
  accuracy_depth, logical_flow   text judge on the SRT transcript, 0-1
  visual_relevance, element_layout   keyframes with the line being spoken, 1-5 -> /5
  visual_consistency   filmstrips of consecutive frames per ~10 s chunk, 1-5 -> /5

Differences from the paper, so numbers are comparable in method but not identical:
the judge is Claude (the paper used GPT-4o and Gemini 2.0 Flash for video chunks),
chunks are shown as filmstrips because the judge takes images not video, and the paper
does not state its 1-5 -> 0-1 mapping (score/5 is used here).
"""

import io
import math
import subprocess
from pathlib import Path

from PIL import Image
from pydantic import BaseModel, Field

from . import av, config, critic, llm, subtitles

JUDGE_MODEL = config.JUDGE_MODEL
MAX_KEYFRAMES = 12
CHUNK_S = 10.0
FRAMES_PER_CHUNK = 4


class TextScores(BaseModel):
    accuracy_depth: float = Field(description="0 to 1")
    logical_flow: float = Field(description="0 to 1")
    rationale: str


class FrameScore(BaseModel):
    frame: int
    visual_relevance: int = Field(description="1 to 5")
    element_layout: int = Field(description="1 to 5")


class KeyframeScores(BaseModel):
    frames: list[FrameScore]


class ChunkScore(BaseModel):
    chunk: int
    visual_consistency: int = Field(description="1 to 5")


class ConsistencyScores(BaseModel):
    chunks: list[ChunkScore]


TEXT_SYSTEM = """\
You evaluate the transcript of an educational video that explains a theorem.
Score two dimensions from 0 to 1 (decimals allowed):
- accuracy_depth: is everything stated correct, and does it explain the theorem in enough
  depth for the target level (statement, intuition, why it holds, an example or application)?
  Factual errors weigh heavily; shallow but correct explanations score in the middle.
- logical_flow: does the explanation build step by step, each idea following from the last,
  without gaps, jumps, or repetition?
Judge only what the transcript says. Be strict and consistent."""

KEYFRAME_SYSTEM = """\
You evaluate frames from an educational animation. Each numbered frame comes with the line
of narration being spoken at that moment. Score every frame from 1 to 5 on:
- visual_relevance: does the frame show what the narration is talking about, in a way that
  helps understanding? (1 = unrelated or empty, 5 = directly illustrates the point)
- element_layout: are elements well placed: nothing overlapping, cut off, crowded or too small,
  with clear visual hierarchy? (1 = badly broken, 5 = clean)
Return one entry per frame."""

CONSISTENCY_SYSTEM = """\
You evaluate the visual consistency of an educational animation. Each image is a filmstrip of
consecutive frames from one chunk of the video, left to right in time. Score every chunk from
1 to 5 on visual_consistency: consistent style, colors, fonts and positions within the chunk;
smooth, coherent transitions; no flicker, jumps, objects popping in and out, or style changes.
Return one entry per chunk."""


def _png(data: bytes) -> dict:
    import base64
    return {"type": "image", "source": {"type": "base64", "media_type": "image/png",
                                        "data": base64.standard_b64encode(data).decode()}}


def _frame(video: Path, t: float, out: Path, width: int) -> Image.Image | None:
    out.unlink(missing_ok=True)
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-ss", f"{t:.3f}", "-i", str(video),
                    "-frames:v", "1", "-vf", f"scale={width}:-2", str(out)], check=True)
    return Image.open(out).convert("RGB") if out.exists() else None


def _clamp(x: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, x))


def text_scores(transcript: str, theorem: str, description: str) -> TextScores:
    user = f"Theorem: {theorem}\nContext: {description}\n\nTranscript (SRT):\n{transcript}"
    s = llm._parse(TEXT_SYSTEM, user, TextScores, model=JUDGE_MODEL)
    s.accuracy_depth, s.logical_flow = _clamp(s.accuracy_depth, 0, 1), _clamp(s.logical_flow, 0, 1)
    return s


def keyframe_scores(video: Path, cues: list, work: Path) -> tuple[float, float]:
    work.mkdir(parents=True, exist_ok=True)
    picks = cues if len(cues) <= MAX_KEYFRAMES else \
        [cues[round(i * (len(cues) - 1) / (MAX_KEYFRAMES - 1))] for i in range(MAX_KEYFRAMES)]
    times = [max(0.0, end - 0.3) for _, end, _ in picks]
    lines = [text for _, _, text in picks]
    sheet = critic.contact_sheet(video, times, work / "keyframes.png")  # trims `times` in place
    numbered = "\n".join(f"{i + 1}: \"{lines[i]}\"" for i in range(len(times)))
    content = [_png(sheet), {"type": "text", "text":
               f"Frames are numbered on the sheet, left to right, top to bottom.\n"
               f"Narration at each frame:\n{numbered}"}]
    s = llm._parse(KEYFRAME_SYSTEM, content, KeyframeScores, model=JUDGE_MODEL)
    vr = [_clamp(f.visual_relevance, 1, 5) for f in s.frames] or [1]
    el = [_clamp(f.element_layout, 1, 5) for f in s.frames] or [1]
    return sum(vr) / len(vr) / 5, sum(el) / len(el) / 5


def consistency_score(video: Path, work: Path) -> float:
    work.mkdir(parents=True, exist_ok=True)
    duration = av.duration(video)
    n_chunks = max(1, math.ceil(duration / CHUNK_S))
    content = []
    for c in range(n_chunks):
        start, end = c * CHUNK_S, min(duration - 0.25, (c + 1) * CHUNK_S)
        frames = [_frame(video, start + (end - start) * (k + 0.5) / FRAMES_PER_CHUNK,
                         work / f"c{c}_{k}.png", 320) for k in range(FRAMES_PER_CHUNK)]
        frames = [f for f in frames if f]
        if not frames:
            continue
        strip = Image.new("RGB", (sum(f.width for f in frames), frames[0].height))
        x = 0
        for f in frames:
            strip.paste(f, (x, 0))
            x += f.width
        buf = io.BytesIO()
        strip.save(buf, format="PNG")
        content += [{"type": "text", "text": f"Chunk {c + 1}:"}, _png(buf.getvalue())]
    content.append({"type": "text", "text": "Score every chunk."})
    s = llm._parse(CONSISTENCY_SYSTEM, content, ConsistencyScores, model=JUDGE_MODEL)
    vals = [_clamp(c.visual_consistency, 1, 5) for c in s.chunks] or [1]
    return sum(vals) / len(vals) / 5


def evaluate(video: Path, board: dict, ok_reports: list[dict], theorem: str, description: str,
             work: Path) -> dict:
    cues = subtitles.cues(board, ok_reports)
    srt = subtitles.build_srt(board, ok_reports)
    llm.drain_usage()
    text = text_scores(srt, theorem, description)
    vr, el = keyframe_scores(video, cues, work / "keyframes")
    vc = consistency_score(video, work / "chunks")
    scores = {"accuracy_depth": text.accuracy_depth, "visual_relevance": vr,
              "logical_flow": text.logical_flow, "element_layout": el, "visual_consistency": vc}
    overall = math.prod(max(v, 1e-6) for v in scores.values()) ** (1 / len(scores))
    return {**{k: round(v, 4) for k, v in scores.items()}, "overall": round(overall, 4),
            "rationale": text.rationale, "judge_usage": llm.summarize_usage(llm.drain_usage())}
