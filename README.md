# mathvid: distributed math explainer video generation

Type a math question and get a narrated, animated explainer video. An LLM plans a
storyboard, each scene's narration is synthesized first, and the LLM then writes
[Manim](https://www.manim.community/) code sized to the measured speech length.
Every scene is statically validated, rendered in a locked-down container, and
repaired automatically if it fails. Scenes render in parallel across Celery
workers.

```
                                 per scene, all scenes in parallel
                  ┌──────────────────────────────────────────────────────────────┐
mathvid submit ─► start_job ─► chord( tts ─► generate ─► render ⇄ repair ─► sync+mux ) ─► concat ─► MinIO ─► URL
                  (storyboard)   (voice) (code sized   (Docker   (LLM)    (FFmpeg)
                                          to speech)   sandbox)
```

## Results so far

| | |
|---|---|
| End-to-end, 5-scene video | **241 s sequential → 72 s distributed (3.4×)** |
| Render throughput (20 real scenes, sandboxed) | 1 → 2 → 4 → 8 workers: **1.0× → 1.9× → 3.0× → 3.6×** (flattens at 5 performance cores on an M3 Pro) |
| Fault tolerance | render workers `kill -9`'d mid-task → tasks redelivered, orphaned containers removed, job finishes 5/5 |
| Security tests | 50/50 attack samples blocked, 0 false positives on real generated code, 8/8 sandbox probes contained |
| Narration sync | renders land within **0.4%** of the measured speech length; residual drift fixed by ≤0.4% video retime |
| Scene success | 5/5 scenes in recent runs; 4–5 of 5 on the first try (rest fixed by the repair loop) |

## Architecture

| Component | File | Role |
|---|---|---|
| LLM | `llm.py`, `prompts.py` | Claude Haiku 5.5 with structured output; on a refusal, retries once on Sonnet 5.5 with server-side fallback |
| Static validator | `validator.py` | AST allowlist: imports, builtins, `_`-attributes, Manim file/config APIs, numpy I/O, LaTeX `\input`/`\write18`; neutralizes Manim's re-exported submodules |
| Narration | `tts.py`, `av.py` | ElevenLabs (or macOS `say` for development). Speech is generated first and its length sets the scene target. Sync retimes the video by up to 10%, otherwise freezes the last frame or pads with silence; the voice is never time-stretched |
| Sandbox | `sandbox.py` | `docker run --network none --read-only --cap-drop ALL --pids-limit --memory --cpus --init` |
| Tasks | `tasks.py`, `celery_app.py` | `tts` / `llm` / `render` / `compose` queues; `acks_late` + `reject_on_worker_lost`; repair loop via `self.replace()` inside a chord |
| Storage | `storage.py` | MinIO with deterministic keys (`jobs/<id>/...`), so retries overwrite instead of duplicating |
| Local mode | `pipeline.py` | The same steps run sequentially in one process (development, baselines) |

## Running it

Requirements: macOS/Linux, [uv](https://docs.astral.sh/uv/), Docker, FFmpeg, and a LaTeX
install for local mode (BasicTeX plus the packages in the Manim docs).

```bash
cp .env.example .env                 # add ANTHROPIC_API_KEY (and ELEVENLABS_API_KEY for a real voice)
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
- [x] **Step 4: Narration.** TTS on a `tts` queue, generated *before* the code; measured speech length drives scene timing; FFmpeg retime/freeze/pad absorbs residual drift; every clip muxed to H.264 + AAC
  - next: ElevenLabs `with-timestamps` alignment so individual animations trigger on the words that mention them
- [ ] **Step 5: Real-time progress and UI.** Workers publish `{job, scene, stage}` to Redis pub/sub; FastAPI + Socket.IO push them to a Next.js page with per-scene progress bars and a player
- [ ] **Step 6: Visual critic.** Render keyframes, have a vision model flag overlaps, off-screen objects and wrong geometry, then repair (as in Code2Video and OmniManim)
- [ ] **Step 7: Benchmark.** Run TheoremExplainBench and compare render success, timing and quality against TheoremExplainAgent and Code2Video
- [ ] **Hardening.** Cleanup job for old MinIO objects; a per-job LLM token budget; a gVisor (`runsc`) runtime for the sandbox on Linux hosts

## Related work

TheoremExplainAgent (arXiv 2502.19400), Code2Video (2510.01174), OmniManim / See Before
You Code (2605.15585), ManimCode (2611.08294), Paper2Video (2510.05096). For safe
execution of generated code: STELP (2601.05467) and LlamaFirewall (2505.03574).
