"""Render-throughput benchmark: same scenes, different render worker counts.

Uses real, previously generated scenes stored in MinIO (the final successful
attempt of every scene in every finished job), so LLM latency and randomness are
excluded and only the distributed rendering layer is measured.

Stop scripts/workers.sh first; this script starts its own render worker per level.
    uv run python scripts/benchmark_render.py --levels 1 2 4 8
"""

import argparse
import json
import os
import signal
import subprocess
import sys
import time
import uuid

from dataclasses import asdict

from celery import group

from mathvid import config, storage
from mathvid.celery_app import app
from mathvid.pipeline import SceneReport
from mathvid.tasks import render_scene


def collect_scenes() -> list[str]:
    c = storage.client()
    codes = []
    for obj in c.list_objects(config.MINIO_BUCKET, "jobs/", recursive=True):
        if not obj.object_name.endswith("metrics.json") or obj.object_name.startswith("jobs/bench-"):
            continue
        metrics = json.loads(c.get_object(config.MINIO_BUCKET, obj.object_name).read())
        job = metrics["job_id"]
        for r in metrics["reports"]:
            if r["ok"]:
                key = storage.job_key(job, "code", f"scene_{r['index']:02d}_attempt_{r['attempts'] - 1}.py")
                codes.append(c.get_object(config.MINIO_BUCKET, key).read().decode())
    return codes


def start_worker(concurrency: int) -> subprocess.Popen:
    # Critic off: this measures the render layer only, without LLM calls.
    env = os.environ | {"OBJC_DISABLE_INITIALIZE_FORK_SAFETY": "YES", "PYTHONWARNINGS": "ignore",
                        "MATHVID_CRITIC": "off"}
    proc = subprocess.Popen(
        [sys.executable, "-m", "celery", "-A", "mathvid.celery_app", "worker", "-Q", "render",
         "-c", str(concurrency), "-n", f"bench{concurrency}-{uuid.uuid4().hex[:4]}@%h",
         "--loglevel=WARNING"],
        env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    deadline = time.time() + 60
    while time.time() < deadline:
        if app.control.ping(timeout=1):
            return proc
    raise RuntimeError("render worker did not start")


def run_level(codes: list[str], concurrency: int) -> dict:
    worker = start_worker(concurrency)
    try:
        tag = f"bench-c{concurrency}-{uuid.uuid4().hex[:4]}"
        # attempt=MAX_REPAIRS: render only, never hop to the repair (LLM) queue.
        sigs = [render_scene.si(tag, i, code, config.MAX_REPAIRS,
                                asdict(SceneReport(index=i)) | {"started_at": time.time()})
                for i, code in enumerate(codes)]
        t0 = time.time()
        reports = group(sigs).apply_async().get(timeout=3600)
        wall = time.time() - t0
    finally:
        worker.send_signal(signal.SIGTERM)
        worker.wait(timeout=120)
    ok = sum(r["ok"] for r in reports)
    video_s = sum(r.get("actual_s", 0) for r in reports)
    return {"workers": concurrency, "scenes": len(codes), "ok": ok, "wall_s": round(wall, 1),
            "scenes_per_min": round(60 * ok / wall, 1), "video_s_rendered": round(video_s, 1)}


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--levels", type=int, nargs="+", default=[1, 2, 4, 8])
    args = parser.parse_args()

    if app.control.ping(timeout=1):
        sys.exit("stop scripts/workers.sh first: other workers would steal benchmark tasks")

    codes = collect_scenes()
    print(f"benchmarking {len(codes)} real generated scenes (sandboxed, -q{config.QUALITY})")
    results = []
    for level in args.levels:
        r = run_level(codes, level)
        results.append(r)
        base = results[0]["wall_s"]
        print(f"  {level} worker(s): {r['wall_s']:6.1f}s  {r['scenes_per_min']:5.1f} scenes/min  "
              f"speedup {base / r['wall_s']:.2f}x  ({r['ok']}/{r['scenes']} ok)")
    storage.put_json("benchmarks/render_latest.json", results)
    print("saved benchmarks/render_latest.json to MinIO")


if __name__ == "__main__":
    main()
