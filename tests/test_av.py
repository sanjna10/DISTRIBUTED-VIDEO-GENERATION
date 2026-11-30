"""Audio/video sync: decision logic plus real FFmpeg runs on synthetic media."""

import subprocess

import pytest

from mathvid import av, render


@pytest.mark.parametrize("video_s, speech_s, method", [
    (10.0, 9.1, "retime"),     # wanted 10.0 (0.3 + 9.1 + 0.6)
    (10.0, 9.9, "retime"),     # wanted 10.8, +8%
    (10.0, 8.5, "retime"),     # wanted 9.4, -6%
    (10.0, 12.0, "freeze"),    # wanted 12.9, +29%: never speed the voice up
    (10.0, 6.0, "pad_audio"),  # wanted 6.9, -31%: animation runs past the voice
    (10.0, None, "silent"),
])
def test_plan_method(video_s, speech_s, method):
    plan = av.plan_sync(video_s, speech_s, lead_s=0.3, tail_s=0.6, max_retime=0.10)
    assert plan.method == method
    if speech_s:
        # The voice always fits entirely inside the clip, with its lead and tail.
        assert plan.final_s >= 0.3 + speech_s + 0.6 - 1e-9


def test_retime_hits_target_exactly():
    plan = av.plan_sync(10.0, 9.9, lead_s=0.3, tail_s=0.6, max_retime=0.10)
    assert plan.final_s == pytest.approx(10.8)
    assert plan.factor == pytest.approx(1.08)


def _make_video(path, seconds, fps=15):
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i",
                    f"testsrc=size=320x240:rate={fps}:duration={seconds}",
                    "-c:v", "libx264", "-pix_fmt", "yuv420p", str(path)], check=True)
    return path


def _make_audio(path, seconds):
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i",
                    f"sine=frequency=440:duration={seconds}", str(path)], check=True)
    return path


@pytest.mark.parametrize("video_s, speech_s, method", [
    (6.0, 5.5, "retime"),
    (4.0, 6.0, "freeze"),
    (8.0, 3.0, "pad_audio"),
    (5.0, None, "silent"),
])
def test_sync_and_mux_output(tmp_path, video_s, speech_s, method):
    video = _make_video(tmp_path / "v.mp4", video_s)
    audio = _make_audio(tmp_path / "a.wav", speech_s) if speech_s else None
    out = tmp_path / "out.mp4"

    plan = av.sync_and_mux(video, audio, out)

    assert plan.method == method
    info = av.probe(out)
    kinds = sorted(s["codec_type"] for s in info["streams"])
    assert kinds == ["audio", "video"]           # silent scenes get a silent track too
    assert av.duration(out) == pytest.approx(plan.final_s, abs=0.15)
    assert av.frame_rate(out) == "15/1"           # retime keeps the frame rate


def test_synced_clips_concat_without_reencode(tmp_path):
    clips = []
    for i, (v, a) in enumerate([(6.0, 5.5), (4.0, None), (3.0, 4.0)]):
        video = _make_video(tmp_path / f"v{i}.mp4", v)
        audio = _make_audio(tmp_path / f"a{i}.wav", a) if a else None
        out = tmp_path / f"c{i}.mp4"
        av.sync_and_mux(video, audio, out)
        clips.append(out)
    final = render.concat_clips(clips, tmp_path / "final.mp4")
    expected = sum(av.duration(c) for c in clips)
    assert av.duration(final) == pytest.approx(expected, abs=0.3)
    assert sorted(s["codec_type"] for s in av.probe(final)["streams"]) == ["audio", "video"]


def test_subtitles_follow_scene_timing():
    from mathvid import subtitles
    board = {"scenes": [{"narration": "First idea. Second idea!"},
                        {"narration": "A silent scene."},
                        {"narration": "Last point."}]}
    reports = [{"index": 0, "actual_s": 10.0, "speech_s": 8.0},
               {"index": 1, "actual_s": 5.0, "speech_s": 0.0},
               {"index": 2, "actual_s": 6.0, "speech_s": 4.0}]
    cues = subtitles.cues(board, reports)
    assert [c[2] for c in cues] == ["First idea.", "Second idea!", "A silent scene.", "Last point."]
    assert cues[0][0] == pytest.approx(0.3)                 # after the audio lead-in
    assert cues[1][1] == pytest.approx(8.3)                 # scene 1 speech ends at lead + 8s
    assert cues[2][0] == pytest.approx(10.0) and cues[2][1] == pytest.approx(15.0)
    assert cues[3][0] == pytest.approx(15.3)                # third clip starts at 15s
    srt = subtitles.build_srt(board, reports)
    assert srt.startswith("1\n00:00:00,300 --> ")
