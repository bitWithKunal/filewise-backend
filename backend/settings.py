"""Runtime settings, read from environment variables (see .env.example)."""
VERSION = "1.2.0"   # also in pyproject.toml and the page footers; shown by /api/health
import os

HOST = os.environ.get("CONVERTER_HOST", "127.0.0.1")
PORT = int(os.environ.get("CONVERTER_PORT", "5050"))   # 5050, not 5000: avoids clashing with other local Flask apps
DEBUG = os.environ.get("CONVERTER_DEBUG", "0") == "1"
SECRET_KEY = os.environ.get("CONVERTER_SECRET_KEY")          # unset: a random key is generated once and kept in data/
FILE_TTL = int(os.environ.get("CONVERTER_FILE_TTL", "3600"))  # seconds before uploads/results are swept
COOKIE_SECURE = os.environ.get("CONVERTER_COOKIE_SECURE", "0") == "1"   # set to 1 behind HTTPS
BEHIND_PROXY = os.environ.get("CONVERTER_BEHIND_PROXY", "0") == "1"   # 1 on Render etc.: client IP from X-Forwarded-For

# per-plan limits; daily=None means unlimited
PLANS = {"guest": {"mb": 25, "daily": 10}, "free": {"mb": 50, "daily": 30}, "pro": {"mb": 500, "daily": None}}
