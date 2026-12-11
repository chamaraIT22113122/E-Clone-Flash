from pathlib import Path
import zipfile

from webtwin import create_app
from webtwin.design import build_design_tokens, generate_ai_summary, generate_tailwind_config, rgb_to_hex
from webtwin.packager import package_extraction, rewrite_css_urls, rewrite_html_urls
from webtwin.parser import (
    classify_asset,
    is_same_origin,
    normalize_url,
    url_to_local_asset_path,
    url_to_local_page_path,
)


def test_url_normalization_and_origin():
    assert normalize_url("/about#team", "https://Example.COM/docs/") == "https://example.com/about"
    assert normalize_url("javascript:void(0)", "https://example.com") is None
    assert normalize_url("data:image/png;base64,abc", "https://example.com") is None
    assert is_same_origin("https://example.com/pricing", "https://example.com/")
    assert not is_same_origin("https://other.com/pricing", "https://example.com/")


def test_asset_classification_and_paths():
    assert classify_asset("https://cdn.site.com/app.css") == "css"
    assert classify_asset("https://cdn.site.com/font.woff2") == "fonts"
    assert classify_asset("https://cdn.site.com/pic", "image/webp") == "images"
    p = url_to_local_asset_path("https://cdn.site.com/styles/main.css?v=2", "css")
    assert p.startswith("assets/css/main_") and p.endswith(".css")
    assert url_to_local_page_path("https://example.com/", "https://example.com/") == "index.html"
    assert url_to_local_page_path("https://example.com/blog/post-1", "https://example.com/") == "pages/blog_post-1.html"


def test_css_and_html_rewriting():
    asset_map = {
        "https://example.com/css/app.css": "assets/css/app_123.css",
        "https://example.com/fonts/inter.woff2": "assets/fonts/inter_456.woff2",
        "https://example.com/img/logo.png": "assets/images/logo_789.png",
    }
    page_map = {
        "https://example.com/": "index.html",
        "https://example.com/about": "pages/about.html",
    }

    css_out = rewrite_css_urls(
        "body { background: url('/img/logo.png'); } @font-face { src: url('../fonts/inter.woff2'); }",
        "https://example.com/css/app.css",
        asset_map,
        "assets/css/app_123.css",
    )
    assert "../images/logo_789.png" in css_out
    assert "../fonts/inter_456.woff2" in css_out

    html_in = """
    <html><head><link rel="stylesheet" href="/css/app.css"></head>
    <body><img src="/img/logo.png"><a href="/about">About</a></body></html>
    """
    html_out = rewrite_html_urls(html_in, "https://example.com/", "index.html", asset_map, page_map)
    assert 'href="assets/css/app_123.css"' in html_out
    assert 'src="assets/images/logo_789.png"' in html_out
    assert 'href="pages/about.html"' in html_out


def test_design_tokens_and_tailwind():
    assert rgb_to_hex("rgb(99, 102, 241)") == "#6366f1"
    assert rgb_to_hex("rgba(0, 0, 0, 0)") is None
    tokens = build_design_tokens(
        {
            "text_colors": [{"value": "rgb(17, 24, 39)", "count": 40}],
            "background_colors": [{"value": "rgb(99, 102, 241)", "count": 12}],
            "font_families": [{"value": "'Inter', sans-serif", "count": 50}],
            "border_radii": [{"value": "8px", "count": 10}],
        }
    )
    assert tokens["palette"][0]["hex"] == "#111827"
    tw = generate_tailwind_config(tokens)
    assert '"primary": "#111827"' in tw
    assert '"Inter"' in tw
    summary = generate_ai_summary(
        "https://example.com/",
        [{"url": "https://example.com/", "local_path": "index.html", "metadata": {"title": "Demo", "headings": []}}],
        tokens,
        {},
        {"css": 1},
    )
    assert "# Site Analysis: Demo" in summary


def test_package_extraction(tmp_path: Path):
    manifest = package_extraction(
        output_dir=tmp_path,
        root_url="https://example.com/",
        engine="playwright",
        pages=[
            {
                "url": "https://example.com/",
                "local_path": "index.html",
                "html": '<html><head><link rel="stylesheet" href="/style.css"></head><body><h1>Hi</h1></body></html>',
                "metadata": {"title": "Example", "headings": []},
            }
        ],
        assets={
            "https://example.com/style.css": {
                "content": b"body { color: #111; }",
                "content_type": "text/css",
                "asset_type": "css",
            }
        },
        screenshots={"desktop.png": b"\x89PNG\r\n\x1a\nfake"},
        tokens={"palette": [{"hex": "#111111", "count": 1}]},
        tailwind_config="module.exports = {};",
        ai_summary="# Summary",
        components={"headers": []},
    )
    assert manifest["page_count"] == 1
    assert manifest["asset_count"] == 1
    zip_path = tmp_path / "archive.zip"
    assert zip_path.exists()
    with zipfile.ZipFile(zip_path) as zf:
        names = set(zf.namelist())
        assert "index.html" in names
        assert "design/design-tokens.json" in names
        assert "design/tailwind.config.js" in names
        assert "ai/site-summary.md" in names
        assert "screenshots/desktop.png" in names


def test_flask_routes():
    app = create_app()
    client = app.test_client()
    resp = client.get("/api/status")
    assert resp.status_code == 200
    assert resp.get_json()["version"] == "2.0.0"

    bad = client.post("/api/extract", json={"url": ""})
    assert bad.status_code == 400
