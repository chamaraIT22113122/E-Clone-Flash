import json
from concurrent.futures import ThreadPoolExecutor, as_completed
from urllib.parse import urlparse

import requests

from webtwin.config import DEFAULT_TIMEOUT, DEFAULT_USER_AGENT, MAX_ASSET_WORKERS, MAX_SINGLE_ASSET_BYTES
from webtwin.parser import classify_asset


def parse_custom_headers(headers_raw: str | dict | None) -> dict[str, str]:
    if not headers_raw:
        return {}
    if isinstance(headers_raw, dict):
        return {str(k): str(v) for k, v in headers_raw.items() if k}
    text = str(headers_raw).strip()
    if not text:
        return {}
    try:
        parsed = json.loads(text)
        if isinstance(parsed, dict):
            return {str(k): str(v) for k, v in parsed.items() if k}
    except Exception:
        pass
    # Fallback: line-by-line "Key: Value"
    result: dict[str, str] = {}
    for line in text.splitlines():
        if ":" in line:
            k, v = line.split(":", 1)
            if k.strip():
                result[k.strip()] = v.strip()
    return result


def parse_cookie_string(cookies_raw: str | None) -> dict[str, str]:
    if not cookies_raw:
        return {}
    cookies: dict[str, str] = {}
    for pair in str(cookies_raw).split(";"):
        if "=" in pair:
            k, v = pair.split("=", 1)
            if k.strip():
                cookies[k.strip()] = v.strip()
    return cookies


def build_playwright_cookies(cookies_raw: str | None, url: str) -> list[dict]:
    parsed = urlparse(url)
    domain = parsed.hostname or ""
    if not domain:
        return []
    cookies_dict = parse_cookie_string(cookies_raw)
    return [
        {"name": k, "value": v, "domain": domain, "path": "/"}
        for k, v in cookies_dict.items()
    ]


def fetch_page_http(
    url: str,
    headers: dict[str, str] | None = None,
    cookies: dict[str, str] | None = None,
    timeout: int = DEFAULT_TIMEOUT,
) -> tuple[str, str, int]:
    req_headers = {
        "User-Agent": DEFAULT_USER_AGENT,
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "en-US,en;q=0.9",
    }
    if headers:
        req_headers.update(headers)

    resp = requests.get(
        url,
        headers=req_headers,
        cookies=cookies or None,
        timeout=timeout,
        allow_redirects=True,
    )
    resp.raise_for_status()
    resp.encoding = resp.encoding or resp.apparent_encoding or "utf-8"
    return resp.text, resp.url, resp.status_code


def _download_one(
    session: requests.Session,
    url: str,
    base_url: str,
    timeout: int,
) -> tuple[str, dict | None]:
    try:
        resp = session.get(
            url,
            headers={"Referer": base_url},
            timeout=timeout,
            allow_redirects=True,
            stream=True,
        )
        if resp.status_code != 200:
            return url, None

        chunks: list[bytes] = []
        total = 0
        for chunk in resp.iter_content(chunk_size=32768):
            if not chunk:
                continue
            total += len(chunk)
            if total > MAX_SINGLE_ASSET_BYTES:
                return url, None
            chunks.append(chunk)

        content = b"".join(chunks)
        content_type = resp.headers.get("Content-Type", "")
        asset_type = classify_asset(url, content_type)
        return url, {
            "content": content,
            "content_type": content_type,
            "asset_type": asset_type,
        }
    except Exception:
        return url, None


def download_assets_concurrent(
    urls: list[str],
    base_url: str,
    headers: dict[str, str] | None = None,
    cookies: dict[str, str] | None = None,
    existing_assets: dict[str, dict] | None = None,
    max_workers: int = MAX_ASSET_WORKERS,
    timeout: int = 15,
    on_progress=None,
) -> dict[str, dict]:
    """Download missing assets concurrently using a shared requests.Session."""
    assets = dict(existing_assets or {})
    missing = [u for u in dict.fromkeys(urls) if u not in assets]
    if not missing:
        return assets

    session = requests.Session()
    session.headers.update({"User-Agent": DEFAULT_USER_AGENT, "Accept": "*/*"})
    if headers:
        session.headers.update(headers)
    if cookies:
        session.cookies.update(cookies)

    completed = 0
    total = len(missing)
    with ThreadPoolExecutor(max_workers=min(max_workers, max(1, total))) as pool:
        futures = [pool.submit(_download_one, session, u, base_url, timeout) for u in missing]
        for fut in as_completed(futures):
            url, data = fut.result()
            completed += 1
            if data is not None:
                assets[url] = data
            if on_progress:
                on_progress(completed, total)

    session.close()
    return assets
