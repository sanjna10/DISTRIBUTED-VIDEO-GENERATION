"""Layout audit: re-render the published code of stored jobs with the layout probe attached.

Measures how often accepted scenes contain overlapping text or off-screen objects.
No LLM calls; renders run in the sandbox, in parallel.
    uv run python scripts/layout_audit.py [--jobs JOB_ID ...]
"""

import argparse
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from mathvid import config, probe, render, storage


def published_code(job_ids: list[str] | None) -> list[tuple[str, int, str]]:
    c = storage.client()
    out = []
    for obj in c.list_objects(config.MINIO_BUCKET, "jobs/", recursive=True):
        name = obj.object_name
        if not name.endswith("/metrics.json") or name.startswith("jobs/bench-"):
            continue
        m = storage.get_json(name)
        if job_ids and m["job_id"] not in job_ids:
            continue
        for r in m["reports"]:
            if not r["ok"]:
                continue
            label = r.get("kept") or f"attempt_{r['attempts'] - 1}"
            key = storage.job_key(m["job_id"], "code", f"scene_{r['index']:02d}_{label}.py")
            src = storage.get_bytes(key).decode()
            # Stored code is already hardened + probed; strip back to the generated source.
            src = src.split(probe.PROBE_MARKER)[0]
            src = "\n".join(l for l in src.splitlines()
                            if not l.startswith("# --- mathvid") and not l.startswith("AS2700 = "))
            out.append((m["job_id"], r["index"], src + "\n"))
    return out


def audit_one(item, root: Path) -> dict:
    job, index, src = item
    d = root / f"{job}_{index:02d}"
    d.mkdir(parents=True)
    f = d / "scene.py"
    f.write_text(src)
    result = render.render_scene(f, d / "media")
    issues = probe.read_report(d / "media") if result.ok else []
    return {"job": job, "scene": index + 1, "ok": result.ok, "issues": issues,
            "error": result.error.strip().splitlines()[-1] if result.error.strip() else ""}


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--jobs", nargs="*")
    parser.add_argument("--workers", type=int, default=5)
    args = parser.parse_args()

    items = published_code(args.jobs)
    with tempfile.TemporaryDirectory() as tmp, ThreadPoolExecutor(args.workers) as pool:
        results = list(pool.map(lambda it: audit_one(it, Path(tmp)), items))

    ok = [r for r in results if r["ok"]]
    flagged = [r for r in ok if r["issues"]]
    overlap = sum(any(i["type"] == "overlap" for i in r["issues"]) for r in ok)
    offscreen = sum(any(i["type"] == "offscreen" for i in r["issues"]) for r in ok)
    print(f"{len(ok)} published scenes from {len({r['job'] for r in ok})} jobs re-rendered")
    for r in results:
        if not r["ok"]:
            print(f"  render failed: {r['job']} scene {r['scene']}: {r['error'][:200]}")
    print(f"  with any layout issue: {len(flagged)} ({100 * len(flagged) / max(1, len(ok)):.0f}%)")
    print(f"  text overlap: {overlap}   off-screen: {offscreen}")
    for r in flagged:
        print(f"  {r['job']} scene {r['scene']}:\n" + probe.describe(r["issues"]).replace("- ", "    - "))
    storage.put_json("benchmarks/layout_audit_latest.json", results)


if __name__ == "__main__":
    main()
