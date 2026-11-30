"""Second security layer: run each Manim render inside a locked-down container.

Whatever slips past the static validator still cannot reach the network,
write outside its own output directory, escalate privileges, fork-bomb the
host, or run forever.
"""

import subprocess
import uuid
from pathlib import Path

from . import config


def docker_render_cmd(scene_file: Path, media_dir: Path, container_name: str) -> list[str]:
    media_dir.mkdir(parents=True, exist_ok=True)
    return [
        "docker", "run", "--rm",
        "--init",                                # PID 1 reaps manim's ffmpeg children so exit can't hang
        "--name", container_name,
        "--network", "none",                     # no exfiltration, no downloads
        "--read-only",                           # root filesystem is immutable
        "--tmpfs", "/tmp:rw,size=256m",          # scratch space (font cache, HOME)
        "--memory", config.SANDBOX_MEMORY,
        "--memory-swap", config.SANDBOX_MEMORY,  # no swap beyond the memory cap
        "--cpus", str(config.SANDBOX_CPUS),
        "--pids-limit", "128",                   # no fork bombs
        "--cap-drop", "ALL",
        "--security-opt", "no-new-privileges",
        "-e", "HOME=/tmp",
        "-v", f"{scene_file.resolve()}:/work/{scene_file.name}:ro",
        "-v", f"{media_dir.resolve()}:/out:rw",  # the only writable host path
        "-w", "/tmp",
        config.SANDBOX_IMAGE,
        "manim", "render", f"-q{config.QUALITY}", "--disable_caching",
        "--media_dir", "/out",
        f"/work/{scene_file.name}", "GeneratedScene",
    ]


def run_in_sandbox(scene_file: Path, media_dir: Path, timeout: int,
                   container_name: str | None = None) -> subprocess.CompletedProcess:
    """Run the render; on timeout, kill the container (subprocess timeout alone would orphan it).

    Pass a deterministic container_name from distributed workers: if a worker was
    killed mid-render, its container keeps running. Removing any container with the
    same name first stops that orphan from racing the redelivered task.
    """
    name = container_name or f"mathvid-{uuid.uuid4().hex[:12]}"
    if container_name:
        subprocess.run(["docker", "rm", "-f", name], capture_output=True)
    cmd = docker_render_cmd(scene_file, media_dir, name)
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        subprocess.run(["docker", "kill", name], capture_output=True)
        raise
