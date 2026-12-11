from datetime import datetime, timezone
import queue
import threading
import traceback
import uuid

from webtwin.crawler import crawl_site
from webtwin.design import build_design_tokens, generate_ai_summary, generate_tailwind_config
from webtwin.http_fetcher import parse_custom_headers
from webtwin.packager import package_extraction
from webtwin.storage import get_job_dir, save_job_record


class JobManager:
    """Runs extraction jobs in background threads and broadcasts SSE progress events."""

    def __init__(self):
        self._lock = threading.Lock()
        self._jobs: dict[str, dict] = {}

    def start_job(self, params: dict) -> str:
        job_id = f"wt_{datetime.now(timezone.utc).strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:6]}"
        job_state = {
            "job_id": job_id,
            "status": "queued",
            "progress": 0,
            "message": "Queued extraction...",
            "logs": [],
            "result": None,
            "error": None,
            "subscribers": [],
            "created_at": datetime.now(timezone.utc).isoformat(),
            "url": params.get("url", ""),
        }
        with self._lock:
            self._jobs[job_id] = job_state

        thread = threading.Thread(target=self._run_job, args=(job_id, params), daemon=True)
        thread.start()
        return job_id

    def get_job(self, job_id: str) -> dict | None:
        with self._lock:
            job = self._jobs.get(job_id)
            if not job:
                return None
            return {k: v for k, v in job.items() if k != "subscribers"}

    def subscribe(self, job_id: str) -> queue.Queue | None:
        with self._lock:
            job = self._jobs.get(job_id)
            if not job:
                return None
            q: queue.Queue = queue.Queue()
            # Replay current state immediately
            q.put(
                {
                    "type": "progress",
                    "status": job["status"],
                    "progress": job["progress"],
                    "message": job["message"],
                }
            )
            if job["status"] in ("completed", "failed"):
                q.put(
                    {
                        "type": job["status"],
                        "status": job["status"],
                        "progress": job["progress"],
                        "message": job["message"],
                        "result": job["result"],
                        "error": job["error"],
                    }
                )
            else:
                job["subscribers"].append(q)
            return q

    def unsubscribe(self, job_id: str, q: queue.Queue) -> None:
        with self._lock:
            job = self._jobs.get(job_id)
            if job and q in job["subscribers"]:
                job["subscribers"].remove(q)

    def _emit(self, job_id: str, event: dict) -> None:
        with self._lock:
            job = self._jobs.get(job_id)
            if not job:
                return
            if "progress" in event:
                job["progress"] = event["progress"]
            if "message" in event:
                job["message"] = event["message"]
                job["logs"].append(event["message"])
                if len(job["logs"]) > 200:
                    job["logs"] = job["logs"][-200:]
            if "status" in event:
                job["status"] = event["status"]
            if "result" in event:
                job["result"] = event["result"]
            if "error" in event:
                job["error"] = event["error"]
            for q in list(job["subscribers"]):
                q.put(event)

    def _run_job(self, job_id: str, params: dict) -> None:
        try:
            raw_url = (params.get("url") or "").strip()
            if not raw_url:
                raise ValueError("Please enter a valid website URL.")
            if not raw_url.startswith(("http://", "https://")):
                raw_url = "https://" + raw_url

            headers = parse_custom_headers(params.get("headers"))
            cookies_raw = params.get("cookies") or ""

            self._emit(job_id, {"type": "progress", "status": "running", "progress": 3, "message": f"Starting extraction for {raw_url}"})

            crawl_result = crawl_site(
                root_url=raw_url,
                mode=params.get("crawl_mode", "single"),
                max_depth=int(params.get("max_depth", 1)),
                max_pages=int(params.get("max_pages", 1)),
                use_playwright=bool(params.get("use_playwright", True)),
                capture_screenshots=bool(params.get("capture_screenshots", True)),
                capture_design_tokens=bool(params.get("extract_design_tokens", True)),
                headers=headers,
                cookies_raw=cookies_raw,
                on_progress=lambda pct, msg: self._emit(
                    job_id, {"type": "progress", "status": "running", "progress": pct, "message": msg}
                ),
            )

            self._emit(job_id, {"type": "progress", "status": "running", "progress": 82, "message": "Extracting design tokens & AI summary..."})

            css_texts = []
            for info in crawl_result["assets"].values():
                if info.get("asset_type") == "css":
                    try:
                        css_texts.append(info["content"].decode("utf-8", errors="ignore"))
                    except Exception:
                        pass

            tokens = build_design_tokens(crawl_result.get("raw_design"), css_texts=css_texts)
            tailwind_config = generate_tailwind_config(tokens)
            root_components = crawl_result["pages"][0].get("components", {}) if crawl_result["pages"] else {}

            assets_summary: dict[str, int] = {}
            for info in crawl_result["assets"].values():
                t = info.get("asset_type", "other")
                assets_summary[t] = assets_summary.get(t, 0) + 1

            ai_summary = generate_ai_summary(
                root_url=crawl_result["root_url"],
                pages=crawl_result["pages"],
                tokens=tokens,
                components=root_components,
                assets_summary=assets_summary,
            )

            self._emit(job_id, {"type": "progress", "status": "running", "progress": 90, "message": "Rewriting offline links & building ZIP archive..."})

            job_dir = get_job_dir(job_id)
            manifest = package_extraction(
                output_dir=job_dir,
                root_url=crawl_result["root_url"],
                engine=crawl_result["engine"],
                pages=crawl_result["pages"],
                assets=crawl_result["assets"],
                screenshots=crawl_result["screenshots"],
                tokens=tokens,
                tailwind_config=tailwind_config,
                ai_summary=ai_summary,
                components=root_components,
            )

            record = {
                "job_id": job_id,
                "url": crawl_result["root_url"],
                "title": manifest["title"],
                "engine": manifest["engine"],
                "page_count": manifest["page_count"],
                "asset_count": manifest["asset_count"],
                "assets_by_type": manifest["assets_by_type"],
                "screenshots": manifest["screenshots"],
                "zip_size_bytes": manifest["zip_size_bytes"],
                "created_at": datetime.now(timezone.utc).isoformat(),
            }
            save_job_record(job_dir, record)

            self._emit(
                job_id,
                {
                    "type": "completed",
                    "status": "completed",
                    "progress": 100,
                    "message": f"Done! Archived {manifest['page_count']} page(s) and {manifest['asset_count']} asset(s).",
                    "result": record,
                },
            )
        except Exception as exc:
            traceback.print_exc()
            self._emit(
                job_id,
                {
                    "type": "failed",
                    "status": "failed",
                    "progress": 100,
                    "message": f"Extraction failed: {exc}",
                    "error": str(exc),
                },
            )


job_manager = JobManager()
