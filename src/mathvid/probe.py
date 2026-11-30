"""Layout probe: trusted code appended to each validated scene before it renders.

After every `self.play(...)` it inspects what is actually on screen, using
Manim's own bounding boxes, and records:
  overlap    two text/equation objects covering each other
  offscreen  an object extending past the visible frame
The findings go to <media_dir>/layout_report.json. This is deterministic and
free, unlike a vision model, so it catches layout bugs exactly; the vision
critic (critic.py) covers what geometry can't (wrong math, wrong diagram).

The probe is added *after* validation, so it may use names the validator forbids
for generated code (config, underscores). It still runs inside the sandbox.
"""

import json
from pathlib import Path

PROBE_MARKER = "# --- mathvid: layout probe (trusted, added after validation) ---"
REPORT_NAME = "layout_report.json"

PROBE_SOURCE = PROBE_MARKER + '''
def _mv_install_probe(scene_cls):
    import json as _json
    from pathlib import Path as _Path
    from manim import config as _cfg, Text, MarkupText, SingleStringMathTex, DecimalNumber

    _TEXT = (Text, MarkupText, SingleStringMathTex, DecimalNumber)
    _issues, _seen, _checkpoints = [], set(), []

    def _visible(m):
        # Containers (MathTex, VGroup) may have opacity 0 themselves while their glyphs are
        # drawn, so judge visibility by the submobjects that actually have points.
        try:
            parts = m.family_members_with_points() or [m]
            return any(p.get_fill_opacity() > 0.05 or
                       (p.get_stroke_opacity() > 0.05 and p.get_stroke_width() > 0)
                       for p in parts)
        except Exception:
            return True

    def _label(m):
        s = getattr(m, "tex_string", None) or getattr(m, "text", None) or type(m).__name__
        return str(s).strip()[:40]

    def _box(m):
        dl, ur = m.get_corner(DL), m.get_corner(UR)
        return float(dl[0]), float(dl[1]), float(ur[0]), float(ur[1])

    def _texts(m, out):
        if isinstance(m, _TEXT):
            if _visible(m) and m.width > 0.01 and m.height > 0.01:
                out.append(m)
            return
        for sub in m.submobjects:
            _texts(sub, out)

    def _check(scene):
        t = round(float(scene.renderer.time), 2)
        _checkpoints.append(t)  # end of an animation: a settled frame worth reviewing
        texts = []
        for m in scene.mobjects:
            _texts(m, texts)
        for i in range(len(texts)):
            a = _box(texts[i])
            for j in range(i + 1, len(texts)):
                b = _box(texts[j])
                w = min(a[2], b[2]) - max(a[0], b[0])
                h = min(a[3], b[3]) - max(a[1], b[1])
                if w <= 0 or h <= 0:
                    continue
                smaller = min((a[2] - a[0]) * (a[3] - a[1]), (b[2] - b[0]) * (b[3] - b[1]))
                frac = (w * h) / smaller if smaller > 0 else 0
                key = ("overlap", _label(texts[i]), _label(texts[j]))
                if frac > 0.2 and key not in _seen:
                    _seen.add(key)
                    _issues.append({"type": "overlap", "time": t, "a": key[1], "b": key[2],
                                    "overlap_fraction": round(frac, 2)})
        if hasattr(scene.camera, "frame"):
            return  # moving camera: the visible region is not the default frame
        hw, hh, margin = _cfg.frame_width / 2, _cfg.frame_height / 2, 0.05
        for m in scene.mobjects:
            if not _visible(m) or m.width == 0:
                continue
            x0, y0, x1, y1 = _box(m)
            over = max(-hw - x0, x1 - hw, -hh - y0, y1 - hh)
            key = ("offscreen", _label(m))
            if over > margin and key not in _seen:
                _seen.add(key)
                _issues.append({"type": "offscreen", "time": t, "object": key[1],
                                "beyond_frame_by": round(over, 2)})

    def _write():
        try:
            path = _Path(_cfg.media_dir) / "''' + REPORT_NAME + '''"
            path.write_text(_json.dumps({"issues": _issues, "checkpoints": _checkpoints}))
        except Exception:
            pass

    _orig_play, _orig_construct = scene_cls.play, scene_cls.construct

    def play(self, *args, **kwargs):
        _orig_play(self, *args, **kwargs)
        try:
            _check(self)
        except Exception:
            pass  # the probe must never break a render
        _write()

    def construct(self):
        _orig_construct(self)
        _write()

    scene_cls.play, scene_cls.construct = play, construct


_mv_install_probe(GeneratedScene)
'''


def instrument(source: str) -> str:
    """Append the probe. Only for source that already passed validator.validate()."""
    return source.rstrip("\n") + "\n\n\n" + PROBE_SOURCE


def read_report(media_dir: Path) -> list[dict]:
    return _load(media_dir).get("issues", [])


def read_checkpoints(media_dir: Path) -> list[float]:
    """Times (seconds) at which an animation finished: settled frames for the critic."""
    return _load(media_dir).get("checkpoints", [])


def _load(media_dir: Path) -> dict:
    path = media_dir / REPORT_NAME
    if not path.exists():
        return {}
    try:
        return json.loads(path.read_text())
    except (json.JSONDecodeError, OSError):
        return {}


def describe(issues: list[dict]) -> str:
    lines = []
    for i in issues:
        if i["type"] == "overlap":
            lines.append(f"- t={i['time']}s: '{i['a']}' overlaps '{i['b']}' "
                         f"({int(100 * i['overlap_fraction'])}% of the smaller one covered)")
        else:
            lines.append(f"- t={i['time']}s: '{i['object']}' extends {i['beyond_frame_by']} "
                         f"units past the edge of the frame")
    return "\n".join(lines)
