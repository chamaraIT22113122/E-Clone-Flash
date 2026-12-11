import hashlib
import json
import mimetypes
import os
import re
from urllib.parse import unquote, urldefrag, urljoin, urlparse

from bs4 import BeautifulSoup

CSS_URL_RE = re.compile(r'url\(\s*([\'"]?)(.*?)\1\s*\)', re.IGNORECASE)
CSS_IMPORT_RE = re.compile(
    r'@import\s+(?:url\(\s*)?[\'"]([^\'"]+)[\'"]\s*\)?', re.IGNORECASE
)

EXTENSION_MAP = {
    ".css": "css",
    ".js": "js",
    ".mjs": "js",
    ".cjs": "js",
    ".svg": "svg",
    ".png": "images",
    ".jpg": "images",
    ".jpeg": "images",
    ".gif": "images",
    ".webp": "images",
    ".avif": "images",
    ".ico": "images",
    ".bmp": "images",
    ".woff": "fonts",
    ".woff2": "fonts",
    ".ttf": "fonts",
    ".otf": "fonts",
    ".eot": "fonts",
    ".mp4": "media",
    ".webm": "media",
    ".ogg": "media",
    ".mp3": "media",
    ".wav": "media",
}

DEFAULT_EXT_BY_TYPE = {
    "css": ".css",
    "js": ".js",
    "svg": ".svg",
    "images": ".png",
    "fonts": ".woff2",
    "media": ".mp4",
    "other": ".bin",
}


def normalize_url(url: str, base_url: str | None = None) -> str | None:
    """Resolve relative URLs, strip fragments, and skip non-HTTP schemes."""
    if not url:
        return None
    raw = url.strip()
    if not raw or raw.startswith(("data:", "javascript:", "mailto:", "tel:", "blob:", "#")):
        return None
    resolved = urljoin(base_url, raw) if base_url else raw
    resolved, _ = urldefrag(resolved)
    parsed = urlparse(resolved)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        return None
    # Normalize default trailing slash on empty path
    path = parsed.path or "/"
    normalized = f"{parsed.scheme.lower()}://{parsed.netloc.lower()}{path}"
    if parsed.query:
        normalized += f"?{parsed.query}"
    return normalized


def is_same_origin(url: str, root_url: str) -> bool:
    p1 = urlparse(url)
    p2 = urlparse(root_url)
    return (p1.scheme.lower(), p1.netloc.lower()) == (p2.scheme.lower(), p2.netloc.lower())


def is_likely_html_url(url: str) -> bool:
    """Heuristic check to avoid crawling direct asset/binary URLs as pages."""
    path = urlparse(url).path.lower()
    _, ext = os.path.splitext(path)
    if not ext or ext in (".html", ".htm", ".php", ".asp", ".aspx", ".jsp"):
        return True
    return ext not in EXTENSION_MAP and ext not in (".pdf", ".zip", ".gz", ".tar", ".dmg", ".exe", ".xml", ".json")


def classify_asset(url: str, content_type: str = "") -> str:
    ct = (content_type or "").split(";")[0].strip().lower()
    if ct:
        if "css" in ct:
            return "css"
        if "javascript" in ct or "ecmascript" in ct:
            return "js"
        if "svg" in ct:
            return "svg"
        if ct.startswith("image/"):
            return "images"
        if ct.startswith("font/") or "font" in ct:
            return "fonts"
        if ct.startswith(("video/", "audio/")):
            return "media"

    path = urlparse(url).path.lower()
    _, ext = os.path.splitext(path)
    if ext in EXTENSION_MAP:
        return EXTENSION_MAP[ext]

    if any(k in url.lower() for k in ("fonts.googleapis.com", "fonts.gstatic.com")):
        return "css" if "css" in url.lower() else "fonts"

    return "other"


def url_to_local_asset_path(url: str, asset_type: str, content_type: str = "") -> str:
    """Create a deterministic, collision-free relative path inside assets/<type>/."""
    parsed = urlparse(url)
    base_name = os.path.basename(unquote(parsed.path)) or "asset"
    base_name = re.sub(r"[^a-zA-Z0-9._-]", "_", base_name)[:48]
    stem, ext = os.path.splitext(base_name)
    if not ext or len(ext) > 8:
        guessed = mimetypes.guess_extension((content_type or "").split(";")[0].strip())
        ext = guessed or DEFAULT_EXT_BY_TYPE.get(asset_type, ".bin")
    url_hash = hashlib.sha1(url.encode("utf-8")).hexdigest()[:10]
    folder = asset_type if asset_type in DEFAULT_EXT_BY_TYPE else "other"
    return f"assets/{folder}/{stem or 'file'}_{url_hash}{ext}"


def url_to_local_page_path(url: str, root_url: str) -> str:
    """Map the root page to index.html and crawled subpages to pages/<slug>.html."""
    norm_url = normalize_url(url) or url
    norm_root = normalize_url(root_url) or root_url
    if norm_url.rstrip("/") == norm_root.rstrip("/"):
        return "index.html"

    parsed = urlparse(norm_url)
    path = parsed.path.strip("/")
    if not path:
        slug = "home"
    else:
        slug = re.sub(r"[^a-zA-Z0-9_-]+", "_", path).strip("_")[:64] or "page"
    if parsed.query:
        q_hash = hashlib.sha1(parsed.query.encode("utf-8")).hexdigest()[:6]
        slug = f"{slug}_{q_hash}"
    return f"pages/{slug}.html"


def parse_srcset(srcset: str, base_url: str) -> list[str]:
    urls: list[str] = []
    for part in srcset.split(","):
        token = part.strip().split()
        if not token:
            continue
        norm = normalize_url(token[0], base_url)
        if norm:
            urls.append(norm)
    return urls


def extract_asset_urls_from_css(css_text: str, css_url: str) -> list[str]:
    found: list[str] = []
    for match in CSS_URL_RE.finditer(css_text):
        norm = normalize_url(match.group(2), css_url)
        if norm:
            found.append(norm)
    for match in CSS_IMPORT_RE.finditer(css_text):
        norm = normalize_url(match.group(1), css_url)
        if norm:
            found.append(norm)
    return list(dict.fromkeys(found))


def extract_asset_urls_from_html(soup: BeautifulSoup, base_url: str) -> list[str]:
    """Discover linked CSS, JS, images, fonts, icons, media, and inline CSS URLs."""
    urls: list[str] = []

    for link in soup.find_all("link", href=True):
        rels = [r.lower() for r in (link.get("rel") or [])]
        if any(r in rels for r in ("stylesheet", "icon", "shortcut", "apple-touch-icon", "preload", "manifest")):
            norm = normalize_url(link["href"], base_url)
            if norm:
                urls.append(norm)

    for script in soup.find_all("script", src=True):
        norm = normalize_url(script["src"], base_url)
        if norm:
            urls.append(norm)

    for tag in soup.find_all(["img", "source", "video", "audio", "embed"]):
        for attr in ("src", "data-src", "poster"):
            if tag.get(attr):
                norm = normalize_url(tag[attr], base_url)
                if norm:
                    urls.append(norm)
        for attr in ("srcset", "data-srcset"):
            if tag.get(attr):
                urls.extend(parse_srcset(tag[attr], base_url))

    for style_tag in soup.find_all("style"):
        if style_tag.string:
            urls.extend(extract_asset_urls_from_css(style_tag.string, base_url))

    for tag in soup.find_all(style=True):
        urls.extend(extract_asset_urls_from_css(tag["style"], base_url))

    return list(dict.fromkeys(urls))


def extract_internal_links(soup: BeautifulSoup, page_url: str, root_url: str) -> list[str]:
    links: list[str] = []
    for a in soup.find_all("a", href=True):
        norm = normalize_url(a["href"], page_url)
        if norm and is_same_origin(norm, root_url) and is_likely_html_url(norm):
            links.append(norm)
    return list(dict.fromkeys(links))


def extract_metadata(soup: BeautifulSoup, base_url: str) -> dict:
    title = soup.title.string.strip() if soup.title and soup.title.string else ""
    html_tag = soup.find("html")
    lang = html_tag.get("lang", "") if html_tag else ""

    meta_desc = ""
    og: dict[str, str] = {}
    twitter: dict[str, str] = {}
    for m in soup.find_all("meta"):
        name = (m.get("name") or "").lower()
        prop = (m.get("property") or "").lower()
        content = m.get("content") or ""
        if name == "description" and content:
            meta_desc = content
        if prop.startswith("og:") and content:
            og[prop] = content
        if name.startswith("twitter:") and content:
            twitter[name] = content

    canonical_tag = soup.find("link", rel=lambda r: r and "canonical" in [x.lower() for x in (r if isinstance(r, list) else [r])])
    canonical = normalize_url(canonical_tag["href"], base_url) if canonical_tag and canonical_tag.get("href") else ""

    json_ld = []
    for s in soup.find_all("script", type="application/ld+json"):
        try:
            if s.string:
                json_ld.append(json.loads(s.string))
        except Exception:
            pass

    headings = []
    for h in soup.find_all(["h1", "h2", "h3"]):
        text = " ".join(h.get_text(" ", strip=True).split())
        if text:
            headings.append({"level": h.name, "text": text[:160]})

    return {
        "url": base_url,
        "title": title,
        "lang": lang,
        "description": meta_desc,
        "canonical": canonical,
        "open_graph": og,
        "twitter": twitter,
        "structured_data": json_ld,
        "headings": headings[:40],
    }


def _clean_snippet(element, max_chars: int = 2400) -> str:
    raw = str(element)
    compact = re.sub(r"\s+", " ", raw).strip()
    if len(compact) > max_chars:
        return compact[:max_chars] + " <!-- truncated -->"
    return compact


def extract_components(soup: BeautifulSoup) -> dict[str, list[dict]]:
    """Identify key UI components with cleaned HTML snippets for AI & design reference."""
    buckets: dict[str, list[dict]] = {
        "headers": [],
        "navigation": [],
        "heroes": [],
        "sections": [],
        "cards": [],
        "forms": [],
        "footers": [],
    }

    def record(bucket: str, el, limit: int = 6):
        if len(buckets[bucket]) >= limit:
            return
        text_preview = " ".join(el.get_text(" ", strip=True).split())[:180]
        buckets[bucket].append(
            {
                "tag": el.name,
                "id": el.get("id", ""),
                "classes": el.get("class", []) or [],
                "text_preview": text_preview,
                "html_snippet": _clean_snippet(el),
            }
        )

    for el in soup.find_all("header"):
        record("headers", el, limit=2)
    for el in soup.find_all("nav"):
        record("navigation", el, limit=4)
    for el in soup.find_all("footer"):
        record("footers", el, limit=2)
    for el in soup.find_all("form"):
        record("forms", el, limit=4)

    for el in soup.find_all(["section", "div", "article"]):
        cls = " ".join(el.get("class") or []).lower()
        el_id = (el.get("id") or "").lower()
        marker = f"{cls} {el_id}"
        if "hero" in marker or "banner" in marker or "jumbotron" in marker:
            record("heroes", el, limit=2)
        elif "card" in marker or "pricing" in marker or "feature" in marker:
            record("cards", el, limit=8)
        elif el.name == "section":
            record("sections", el, limit=8)

    return buckets
