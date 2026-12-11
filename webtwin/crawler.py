from collections import deque
from typing import Callable
from urllib.parse import urljoin
import xml.etree.ElementTree as ET

from bs4 import BeautifulSoup
import requests

from webtwin.config import DEFAULT_USER_AGENT, MAX_CRAWL_DEPTH, MAX_CRAWL_PAGES
from webtwin.http_fetcher import download_assets_concurrent, fetch_page_http, parse_cookie_string
from webtwin.parser import (
    extract_asset_urls_from_css,
    extract_asset_urls_from_html,
    extract_components,
    extract_internal_links,
    extract_metadata,
    is_likely_html_url,
    is_same_origin,
    normalize_url,
    url_to_local_page_path,
)
from webtwin.renderer import PLAYWRIGHT_AVAILABLE, PlaywrightRenderer


def fetch_sitemap_urls(
    root_url: str,
    max_pages: int = 100,
    headers: dict[str, str] | None = None,
    cookies: dict[str, str] | None = None,
) -> list[str]:
    """Fetch URLs from /sitemap.xml or /sitemap_index.xml, recursively expanding nested <sitemapindex> files."""
    req_headers = {"User-Agent": DEFAULT_USER_AGENT}
    if headers:
        req_headers.update(headers)
    urls: list[str] = []
    seen_sitemaps: set[str] = set()

    def parse_sitemap(sm_url: str, depth: int = 0):
        if depth > 2 or sm_url in seen_sitemaps or len(urls) >= max_pages:
            return
        seen_sitemaps.add(sm_url)
        try:
            resp = requests.get(sm_url, headers=req_headers, cookies=cookies or None, timeout=15)
            if resp.status_code != 200:
                return
            root = ET.fromstring(resp.content)
        except Exception:
            return

        tag_lower = root.tag.lower()
        if tag_lower.endswith("sitemapindex"):
            for sm in root:
                if not sm.tag.lower().endswith("sitemap"):
                    continue
                for child in sm:
                    if child.tag.lower().endswith("loc") and child.text:
                        child_url = child.text.strip()
                        if "elementor-hf" in child_url.lower():
                            continue
                        parse_sitemap(child_url, depth + 1)
                        if len(urls) >= max_pages:
                            return
        else:
            for url_el in root:
                if not url_el.tag.lower().endswith("url"):
                    continue
                for child in url_el:
                    # Only take direct <loc> (ignore <image:loc>)
                    if child.tag.lower().endswith("}loc") or child.tag.lower() == "loc":
                        if "image" in child.tag.lower():
                            continue
                        if child.text:
                            norm = normalize_url(child.text.strip())
                            if norm and is_same_origin(norm, root_url) and is_likely_html_url(norm):
                                urls.append(norm)
                                if len(urls) >= max_pages:
                                    return

    for candidate in ("/sitemap.xml", "/sitemap_index.xml"):
        parse_sitemap(urljoin(root_url, candidate))
        if urls:
            break

    return list(dict.fromkeys(urls))


def crawl_site(
    root_url: str,
    mode: str = "single",
    max_depth: int = 1,
    max_pages: int = 1,
    use_playwright: bool = True,
    capture_screenshots: bool = True,
    capture_design_tokens: bool = True,
    headers: dict[str, str] | None = None,
    cookies_raw: str | None = None,
    on_progress: Callable[[int, str], None] | None = None,
) -> dict:
    """Crawl 1 or more pages, capture assets via Playwright network interception + concurrent HTTP fallback."""
    def emit(pct: int, msg: str):
        if on_progress:
            on_progress(pct, msg)

    norm_root = normalize_url(root_url)
    if not norm_root:
        raise ValueError(f"Invalid URL: {root_url}")

    mode = mode if mode in ("single", "crawl", "sitemap") else "single"
    max_depth = max(1, min(int(max_depth), MAX_CRAWL_DEPTH))
    max_pages = 1 if mode == "single" else max(1, min(int(max_pages), MAX_CRAWL_PAGES))
    cookies_dict = parse_cookie_string(cookies_raw)

    effective_playwright = bool(use_playwright and PLAYWRIGHT_AVAILABLE)
    if use_playwright and not PLAYWRIGHT_AVAILABLE:
        emit(5, "Playwright not available; falling back to fast HTTP mode.")

    queue: deque[tuple[str, int]] = deque([(norm_root, 0)])
    if mode == "sitemap":
        emit(6, "Fetching sitemap.xml...")
        for sm_url in fetch_sitemap_urls(norm_root, max_pages=max_pages, headers=headers, cookies=cookies_dict):
            if sm_url != norm_root:
                queue.append((sm_url, 1))

    visited: set[str] = set()
    pages: list[dict] = []
    all_assets: dict[str, dict] = {}
    screenshots: dict[str, bytes] = {}
    raw_design: dict | None = None
    discovered_asset_urls: list[str] = []

    def process_one_page(page_url: str, depth: int, renderer: PlaywrightRenderer | None):
        nonlocal screenshots, raw_design
        is_root = len(pages) == 0

        if renderer is not None:
            rendered = renderer.render_page(
                page_url,
                capture_screenshots=(capture_screenshots and is_root),
                capture_design_tokens=(capture_design_tokens and is_root),
                on_log=lambda m: emit(min(55, 10 + int((len(pages) / max_pages) * 45)), m),
            )
            html_content = rendered["html"]
            final_url = normalize_url(rendered["final_url"]) or page_url
            all_assets.update(rendered["assets"])
            if is_root:
                screenshots = rendered["screenshots"]
                raw_design = rendered["raw_design"]
        else:
            emit(min(55, 10 + int((len(pages) / max_pages) * 45)), f"Fetching {page_url} via HTTP...")
            html_content, final_raw, _ = fetch_page_http(page_url, headers=headers, cookies=cookies_dict)
            final_url = normalize_url(final_raw) or page_url

        soup = BeautifulSoup(html_content, "html.parser")
        metadata = extract_metadata(soup, final_url)
        components = extract_components(soup) if is_root else {}
        asset_urls = extract_asset_urls_from_html(soup, final_url)
        discovered_asset_urls.extend(asset_urls)

        local_path = url_to_local_page_path(final_url, norm_root)
        # Ensure unique local paths if redirects collide
        existing_paths = {p["local_path"] for p in pages}
        if local_path in existing_paths:
            local_path = f"pages/page_{len(pages)}.html"

        pages.append(
            {
                "url": final_url,
                "local_path": local_path,
                "html": html_content,
                "metadata": metadata,
                "components": components,
            }
        )

        if mode in ("crawl", "sitemap") and depth < max_depth and len(pages) < max_pages:
            for link in extract_internal_links(soup, final_url, norm_root):
                if link not in visited and len(visited) + len(queue) < max_pages * 3:
                    queue.append((link, depth + 1))

    if effective_playwright:
        with PlaywrightRenderer(headers=headers, cookies_raw=cookies_raw) as renderer:
            while queue and len(pages) < max_pages:
                cur_url, depth = queue.popleft()
                if cur_url in visited:
                    continue
                visited.add(cur_url)
                try:
                    process_one_page(cur_url, depth, renderer)
                except Exception as exc:
                    emit(min(55, 12 + len(pages) * 5), f"Skipped {cur_url}: {exc}")
                    if len(pages) == 0:
                        raise
    else:
        while queue and len(pages) < max_pages:
            cur_url, depth = queue.popleft()
            if cur_url in visited:
                continue
            visited.add(cur_url)
            try:
                process_one_page(cur_url, depth, None)
            except Exception as exc:
                emit(min(55, 12 + len(pages) * 5), f"Skipped {cur_url}: {exc}")
                if len(pages) == 0:
                    raise

    # Download any assets referenced in HTML not already intercepted by Playwright
    emit(60, f"Downloading remaining assets concurrently ({len(set(discovered_asset_urls))} discovered, {len(all_assets)} already captured)...")
    all_assets = download_assets_concurrent(
        discovered_asset_urls,
        base_url=norm_root,
        headers=headers,
        cookies=cookies_dict,
        existing_assets=all_assets,
        on_progress=lambda done, tot: emit(60 + int((done / max(1, tot)) * 15), f"Fetched {done}/{tot} additional assets..."),
    )

    # Scan CSS files for nested url(...) / @import assets (fonts, background images)
    css_nested_urls: list[str] = []
    for asset_url, info in list(all_assets.items()):
        if info.get("asset_type") == "css":
            try:
                css_text = info["content"].decode("utf-8", errors="ignore")
                css_nested_urls.extend(extract_asset_urls_from_css(css_text, asset_url))
            except Exception:
                pass

    if css_nested_urls:
        missing_nested = [u for u in dict.fromkeys(css_nested_urls) if u not in all_assets]
        if missing_nested:
            emit(76, f"Downloading {len(missing_nested)} CSS-referenced fonts & images...")
            all_assets = download_assets_concurrent(
                missing_nested,
                base_url=norm_root,
                headers=headers,
                cookies=cookies_dict,
                existing_assets=all_assets,
            )

    return {
        "root_url": norm_root,
        "engine": "playwright" if effective_playwright else "http",
        "pages": pages,
        "assets": all_assets,
        "screenshots": screenshots,
        "raw_design": raw_design,
    }
