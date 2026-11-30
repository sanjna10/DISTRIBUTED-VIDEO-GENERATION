# mathvid web UI

Real-time dashboard for the distributed pipeline. See the main [README](../README.md#real-time-ui).

```bash
npm install
cp .env.example .env.local      # NEXT_PUBLIC_API_URL, default http://localhost:8000
npm run dev                     # http://localhost:3000
```

The API (`uv run uvicorn mathvid.api:asgi --port 8000`), Redis, MinIO and the Celery
workers must be running; `scripts/ui.sh` from the repo root starts the API and this app together.
