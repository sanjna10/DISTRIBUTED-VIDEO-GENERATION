"""SubRip subtitles for the final video, built from the narration and measured scene timings.

Each scene's speech starts AUDIO_LEAD_S into its clip and lasts speech_s; its sentences
are spread across that window in proportion to their length.
"""

import re

from . import config

_SENTENCE = re.compile(r"(?<=[.!?])\s+")


def _ts(seconds: float) -> str:
    ms = int(round(seconds * 1000))
    h, ms = divmod(ms, 3_600_000)
    m, ms = divmod(ms, 60_000)
    s, ms = divmod(ms, 1000)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def cues(board: dict, ok_reports: list[dict]) -> list[tuple[float, float, str]]:
    """(start, end, text) for every sentence, in video time. ok_reports in published order."""
    out, offset = [], 0.0
    for r in ok_reports:
        narration = board["scenes"][r["index"]]["narration"].strip()
        clip_s = r["actual_s"]
        if r.get("speech_s"):
            start, length = offset + config.AUDIO_LEAD_S, r["speech_s"]
        else:  # silent scene: spread the text over the clip
            start, length = offset, clip_s
        sentences = [s for s in _SENTENCE.split(narration) if s]
        total = sum(len(s) for s in sentences) or 1
        t = start
        for sentence in sentences:
            dur = length * len(sentence) / total
            out.append((t, t + dur, sentence))
            t += dur
        offset += clip_s
    return out


def build_srt(board: dict, ok_reports: list[dict]) -> str:
    blocks = [f"{i}\n{_ts(a)} --> {_ts(b)}\n{text}\n"
              for i, (a, b, text) in enumerate(cues(board, ok_reports), start=1)]
    return "\n".join(blocks)
