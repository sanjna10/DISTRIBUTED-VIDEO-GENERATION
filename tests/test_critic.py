"""Visual critic: frame selection, decision logic, and the layout probe on real renders."""

import shutil
import subprocess

import pytest

from mathvid import critic, probe, render
from mathvid.critic import Review
from mathvid.schemas import Critique, VisualIssue


def test_frame_times_spread_and_include_end():
    checkpoints = [1.0, 2.0, 3.0, 4.0, 5.0, 6.0, 7.0, 8.0, 9.0, 10.0]
    times = critic.pick_frame_times(checkpoints, duration=12.0, n=6)
    assert len(times) == 6
    assert times == sorted(times)
    assert times[0] == pytest.approx(0.95) and times[-1] >= 9.0


def test_frame_times_without_checkpoints_are_even():
    times = critic.pick_frame_times([], duration=10.0, n=4)
    assert len(times) == 4 and all(0 < t < 10 for t in times)


def test_frame_times_never_past_last_frame():
    times = critic.pick_frame_times([4.99], duration=5.0, n=6)
    assert max(times) <= 5.0 - 0.25


def _issue(severity):
    return VisualIssue(severity=severity, category="geometry", frame=1, description="d", fix="f")


def test_probe_findings_force_revision_even_if_model_passes():
    rev = Review(layout=[{"type": "overlap", "time": 1.0, "a": "x", "b": "y",
                          "overlap_fraction": 0.5}],
                 critique=Critique(issues=[], verdict="pass"), frame_times=[1.0])
    assert rev.needs_revision and rev.score == 2


def test_minor_issues_do_not_trigger_revision():
    rev = Review(critique=Critique(issues=[_issue("minor")] * 3, verdict="pass"), frame_times=[1.0])
    assert not rev.needs_revision and rev.score == 0


def test_blocker_outweighs_majors():
    blocker = Review(critique=Critique(issues=[_issue("blocker")], verdict="revise"))
    majors = Review(critique=Critique(issues=[_issue("major")] * 3, verdict="revise"))
    assert blocker.score > majors.score


def test_critic_failure_still_uses_probe():
    rev = Review(layout=[{"type": "offscreen", "time": 2.0, "object": "T", "beyond_frame_by": 1.0}],
                 critic_error="model refused")
    assert rev.needs_revision
    assert "Layout probe" in rev.feedback()


def _docker_up() -> bool:
    return shutil.which("docker") is not None and \
        subprocess.run(["docker", "info"], capture_output=True).returncode == 0


SCENE_WITH_PROBLEMS = '''from manim import *

class GeneratedScene(Scene):
    def construct(self):
        eq = MathTex(r"a^2 + b^2 = c^2").move_to(ORIGIN)
        label = MathTex(r"\\alpha").move_to(eq.get_center() + RIGHT * 0.2)
        far = Text("cut off").move_to(RIGHT * 7.5)
        self.play(Write(eq), FadeIn(label), run_time=1)
        self.play(FadeIn(far), run_time=0.5)
        self.wait(0.5)
'''

CLEAN_SCENE = '''from manim import *

class GeneratedScene(Scene):
    def construct(self):
        eq = MathTex(r"a^2 + b^2 = c^2").to_edge(UP)
        label = MathTex(r"\\alpha").to_edge(DOWN)
        self.play(Write(eq), FadeIn(label), run_time=1)
        self.wait(0.5)
'''


@pytest.mark.skipif(not _docker_up(), reason="docker not running")
def test_probe_detects_overlap_and_offscreen(tmp_path):
    f = tmp_path / "bad.py"
    f.write_text(SCENE_WITH_PROBLEMS)
    result = render.render_scene(f, tmp_path / "media")
    assert result.ok, result.error
    issues = probe.read_report(tmp_path / "media")
    kinds = {i["type"] for i in issues}
    assert kinds == {"overlap", "offscreen"}, issues
    # one per self.play and per self.wait (manim implements wait as a play)
    assert len(probe.read_checkpoints(tmp_path / "media")) == 3


@pytest.mark.skipif(not _docker_up(), reason="docker not running")
def test_probe_quiet_on_clean_scene(tmp_path):
    f = tmp_path / "clean.py"
    f.write_text(CLEAN_SCENE)
    result = render.render_scene(f, tmp_path / "media")
    assert result.ok, result.error
    assert probe.read_report(tmp_path / "media") == []
