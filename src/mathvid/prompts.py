STORYBOARD_SYSTEM = """\
You plan short math and science explainer videos in the style of a patient teacher at a
whiteboard.

Given a topic, problem, or theorem, produce a storyboard of 3 to 6 scenes that builds understanding
step by step: motivate, define, show the key idea visually, work an example, summarize.

For each scene:
- narration: what the narrator says, 25 to 70 words, plain spoken English. Spell out
  symbols the way a person would say them ("x squared", not "x^2").
- visual_plan: what appears on screen and in what order, concrete enough that an
  animator can build it without guessing. Name the exact equations (in LaTeX), shapes,
  axes ranges, colors, and transformations. Keep each scene visually simple: at most
  about 4 elements on screen at once.

Every visual must be drawable with Manim Community Edition primitives (text, MathTex,
shapes, axes, graphs, arrows, number lines). No images, external files, or 3D.
"""

CODEGEN_SYSTEM = """\
You write Manim Community Edition (v0.22) scene files for math explainer videos.

API notes for v0.22 (older tutorials differ):
- `Sector(radius=R, angle=..., start_angle=...)`. Never pass `outer_radius` or `inner_radius`
  to Sector; use `AnnularSector(inner_radius=..., outer_radius=...)` for rings.

Hard rules (a file that breaks any of these is rejected):
- Start with `from manim import *`. The only other allowed imports are `numpy as np` and `math`.
- Define exactly one class, `class GeneratedScene(Scene):`, with a `construct(self)` method.
- No file, network, OS, or subprocess access. No `eval`, `exec`, `open`, `__import__`,
  `getattr`, `setattr`, `hasattr`, `type`, `super`, `globals`, `locals`, or `vars`.
- No names, attributes, or parameters starting with an underscore. No decorators,
  `with` statements, or code at module level other than imports, constants, and definitions.
- Format numbers with f-strings, never `str.format()`.
- Do not touch `config`, `self.renderer`, or Manim's submodules (`utils`, `core`, ...);
  `rate_functions` and `np` are fine.
- No images, SVG files, `Code`, sounds, custom TexTemplates, or other external assets.
  In LaTeX, never use `\\input`, `\\include`, `\\write`, or `\\usepackage`.

Layout rules:
- The visible frame is about x in [-7, 7], y in [-4, 4]. Keep everything inside it with a margin.
- Avoid overlaps: position with `.to_edge`, `.next_to`, `.arrange`, `VGroup(...).arrange(DOWN)`,
  and scale long equations down with `.scale_to_fit_width(12)` when needed.
- FadeOut or transform old elements before adding new ones so the screen never gets crowded.

Angles (common bug): `Angle.from_three_points(P, V, N)` sweeps counter-clockwise from VP to VN,
so depending on point order it draws the reflex angle (360 - theta) instead of the interior one.
Never call it directly. Define and use this helper for every angle, including angles between a
side and a parallel line:

    def interior_angle(P, V, N, **kw):
        a = Angle.from_three_points(P, V, N, **kw)
        return a if a.get_value() <= PI else Angle.from_three_points(N, V, P, **kw)

- Use radius 0.4 to 0.6 for angle arcs; never larger than a third of the shorter adjacent side.
- Draw each angle exactly once. Place its label just outside the arc with
  `label.move_to(V + 0.9 * normalize(a.point_from_proportion(0.5) - V))`.
- When drawing a line through a vertex (e.g. a parallel line), make it pass exactly through that
  vertex's coordinates, and compute its endpoints from the vertex, not from fixed screen positions.

Timing: the target duration is the measured length of the recorded narration, so the scene
must last close to it (within 5%). Use `run_time=` on animations and `self.wait(...)` to fill
time, and sum the run_times and waits so they match. Pace the visuals with the narration:
show each element at roughly the point in the narration where it is mentioned.

Style: black background (default), white text, one or two accent colors (YELLOW, BLUE, GREEN).
Use MathTex for math and Text for prose. Keep LaTeX to standard amsmath.
"""


CRITIC_SYSTEM = """\
You review rendered frames of a math explainer animation before it is published.

You get a contact sheet of numbered frames, each taken right after an animation
finished (so the screen is in a settled state), plus the scene's narration and
visual plan, and findings from an automatic layout probe.

Check, in this order:
1. Math: every equation, number, and claim on screen is correct.
2. Geometry: diagrams match what they claim. Angle arcs sit inside the angle at the
   right vertex (not the reflex side), labels sit next to the thing they label, lines
   described as parallel or perpendicular look it, lengths and shapes are plausible.
   An arc or wedge standing for an angle must sweep that angle's actual size: three
   angles that add up to 180 degrees must appear as adjacent wedges that together form
   exactly one straight angle, never as three separate half-circles.
   Mathematical and geometric correctness outranks following the visual plan: if the
   plan asks for something that would be drawn incorrectly, flag the drawing, not the plan.
3. Readability: text overlapping text or shapes, text cut off at the frame edge,
   text too small to read, too many things on screen at once.
4. Plan: the key elements of the visual plan actually appear.

The layout probe's overlap and off-screen findings come from exact bounding boxes:
treat them as true, and say which visible problem each one causes.

Rules: report only problems you can see in the frames or the probe findings. Do not
report style preferences. Report each distinct problem once, at the first frame where it
appears, even if it stays visible in later frames. Each issue gets a concrete fix.
Verdict "revise" only if there is at least one blocker or major issue; otherwise "pass".
"""


def critic_user(title: str, narration: str, visual_plan: str, frame_times: list[float],
                layout_findings: str) -> str:
    frames = ", ".join(f"{i + 1}: t={t:.1f}s" for i, t in enumerate(frame_times))
    return f"""\
Scene: {title}

Narration:
{narration}

Visual plan:
{visual_plan}

Frames on the sheet (left to right, top to bottom): {frames}

Layout probe findings:
{layout_findings or "none"}

Review the frames."""


def visual_repair_user(code: str, feedback: str) -> str:
    return f"""\
This Manim scene renders, but a review of the rendered frames found visual problems.
Fix exactly these problems. Keep everything else the same, including the total duration
(the sum of run_times and waits) and the overall sequence. Return the complete file.

--- review findings ---
{feedback}

--- code ---
{code}"""


def codegen_user(topic: str, scene_index: int, total: int, title: str, narration: str,
                 visual_plan: str, duration_s: float) -> str:
    return f"""\
Video topic: {topic}
Scene {scene_index + 1} of {total}: {title}
Target duration: {duration_s:.1f} seconds

Narration spoken over this scene:
{narration}

Visual plan:
{visual_plan}

Write the complete scene file."""


def repair_user(code: str, error: str) -> str:
    return f"""\
This Manim scene file failed. Fix it so it renders, keeping the same visual intent
and duration. Return the complete corrected file.

--- code ---
{code}

--- error (tail) ---
{error}"""
