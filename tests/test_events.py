"""Live progress events and the API that serves them (Step 5). Needs the local Redis."""

import uuid

import pytest
import redis
from fastapi.testclient import TestClient

from mathvid import api as api_mod
from mathvid import events


def _redis_up() -> bool:
    try:
        return events.client().ping()
    except redis.RedisError:
        return False


pytestmark = pytest.mark.skipif(not _redis_up(), reason="redis not running")


@pytest.fixture
def job_id():
    jid = "test" + uuid.uuid4().hex[:8]
    yield jid
    r = events.client()
    r.delete(events.log_key(jid), events.seq_key(jid), events.job_key(jid))
    r.zrem(events.JOBS_INDEX, jid)
    r.srem(events.ACTIVE, jid)


def test_events_are_sequenced_and_replayable(job_id):
    events.emit(job_id, "job", status="queued", prompt="p")
    events.emit(job_id, "scene", index=0, stage="tts", status="running")
    events.emit(job_id, "scene", index=0, stage="tts", status="done", speech_s=4.2)
    history = events.history(job_id)
    assert [e["seq"] for e in history] == [1, 2, 3]
    assert history[-1]["speech_s"] == 4.2 and history[-1]["job_id"] == job_id


def test_job_record_index_and_active_set(job_id):
    events.emit(job_id, "job", status="queued", prompt="Why?", options={"critic": False})
    assert job_id in events.active_jobs()
    assert job_id in [j["job_id"] for j in events.recent_jobs(200)]
    events.emit(job_id, "job", status="running", title="T", scenes=3)
    rec = events.job(job_id)
    assert rec["status"] == "running" and rec["scenes"] == 3 and rec["prompt"] == "Why?"
    assert rec["options"] == {"critic": False}
    events.emit(job_id, "job", status="done", cost_usd=0.03)
    assert job_id not in events.active_jobs()
    assert events.job(job_id)["cost_usd"] == 0.03


def test_emit_survives_redis_outage(monkeypatch):
    class Down:
        def incr(self, *_):
            raise redis.ConnectionError("down")
    monkeypatch.setattr(events, "client", lambda: Down())
    assert events.emit("x", "job", status="queued") is None


def test_api_submit_and_read(job_id, monkeypatch):
    import mathvid.tasks as tasks

    def fake_submit(prompt, options):
        events.emit(job_id, "job", status="queued", prompt=prompt, options=options)
        return job_id
    monkeypatch.setattr(tasks, "submit_job", fake_submit)
    client = TestClient(api_mod.api)

    r = client.post("/api/jobs", json={"prompt": "  Why is the sky blue?  ", "critic": False})
    assert r.status_code == 201 and r.json() == {"job_id": job_id}
    body = client.get(f"/api/jobs/{job_id}").json()
    assert body["prompt"] == "Why is the sky blue?" and body["options"] == {"critic": False}
    assert [e["status"] for e in body["events"]] == ["queued"]

    assert client.post("/api/jobs", json={"prompt": "x"}).status_code == 422
    assert client.get("/api/jobs/doesnotexist").status_code == 404


def test_api_files_only_serves_job_artifacts():
    client = TestClient(api_mod.api)
    assert client.get("/api/files/etc/passwd").status_code == 404
    assert client.get("/api/files/jobs/../secret.py").status_code == 404


def test_reconcile_marks_crashed_jobs_failed(job_id, monkeypatch):
    events.emit(job_id, "job", status="running")

    class Crashed:
        state = "FAILURE"
        result = RuntimeError("worker lost")
    monkeypatch.setattr(api_mod, "AsyncResult", lambda *_a, **_k: Crashed())
    assert job_id in api_mod.reconcile()
    rec = events.job(job_id)
    assert rec["status"] == "failed" and "worker lost" in rec["error"]
    assert job_id not in events.active_jobs()


def test_describe_task_finds_job_and_scene():
    assert api_mod._describe_task({"name": "mathvid.render_scene", "args": ["ab12", 3, "code"]}) == \
        {"task": "render_scene", "job_id": "ab12", "index": 3}
    assert api_mod._describe_task({"name": "mathvid.compose", "args": [[{}], "ab12", "p"]}) == \
        {"task": "compose", "job_id": "ab12", "index": None}
    assert api_mod._describe_task({"name": "mathvid.start_job", "args": ["ab12", "prompt"]})["index"] is None
