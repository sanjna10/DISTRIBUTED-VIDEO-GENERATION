import os
from pathlib import Path

from dotenv import load_dotenv

load_dotenv()

MODEL = os.getenv("MATHVID_MODEL", "claude-haiku-5-5")
# Used only when MODEL refuses a request; must support server-side fallbacks.
FALLBACK_MODEL = os.getenv("MATHVID_FALLBACK_MODEL", "claude-sonnet-5-5")
EFFORT = os.getenv("MATHVID_EFFORT", "high")
QUALITY = os.getenv("MATHVID_QUALITY", "l")
RENDER_TIMEOUT = int(os.getenv("MATHVID_RENDER_TIMEOUT", "180"))
MAX_REPAIRS = int(os.getenv("MATHVID_MAX_REPAIRS", "2"))
OUTPUT_DIR = Path(os.getenv("MATHVID_OUTPUT_DIR", "output"))

# Where renders run: "docker" (sandboxed, default) or "local" (fast, for development only).
SANDBOX = os.getenv("MATHVID_SANDBOX", "docker")
SANDBOX_IMAGE = os.getenv("MATHVID_SANDBOX_IMAGE", "manimcommunity/manim:v0.22.1")
SANDBOX_MEMORY = os.getenv("MATHVID_SANDBOX_MEMORY", "1g")
SANDBOX_CPUS = float(os.getenv("MATHVID_SANDBOX_CPUS", "1"))

# Distributed mode (Step 3): Celery over Redis, artifacts in MinIO (S3-compatible).
REDIS_URL = os.getenv("MATHVID_REDIS_URL", "redis://localhost:6379/0")
MINIO_ENDPOINT = os.getenv("MATHVID_MINIO_ENDPOINT", "localhost:9000")
MINIO_ACCESS_KEY = os.getenv("MINIO_ACCESS_KEY", "mathvid")
MINIO_SECRET_KEY = os.getenv("MINIO_SECRET_KEY", "mathvid-dev-secret")
MINIO_SECURE = os.getenv("MATHVID_MINIO_SECURE", "false").lower() == "true"
MINIO_BUCKET = os.getenv("MATHVID_MINIO_BUCKET", "mathvid")
PRESIGNED_URL_HOURS = int(os.getenv("MATHVID_PRESIGNED_URL_HOURS", "24"))
# Local scratch space on each worker; durable artifacts go to MinIO.
WORK_DIR = Path(os.getenv("MATHVID_WORK_DIR", "output/work"))

# Narration (Step 4). "auto" = ElevenLabs if a key is set, else macOS `say`, else silent.
TTS_PROVIDER = os.getenv("MATHVID_TTS", "auto")
ELEVENLABS_API_KEY = os.getenv("ELEVENLABS_API_KEY", "")
ELEVENLABS_VOICE_ID = os.getenv("ELEVENLABS_VOICE_ID", "JBFqnCBsd6RMkjVDRZzb")
ELEVENLABS_MODEL = os.getenv("ELEVENLABS_MODEL", "eleven_multilingual_v2")
SAY_VOICE = os.getenv("MATHVID_SAY_VOICE", "Samantha")
SAY_RATE = int(os.getenv("MATHVID_SAY_RATE", "175"))  # words per minute
# Silence before the voice starts and after it ends, within each scene.
AUDIO_LEAD_S = float(os.getenv("MATHVID_AUDIO_LEAD_S", "0.3"))
AUDIO_TAIL_S = float(os.getenv("MATHVID_AUDIO_TAIL_S", "0.6"))
# Largest video speed change applied to hit the audio length exactly; beyond it, pad instead.
MAX_RETIME = float(os.getenv("MATHVID_MAX_RETIME", "0.10"))

# Visual critic (Step 6): review keyframes after a successful render, repair once if needed.
CRITIC_ENABLED = os.getenv("MATHVID_CRITIC", "on").lower() in {"on", "true", "1"}
CRITIC_MODEL = os.getenv("MATHVID_CRITIC_MODEL", MODEL)
MAX_VISUAL_REPAIRS = int(os.getenv("MATHVID_MAX_VISUAL_REPAIRS", "1"))
CRITIC_FRAMES = int(os.getenv("MATHVID_CRITIC_FRAMES", "6"))

# Benchmark judge (Step 7): a different, stronger model than the generator, to limit
# self-preference bias when scoring Haiku's videos.
JUDGE_MODEL = os.getenv("MATHVID_JUDGE_MODEL", "claude-sonnet-5-5")

# Rough speaking rate used to size scenes until real TTS durations exist (Step 4).
WORDS_PER_SECOND = 2.5

# Real-time UI (Step 5): browser origins allowed to call the API and open sockets.
UI_ORIGINS = [o.strip() for o in
              os.getenv("MATHVID_UI_ORIGINS", "http://localhost:3000,http://127.0.0.1:3000").split(",")
              if o.strip()]
