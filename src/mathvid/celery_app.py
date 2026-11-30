"""Celery application: Redis as broker and result backend, four queues.

  tts      narration synthesis (I/O bound: ElevenLabs API, or local `say` in development)
  llm      storyboard planning, scene code generation, code repair (I/O bound: Claude API)
  render   sandboxed Manim renders (CPU bound: one Docker container per task)
  compose  FFmpeg concat + upload of the final video

Each queue gets its own worker pool, so CPU-heavy renders scale independently
of API-bound LLM calls.
"""

from celery import Celery

from . import config

app = Celery("mathvid", broker=config.REDIS_URL, backend=config.REDIS_URL,
             include=["mathvid.tasks"])

app.conf.update(
    task_serializer="json",
    result_serializer="json",
    accept_content=["json"],
    task_routes={
        "mathvid.start_job": {"queue": "llm"},
        "mathvid.tts_scene": {"queue": "tts"},
        "mathvid.generate_scene": {"queue": "llm"},
        "mathvid.repair_scene": {"queue": "llm"},
        "mathvid.render_scene": {"queue": "render"},
        "mathvid.critique_scene": {"queue": "llm"},
        "mathvid.finalize_scene": {"queue": "render"},
        "mathvid.compose": {"queue": "compose"},
    },
    # Reliability: a task is acknowledged only after it finishes, so if a worker
    # dies mid-render the message goes back on the queue and another worker runs it.
    task_acks_late=True,
    task_reject_on_worker_lost=True,
    # Renders are long and uneven; don't let one worker hoard queued tasks.
    worker_prefetch_multiplier=1,
    # Must exceed the longest task, or Redis redelivers a task that is still running.
    broker_transport_options={"visibility_timeout": 3600},
    task_track_started=True,
    result_expires=60 * 60 * 24,
    worker_hijack_root_logger=False,
)
