"""Audio/video sync: make each scene's animation and narration end together.

The code generator is told the real speech length, so renders usually land
within a few percent. The remaining drift is absorbed here:

  retime     |mismatch| <= MAX_RETIME: speed the *video* up or down (setpts) to match exactly.
  freeze     video too short: hold the last frame (tpad) until the narration ends.
  pad_audio  video too long: let the animation finish after the narration (silence).

The voice is never time-stretched; changing speech speed is audible, small video
speed changes are not.
"""

import json
import subprocess
from dataclasses import asdict, dataclass
from pathlib import Path

from . import config

SAMPLE_RATE = 44100


@dataclass
class SyncPlan:
    method: str          # retime | freeze | pad_audio | silent
    video_s: float       # rendered animation length
    speech_s: float      # narration length (0 when silent)
    final_s: float       # length of the synced clip
    factor: float = 1.0  # setpts multiplier for retime (>1 slows the video down)

    def as_dict(self) -> dict:
        return asdict(self)


def plan_sync(video_s: float, speech_s: float | None, lead_s: float = None,
              tail_s: float = None, max_retime: float = None) -> SyncPlan:
    lead_s = config.AUDIO_LEAD_S if lead_s is None else lead_s
    tail_s = config.AUDIO_TAIL_S if tail_s is None else tail_s
    max_retime = config.MAX_RETIME if max_retime is None else max_retime

    if not speech_s:
        return SyncPlan("silent", video_s, 0.0, video_s)
    wanted = lead_s + speech_s + tail_s
    factor = wanted / video_s
    if abs(factor - 1) <= max_retime:
        return SyncPlan("retime", video_s, speech_s, wanted, round(factor, 4))
    if video_s < wanted:
        return SyncPlan("freeze", video_s, speech_s, wanted)
    return SyncPlan("pad_audio", video_s, speech_s, video_s)


def probe(path: Path) -> dict:
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration:stream=codec_type,r_frame_rate",
         "-of", "json", str(path)],
        capture_output=True, text=True, check=True,
    )
    return json.loads(out.stdout)


def duration(path: Path) -> float:
    return float(probe(path)["format"]["duration"])


def frame_rate(path: Path) -> str:
    for s in probe(path)["streams"]:
        if s["codec_type"] == "video":
            return s["r_frame_rate"]
    raise ValueError(f"{path} has no video stream")


def sync_and_mux(video: Path, audio: Path | None, out: Path) -> SyncPlan:
    """Write `out`: the scene video with narration, both exactly plan.final_s long.

    Every clip gets the same codecs and audio layout (H.264 + AAC 44.1 kHz stereo,
    even when silent) so the final concat can stream-copy without re-encoding.
    """
    video_s = duration(video)
    speech_s = duration(audio) if audio else None
    plan = plan_sync(video_s, speech_s)
    fps = frame_rate(video)

    vf = {"retime": f"setpts={plan.factor}*PTS,fps={fps}",
          "freeze": f"tpad=stop_mode=clone:stop_duration={plan.final_s - video_s:.3f}"}.get(plan.method, "null")

    if audio:
        lead_ms = int(config.AUDIO_LEAD_S * 1000)
        af = (f"aformat=sample_rates={SAMPLE_RATE}:channel_layouts=stereo,"
              f"adelay={lead_ms}:all=1,apad")
        inputs = ["-i", str(video), "-i", str(audio)]
    else:
        af = "anull"
        inputs = ["-i", str(video), "-f", "lavfi", "-i",
                  f"anullsrc=r={SAMPLE_RATE}:cl=stereo"]

    subprocess.run(
        ["ffmpeg", "-y", "-loglevel", "error", *inputs,
         "-filter_complex", f"[0:v]{vf}[v];[1:a]{af}[a]",
         "-map", "[v]", "-map", "[a]", "-t", f"{plan.final_s:.3f}",
         "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-pix_fmt", "yuv420p",
         "-c:a", "aac", "-b:a", "160k", "-ar", str(SAMPLE_RATE), "-ac", "2",
         str(out)],
        check=True,
    )
    return plan
