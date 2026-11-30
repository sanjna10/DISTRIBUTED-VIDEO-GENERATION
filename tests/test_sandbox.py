"""Runtime checks for the container sandbox: run probes with the exact flags renders use.

These simulate code that got past the static validator and verify the container
still contains it. Skipped when Docker isn't running.
"""

import shutil
import subprocess
from pathlib import Path

import pytest

from mathvid import config
from mathvid.sandbox import docker_render_cmd


def _docker_up() -> bool:
    return shutil.which("docker") is not None and \
        subprocess.run(["docker", "info"], capture_output=True).returncode == 0


pytestmark = pytest.mark.skipif(not _docker_up(), reason="docker not running")


def probe(tmp_path: Path, python_code: str, timeout: int = 60) -> subprocess.CompletedProcess:
    """Run python_code inside the sandbox with the same flags as a real render."""
    scene = tmp_path / "scene.py"
    scene.write_text("# placeholder\n")
    cmd = docker_render_cmd(scene, tmp_path / "media", "mathvid-test-probe")
    image_at = cmd.index(config.SANDBOX_IMAGE)
    cmd = cmd[: image_at + 1] + ["python", "-c", python_code]
    return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)


def test_no_network(tmp_path):
    r = probe(tmp_path, "import socket; socket.create_connection(('1.1.1.1', 53), timeout=3)")
    assert r.returncode != 0
    assert "unreachable" in r.stderr.lower() or "error" in r.stderr.lower()


def test_root_filesystem_read_only(tmp_path):
    r = probe(tmp_path, "open('/etc/pwned', 'w').write('x')")
    assert r.returncode != 0 and "Read-only file system" in r.stderr


def test_scene_file_mounted_read_only(tmp_path):
    r = probe(tmp_path, "open('/work/scene.py', 'a').write('x')")
    assert r.returncode != 0
    assert (tmp_path / "scene.py").read_text() == "# placeholder\n"


def test_host_files_not_visible(tmp_path):
    r = probe(tmp_path, "import os; print(os.path.exists('/Users'), os.path.exists('/host'))")
    assert r.stdout.strip() == "False False"


def test_only_output_dir_writable(tmp_path):
    r = probe(tmp_path, "open('/out/ok.txt', 'w').write('ok')")
    assert r.returncode == 0 and (tmp_path / "media" / "ok.txt").read_text() == "ok"


def test_fork_bomb_contained(tmp_path):
    code = ("import os, sys\n"
            "n = 0\n"
            "try:\n"
            "    for _ in range(1000):\n"
            "        if os.fork() == 0:\n"
            "            import time; time.sleep(30); os._exit(0)\n"
            "        n += 1\n"
            "except OSError:\n"
            "    print('fork blocked after', n); sys.exit(0)\n"
            "print('forked', n)")
    r = probe(tmp_path, code)
    assert "fork blocked" in r.stdout, r.stdout + r.stderr


def test_memory_capped(tmp_path):
    r = probe(tmp_path, "x = bytearray(4 * 1024**3); print('allocated')")
    assert "allocated" not in r.stdout  # killed by the cgroup (exit 137) or MemoryError


def test_no_capabilities(tmp_path):
    r = probe(tmp_path, "print(open('/proc/self/status').read())")
    cap_eff = next(line for line in r.stdout.splitlines() if line.startswith("CapEff"))
    assert cap_eff.split()[1] == "0000000000000000"
