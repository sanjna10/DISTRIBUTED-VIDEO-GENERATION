# mathvid: Distributed Math Explainer Video Generation

**Type a question, get a narrated, animated explainer video.**
An LLM plans a storyboard, narration is synthesized, and the LLM writes
[Manim](https://www.manim.community/) animation code sized to the measured length
of the speech. Every scene is statically validated, rendered inside a locked-down
container, repaired automatically when it fails, reviewed by a visual critic, and
synced to its narration. Scenes are processed in parallel across Celery workers.

```bash
uv run mathvid submit "Explain why the sum of angles in a triangle is 180 degrees"
# job 060bdb6d: 6/6 scenes, 6 first try, 94.6s
# video: http://localhost:9000/mathvid/jobs/060bdb6d/final.mp4?...
```

![Frames from a generated video explaining why a triangle's angles sum to 180 degrees](docs/images/demo_frames.jpg)
<sub>Frames from a generated 112-second video (6 scenes, ElevenLabs narration), produced end to end with no human edits.</sub>

---

## Highlights

| | |
|---|---|
| **Benchmark** | 100% success on a 24-theorem stratified sample of [TheoremExplainBench](https://arxiv.org/abs/2502.19400) (best published agent: 93.8%), at **$0.03 per video** vs $1.16 |
| **Speed** | 5-scene video in **72 s** distributed vs 241 s sequential (**3.4×**); 48 benchmark videos in 18 minutes on one laptop |
| **Scaling** | render throughput 1 → 2 → 4 → 8 workers: **1.0× → 1.9× → 3.0× → 3.6×** |
| **Security** | LLM-written code passes an AST allowlist validator *and* a Docker sandbox: **50/50 attack samples blocked**, 0 false positives on real generated code, 8/8 sandbox escape probes contained |
| **Reliability** | workers `kill -9`'d mid-render → tasks redelivered, orphaned containers cleaned up, job still completes |
| **Visual quality** | a layout probe plus a vision critic repairs bad scenes; blind evaluation on identical storyboards: element layout **+0.051 (p = 0.012)**, visual relevance **+0.028 (p = 0.04)** |
| **Narration sync** | animations land within **1%** of the measured speech length; no audio time-stretching |
| **Tests** | 97 tests: validator attack suite, sandbox containment probes, A/V sync on real FFmpeg output, critic logic, layout probe on real renders |

---

## Contents

- [How it works](#how-it-works)
- [Architecture](#architecture)
- [Tech stack](#tech-stack)
- [Results](#results)
- [Design deep dives](#design-deep-dives)
- [Lessons learned](#lessons-learned)
- [Getting started](#getting-started)
- [Configuration](#configuration)
- [Project structure](#project-structure)
- [Testing](#testing)
- [Limitations and roadmap](#limitations-and-roadmap)
- [Related work](#related-work)

---

## How it works

For each request:

1. **Plan.** Claude turns the question into a storyboard of 3–6 scenes. Each scene has spoken narration and a concrete visual plan (equations in LaTeX, shapes, colors, order of appearance).
2. **Narrate first.** Each scene's narration is synthesized (ElevenLabs, or macOS `say` in development) and its length is measured with `ffprobe`. That length becomes the scene's target duration.
3. **Write code.** Claude writes a Manim scene file whose animations add up to the target duration.
4. **Validate.** An AST allowlist validator rejects unsafe code before it runs. Rejected code goes back to the LLM with the exact violations.
5. **Render in a sandbox.** The scene renders in a Docker container with no network, a read-only filesystem, no Linux capabilities, and CPU, memory and process limits.
6. **Repair.** If rendering fails, the error is sent back to Claude for a fix (up to 2 retries).
7. **Critique.** A layout probe injected into the scene reports overlapping text and off-screen objects from Manim's real bounding boxes. A vision model reviews keyframes for wrong math, wrong geometry, readability and fidelity to the plan. On serious issues the scene is repaired once, re-reviewed blind, and the better render is kept.
8. **Sync and mux.** The video is retimed by up to 10% to match the narration exactly (or the last frame is held, or silence is added). The voice is never time-stretched. Video and audio are muxed into one clip.
9. **Compose.** Scene clips are concatenated, subtitles (SRT) are generated, and everything is stored in MinIO behind a presigned URL.

Steps 2–8 run **independently per scene, in parallel**, across four specialized worker pools.

---

## Architecture

```mermaid
flowchart LR
    U[mathvid submit] --> SJ

    subgraph LLM[llm queue]
        SJ[start_job<br/>storyboard]
        GEN[generate_scene<br/>Manim code]
        REP[repair_scene<br/>fix from error]
        CRIT[critique_scene<br/>probe + vision review<br/>visual repair]
    end

    subgraph TTS[tts queue]
        T[tts_scene<br/>ElevenLabs / say]
    end

    subgraph RENDER[render queue]
        R[render_scene<br/>validate → sandbox]
        F[finalize_scene<br/>sync + mux]
    end

    subgraph COMPOSE[compose queue]
        C[compose<br/>concat + SRT + metrics]
    end

    SJ -- "chord: one chain per scene" --> T
    T --> GEN --> R
    R -- render failed --> REP --> R
    R -- rendered --> CRIT
    CRIT -- needs fix --> R
    CRIT -- accepted --> F
    F --> C
    C --> M[(MinIO<br/>clips, code, audio,<br/>review sheets, final.mp4)]

    B[(Redis<br/>broker + results)] -.-> LLM & TTS & RENDER & COMPOSE
```

### Queues

| Queue | Work | Bound by | Default concurrency |
|---|---|---|---|
| `tts` | narration synthesis | ElevenLabs API | 4 |
| `llm` | storyboard, code generation, error repair, visual critique and repair | Claude API | 6–10 |
| `render` | static validation, sandboxed Manim render, keyframe extraction, A/V sync | CPU | ~1 per performance core |
| `compose` | concat, subtitles, metrics, upload | I/O | 1 |

Separate pools let CPU-heavy rendering scale independently of API-bound LLM calls. An LLM call never occupies a render slot.

### Task flow

Each scene is one chain inside a Celery **chord**. The final `compose` step fires once every scene has finished or used up its retries. The repair loops move between queues with `self.replace()`: a task replaces itself with the next step, and the chord keeps waiting on the same slot.

```
start_job ─► chord(
               tts_scene ─► generate_scene ─► render_scene ─┬─ fail ─► repair_scene ─► render_scene (≤2×)
                                                             └─ ok ───► critique_scene ─┬─ fix ─► render_scene(visual) ─► critique_scene
                                                                                        └─ ok ──► finalize_scene
               × N scenes ) ─► compose
```

### Reliability

| Mechanism | Why |
|---|---|
| `task_acks_late` + `task_reject_on_worker_lost` | A message is acknowledged only after its task finishes, so a crashed worker's task goes back on the queue |
| `worker_prefetch_multiplier = 1` | Long, uneven renders aren't hoarded by one worker |
| Deterministic object keys (`jobs/<id>/scenes/scene_03.mp4`) | A retried task overwrites its own output instead of duplicating it |
| Deterministic container names (`mathvid-<job>-s03-attempt0`) | A redelivered render first removes any orphaned container left by the dead worker |
| Fresh output directory per attempt | A retry never reads half-written files |
| `docker run --init` + timeout recovery | Exit hangs can't block a worker; a complete video survives a hang on exit |
| Celery autoretry with exponential backoff + jitter | Transient API errors (rate limits, 5xx, connection) are retried; refusals and validation errors are not |

### Storage layout (MinIO)

```
jobs/<job_id>/
  storyboard.json          plan from the LLM
  audio/scene_XX.mp3       narration
  code/scene_XX_<attempt>.py   every code attempt (hardened, as executed)
  raw/scene_XX_<attempt>.mp4   every successful render, before sync
  review/scene_XX_<attempt>.png   contact sheets the critic saw
  scenes/scene_XX.mp4      final synced clip per scene
  final.mp4                the video
  subtitles.srt            subtitles
  metrics.json             per-scene attempts, errors, reviews, sync, tokens and cost
```

---

## Tech stack

| Layer | Technology | Used for |
|---|---|---|
| Language and tooling | Python 3.12, [uv](https://docs.astral.sh/uv/), pytest | project, dependencies, tests |
| LLM | Anthropic Claude API ([`anthropic`](https://github.com/anthropics/anthropic-sdk-python) SDK): **Claude Haiku 5.5** (generation, critic), **Claude Sonnet 5.5** (refusal fallback, benchmark judge) | storyboards, code, repairs, vision review; structured outputs via Pydantic; streaming |
| Animation | [Manim Community](https://www.manim.community/) v0.22, LaTeX | rendering math animations |
| Speech | [ElevenLabs](https://elevenlabs.io/) TTS (`eleven_multilingual_v2`), macOS `say` for development | narration |
| Media | FFmpeg / ffprobe (libx264, AAC), Pillow | sync, mux, concat, keyframes, contact sheets |
| Distributed tasks | [Celery](https://docs.celeryq.dev/) 5.7 (chords, task replacement, autoretry) | orchestration across four queues |
| Broker and results | Redis 7 | task messages and results |
| Object storage | [MinIO](https://min.io/) (S3-compatible), presigned URLs | all artifacts |
| Isolation | Docker (official `manimcommunity/manim` image) | sandboxed execution of generated code |
| Static analysis | Python `ast` | allowlist validator |
| Infrastructure | Docker Compose | Redis + MinIO |
| Data | Hugging Face datasets-server API | TheoremExplainBench download |

---

## Results

All numbers below were measured on an Apple M3 Pro (5 performance + 6 efficiency cores) with Claude Haiku 5.5 as the generator.

### TheoremExplainBench

[TheoremExplainBench](https://huggingface.co/datasets/TIGER-Lab/TheoremExplainBench) (Ku et al., 2025) has 240 theorems across math, physics, computer science and chemistry at three difficulty levels. I ran a **stratified sample of 24 theorems** (2 per subject × difficulty), each generated twice (critic off / on), and scored them with the paper's five-dimension rubric. The overall score is the geometric mean of the five dimensions.

| System | Success | Accuracy & depth | Visual relevance | Logical flow | Element layout | Visual consistency | **Overall** | $/video |
|---|---|---|---|---|---|---|---|---|
| **mathvid, critic on** | **100%** | 0.69 | 0.76 | 0.80 | **0.68** | 0.73 | **0.73** | **0.032** |
| mathvid, critic off | 100% | 0.69 | 0.74 | 0.80 | 0.66 | 0.73 | 0.72 | 0.024 |
| TheoremExplainAgent, o3-mini (paper) | 93.8% | 0.76 | 0.76 | 0.89 | 0.61 | 0.88 | 0.77 | 1.16 |
| TheoremExplainAgent, GPT-4o (paper) | 55.0% | 0.79 | 0.79 | 0.89 | 0.59 | 0.87 | 0.78 | – |
| Human-made Manim videos (paper) | – | 0.80 | 0.81 | 0.70 | 0.73 | 0.87 | 0.77 | – |

How to read this:
- **Success rate and cost compare directly.** All 48 videos rendered every scene, with a stricter repair budget than the paper's (2 retries per scene vs 5). Generation cost $0.024–0.032 per video vs $1.16.
- **Quality scores are comparable in method, not identical.** The paper's judges were GPT-4o and Gemini 2.0 Flash. Mine is Claude Sonnet 5.5 running the same rubric (different from the generator, to limit self-preference). Visual consistency is judged from filmstrips of frames rather than video, which likely accounts for part of the 0.73 vs 0.88 gap. The paper doesn't state its 1–5 → 0–1 mapping, so I used score / 5.
- **The largest real gap is accuracy and depth** (0.69 vs 0.76). Haiku's explanations are correct but shallow; this is the main thing to improve.
- **Element layout beats both published agents** (0.68 vs 0.61) and approaches human-made videos (0.73).
- **Judge noise:** re-judging the same video moves its overall score by 0.018 on average, so differences under about 0.01 between 24-video means aren't meaningful.

Breakdowns by subject and difficulty are in the [full benchmark report](docs/benchmark-theoremexplainbench.md).

### Does the visual critic help?

Two experiments, with different answers:

| Experiment | Result |
|---|---|
| Whole videos, critic on vs off (24 theorems, generated independently) | overall +0.002 (p = 0.82): **not detectable**. Two separate generations of the same theorem differ by ~0.08 sd, which swamps a small effect |
| **Same storyboard, original vs repaired render** (27 repaired scenes, judged blind in random order) | element layout **0.620 → 0.671 (p = 0.012)**, visual relevance **0.720 → 0.748 (p = 0.04)** |

The critic flagged 34 of 127 scenes (27%) and kept 27 of its repairs (79%). Only about 1 in 5 scenes changes, so a +0.05 scene-level gain becomes about +0.01 per video. That matches the first experiment, and it's below what 24 videos can detect.

Examples of the critic at work (top: original, bottom: after repair):

**Overlap fixed.** The probe found the α label covering 57% of the "α + β + γ" equation (frames 5–6); the repair moved it clear.

![Critic fixing an overlapping label](docs/images/critic_overlap_fix.jpg)

**Math error fixed.** Rings of a circle "unrolled" into a triangle with base ≈ 4× its height, contradicting the 2πr label beneath it. After repair the ratio is ≈ 6.2, matching 2π ≈ 6.28.

![Critic fixing a wrong proportion](docs/images/critic_circle_fix.jpg)

### Distribution and scaling

| Measurement | Result |
|---|---|
| 5-scene video, one process vs distributed | 241 s → **72 s (3.4×)**; 156 s of scene work completed in 72 s of wall-clock time |
| Render throughput, 20 real scenes, sandboxed | 1 worker 82.0 s · 2: 43.5 s · 4: 27.6 s · 8: 22.9 s → **1.0× / 1.9× / 3.0× / 3.6×** (14.6 → 52.5 scenes/min) |
| Scaling limit | flattens past 4–5 workers: the M3 Pro has 5 performance cores; extra renders land on efficiency cores |
| Benchmark throughput | **48 videos in 1,072 s** (~22 s per video, all jobs concurrent) |
| Single job, end to end | ~1.5–2 minutes for a 5–6 scene video with critic and narration |
| Sandbox overhead | ~1.5 s per render (3.2 s vs 1.6 s locally) |

### Security

| Test suite | Result |
|---|---|
| Attack samples (imports, `eval`/`exec`, reflection escapes, Manim re-exported modules, LaTeX file reads, numpy file I/O, frame introspection) | **50 / 50 blocked** |
| Malformed or structurally invalid files | 9 / 9 rejected |
| All real scenes generated by the LLM | **0 false positives** |
| Attribute-graph reachability search from every usable name | no path to `os`, `sys`, `subprocess`, `ctypes`, …; mutation-tested |
| Sandbox probes run with production flags (network, root writes, host files, scene file writes, fork bomb, 4 GB allocation, capabilities) | **8 / 8 contained** |

### Narration and cost

| Measurement | Result |
|---|---|
| Rendered length vs measured speech | within **0.4%** (macOS voice) and **0.8%** (ElevenLabs) on every scene |
| Sync correction applied | retime 0.992×–1.004×; freeze/pad fallbacks never needed |
| Generation cost per video (Haiku 5.5) | $0.024 (critic off) – $0.032 (critic on) |
| Judge cost per video (Sonnet 5.5) | ~$0.03 |
| ElevenLabs usage | ~1,600 characters per 5–6 scene video |

---

## Design deep dives

### 1. Running LLM-written code safely

Generated code is untrusted, so there are two independent layers. Static analysis of Python can never be complete on its own.

**Layer 1: AST allowlist validator** ([`validator.py`](src/mathvid/validator.py))

- **Imports:** only `from manim import *`, `numpy as np` and `math`, all at the top of the file.
- **Structure:** exactly one `GeneratedScene(Scene)` class; module level may contain only imports, definitions and constants; no decorators, metaclasses, `with`, `global` or `async`.
- **Names and attributes:** nothing starting with `_` (this closes the `().__class__.__bases__[0].__subclasses__()` family of escapes). Dangerous builtins are blocked (`eval`, `exec`, `open`, `getattr`, `type`, `vars`, …), as are frame and traceback introspection (`gi_frame`, `f_globals`, `tb_frame`, …).
- **Manim's own escape hatches:** `from manim import *` re-exports 24 modules (`utils.commands.os` reaches the OS) and file APIs like `open_file`, `SVGMobject` and `config`. Those APIs are blocked. The modules are **neutralized** rather than rejected: after the imports, the validator inserts `utils = core = color = … = None`. Rejecting them by name had caused false positives, since the LLM names variables `color` and `unit`.
- **LaTeX:** `\input`, `\write18`, `\openin`, `\usepackage` and similar are blocked. Without this, `MathTex(r"\input{/etc/passwd}")` would print a host file into the video.
- **Proof, not just examples:** a test searches the attribute graph from every name generated code can use and asserts that no allowed path leads to a dangerous module. Mutation testing shows the search catches a removed block.

**Layer 2: container sandbox** ([`sandbox.py`](src/mathvid/sandbox.py))

```
docker run --rm --init --network none --read-only --tmpfs /tmp:size=256m
           --memory 1g --memory-swap 1g --cpus 1 --pids-limit 128
           --cap-drop ALL --security-opt no-new-privileges
           -v scene.py:/work/scene.py:ro -v media:/out:rw  manimcommunity/manim:v0.22.1
```

Whatever slips past the validator still can't reach the network, write outside its output directory, escalate privileges, fork-bomb the host, or run forever.

### 2. Narration-driven timing

Most pipelines write the animation first and then stretch audio to fit. That's audible. Here the **speech is generated first**, its length is measured, and the code generator is told the target duration. Renders land within 1%. The remaining drift is absorbed by [`av.py`](src/mathvid/av.py):

| Mismatch | Action |
|---|---|
| ≤ 10% | retime the **video** (`setpts`) to match exactly |
| video too short | hold the last frame (`tpad`) |
| video too long | pad the audio with silence |

Every clip is encoded identically (H.264 + AAC 44.1 kHz stereo, with a silent track if needed), so the final concat is a lossless stream copy.

### 3. The visual critic

**Layout probe** ([`probe.py`](src/mathvid/probe.py)): trusted code appended to each scene *after* validation. It wraps `Scene.play` so that after every animation it inspects what's on screen using Manim's real bounding boxes, and records text-on-text overlaps and objects past the frame edge, with timestamps. It's deterministic, exact and free. It also records when each animation ends, so the critic sees settled frames, not mid-transition ones.

**Vision critic** ([`critic.py`](src/mathvid/critic.py)): up to 6 settled keyframes are tiled into one numbered contact sheet and sent with the scene's plan, narration and probe findings. The model returns structured issues (`blocker` / `major` / `minor` × `math` / `geometry` / `overlap` / …). Probe findings force a revision even if the model misses them.

**Repair and selection:** one visual repair per scene. The repaired render is **reviewed from scratch, without being told what was fixed**, and kept only if it scores strictly better. A failed or worse repair falls back to the original, so the critic can't make a video worse.

### 4. Evaluation methodology

- Stratified sampling (subject × difficulty), fixed seed, resumable runs keyed by (theorem, arm).
- A judge model different from the generator, to limit self-preference bias.
- The judge's noise was measured (re-judging) before any differences were interpreted.
- The ablation was redesigned when the first design couldn't isolate the effect. The second design is paired on identical storyboards, blind and randomized, with a permutation test.
- Per-job token accounting turns cost per video into a measured number, not an estimate.

---

## Lessons learned

Real problems found while building this, each now covered by a fix or a test:

1. **A repair can look better while being mathematically worse.** A visual repair turned three angle wedges (which together form 180°) into three separate half-circles, each drawn as 180°. The critic gave it a perfect score because it now matched the plan. Fix: explicit geometric invariants in the critic prompt, and math correctness ranked above plan fidelity.

   ![A repair that fixed the colors but broke the geometry](docs/images/critic_trap_repair.jpg)
   <sub>Top: original (one combined straight angle, which is correct). Bottom: the "repair" (colors now match, but each angle is drawn as a 180° arc). With the geometric rule, the critic now flags the bottom version as a blocker and keeps the top one.</sub>
2. **Pairwise judges anchor on what they're told.** A "which is better, A or B?" judge, shown the list of problems the fix addressed, picked that broken repair **6 out of 6 times, with both Haiku and Sonnet**. It checked the listed items and missed the new error. The pipeline uses blind re-review instead.
3. **Killing a worker doesn't kill its container.** After a `kill -9`, the orphaned render kept writing to the same directory as the redelivered task, and LaTeX failed on the race. Fix: deterministic container names (remove any orphan before starting) and a fresh directory per attempt.
4. **Name-based blocklists cause false positives.** Blocking Manim's module names rejected 5 of 14 real scenes that used `color` as a variable. Neutralizing the modules instead gave 0 false positives with the same protection.
5. **The LLM knows old APIs.** Haiku kept writing `Sector(outer_radius=…)` (removed in newer Manim) and drawing reflex angles with `Angle.from_three_points`. Version-specific API notes and a safe `interior_angle` helper in the prompt fixed both.
6. **Comparing whole videos is a weak experiment.** Independent generations vary more than the effect being measured. Holding the storyboard fixed turned "no detectable effect" into a significant one.
7. **Hardware limits show up in benchmarks.** Speedup flattened at 4–5 workers: the CPU has 5 performance cores.

---

## Getting started

### Prerequisites

- macOS or Linux
- [uv](https://docs.astral.sh/uv/) (Python 3.12 is installed automatically)
- Docker (Docker Desktop on macOS)
- FFmpeg
- An [Anthropic API key](https://console.anthropic.com/)
- Optional: an [ElevenLabs API key](https://elevenlabs.io/). Only the **Text to Speech** permission is needed. Without it, macOS `say` is used.
- For local mode only (rendering outside Docker): LaTeX

On macOS with Homebrew:

```bash
brew install uv ffmpeg
brew install --cask docker basictex          # then open Docker once
# LaTeX packages Manim needs (local mode only)
sudo /Library/TeX/texbin/tlmgr update --self
sudo /Library/TeX/texbin/tlmgr install standalone preview doublestroke relsize fundus-calligra \
     wasysym physics dvisvgm rsfs wasy cm-super
```

### Install

```bash
git clone https://github.com/sanjna10/DISTRIBUTED-VIDEO-GENERATION.git
cd DISTRIBUTED-VIDEO-GENERATION
uv sync
cp .env.example .env                          # add ANTHROPIC_API_KEY (and ELEVENLABS_API_KEY)
docker pull manimcommunity/manim:v0.22.1      # sandbox image
```

### Run locally (single process)

Scenes are processed one at a time; useful for development.

```bash
uv run mathvid run "Explain why the sum of angles in a triangle is 180 degrees"
# -> output/<job_id>/final.mp4, metrics.json, and every attempt per scene
```

### Run distributed

```bash
docker compose up -d                           # Redis :6379, MinIO :9000 (console :9001)
RENDER_CONCURRENCY=4 scripts/workers.sh        # tts, llm, render and compose worker pools
```

In another terminal:

```bash
uv run mathvid submit "Show visually why (a+b)^2 = a^2 + 2ab + b^2"
uv run mathvid submit "Area of a circle by unrolling rings" --no-wait   # returns a job id
uv run mathvid status <job_id>
```

The MinIO console at http://localhost:9001 (user `mathvid`, password `mathvid-dev-secret` by default) shows every artifact of every job.

### CLI

| Command | Does |
|---|---|
| `mathvid run "<prompt>"` | whole pipeline in this process, scenes sequential |
| `mathvid submit "<prompt>" [--no-wait] [--timeout S]` | submit to the workers; prints the video URL when done |
| `mathvid status <job_id>` | state, or the result with the video URL |

---

## Configuration

All settings are environment variables (read from `.env`).

| Variable | Default | Meaning |
|---|---|---|
| `ANTHROPIC_API_KEY` | – | Claude API key (required) |
| `MATHVID_MODEL` | `claude-haiku-5-5` | generator model (storyboard, code, repairs) |
| `MATHVID_FALLBACK_MODEL` | `claude-sonnet-5-5` | retried only if the generator refuses a request |
| `MATHVID_EFFORT` | `high` | model effort level |
| `MATHVID_CRITIC` | `on` | visual critic on/off |
| `MATHVID_CRITIC_MODEL` | = `MATHVID_MODEL` | model for the visual critic |
| `MATHVID_MAX_VISUAL_REPAIRS` | `1` | visual repairs per scene |
| `MATHVID_CRITIC_FRAMES` | `6` | keyframes per review |
| `MATHVID_JUDGE_MODEL` | `claude-sonnet-5-5` | benchmark judge |
| `MATHVID_MAX_REPAIRS` | `2` | error repairs per scene |
| `MATHVID_QUALITY` | `l` | Manim quality: `l` 480p15, `m` 720p30, `h` 1080p60 |
| `MATHVID_RENDER_TIMEOUT` | `180` | seconds per render |
| `MATHVID_SANDBOX` | `docker` | `docker` (sandboxed) or `local` (development only) |
| `MATHVID_SANDBOX_IMAGE` | `manimcommunity/manim:v0.22.1` | render image |
| `MATHVID_SANDBOX_MEMORY` / `_CPUS` | `1g` / `1` | per-render limits |
| `MATHVID_TTS` | `auto` | `auto` (ElevenLabs if a key is set, else `say`), `elevenlabs`, `say`, `none` |
| `ELEVENLABS_API_KEY` | – | ElevenLabs key |
| `ELEVENLABS_VOICE_ID` | `JBFqnCBsd6RMkjVDRZzb` | voice |
| `ELEVENLABS_MODEL` | `eleven_multilingual_v2` | TTS model (`eleven_flash_v2_5` is cheaper) |
| `MATHVID_SAY_VOICE` / `_RATE` | `Samantha` / `175` | macOS voice and words per minute |
| `MATHVID_AUDIO_LEAD_S` / `_TAIL_S` | `0.3` / `0.6` | silence before and after narration in each scene |
| `MATHVID_MAX_RETIME` | `0.10` | largest video speed change used for sync |
| `MATHVID_REDIS_URL` | `redis://localhost:6379/0` | broker and result backend |
| `MATHVID_MINIO_ENDPOINT` | `localhost:9000` | object storage |
| `MINIO_ACCESS_KEY` / `MINIO_SECRET_KEY` | `mathvid` / `mathvid-dev-secret` | MinIO credentials (change for anything beyond local use) |
| `MATHVID_MINIO_BUCKET` | `mathvid` | bucket |
| `MATHVID_PRESIGNED_URL_HOURS` | `24` | lifetime of video links |
| `MATHVID_OUTPUT_DIR` / `MATHVID_WORK_DIR` | `output` / `output/work` | local outputs and worker scratch space |

Worker pool sizes are set when starting `scripts/workers.sh`: `TTS_CONCURRENCY`, `LLM_CONCURRENCY`, `RENDER_CONCURRENCY`.

---

## Project structure

```
src/mathvid/
  cli.py          mathvid run | submit | status
  config.py       all settings (environment variables)
  schemas.py      Pydantic models: Storyboard, Scene, SceneCode, Critique, VisualIssue
  prompts.py      system prompts: storyboard, code, repair, critic, visual repair
  llm.py          Claude calls, structured output, refusal fallback, token and cost tracking
  pipeline.py     single-process pipeline; shared scene logic (narrate, visual pass)
  validator.py    AST allowlist validator + harden() (module neutralization)
  sandbox.py      locked-down docker run
  render.py       validate → harden → probe → render; concat; timeout recovery
  probe.py        layout probe injected into scenes (overlaps, off-screen, checkpoints)
  critic.py       keyframes, contact sheets, vision review, scoring
  tts.py          ElevenLabs / say
  av.py           sync planning and FFmpeg mux
  subtitles.py    SRT from narration and measured timings
  storage.py      MinIO helpers, presigned URLs
  celery_app.py   Celery app, queues and reliability settings
  tasks.py        distributed pipeline (chord of per-scene chains)
  judge.py        TheoremExplainBench-style evaluator
scripts/
  workers.sh            start the four worker pools
  benchmark_render.py   render throughput at 1/2/4/8 workers
  layout_audit.py       re-render published scenes with the probe
  teb_bench.py          TheoremExplainBench: run, judge, report (resumable)
tests/
  test_validator.py     attack corpus, structure, false positives, reachability proof
  test_sandbox.py       containment probes with production flags
  test_av.py            sync decisions + real FFmpeg output + subtitles
  test_critic.py        frame selection, scoring, probe on real renders
docs/
  benchmark-theoremexplainbench.md   full benchmark report
docker-compose.yml      Redis + MinIO
```

About 3,200 lines of Python across source, scripts and tests.

---

## Testing

```bash
uv run pytest            # 97 tests; sandbox and probe tests need Docker running
```

| Suite | What it proves |
|---|---|
| `test_validator.py` | 50 attacks blocked, 9 malformed files rejected, real scenes accepted, module neutralization works, no reachable path to dangerous modules |
| `test_sandbox.py` | no network, read-only root, scene file immutable, host files invisible, only `/out` writable, fork bomb stopped, memory capped, zero capabilities |
| `test_av.py` | sync method chosen correctly; output has exact duration, frame rate and an audio track; synced clips concat without re-encoding; subtitle timing |
| `test_critic.py` | frame selection keeps start and end; probe findings force revision; scoring; probe detects overlap and off-screen objects on real renders and stays quiet on clean ones |

Benchmarks:

```bash
uv run python scripts/benchmark_render.py --levels 1 2 4 8     # stop workers.sh first
uv run python scripts/layout_audit.py
uv run python scripts/teb_bench.py run --per-cell 2            # needs workers.sh running
uv run python scripts/teb_bench.py judge
uv run python scripts/teb_bench.py report                      # writes output/teb/report.md
```

---

## Limitations and roadmap

**Known limitations**

- Explanations are correct but shallower than the best published agent (accuracy and depth 0.69 vs 0.76).
- Benchmark quality scores use a Claude judge, not the paper's GPT-4o/Gemini setup, so they're comparable in method only. The sample is 24 of 240 theorems.
- The validator's reachability proof covers names and classes, not attributes that exist only on runtime instances. The sandbox covers that gap.
- Default MinIO credentials and a presigned-URL scheme are fine for local use only.

**Roadmap**

- [x] Core pipeline with error repair and per-scene metrics
- [x] Security: AST validator, attack suite, reachability proof, Docker sandbox
- [x] Distribution: Celery queues, chords, MinIO, fault tolerance, scaling benchmark
- [x] Narration: TTS-first timing, A/V sync, ElevenLabs
- [x] Visual critic: layout probe, vision review, blind re-review
- [x] Benchmark: TheoremExplainBench with ablations, cost tracking, subtitles
- [ ] **Real-time UI:** workers publish progress to Redis pub/sub; FastAPI + Socket.IO push it to a Next.js page with per-scene progress bars and a player
- [ ] **Depth:** a planning step that adds proof sketches, worked examples and applications, targeting the accuracy-and-depth gap
- [ ] **Word-level sync:** ElevenLabs timestamps, so each animation starts on the word that mentions it
- [ ] **Hardening:** expiry for old MinIO objects, per-job token budget, gVisor (`runsc`) runtime on Linux
- [ ] **Full benchmark:** all 240 theorems

---

## Related work

- **TheoremExplainAgent / TheoremExplainBench:** Ku et al., *Towards Video-based Multimodal Explanations for LLM Theorem Understanding*, [arXiv:2502.19400](https://arxiv.org/abs/2502.19400)
- **Code2Video:** a code-centric Planner–Coder–Critic paradigm for educational videos, [arXiv:2510.01174](https://arxiv.org/abs/2510.01174)
- **See Before You Code (OmniManim):** visual priors for spatially aware animation generation, [arXiv:2605.15585](https://arxiv.org/abs/2605.15585)
- **ManimCode:** learning visual self-correction for educational animation, [arXiv:2611.08294](https://arxiv.org/abs/2611.08294)
- **Paper2Video:** automatic presentation videos from papers, [arXiv:2510.05096](https://arxiv.org/abs/2510.05096)
- **Safe execution of generated code:** STELP, [arXiv:2601.05467](https://arxiv.org/abs/2601.05467); LlamaFirewall, [arXiv:2505.03574](https://arxiv.org/abs/2505.03574)
