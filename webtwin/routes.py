import json
import queue

from flask import Blueprint, Response, abort, jsonify, render_template, request, send_file, send_from_directory, stream_with_context

from webtwin.config import MAX_CRAWL_DEPTH, MAX_CRAWL_PAGES
from webtwin.jobs import job_manager
from webtwin.renderer import PLAYWRIGHT_AVAILABLE
from webtwin.storage import (
    delete_extraction,
    get_job_dir,
    list_history,
    load_extraction_details,
    load_job_record,
    make_download_filename,
)

bp = Blueprint("webtwin", __name__)


@bp.route("/")
def index():
    return render_template("index.html")


@bp.route("/api/status")
def api_status():
    return jsonify(
        {
            "playwright_available": PLAYWRIGHT_AVAILABLE,
            "max_crawl_pages": MAX_CRAWL_PAGES,
            "max_crawl_depth": MAX_CRAWL_DEPTH,
            "version": "2.0.0",
        }
    )


@bp.route("/api/extract", methods=["POST"])
def api_extract():
    data = request.get_json(silent=True) or request.form.to_dict()
    url = (data.get("url") or "").strip()
    if not url:
        return jsonify({"error": "URL is required"}), 400
    job_id = job_manager.start_job(data)
    return jsonify({"job_id": job_id, "status": "queued"}), 202


@bp.route("/api/jobs/<job_id>")
def api_job_status(job_id: str):
    job = job_manager.get_job(job_id)
    if job:
        return jsonify(job)
    rec = load_job_record(job_id)
    if rec:
        return jsonify({"job_id": job_id, "status": "completed", "progress": 100, "result": rec})
    return jsonify({"error": "Job not found"}), 404


@bp.route("/api/jobs/<job_id>/stream")
def api_job_stream(job_id: str):
    q = job_manager.subscribe(job_id)
    if q is None:
        return jsonify({"error": "Job not found"}), 404

    def generate():
        try:
            while True:
                try:
                    event = q.get(timeout=20)
                    yield f"data: {json.dumps(event)}\n\n"
                    if event.get("type") in ("completed", "failed"):
                        break
                except queue.Empty:
                    yield ": keepalive\n\n"
        finally:
            job_manager.unsubscribe(job_id, q)

    return Response(
        stream_with_context(generate()),
        mimetype="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@bp.route("/api/history")
def api_history():
    return jsonify({"items": list_history()})


@bp.route("/api/extractions/<job_id>/details")
def api_extraction_details(job_id: str):
    details = load_extraction_details(job_id)
    if not details:
        return jsonify({"error": "Extraction not found"}), 404
    return jsonify(details)


@bp.route("/api/extractions/<job_id>/download")
def api_extraction_download(job_id: str):
    rec = load_job_record(job_id)
    if not rec:
        return jsonify({"error": "Extraction not found"}), 404
    zip_path = get_job_dir(job_id) / "archive.zip"
    if not zip_path.exists():
        return jsonify({"error": "Archive file missing"}), 404
    filename = make_download_filename(rec.get("url", ""), job_id)
    return send_file(zip_path, mimetype="application/zip", as_attachment=True, download_name=filename)


@bp.route("/api/extractions/<job_id>", methods=["DELETE"])
def api_extraction_delete(job_id: str):
    if not delete_extraction(job_id):
        return jsonify({"error": "Extraction not found"}), 404
    return jsonify({"deleted": job_id})


@bp.route("/preview/<job_id>/")
@bp.route("/preview/<job_id>/<path:subpath>")
def preview_site(job_id: str, subpath: str = "index.html"):
    try:
        site_dir = get_job_dir(job_id) / "site"
    except ValueError:
        abort(404)
    if not site_dir.exists():
        abort(404)
    return send_from_directory(site_dir, subpath)
