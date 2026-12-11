import json
import os
import posixpath
from pathlib import Path
import zipfile

from bs4 import BeautifulSoup

from webtwin.parser import (
    CSS_IMPORT_RE,
    CSS_URL_RE,
    normalize_url,
    url_to_local_asset_path,
)


def _relpath_posix(target_rel: str, from_file_rel: str) -> str:
    from_dir = posixpath.dirname(from_file_rel) or "."
    rel = posixpath.relpath(target_rel, from_dir)
    return rel


def rewrite_css_urls(
    css_text: str,
    css_url: str,
    asset_path_map: dict[str, str],
    css_local_path: str,
) -> str:
    """Rewrite url(...) and @import in CSS to relative local paths."""

    def replace_url(match):
        quote = match.group(1) or ""
        raw_ref = match.group(2).strip()
        norm = normalize_url(raw_ref, css_url)
        if norm and norm in asset_path_map:
            rel = _relpath_posix(asset_path_map[norm], css_local_path)
            return f"url({quote}{rel}{quote})"
        return match.group(0)

    def replace_import(match):
        raw_ref = match.group(1).strip()
        norm = normalize_url(raw_ref, css_url)
        if norm and norm in asset_path_map:
            rel = _relpath_posix(asset_path_map[norm], css_local_path)
            return f'@import url("{rel}")'
        return match.group(0)

    updated = CSS_URL_RE.sub(replace_url, css_text)
    updated = CSS_IMPORT_RE.sub(replace_import, updated)
    return updated


def _rewrite_srcset(
    srcset: str,
    page_url: str,
    page_local_path: str,
    asset_path_map: dict[str, str],
) -> str:
    out_parts = []
    for part in srcset.split(","):
        tokens = part.strip().split()
        if not tokens:
            continue
        norm = normalize_url(tokens[0], page_url)
        if norm and norm in asset_path_map:
            tokens[0] = _relpath_posix(asset_path_map[norm], page_local_path)
        out_parts.append(" ".join(tokens))
    return ", ".join(out_parts)


def rewrite_html_urls(
    html_content: str,
    page_url: str,
    page_local_path: str,
    asset_path_map: dict[str, str],
    page_path_map: dict[str, str],
) -> str:
    """Rewrite asset references and crawled internal links so the archive works offline."""
    soup = BeautifulSoup(html_content, "html.parser")

    # Remove <base> tags which break relative offline paths
    for base in soup.find_all("base"):
        base.decompose()

    # Rewrite asset-bearing tags
    for link in soup.find_all("link", href=True):
        norm = normalize_url(link["href"], page_url)
        if norm and norm in asset_path_map:
            link["href"] = _relpath_posix(asset_path_map[norm], page_local_path)

    for script in soup.find_all("script", src=True):
        norm = normalize_url(script["src"], page_url)
        if norm and norm in asset_path_map:
            script["src"] = _relpath_posix(asset_path_map[norm], page_local_path)

    for tag in soup.find_all(["img", "source", "video", "audio", "embed"]):
        for attr in ("src", "data-src", "poster"):
            if tag.get(attr):
                norm = normalize_url(tag[attr], page_url)
                if norm and norm in asset_path_map:
                    rel = _relpath_posix(asset_path_map[norm], page_local_path)
                    tag[attr] = rel
                    if attr == "data-src" and not tag.get("src"):
                        tag["src"] = rel
        for attr in ("srcset", "data-srcset"):
            if tag.get(attr):
                tag[attr] = _rewrite_srcset(tag[attr], page_url, page_local_path, asset_path_map)

    # Rewrite inline <style> blocks and style="" attributes
    for style_tag in soup.find_all("style"):
        if style_tag.string:
            style_tag.string.replace_with(
                rewrite_css_urls(style_tag.string, page_url, asset_path_map, page_local_path)
            )

    for tag in soup.find_all(style=True):
        tag["style"] = rewrite_css_urls(tag["style"], page_url, asset_path_map, page_local_path)

    # Rewrite internal page links for multi-page offline navigation
    for a in soup.find_all("a", href=True):
        norm = normalize_url(a["href"], page_url)
        if norm and norm in page_path_map:
            a["href"] = _relpath_posix(page_path_map[norm], page_local_path)

    return str(soup)


def package_extraction(
    output_dir: Path,
    root_url: str,
    engine: str,
    pages: list[dict],
    assets: dict[str, dict],
    screenshots: dict[str, bytes],
    tokens: dict,
    tailwind_config: str,
    ai_summary: str,
    components: dict,
) -> dict:
    """Write unpacked offline site (for live preview) and archive.zip (for download)."""
    site_dir = output_dir / "site"
    site_dir.mkdir(parents=True, exist_ok=True)

    # Build deterministic URL -> local path maps
    asset_path_map: dict[str, str] = {}
    assets_by_type: dict[str, int] = {}
    for url, info in assets.items():
        atype = info.get("asset_type", "other")
        local_rel = url_to_local_asset_path(url, atype, info.get("content_type", ""))
        asset_path_map[url] = local_rel
        assets_by_type[atype] = assets_by_type.get(atype, 0) + 1

    page_path_map: dict[str, str] = {p["url"]: p["local_path"] for p in pages}

    # Write assets (rewriting CSS files)
    for url, info in assets.items():
        local_rel = asset_path_map[url]
        target = site_dir / local_rel
        target.parent.mkdir(parents=True, exist_ok=True)
        content: bytes = info["content"]
        if info.get("asset_type") == "css":
            try:
                css_text = content.decode("utf-8", errors="ignore")
                rewritten = rewrite_css_urls(css_text, url, asset_path_map, local_rel)
                target.write_text(rewritten, encoding="utf-8")
            except Exception:
                target.write_bytes(content)
        else:
            target.write_bytes(content)

    # Write rewritten HTML pages
    for page in pages:
        rewritten_html = rewrite_html_urls(
            page["html"],
            page["url"],
            page["local_path"],
            asset_path_map,
            page_path_map,
        )
        target = site_dir / page["local_path"]
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(rewritten_html, encoding="utf-8")

    # Write screenshots
    screenshot_files: list[str] = []
    if screenshots:
        ss_dir = site_dir / "screenshots"
        ss_dir.mkdir(parents=True, exist_ok=True)
        for name, data in screenshots.items():
            (ss_dir / name).write_bytes(data)
            screenshot_files.append(f"screenshots/{name}")

    # Write design system files
    design_dir = site_dir / "design"
    design_dir.mkdir(parents=True, exist_ok=True)
    (design_dir / "design-tokens.json").write_text(json.dumps(tokens, indent=2), encoding="utf-8")
    (design_dir / "tailwind.config.js").write_text(tailwind_config, encoding="utf-8")

    # Write AI-ready files
    ai_dir = site_dir / "ai"
    ai_dir.mkdir(parents=True, exist_ok=True)
    (ai_dir / "site-summary.md").write_text(ai_summary, encoding="utf-8")
    (ai_dir / "components.json").write_text(json.dumps(components, indent=2), encoding="utf-8")
    (ai_dir / "metadata.json").write_text(
        json.dumps([p["metadata"] for p in pages], indent=2), encoding="utf-8"
    )

    manifest = {
        "root_url": root_url,
        "engine": engine,
        "title": (pages[0]["metadata"].get("title") if pages else "") or root_url,
        "page_count": len(pages),
        "pages": [{"url": p["url"], "path": p["local_path"], "title": p["metadata"].get("title", "")} for p in pages],
        "asset_count": len(assets),
        "assets_by_type": assets_by_type,
        "screenshots": screenshot_files,
    }
    (site_dir / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")

    # Build archive.zip
    zip_path = output_dir / "archive.zip"
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
        for file_path in sorted(site_dir.rglob("*")):
            if file_path.is_file():
                arcname = file_path.relative_to(site_dir).as_posix()
                zf.write(file_path, arcname)

    manifest["zip_size_bytes"] = os.path.getsize(zip_path)
    return manifest
