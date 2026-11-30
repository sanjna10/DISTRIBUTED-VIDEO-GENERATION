# mathvid: distributed math explainer video generation

Type a math question and get a narrated, animated explainer video. An LLM plans a
storyboard and writes [Manim](https://www.manim.community/) code for each scene.
Every scene is statically validated, rendered in a locked-down container, and
repaired automatically if it fails. Scenes render in parallel across Celery
workers.

```
                     ┌─ llm queue ─┐   ┌─ render queue ─────────────┐   ┌─ compose ─┐
mathvid submit ─► start_job ─► chord( generate ─► render ⇄ repair ) ─► FFmpeg concat ─► MinIO ─► presigned URL
                  (storyboard)       × N scenes in parallel             (Docker sandbox)
```

## Results so far

| | |
|---|---|
| End-to-end, 5-scene video | **241 s sequential → 72 s distributed (3.4×)** |
| Render throughput (20 real scenes, sandboxed) | 1 → 2 → 4 → 8 workers: **1.0× → 1.9× → 3.0× → 3.6×** (flattens at 5 performance cores on an M3 Pro) |
| Fault tolerance | render workers `kill -9`'d mid-task → tasks redelivered, orphaned containers removed, job finishes 5/5 |
| Security tests | 50/50 attack samples blocked, 0 false positives on real generated code, 8/8 sandbox probes contained |
| Scene success | 5/5 scenes in recent runs; 4–5 of 5 on the first try (rest fixed by the repair loop) |

## Architecture

| Component | File | Role |
|---|---|---|
| LLM | `llm.py`, `prompts.py` | Claude Haiku 5.5 with structured output; on a refusal, retries once on Sonnet 5.5 with server-side fallback |
| Static validator | `validator.py` | AST allowlist: imports, builtins, `_`-attributes, Manim file/config APIs, numpy I/O, LaTeX `\input`/`\write18`; neutralizes Manim's re-exported submodules |
| Sandbox | `sandbox.py` | `docker run --network none --read-only --cap-drop ALL --pids-limit --memory --cpus --init` |
| Tasks | `tasks.py`, `celery_app.py` | `llm` / `render` / `compose` queues; `acks_late` + `reject_on_worker_lost`; repair loop via `self.replace()` inside a chord |
| Storage | `storage.py` | MinIO with deterministic keys (`jobs/<id>/...`), so retries overwrite instead of duplicating |
| Local mode | `pipeline.py` | The same steps run sequentially in one process (development, baselines) |

## Running it

Requirements: macOS/Linux, [uv](https://docs.astral.sh/uv/), Docker, FFmpeg, and a LaTeX
install for local mode (BasicTeX plus the packages in the Manim docs).

```bash
cp .env.example .env                 # add ANTHROPIC_API_KEY
uv sync
docker pull manimcommunity/manim:v0.22.1

# Local mode (one process, scenes one at a time)
uv run mathvid run "Explain why the angles of a triangle sum to 180 degrees"

# Distributed mode
docker compose up -d                 # Redis + MinIO (console: http://localhost:9001)
RENDER_CONCURRENCY=4 scripts/workers.sh
uv run mathvid submit "Show visually why (a+b)^2 = a^2 + 2ab + b^2"

# Tests and benchmark
uv run pytest
uv run python scripts/benchmark_render.py --levels 1 2 4 8   # stop workers.sh first
```

## Roadmap

- [x] **Step 1: Core pipeline.** Storyboard → Manim code → render → repair loop → concat, with per-scene metrics
- [x] **Step 2: Security.** AST allowlist validator, attack test suite, reachability proof, Docker sandbox
- [x] **Step 3: Distribution.** Celery and Redis, parallel scenes with a chord, MinIO, fault tolerance, render benchmark
- [ ] **Step 4: Narration.** ElevenLabs TTS on a `tts` queue, generated *before* the code; real audio durations drive scene timing; FFmpeg `atempo`/`tpad` absorb residual drift; mux audio into the final video
- [ ] **Step 5: Real-time progress and UI.** Workers publish `{job, scene, stage}` to Redis pub/sub; FastAPI + Socket.IO push them to a Next.js page with per-scene progress bars and a player
- [ ] **Step 6: Visual critic.** Render keyframes, have a vision model flag overlaps, off-screen objects and wrong geometry, then repair (as in Code2Video and OmniManim)
- [ ] **Step 7: Benchmark.** Run TheoremExplainBench and compare render success, timing and quality against TheoremExplainAgent and Code2Video
- [ ] **Hardening.** Cleanup job for old MinIO objects; a per-job LLM token budget; a gVisor (`runsc`) runtime for the sandbox on Linux hosts

## Related work

TheoremExplainAgent (arXiv 2502.19400), Code2Video (2510.01174), OmniManim / See Before
You Code (2605.15585), ManimCode (2611.08294), Paper2Video (2510.05096). For safe
execution of generated code: STELP (2601.05467) and LlamaFirewall (2505.03574).
