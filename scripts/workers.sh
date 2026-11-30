#!/usr/bin/env bash
# Start one Celery worker pool per queue. Ctrl-C stops all of them.
#   RENDER_CONCURRENCY=6 scripts/workers.sh
set -euo pipefail
cd "$(dirname "$0")/.."

LLM_CONCURRENCY="${LLM_CONCURRENCY:-6}"        # API-bound: cheap to run many
RENDER_CONCURRENCY="${RENDER_CONCURRENCY:-4}"  # CPU-bound: ~1 per spare core (each render = 1 sandboxed CPU)

export PATH="/Library/TeX/texbin:$PATH"
# macOS: allow forked workers to initialize Objective-C classes (cairo/pango via manim).
export OBJC_DISABLE_INITIALIZE_FORK_SAFETY=YES
export PYTHONWARNINGS=ignore

celery_worker() {
  uv run celery -A mathvid.celery_app worker --loglevel=INFO "$@" &
}

celery_worker -Q tts     -c "${TTS_CONCURRENCY:-4}" -n "tts@%h"
celery_worker -Q llm     -c "$LLM_CONCURRENCY"    -n "llm@%h"
celery_worker -Q render  -c "$RENDER_CONCURRENCY" -n "render@%h"
celery_worker -Q compose -c 1                     -n "compose@%h"

trap 'kill $(jobs -p) 2>/dev/null; wait' INT TERM
echo "workers started: tts=${TTS_CONCURRENCY:-4} llm=$LLM_CONCURRENCY render=$RENDER_CONCURRENCY compose=1 (Ctrl-C to stop)"
wait
