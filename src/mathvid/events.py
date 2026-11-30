"""Live progress events (Step 5): workers publish, the API fans them out over Socket.IO.

Every event is
  1. appended to a per-job log (Redis list), so a browser that connects late, or
     reconnects, replays the whole history, and
  2. published on a Redis pub/sub channel, so connected browsers see it instantly.

Each event carries a per-job sequence number; clients drop the duplicates that a
replay racing a live publish can produce.

Job-level events also update a small job record (Redis hash) and the job index
(sorted set by creation time) that the API lists.

Emitting is best effort: a Redis hiccup must never fail a render.
"""

import functools
import json
import logging
import time

import redis

from . import config

log = logging.getLogger(__name__)

CHANNEL_PREFIX = "mathvid:events:"
TTL_S = 7 * 24 * 3600
JOBS_INDEX = "mathvid:jobs"
ACTIVE = "mathvid:jobs:active"
TERMINAL = {"done", "failed"}


def channel(job_id: str) -> str:
    return CHANNEL_PREFIX + job_id


def log_key(job_id: str) -> str:
    return f"mathvid:job:{job_id}:events"


def seq_key(job_id: str) -> str:
    return f"mathvid:job:{job_id}:seq"


def job_key(job_id: str) -> str:
    return f"mathvid:job:{job_id}"


@functools.cache
def client() -> redis.Redis:
    return redis.Redis.from_url(config.REDIS_URL, decode_responses=True)


def emit(job_id: str, type: str, **data) -> dict | None:
    """Record and broadcast one event. Returns it, or None if Redis was unavailable."""
    try:
        return _emit(client(), job_id, type, data)
    except redis.RedisError as e:
        log.warning("event %s for job %s dropped: %s", type, job_id, e)
        return None


def _emit(r: redis.Redis, job_id: str, type: str, data: dict) -> dict:
    event = {"seq": r.incr(seq_key(job_id)), "ts": round(time.time(), 3),
             "job_id": job_id, "type": type, **data}
    payload = json.dumps(event, default=str)
    pipe = r.pipeline()
    pipe.rpush(log_key(job_id), payload)
    pipe.expire(log_key(job_id), TTL_S)
    pipe.expire(seq_key(job_id), TTL_S)
    if type == "job":
        _update_job(pipe, job_id, event)
    pipe.publish(channel(job_id), payload)
    pipe.execute()
    return event


def _update_job(pipe, job_id: str, event: dict) -> None:
    fields = {k: v for k, v in event.items()
              if k not in {"seq", "job_id", "type"} and v is not None}
    fields = {k: v if isinstance(v, str) else json.dumps(v) for k, v in fields.items()}
    fields["updated"] = str(event["ts"])
    pipe.hset(job_key(job_id), mapping=fields)
    pipe.expire(job_key(job_id), TTL_S)
    status = event.get("status")
    if status == "queued":
        pipe.zadd(JOBS_INDEX, {job_id: event["ts"]})
    if status in TERMINAL:
        pipe.srem(ACTIVE, job_id)
    elif status:
        pipe.sadd(ACTIVE, job_id)


def history(job_id: str, r: redis.Redis | None = None) -> list[dict]:
    r = r or client()
    return [json.loads(e) for e in r.lrange(log_key(job_id), 0, -1)]


def _decode(raw: dict) -> dict:
    out = {}
    for k, v in raw.items():
        try:
            out[k] = json.loads(v)
        except (TypeError, ValueError):
            out[k] = v
    return out


def job(job_id: str, r: redis.Redis | None = None) -> dict | None:
    raw = (r or client()).hgetall(job_key(job_id))
    return _decode(raw) | {"job_id": job_id} if raw else None


def recent_jobs(limit: int = 30, r: redis.Redis | None = None) -> list[dict]:
    r = r or client()
    ids = r.zrevrange(JOBS_INDEX, 0, limit - 1)
    pipe = r.pipeline()
    for i in ids:
        pipe.hgetall(job_key(i))
    return [_decode(raw) | {"job_id": i} for i, raw in zip(ids, pipe.execute()) if raw]


def active_jobs(r: redis.Redis | None = None) -> set[str]:
    return set((r or client()).smembers(ACTIVE))
