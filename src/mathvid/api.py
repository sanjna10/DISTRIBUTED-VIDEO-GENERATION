"""HTTP + Socket.IO API for the real-time UI (Step 5).

    uv run uvicorn mathvid.api:asgi --port 8000

REST
  POST /api/jobs               submit {"prompt": ..., "critic": true|false|null}
  GET  /api/jobs               recent jobs
  GET  /api/jobs/{id}          job record + full event history
  GET  /api/jobs/{id}/cues     subtitle cues (JSON) for the finished video
  GET  /api/files/{key}        a job artifact: text inline, media via a presigned MinIO URL
  GET  /api/cluster            workers, their queues and active tasks, queue depths
  GET  /api/health

Socket.IO
  client -> "join" {job_id}    enter the job's room; the ack returns its event history
  client -> "leave" {job_id}
  client -> "watch_jobs"       receive every job-level event and cluster snapshots
  server -> "event"            one progress event (see events.py)
  server -> "job"              a job-level event, for the job list
  server -> "cluster"          a cluster snapshot, every few seconds

Workers never talk to this process: they publish to Redis, and one subscriber here
fans events out to the rooms. Any number of API replicas can run side by side.
"""

import asyncio
import contextlib
import json
import logging
import time

import redis.asyncio as aioredis
import socketio
from celery.result import AsyncResult
from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import PlainTextResponse, RedirectResponse
from pydantic import BaseModel, Field

from . import config, events, storage, subtitles
from .celery_app import app as celery_app

log = logging.getLogger("mathvid.api")

QUEUES = ["tts", "llm", "render", "compose"]
CLUSTER_EVERY_S = 3.0
RECONCILE_EVERY_S = 5.0
TEXT_TYPES = {".py": "text/x-python", ".json": "application/json", ".srt": "application/x-subrip"}

sio = socketio.AsyncServer(async_mode="asgi", cors_allowed_origins=config.UI_ORIGINS)


@contextlib.asynccontextmanager
async def lifespan(_app: FastAPI):
    loops = [asyncio.create_task(_fanout()), asyncio.create_task(_cluster_loop()),
             asyncio.create_task(_reconcile_loop())]
    yield
    for t in loops:
        t.cancel()


api = FastAPI(title="mathvid", lifespan=lifespan)
api.add_middleware(CORSMiddleware, allow_origins=config.UI_ORIGINS,
                   allow_methods=["*"], allow_headers=["*"])
asgi = socketio.ASGIApp(sio, other_asgi_app=api)


# ---------------------------------------------------------------- REST

class JobRequest(BaseModel):
    prompt: str = Field(min_length=3, max_length=500)
    critic: bool | None = None


@api.post("/api/jobs", status_code=201)
async def create_job(req: JobRequest):
    from .tasks import submit_job
    options = {} if req.critic is None else {"critic": req.critic}
    job_id = await asyncio.to_thread(submit_job, req.prompt.strip(), options)
    return {"job_id": job_id}


@api.get("/api/jobs")
async def list_jobs(limit: int = 30):
    return await asyncio.to_thread(events.recent_jobs, min(limit, 200))


@api.get("/api/jobs/{job_id}")
async def get_job(job_id: str):
    record = await asyncio.to_thread(events.job, job_id)
    if record is None:
        raise HTTPException(404, "unknown job")
    return record | {"events": await asyncio.to_thread(events.history, job_id)}


@api.get("/api/jobs/{job_id}/cues")
async def get_cues(job_id: str):
    def load():
        metrics = storage.get_json(storage.job_key(job_id, "metrics.json"))
        board = storage.get_json(storage.job_key(job_id, "storyboard.json"))
        ok = [r for r in sorted(metrics["reports"], key=lambda r: r["index"]) if r["ok"]]
        return [{"start": round(a, 3), "end": round(b, 3), "text": t}
                for a, b, t in subtitles.cues(board, ok)]
    try:
        return await asyncio.to_thread(load)
    except Exception as e:
        raise HTTPException(404, f"no cues yet: {e}") from e


@api.get("/api/files/{key:path}")
async def get_file(key: str):
    if not key.startswith("jobs/") or ".." in key:
        raise HTTPException(404)
    suffix = key[key.rfind("."):] if "." in key else ""
    try:
        if suffix in TEXT_TYPES:
            data = await asyncio.to_thread(storage.get_bytes, key)
            return PlainTextResponse(data.decode(errors="replace"), media_type=TEXT_TYPES[suffix])
        return RedirectResponse(await asyncio.to_thread(storage.presigned_url, key))
    except Exception as e:
        raise HTTPException(404, str(e)) from e


@api.get("/api/cluster")
async def get_cluster():
    return await latest_cluster()


@api.get("/api/health")
async def health():
    out = {"redis": False, "minio": False}
    with contextlib.suppress(Exception):
        out["redis"] = await asyncio.to_thread(events.client().ping)
    with contextlib.suppress(Exception):
        await asyncio.to_thread(storage.client)
        out["minio"] = True
    return out


# ---------------------------------------------------------------- Socket.IO

@sio.event
async def join(sid, data):
    job_id = str((data or {}).get("job_id", ""))[:32]
    await sio.enter_room(sid, f"job:{job_id}")
    # Joined before reading history, so nothing falls in between; clients de-duplicate by seq.
    return await asyncio.to_thread(events.history, job_id)


@sio.event
async def leave(sid, data):
    await sio.leave_room(sid, f"job:{str((data or {}).get('job_id', ''))[:32]}")


@sio.event
async def watch_jobs(sid, _data=None):
    await sio.enter_room(sid, "dashboard")
    return await latest_cluster()


# ---------------------------------------------------------------- background loops

async def _fanout():
    """Forward every worker event from Redis pub/sub to the matching Socket.IO room."""
    while True:
        try:
            r = aioredis.from_url(config.REDIS_URL, decode_responses=True)
            pubsub = r.pubsub()
            await pubsub.psubscribe(events.CHANNEL_PREFIX + "*")
            async for msg in pubsub.listen():
                if msg["type"] != "pmessage":
                    continue
                event = json.loads(msg["data"])
                await sio.emit("event", event, room=f"job:{event['job_id']}")
                if event["type"] == "job":
                    await sio.emit("job", event, room="dashboard")
        except asyncio.CancelledError:
            raise
        except Exception as e:  # Redis restart: reconnect, clients replay history on rejoin
            log.warning("event fan-out lost Redis (%s); reconnecting", e)
            await asyncio.sleep(1)


def cluster_snapshot() -> dict:
    """Which workers are up, what they consume, what they are doing, and queue backlogs."""
    insp = celery_app.control.inspect(timeout=0.6)
    queues = insp.active_queues() or {}
    active = insp.active() or {}
    stats = insp.stats() or {}
    workers = []
    for name in sorted(set(queues) | set(active)):
        tasks = active.get(name, [])
        workers.append({
            "name": name,
            "queues": [q["name"] for q in queues.get(name, [])],
            "concurrency": stats.get(name, {}).get("pool", {}).get("max-concurrency"),
            "active": [_describe_task(t) for t in tasks],
        })
    r = events.client()
    depth = {q: sum(r.llen(k) for k in [q] + [f"{q}\x06\x16{p}" for p in (3, 6, 9)])
             for q in QUEUES}
    return {"ts": time.time(), "workers": workers, "queue_depth": depth}


_cluster_cache: dict = {}


async def latest_cluster(max_age_s: float = 2 * CLUSTER_EVERY_S) -> dict:
    """A broadcast inspect waits out its whole timeout (~2s), so serve a recent snapshot."""
    snap = _cluster_cache.get("snap")
    if snap is None or time.time() - snap["ts"] > max_age_s:
        snap = _cluster_cache["snap"] = await asyncio.to_thread(cluster_snapshot)
    return snap


def _describe_task(task: dict) -> dict:
    """compose(reports, job_id, ...); every other task takes (job_id, index_or_prompt, ...)."""
    name = task["name"].removeprefix("mathvid.")
    args = task.get("args")
    args = args if isinstance(args, list) else []
    job_id = args[1] if name == "compose" and len(args) > 1 else (args[0] if args else None)
    index = args[1] if name != "compose" and len(args) > 1 and isinstance(args[1], int) else None
    return {"task": name, "job_id": job_id if isinstance(job_id, str) else None, "index": index}


async def _cluster_loop():
    while True:
        await asyncio.sleep(CLUSTER_EVERY_S)
        try:
            # Skip the broadcast inspect when nobody is watching.
            if sio.manager.rooms.get("/", {}).get("dashboard"):
                snap = _cluster_cache["snap"] = await asyncio.to_thread(cluster_snapshot)
                await sio.emit("cluster", snap, room="dashboard")
        except asyncio.CancelledError:
            raise
        except Exception as e:
            log.warning("cluster snapshot failed: %s", e)


def reconcile() -> list[str]:
    """Mark jobs failed when Celery says they crashed without emitting a final event.

    A task that raises (rather than reporting a failed scene) fails the chord, and
    the chord callback (compose, which shares the job id) is marked FAILURE.
    """
    fixed = []
    for job_id in events.active_jobs():
        res = AsyncResult(job_id, app=celery_app)
        if res.state == "FAILURE":
            events.emit(job_id, "job", status="failed", error=f"worker error: {res.result!s}"[:500])
            fixed.append(job_id)
        elif res.state == "SUCCESS" and isinstance(res.result, dict):
            record = events.job(job_id) or {}
            if record.get("status") not in events.TERMINAL:
                status = "done" if res.result.get("ok") else "failed"
                events.emit(job_id, "job", status=status, final_key=res.result.get("final_key"))
                fixed.append(job_id)
    return fixed


async def _reconcile_loop():
    while True:
        await asyncio.sleep(RECONCILE_EVERY_S)
        try:
            await asyncio.to_thread(reconcile)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            log.warning("reconcile failed: %s", e)
