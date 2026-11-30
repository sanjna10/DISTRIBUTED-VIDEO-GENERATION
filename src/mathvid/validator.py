"""Static allowlist validator for LLM-generated Manim scene files.

This is the first of two layers. It rejects code before it ever runs; the
second layer (sandbox.py) runs whatever passes inside a locked-down container,
because static analysis of Python can never be complete on its own.

Policy (allowlist, not blocklist, wherever possible):
  * Imports: only `from manim import *`, `numpy` (as np) and `math`.
  * Top level: only imports, function/class definitions, assignments, docstrings.
  * No access to any name or attribute starting with "_" (closes the
    `().__class__.__bases__[0].__subclasses__()` family of escapes).
  * No dangerous builtins (eval/exec/open/getattr/...).
  * No module objects re-exported by `from manim import *` except np and
    rate_functions (manim re-exports `utils`, `core`, ... which reach `os`).
  * No manim APIs that touch files, config, or the shell (open_file, config,
    SVGMobject, ImageMobject, Code, TexTemplate, add_sound, ...).
  * No LaTeX primitives that read/write files (\\input, \\write18, ...),
    which would otherwise leak host files into the rendered video.
  * No strings containing "__" (blocks "{0.__class__}".format(x) tricks).
"""

import ast
import functools
import re
import types
from dataclasses import dataclass, field

MAX_SOURCE_CHARS = 40_000
MAX_AST_NODES = 25_000

ALLOWED_IMPORTS = {
    ("from", "manim", "*"),
    ("import", "numpy", "np"),
    ("import", "math", None),
    ("import", "math", "math"),
}
ALLOWED_FROM_MATH = True  # `from math import sqrt, pi` is fine: pure functions

ALLOWED_SCENE_BASES = {"Scene", "MovingCameraScene", "ZoomedScene"}

FORBIDDEN_BUILTINS = {
    "eval", "exec", "compile", "open", "input", "breakpoint", "help",
    "getattr", "setattr", "delattr", "hasattr", "globals", "locals", "vars", "dir",
    "type", "object", "super", "memoryview", "classmethod", "staticmethod",
    "exit", "quit", "copyright", "credits", "license",
}

FORBIDDEN_MANIM_NAMES = {
    "config", "tempconfig", "logger", "console", "cli_ctx_settings", "ManimConfig",
    "open_file", "SceneFileWriter", "seek_full_path_from_defaults",
    "get_full_raster_image_path", "get_full_sound_file_path",
    "SVGMobject", "ImageMobject", "Code", "TexTemplate", "TexTemplateLibrary",
}

# Attribute names that are dangerous on any object (numpy file I/O, scene internals, ...).
FORBIDDEN_ATTRS = {
    "load", "loads", "save", "savez", "savez_compressed", "savetxt", "loadtxt",
    "genfromtxt", "fromfile", "tofile", "memmap", "DataSource", "ctypeslib", "ctypes",
    "f2py", "distutils", "testing", "lib", "dump", "dumps",
    "system", "popen", "spawn", "fork", "environ", "modules", "builtins",
    "add_sound", "renderer", "file_writer", "frame_globals",
    "format", "format_map", "mro", "func_globals",
    # frame / traceback introspection: reach real globals and builtins from any generator or exception
    "gi_frame", "gi_code", "cr_frame", "ag_frame", "tb_frame", "tb_next",
    "f_globals", "f_locals", "f_builtins", "f_back", "f_code", "co_code",
}
# Modules that give file, process, or interpreter access. Blocking them as attribute
# names cuts chains like `color.core.np.ctypeslib` or `utils.commands.os`; the
# reachability test in tests/test_validator.py checks that no other path remains.
DANGEROUS_MODULES = {
    "os", "sys", "subprocess", "shutil", "socket", "pathlib", "io", "inspect",
    "importlib", "ctypes", "ctypeslib", "tempfile", "pickle", "marshal", "signal",
    "threading", "multiprocessing", "contextlib", "commands", "srt", "builtins",
    "glob", "shlex", "urllib", "http", "requests", "asyncio", "code", "codeop",
    "runpy", "pkgutil", "zipimport", "webbrowser", "platform", "logging", "warnings",
    "gc", "weakref", "types", "functools", "operator", "abc", "copyreg", "atexit",
}
FORBIDDEN_ATTRS |= DANGEROUS_MODULES

ALLOWED_MODULE_NAMES = {"np", "math", "rate_functions"}

# TeX primitives that read or write files, or run shell commands.
TEX_DANGER = re.compile(
    r"\\(input|include|includeonly|InputIfFileExists|write|immediate|openin|openout|read|"
    r"readline|newread|newwrite|catcode|csname|endcsname|special|usepackage|"
    r"documentclass|lstinputlisting|verbatiminput)\b"
)

FORBIDDEN_NODES = (
    ast.Global, ast.Nonlocal, ast.AsyncFunctionDef, ast.AsyncFor, ast.AsyncWith,
    ast.Await, ast.With, ast.Yield, ast.YieldFrom,
)


@dataclass
class Violation:
    line: int
    message: str

    def __str__(self) -> str:
        return f"line {self.line}: {self.message}"


@dataclass
class ValidationResult:
    violations: list[Violation] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.violations

    def report(self) -> str:
        return "Rejected by static validator:\n" + "\n".join(f"- {v}" for v in self.violations)


@functools.cache
def _manim_module_names() -> frozenset[str]:
    """Names that `from manim import *` binds to module objects (computed, not hardcoded)."""
    ns: dict = {}
    exec("from manim import *", ns)  # trusted: our own dependency, not generated code
    return frozenset(k for k, v in ns.items() if isinstance(v, types.ModuleType))


def neutralized_names() -> list[str]:
    """Module objects from `from manim import *` that harden() rebinds to None.

    Rejecting them by name caused false positives (models name variables `color`
    or `unit`), so instead they are shadowed: the code may reuse the name for its
    own variable, but can never reach the module object through it.
    """
    return sorted(_manim_module_names() - ALLOWED_MODULE_NAMES)


def _forbidden_names() -> frozenset[str]:
    # Dangerous modules (os, sys, ...) are never bound by `from manim import *` and can't be
    # imported, so as bare names they are just NameErrors; they're blocked as attributes instead.
    return frozenset(FORBIDDEN_BUILTINS | FORBIDDEN_MANIM_NAMES)


class _Checker(ast.NodeVisitor):
    def __init__(self) -> None:
        self.violations: list[Violation] = []
        self.forbidden_names = _forbidden_names()

    def flag(self, node: ast.AST, msg: str) -> None:
        self.violations.append(Violation(getattr(node, "lineno", 0), msg))

    # --- imports -----------------------------------------------------------------
    def visit_Import(self, node: ast.Import) -> None:
        for alias in node.names:
            if ("import", alias.name, alias.asname) not in ALLOWED_IMPORTS:
                self.flag(node, f"import of '{alias.name}' is not allowed")

    def visit_ImportFrom(self, node: ast.ImportFrom) -> None:
        if node.level:
            self.flag(node, "relative imports are not allowed")
            return
        if node.module == "math" and ALLOWED_FROM_MATH:
            for alias in node.names:
                if alias.name == "*" or alias.name.startswith("_"):
                    self.flag(node, f"'from math import {alias.name}' is not allowed")
            return
        for alias in node.names:
            if ("from", node.module, alias.name) not in ALLOWED_IMPORTS:
                self.flag(node, f"'from {node.module} import {alias.name}' is not allowed")

    # --- names & attributes ---------------------------------------------------------
    def visit_Name(self, node: ast.Name) -> None:
        if node.id.startswith("_"):
            self.flag(node, f"name '{node.id}' starts with an underscore")
        elif node.id in self.forbidden_names:
            self.flag(node, f"use of '{node.id}' is not allowed")

    def visit_Attribute(self, node: ast.Attribute) -> None:
        if node.attr.startswith("_"):
            self.flag(node, f"attribute '.{node.attr}' starts with an underscore")
        elif node.attr in FORBIDDEN_ATTRS:
            self.flag(node, f"attribute '.{node.attr}' is not allowed")
        self.generic_visit(node)

    def visit_arg(self, node: ast.arg) -> None:
        if node.arg.startswith("_"):
            self.flag(node, f"parameter '{node.arg}' starts with an underscore")
        self.generic_visit(node)

    def visit_keyword(self, node: ast.keyword) -> None:
        if node.arg is not None and node.arg.startswith("_"):
            self.flag(node, f"keyword '{node.arg}' starts with an underscore")
        self.generic_visit(node)

    # --- definitions ---------------------------------------------------------------
    def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
        if node.name.startswith("_"):
            self.flag(node, f"function name '{node.name}' starts with an underscore")
        if node.decorator_list:
            self.flag(node, "decorators are not allowed")
        self.generic_visit(node)

    def visit_ClassDef(self, node: ast.ClassDef) -> None:
        if node.name.startswith("_"):
            self.flag(node, f"class name '{node.name}' starts with an underscore")
        if node.decorator_list:
            self.flag(node, "decorators are not allowed")
        if node.keywords:
            self.flag(node, "class keywords (e.g. metaclass=) are not allowed")
        self.generic_visit(node)

    # --- constants -----------------------------------------------------------------
    def visit_Constant(self, node: ast.Constant) -> None:
        if isinstance(node.value, str):
            if "__" in node.value:
                self.flag(node, "string constants may not contain '__'")
            if TEX_DANGER.search(node.value):
                self.flag(node, "LaTeX file/shell primitive in string is not allowed")
        elif isinstance(node.value, bytes):
            self.flag(node, "bytes literals are not allowed")

    def visit_JoinedStr(self, node: ast.JoinedStr) -> None:
        for v in node.values:
            if isinstance(v, ast.FormattedValue) and v.format_spec is not None:
                self.visit(v.format_spec)
        self.generic_visit(node)

    def generic_visit(self, node: ast.AST) -> None:
        if isinstance(node, FORBIDDEN_NODES):
            self.flag(node, f"'{type(node).__name__}' statements are not allowed")
        super().generic_visit(node)


def _check_structure(tree: ast.Module) -> list[Violation]:
    out: list[Violation] = []
    allowed_top = (ast.Import, ast.ImportFrom, ast.FunctionDef, ast.ClassDef,
                   ast.Assign, ast.AnnAssign)

    # Imports must form a single block at the top, so harden() can shadow names right after it.
    seen_other = False
    for stmt in tree.body:
        if isinstance(stmt, (ast.Import, ast.ImportFrom)):
            if seen_other:
                out.append(Violation(stmt.lineno, "imports must all be at the top of the file"))
        elif not (isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Constant)):
            seen_other = True
    for node in ast.walk(tree):
        if isinstance(node, (ast.Import, ast.ImportFrom)) and node not in tree.body:
            out.append(Violation(node.lineno, "imports are only allowed at the top level"))

    for stmt in tree.body:
        is_docstring = isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Constant)
        if not isinstance(stmt, allowed_top) and not is_docstring:
            out.append(Violation(stmt.lineno, f"top-level '{type(stmt).__name__}' is not allowed"))

    scenes = [s for s in tree.body if isinstance(s, ast.ClassDef) and s.name == "GeneratedScene"]
    if len(scenes) != 1:
        out.append(Violation(1, "file must define exactly one class named GeneratedScene"))
        return out
    scene = scenes[0]
    bases = [b.id for b in scene.bases if isinstance(b, ast.Name)]
    if len(bases) != 1 or len(scene.bases) != 1 or bases[0] not in ALLOWED_SCENE_BASES:
        out.append(Violation(scene.lineno,
                             f"GeneratedScene must subclass one of {sorted(ALLOWED_SCENE_BASES)}"))
    if not any(isinstance(s, ast.FunctionDef) and s.name == "construct" for s in scene.body):
        out.append(Violation(scene.lineno, "GeneratedScene must define construct(self)"))
    if not any(isinstance(s, ast.ImportFrom) and s.module == "manim" for s in tree.body):
        out.append(Violation(1, "file must start with 'from manim import *'"))
    return out


def validate(source: str) -> ValidationResult:
    result = ValidationResult()
    if len(source) > MAX_SOURCE_CHARS:
        result.violations.append(Violation(0, f"source longer than {MAX_SOURCE_CHARS} chars"))
        return result
    try:
        tree = ast.parse(source)
    except SyntaxError as e:
        result.violations.append(Violation(e.lineno or 0, f"syntax error: {e.msg}"))
        return result
    if sum(1 for _ in ast.walk(tree)) > MAX_AST_NODES:
        result.violations.append(Violation(0, f"more than {MAX_AST_NODES} AST nodes"))
        return result

    checker = _Checker()
    checker.visit(tree)
    result.violations.extend(checker.violations)
    result.violations.extend(_check_structure(tree))
    result.violations.sort(key=lambda v: v.line)
    return result


HARDEN_MARKER = "# --- mathvid: neutralize manim submodules ---"


def harden(source: str) -> str:
    """Insert a line after the import block that rebinds every non-allowed module name to None.

    Only call on source that passed validate(): that guarantees imports are one top-level block.
    """
    tree = ast.parse(source)
    last_import = max((s.end_lineno for s in tree.body
                       if isinstance(s, (ast.Import, ast.ImportFrom))), default=0)
    lines = source.splitlines()
    shadow = " = ".join(neutralized_names()) + " = None"
    lines[last_import:last_import] = [HARDEN_MARKER, shadow]
    return "\n".join(lines) + "\n"
