"""TheoremExplainBench run: generate, judge, and report, with a critic on/off ablation.

    uv run python scripts/teb_bench.py run --per-cell 2      # 2 per subject x difficulty = 24 theorems
    uv run python scripts/teb_bench.py judge
    uv run python scripts/teb_bench.py report

Needs scripts/workers.sh running. Every step is resumable: state lives in
output/teb/state.json, keyed by (theorem uid, arm).
"""

import argparse
import json
import random
import statistics
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from celery.result import AsyncResult

from mathvid import judge, storage
from mathvid.celery_app import app
from mathvid.tasks import start_job

ROOT = Path("output/teb")
STATE = ROOT / "state.json"
DATASET = ROOT / "theorem_explain_bench.json"
ROWS_API = ("https://datasets-server.huggingface.co/rows?dataset=TIGER-Lab%2FTheoremExplainBench"
            "&config=default&split=train&offset={offset}&length=100")
ARMS = {"critic_off": {"critic": False}, "critic_on": {"critic": True}}

# Reported in Ku et al. 2025 (arXiv 2502.19400), Tables 1, 2 and 5.
PAPER = {
    "TheoremExplainAgent (o3-mini)": {"success": 0.938, "accuracy_depth": 0.76, "visual_relevance": 0.76,
                                      "logical_flow": 0.89, "element_layout": 0.61,
                                      "visual_consistency": 0.88, "overall": 0.77,
                                      "cost_usd": 1.16, "seconds": 1680},
    "TheoremExplainAgent (GPT-4o)": {"success": 0.550, "accuracy_depth": 0.79, "visual_relevance": 0.79,
                                     "logical_flow": 0.89, "element_layout": 0.59,
                                     "visual_consistency": 0.87, "overall": 0.78},
    "Human-made Manim videos": {"accuracy_depth": 0.80, "visual_relevance": 0.81, "logical_flow": 0.70,
                                "element_layout": 0.73, "visual_consistency": 0.87, "overall": 0.77},
}
DIMS = ["accuracy_depth", "visual_relevance", "logical_flow", "element_layout",
        "visual_consistency", "overall"]


def load_state() -> dict:
    return json.loads(STATE.read_text()) if STATE.exists() else {"jobs": {}, "results": {}, "evals": {}}


def save_state(state: dict) -> None:
    ROOT.mkdir(parents=True, exist_ok=True)
    STATE.write_text(json.dumps(state, indent=2))


def dataset() -> list[dict]:
    if not DATASET.exists():
        rows = []
        for offset in (0, 100, 200):
            with urllib.request.urlopen(ROWS_API.format(offset=offset), timeout=60) as r:
                rows += [x["row"] for x in json.load(r)["rows"]]
        ROOT.mkdir(parents=True, exist_ok=True)
        DATASET.write_text(json.dumps(rows, indent=1))
    return json.loads(DATASET.read_text())


def sample(rows: list[dict], per_cell: int, seed: int = 7) -> list[dict]:
    """Stratified: per_cell theorems from every subject x difficulty cell (12 cells)."""
    rng, out = random.Random(seed), []
    cells = sorted({(r["subject"], r["difficulty"]) for r in rows})
    for cell in cells:
        members = sorted((r for r in rows if (r["subject"], r["difficulty"]) == cell),
                         key=lambda r: r["uid"])
        out += rng.sample(members, min(per_cell, len(members)))
    return out


def prompt_for(row: dict) -> str:
    return (f"Explain this theorem for a {row['difficulty'].lower()}-level "
            f"({ {'Easy': 'high school', 'Medium': 'undergraduate', 'Hard': 'graduate'}[row['difficulty']] }) "
            f"audience: {row['theorem']}.\n\nContext: {row['description']}")


def cmd_run(args) -> None:
    state = load_state()
    rows = sample(dataset(), args.per_cell)
    state["sample"] = [r["uid"] for r in rows]
    by_uid = {r["uid"]: r for r in rows}
    submitted = 0
    for arm, options in ARMS.items():
        if args.arms and arm not in args.arms:
            continue
        for r in rows:
            key = f"{r['uid']}:{arm}"
            if key in state["jobs"]:
                continue
            job_id = f"teb-{r['uid'][-3:]}-{arm.split('_')[1]}-{random.randrange(16**4):04x}"
            start_job.apply_async((job_id, prompt_for(r), options), task_id=job_id)
            state["jobs"][key] = job_id
            submitted += 1
    save_state(state)
    print(f"submitted {submitted} jobs ({len(state['jobs'])} total); waiting...")

    t0 = time.time()
    pending = {k: j for k, j in state["jobs"].items() if k not in state["results"]}
    while pending:
        for key, job_id in list(pending.items()):
            res = AsyncResult(job_id, app=app)
            if res.ready():
                if res.successful():
                    out = res.get()
                    state["results"][key] = {"job_id": job_id, "ok": out["ok"],
                                             "metrics": out["metrics"]}
                else:
                    state["results"][key] = {"job_id": job_id, "ok": False,
                                             "error": str(res.result)[:500]}
                del pending[key]
                save_state(state)
                m = state["results"][key].get("metrics", {})
                print(f"  [{len(state['results'])}/{len(state['jobs'])}] {key}: "
                      f"{m.get('scenes_ok', 0)}/{m.get('scenes', '?')} scenes, "
                      f"{m.get('wall_clock_s', '?')}s, ${m.get('usage', {}).get('cost_usd', '?')}")
        time.sleep(5)
    state["run_wall_s"] = round(time.time() - t0, 1)
    save_state(state)
    print(f"all jobs finished in {state['run_wall_s']}s")


def _judge_one(key: str, result: dict, row: dict) -> tuple[str, dict]:
    job = result["job_id"]
    work = ROOT / "judge" / job
    work.mkdir(parents=True, exist_ok=True)
    video = storage.get_file(storage.job_key(job, "final.mp4"), work / "final.mp4")
    board = storage.get_json(storage.job_key(job, "storyboard.json"))
    ok_reports = [r for r in result["metrics"]["reports"] if r["ok"]]
    return key, judge.evaluate(video, board, ok_reports, row["theorem"], row["description"], work)


def cmd_judge(args) -> None:
    state = load_state()
    rows = {r["uid"]: r for r in dataset()}
    todo = [(k, v) for k, v in state["results"].items()
            if v.get("ok") and v["metrics"].get("all_scenes_ok") and k not in state["evals"]]
    print(f"judging {len(todo)} videos with {judge.JUDGE_MODEL}...")
    with ThreadPoolExecutor(args.workers) as pool:
        futures = [pool.submit(_judge_one, k, v, rows[k.split(":")[0]]) for k, v in todo]
        for f in futures:
            try:
                key, ev = f.result()
            except Exception as e:  # keep going; one bad judge call shouldn't sink the run
                print(f"  judge failed: {e}")
                continue
            state["evals"][key] = ev
            save_state(state)
            print(f"  {key}: overall {ev['overall']:.3f}")


def _mean(xs):
    return round(statistics.mean(xs), 3) if xs else None


def cmd_report(args) -> None:
    state = load_state()
    rows = {r["uid"]: r for r in dataset()}
    lines = ["# TheoremExplainBench results", "",
             f"Sample: {len(state.get('sample', []))} theorems, stratified (subject x difficulty). "
             "Generator: Claude Haiku 5.5. Judge: " + judge.JUDGE_MODEL + ".",
             "Our judge reimplements the paper's rubric with Claude (paper: GPT-4o + Gemini 2.0 Flash), "
             "so scores are comparable in method, not identical. Success = every scene rendered; "
             "our repair budget is 2 retries per scene (paper: 5).", ""]
    header = "| System | Success | " + " | ".join(DIMS) + " | $/video | latency s |"
    lines += [header, "|" + "---|" * (len(DIMS) + 4)]
    summary = {}
    for arm in ARMS:
        keys = [k for k in state["results"] if k.endswith(":" + arm)]
        if not keys:
            continue
        res = [state["results"][k] for k in keys]
        succ = [r for r in res if r.get("ok") and r["metrics"].get("all_scenes_ok")]
        evals = [state["evals"][k] for k in keys if k in state["evals"]]
        costs = [r["metrics"]["usage"]["cost_usd"] for r in res if "metrics" in r]
        secs = [r["metrics"]["wall_clock_s"] for r in res if "metrics" in r]
        s = {"n": len(res), "success": len(succ) / len(res),
             **{d: _mean([e[d] for e in evals]) for d in DIMS},
             "cost_usd": _mean(costs), "seconds": _mean(secs), "judged": len(evals)}
        summary[arm] = s
        lines.append(f"| **mathvid, {arm.replace('_', ' ')}** (n={s['n']}, judged {s['judged']}) | "
                     f"{100 * s['success']:.1f}% | " + " | ".join(f"{s[d]:.2f}" if s[d] is not None
                                                              else "-" for d in DIMS)
                     + f" | {s['cost_usd']:.3f} | {s['seconds']:.0f} |")
    for name, p in PAPER.items():
        lines.append(f"| {name} (paper) | " + (f"{100 * p['success']:.1f}%" if "success" in p else "-")
                     + " | " + " | ".join(f"{p[d]:.2f}" for d in DIMS)
                     + f" | {p.get('cost_usd', '-')} | {p.get('seconds', '-')} |")

    lines += ["", "## By difficulty and subject (overall score, success rate)", "",
              "| Arm | Group | n | Success | Overall |", "|---|---|---|---|---|"]
    for arm in summary:
        for field in ("difficulty", "subject"):
            for g in sorted({rows[k.split(':')[0]][field] for k in state["results"]}):
                keys = [k for k in state["results"]
                        if k.endswith(":" + arm) and rows[k.split(":")[0]][field] == g]
                ok = [k for k in keys if state["results"][k].get("ok")
                      and state["results"][k]["metrics"].get("all_scenes_ok")]
                ov = _mean([state["evals"][k]["overall"] for k in keys if k in state["evals"]])
                lines.append(f"| {arm} | {g} | {len(keys)} | {100 * len(ok) / max(1, len(keys)):.0f}% | "
                             f"{ov if ov is not None else '-'} |")

    # Paired comparison: same theorem, critic on vs off.
    paired = [(state["evals"][f"{u}:critic_off"]["overall"], state["evals"][f"{u}:critic_on"]["overall"])
              for u in state.get("sample", [])
              if f"{u}:critic_off" in state["evals"] and f"{u}:critic_on" in state["evals"]]
    if paired:
        diffs = [b - a for a, b in paired]
        lines += ["", "## Critic ablation (paired by theorem)", "",
                  f"- pairs: {len(paired)}; mean overall off {statistics.mean(a for a, _ in paired):.3f} "
                  f"vs on {statistics.mean(b for _, b in paired):.3f} "
                  f"(mean difference {statistics.mean(diffs):+.3f}, "
                  f"on better in {sum(d > 0 for d in diffs)}, worse in {sum(d < 0 for d in diffs)}, "
                  f"tied in {sum(d == 0 for d in diffs)})"]
        for d in DIMS[:-1]:
            pd = [(state["evals"][f"{u}:critic_off"][d], state["evals"][f"{u}:critic_on"][d])
                  for u in state["sample"]
                  if f"{u}:critic_off" in state["evals"] and f"{u}:critic_on" in state["evals"]]
            lines.append(f"- {d}: off {statistics.mean(a for a, _ in pd):.3f} → "
                         f"on {statistics.mean(b for _, b in pd):.3f}")
    if "run_wall_s" in state:
        n = len(state["results"])
        lines += ["", f"Throughput: {n} videos in {state['run_wall_s']:.0f}s of wall-clock time "
                      f"({state['run_wall_s'] / max(1, n):.0f}s per video with jobs running concurrently)."]
    lines.append("Latency for mathvid is per job while all jobs were queued at once (critic-on jobs queued "
                 "behind critic-off ones), so it is not a single-job latency; throughput is the comparable number. "
                 "The paper's 1680 s is one job at a time.")
    abl = ROOT / "scene_ablation.json"
    if abl.exists():
        out = json.loads(abl.read_text())
        lines += ["", "## Critic ablation on identical storyboards (scene level, blind)", "",
                  f"Each of the {len(out)} scenes the critic repaired was judged twice, original and repaired "
                  "render, in random order, each call seeing one version only.", ""]
        for name, i in (("element_layout", "el"), ("visual_relevance", "vr")):
            diffs = [o[i][1] - o[i][0] for o in out]
            rng = random.Random(0)
            m = statistics.mean(diffs)
            pval = sum(abs(statistics.mean(x * rng.choice((1, -1)) for x in diffs)) >= abs(m)
                       for _ in range(20000)) / 20000
            lines.append(f"- {name}: {statistics.mean(o[i][0] for o in out):.3f} → "
                         f"{statistics.mean(o[i][1] for o in out):.3f} ({m:+.3f}; better {sum(d > 0 for d in diffs)}, "
                         f"worse {sum(d < 0 for d in diffs)}, same {sum(d == 0 for d in diffs)}; "
                         f"paired permutation p={pval:.3f})")
    rj = ROOT / "rejudge.json"
    if rj.exists():
        re_ = json.loads(rj.read_text())
        noise = statistics.mean(abs(v["overall"] - state["evals"][k]["overall"]) for k, v in re_.items())
        lines += ["", f"Judge noise: re-judging {len(re_)} videos moved the overall score by {noise:.3f} "
                      "on average, so differences under about 0.01 between 24-video means are not meaningful."]
    judge_cost = sum(e["judge_usage"]["cost_usd"] for e in state["evals"].values())
    lines.append(f"Judge cost: ${judge_cost:.2f} for {len(state['evals'])} videos.")
    out = "\n".join(lines) + "\n"
    (ROOT / "report.md").write_text(out)
    (ROOT / "summary.json").write_text(json.dumps(summary, indent=2))
    print(out)


def main() -> None:
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="cmd", required=True)
    run = sub.add_parser("run")
    run.add_argument("--per-cell", type=int, default=2)
    run.add_argument("--arms", nargs="*", choices=list(ARMS))
    j = sub.add_parser("judge")
    j.add_argument("--workers", type=int, default=4)
    sub.add_parser("report")
    args = parser.parse_args()
    {"run": cmd_run, "judge": cmd_judge, "report": cmd_report}[args.cmd](args)


if __name__ == "__main__":
    main()
