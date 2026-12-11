import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
EXTRACTIONS_DIR = BASE_DIR / "extractions"
EXTRACTIONS_DIR.mkdir(parents=True, exist_ok=True)

DEFAULT_PORT = int(os.environ.get("PORT", "5001"))
SECRET_KEY = os.environ.get("SECRET_KEY", "webtwin-v2-local-dev-key")

DEFAULT_TIMEOUT = 30
MAX_CRAWL_PAGES = 200
MAX_CRAWL_DEPTH = 5
MAX_ASSET_WORKERS = 12
MAX_SINGLE_ASSET_BYTES = 15 * 1024 * 1024  # 15 MB

DEFAULT_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/128.0.0.0 Safari/537.36"
)

VIEWPORTS = {
    "desktop": {"width": 1440, "height": 900},
    "mobile": {"width": 390, "height": 844},
}
