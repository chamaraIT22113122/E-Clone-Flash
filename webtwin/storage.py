from datetime import datetime, timezone
import json
from pathlib import Path
import re
import shutil
from urllib.parse import urlparse

from webtwin.config import EXTRACTIONS_DIR

JOB_ID_RE = re.compile(r"^[a-zA-Z0-9_-]{6,64}$")


def validate_job_id(job_id: str) -> bool:
    return bool(job_id and JOB_ID_RE.match(job_id))


def get_job_dir(job_id: str, base_dir: Path | None = None) -> Path:
    if not validate_job_id(job_id):
        raise ValueError("Invalid job_id")
    root = base_dir or EXTRACTIONS_DIR
    return root / job_id


def save_job_record(job_dir: Path, record: dict) -> None:
    job_dir.mkdir(parents=True, exist_ok=True)
    record.setdefault("created_at", datetime.now(timezone.utc).isoformat())
    (job_dir / "record.json").write_text(json.dumps(record, indent=2), encoding="utf-8")


def load_job_record(job_id: str, base_dir: Path | None = None) -> dict | None:
    try:
        job_dir = get_job_dir(job_id, base_dir)
    except ValueError:
        return None
    rec_path = job_dir / "record.json"
    if not rec_path.exists():
        return None
    try:
        return json.loads(rec_path.read_text(encoding="utf-8"))
    except Exception:
        return None


def list_history(base_dir: Path | None = None) -> list[dict]:
    root = base_dir or EXTRACTIONS_DIR
    if not root.exists():
        return []
    items: list[dict] = []
    for entry in root.iterdir():
        if not entry.is_dir():
            continue
        rec_path = entry / "record.json"
        if not rec_path.exists():
            continue
        try:
            rec = json.loads(rec_path.read_text(encoding="utf-8"))
            items.append(rec)
        except Exception:
            pass
    items.sort(key=lambda r: r.get("created_at", ""), reverse=True)
    return items


def load_extraction_details(job_id: str, base_dir: Path | None = None) -> dict | None:
    rec = load_job_record(job_id, base_dir)
    if not rec:
        return None
    site_dir = get_job_dir(job_id, base_dir) / "site"

    def read_json(rel: str, default):
        p = site_dir / rel
        if p.exists():
            try:
                return json.loads(p.read_text(encoding="utf-8"))
            except Exception:
                return default
        return default

    def read_text(rel: str, default: str = "") -> str:
        p = site_dir / rel
        if p.exists():
            try:
                return p.read_text(encoding="utf-8")
            except Exception:
                return default
        return default

    return {
        "record": rec,
        "manifest": read_json("manifest.json", {}),
        "tokens": read_json("design/design-tokens.json", {}),
        "tailwind_config": read_text("design/tailwind.config.js", ""),
        "ai_summary": read_text("ai/site-summary.md", ""),
        "components": read_json("ai/components.json", {}),
    }


def delete_extraction(job_id: str, base_dir: Path | None = None) -> bool:
    try:
        job_dir = get_job_dir(job_id, base_dir)
    except ValueError:
        return False
    if not job_dir.exists():
        return False
    shutil.rmtree(job_dir, ignore_errors=True)
    return True


def make_download_filename(url: str, job_id: str) -> str:
    domain = urlparse(url).netloc or "website"
    safe = re.sub(r"[^a-zA-Z0-9_-]+", "_", domain).strip("_")
    return f"webtwin_{safe}_{job_id[:8]}.zip"
