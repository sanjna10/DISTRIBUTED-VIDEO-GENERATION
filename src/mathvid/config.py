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

# Rough speaking rate used to size scenes until real TTS durations exist (Step 4).
WORDS_PER_SECOND = 2.5
