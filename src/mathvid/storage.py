"""MinIO (S3-compatible) object storage: the only state shared between workers.

Keys are deterministic (jobs/<job_id>/...), so a retried task overwrites its own
output instead of creating duplicates. That makes every task idempotent.
"""

import functools
import io
import json
from datetime import timedelta
from pathlib import Path

from minio import Minio

from . import config


@functools.cache
def client() -> Minio:
    c = Minio(config.MINIO_ENDPOINT, access_key=config.MINIO_ACCESS_KEY,
              secret_key=config.MINIO_SECRET_KEY, secure=config.MINIO_SECURE)
    if not c.bucket_exists(config.MINIO_BUCKET):
        c.make_bucket(config.MINIO_BUCKET)
    return c


def job_key(job_id: str, *parts: str) -> str:
    return "/".join(["jobs", job_id, *parts])


def put_file(key: str, path: Path, content_type: str = "application/octet-stream") -> str:
    client().fput_object(config.MINIO_BUCKET, key, str(path), content_type=content_type)
    return key


def get_file(key: str, path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    client().fget_object(config.MINIO_BUCKET, key, str(path))
    return path


def put_json(key: str, obj) -> str:
    data = json.dumps(obj, indent=2).encode()
    client().put_object(config.MINIO_BUCKET, key, io.BytesIO(data), len(data),
                        content_type="application/json")
    return key


def put_text(key: str, text: str) -> str:
    data = text.encode()
    client().put_object(config.MINIO_BUCKET, key, io.BytesIO(data), len(data),
                        content_type="text/x-python")
    return key


def put_bytes(key: str, data: bytes, content_type: str = "application/octet-stream") -> str:
    client().put_object(config.MINIO_BUCKET, key, io.BytesIO(data), len(data),
                        content_type=content_type)
    return key


def get_bytes(key: str) -> bytes:
    resp = client().get_object(config.MINIO_BUCKET, key)
    try:
        return resp.read()
    finally:
        resp.close()
        resp.release_conn()


def get_json(key: str):
    return json.loads(get_bytes(key))


def presigned_url(key: str) -> str:
    return client().presigned_get_object(config.MINIO_BUCKET, key,
                                         expires=timedelta(hours=config.PRESIGNED_URL_HOURS))
