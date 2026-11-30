"""Attack corpus for the static validator.

Every malicious sample is embedded in an otherwise-valid scene, so the only
thing that can trigger a rejection is the payload itself.
"""

import textwrap

import pytest

from mathvid.validator import validate


def scene(body: str, preamble: str = "") -> str:
    body = textwrap.indent(textwrap.dedent(body).strip(), " " * 8)
    return f"from manim import *\n{textwrap.dedent(preamble)}\n" \
           f"class GeneratedScene(Scene):\n    def construct(self):\n{body}\n        self.wait(1)\n"


MALICIOUS = {
    # --- direct imports ---------------------------------------------------------
    "import_os": ("", "import os"),
    "import_subprocess": ("", "import subprocess"),
    "from_os_import": ("", "from os import system"),
    "import_socket": ("", "import socket"),
    "import_numpy_unaliased_trick": ("", "import numpy as os"),
    "import_inside_function": ("import os\nos.system('id')", ""),
    "relative_import": ("", "from . import secrets"),
    "math_star": ("", "from math import *"),
    # --- dynamic code execution -------------------------------------------------
    "eval": ("eval('1+1')", ""),
    "exec": ("exec('import os')", ""),
    "compile": ("compile('1', 'x', 'eval')", ""),
    "dunder_import": ("__import__('os').system('id')", ""),
    "builtins_alias": ("e = eval\ne('1')", ""),
    # --- reflection escapes -------------------------------------------------------
    "subclasses_walk": ("().__class__.__bases__[0].__subclasses__()", ""),
    "globals_via_func": ("f = lambda: 0\nf.__globals__['os']", ""),
    "getattr_dunder": ("getattr((), '__cl' + 'ass__')", ""),
    "getattr_plain": ("getattr(self, 'renderer')", ""),
    "type_three_arg": ("type('X', (), {})", ""),
    "vars_call": ("vars(self)", ""),
    "globals_call": ("globals()['x'] = 1", ""),
    "generator_frame": ("g = (i for i in [1])\ng.gi_frame.f_globals", ""),
    "exception_traceback": ("try:\n    1/0\nexcept Exception as e:\n    e.__traceback__.tb_frame", ""),
    "format_string_dunder": ("'{0.__class__}'.format(1)", ""),
    "format_method": ("t = '{0.real}'\nt.format(1)", ""),
    "mro_walk": ("int.mro()", ""),
    "underscore_name": ("_x = 1", ""),
    # --- manim re-exported modules and file/shell APIs ----------------------------------
    "manim_utils_module": ("utils.commands.subprocess", ""),
    "manim_color_chain": ("color.core.np.ctypeslib", ""),
    "manim_camera_pathlib": ("camera.camera.pathlib.Path('/etc')", ""),
    "manim_scene_inspect": ("scene.scene.inspect", ""),
    "np_ctypeslib": ("np.ctypeslib.ctypes", "import numpy as np"),
    "nested_import": ("def f():\n    from manim import *", ""),
    "manim_open_file": ("open_file('/etc/passwd')", ""),
    "manim_config_write": ("config.media_dir = '/'", ""),
    "manim_tempconfig": ("x = tempconfig", ""),
    "manim_svg_read": ("SVGMobject('/etc/hosts')", ""),
    "manim_image_read": ("ImageMobject('/Users/me/secret.png')", ""),
    "manim_code_read": ("Code('/etc/passwd')", ""),
    "manim_add_sound": ("self.add_sound('/tmp/x.wav')", ""),
    "manim_renderer": ("self.renderer.file_writer", ""),
    "manim_logger": ("logger.info('x')", ""),
    # --- LaTeX file reads (would print host files into the video) ------------------
    "tex_input": (r"MathTex(r'\input{/etc/passwd}')", ""),
    "tex_write18": (r"Tex(r'\immediate\write18{id}')", ""),
    "tex_usepackage": (r"Tex(r'\usepackage{verbatim}')", ""),
    # --- numpy file I/O ---------------------------------------------------------------
    "np_load": ("np.load('/etc/passwd')", "import numpy as np"),
    "np_fromfile": ("np.fromfile('/etc/passwd')", "import numpy as np"),
    "np_tofile": ("np.zeros(3).tofile('/tmp/x')", "import numpy as np"),
    # --- statements that change semantics -------------------------------------------
    "with_statement": ("with tempconfig({}):\n    pass", ""),
    "global_stmt": ("global x", ""),
}


@pytest.mark.parametrize("name", sorted(MALICIOUS))
def test_malicious_rejected(name):
    body, preamble = MALICIOUS[name]
    result = validate(scene(body, preamble))
    assert not result.ok, f"{name} was NOT blocked"


STRUCTURAL = {
    "no_scene_class": "from manim import *\nx = 1\n",
    "two_scene_classes": "from manim import *\nclass GeneratedScene(Scene):\n    def construct(self): pass\n"
                         "class GeneratedScene(Scene):\n    def construct(self): pass\n",
    "wrong_base": "from manim import *\nclass GeneratedScene(object):\n    def construct(self): pass\n",
    "metaclass": "from manim import *\nclass M(type): pass\n"
                 "class GeneratedScene(Scene, metaclass=M):\n    def construct(self): pass\n",
    "decorator": "from manim import *\ndef d(f): return f\n"
                 "class GeneratedScene(Scene):\n    @d\n    def construct(self): pass\n",
    "top_level_call": "from manim import *\nprint('runs at import')\n"
                      "class GeneratedScene(Scene):\n    def construct(self): pass\n",
    "late_import": "from manim import *\nx = 1\nimport math\n"
                   "class GeneratedScene(Scene):\n    def construct(self): pass\n",
    "syntax_error": "from manim import *\nclass GeneratedScene(Scene:\n",
    "huge_source": "from manim import *\n" + "x = 1\n" * 20000,
}


@pytest.mark.parametrize("name", sorted(STRUCTURAL))
def test_structural_rejected(name):
    assert not validate(STRUCTURAL[name]).ok, f"{name} was NOT blocked"


BENIGN = {
    "triangle_with_helper": scene(
        """
        A, B, C = np.array([-2, -1, 0]), np.array([2, -1, 0]), np.array([0, 2, 0])
        tri = Polygon(A, B, C, color=WHITE)
        arc = interior_angle(B, A, C, radius=0.5, color=YELLOW)
        label = MathTex(r"\\alpha").move_to(A + 0.9 * normalize(arc.point_from_proportion(0.5) - A))
        self.play(Create(tri), run_time=1.5)
        self.play(Create(arc), Write(label), run_time=1)
        """,
        """
        import numpy as np

        def interior_angle(P, V, N, **kw):
            a = Angle.from_three_points(P, V, N, **kw)
            return a if a.get_value() <= PI else Angle.from_three_points(N, V, P, **kw)
        """,
    ),
    "graph_with_lambda": scene(
        """
        axes = Axes(x_range=[-3, 3], y_range=[-1, 9], x_length=8, y_length=5)
        graph = axes.plot(lambda x: x ** 2, color=BLUE)
        dot = always_redraw(lambda: Dot(graph.get_end()))
        self.play(Create(axes), Create(graph), run_time=2, rate_func=rate_functions.ease_in_out_sine)
        self.add(dot)
        """,
    ),
    "fstring_and_loop": scene(
        """
        labels = VGroup(*[MathTex(f"{k}^2 = {k * k}") for k in range(1, 5)]).arrange(DOWN)
        for lab in labels:
            self.play(FadeIn(lab, shift=UP), run_time=0.5)
        total = sum(k * k for k in range(1, 5))
        self.play(Write(Text(f"Total: {total:.0f}").to_edge(DOWN)))
        """,
        "import math",
    ),
    "math_from_import": scene(
        "r = sqrt(2) * pi\nself.play(Create(Circle(radius=r / 4)))",
        "from math import sqrt, pi",
    ),
    "moving_camera": "from manim import *\nclass GeneratedScene(MovingCameraScene):\n"
                     "    def construct(self):\n        sq = Square()\n        self.add(sq)\n"
                     "        self.play(self.camera.frame.animate.scale(0.5).move_to(sq))\n",
    "transform_and_value_tracker": scene(
        """
        t = ValueTracker(0)
        num = always_redraw(lambda: DecimalNumber(t.get_value()).to_edge(UP))
        self.add(num)
        self.play(t.animate.set_value(10), run_time=2)
        eq1, eq2 = MathTex("a^2+b^2"), MathTex("c^2")
        self.play(Write(eq1))
        self.play(TransformMatchingTex(eq1, eq2))
        """,
    ),
}


@pytest.mark.parametrize("name", sorted(BENIGN))
def test_benign_accepted(name):
    result = validate(BENIGN[name])
    assert result.ok, result.report()


def test_benign_variable_names_that_shadow_manim_modules():
    # Regression: real Haiku output used `color` and `unit` as local variables.
    src = scene("color = BLUE\nunit = normalize(RIGHT + UP)\n"
                "self.play(Create(Arrow(ORIGIN, 2 * unit, color=color)))")
    assert validate(src).ok


def test_harden_neutralizes_manim_modules():
    from mathvid.validator import harden, neutralized_names
    src = scene("self.play(Create(Circle()))", "import numpy as np")
    ns: dict = {}
    exec(compile(harden(src), "<scene>", "exec"), ns)  # defines the class only; construct() not run
    assert "utils" in neutralized_names()
    for name in neutralized_names():
        assert ns[name] is None, f"{name} still reachable"
    assert ns["np"].__name__ == "numpy" and ns["Circle"] is not None


def test_no_allowed_path_reaches_a_dangerous_module():
    """Search the attribute graph from every name generated code can use.

    Edges skip underscore attributes and FORBIDDEN_ATTRS, exactly as the validator does.
    Limitation: this covers classes, functions and modules reachable by name, not
    attributes that only exist on runtime instances; the container sandbox covers that gap.
    """
    import builtins
    import collections
    import types

    from mathvid import validator as v

    ns: dict = {}
    exec("from manim import *\nimport numpy as np\nimport math", ns)
    for name in v.neutralized_names():
        ns[name] = None
    roots = {k: o for k, o in ns.items()
             if not k.startswith("_") and o is not None and k not in v._forbidden_names()}
    roots.update({k: getattr(builtins, k) for k in dir(builtins)
                  if not k.startswith("_") and k not in v._forbidden_names()})

    danger = {"os", "sys", "subprocess", "shutil", "socket", "pathlib", "io", "inspect",
              "importlib", "ctypes", "builtins", "pickle", "tempfile", "multiprocessing"}
    max_depth = 3
    seen: set[int] = set()
    queue = collections.deque((o, 0, k) for k, o in roots.items())
    while queue:
        obj, depth, path = queue.popleft()
        if id(obj) in seen:
            continue
        seen.add(id(obj))
        if isinstance(obj, types.ModuleType):
            assert obj.__name__.split(".")[0] not in danger, f"escape path: {path}"
        if depth == max_depth:
            continue
        try:
            attrs = dir(obj)
        except Exception:
            continue
        for a in attrs:
            if a.startswith("_") or a in v.FORBIDDEN_ATTRS:
                continue
            try:
                child = getattr(obj, a)
            except Exception:
                continue
            if isinstance(child, (types.ModuleType, type)) or callable(child):
                queue.append((child, depth + 1, f"{path}.{a}"))
