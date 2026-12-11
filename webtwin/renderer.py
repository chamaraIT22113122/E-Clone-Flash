import time
from typing import Callable

from webtwin.config import DEFAULT_TIMEOUT, DEFAULT_USER_AGENT, MAX_SINGLE_ASSET_BYTES, VIEWPORTS
from webtwin.http_fetcher import build_playwright_cookies
from webtwin.parser import classify_asset, normalize_url

try:
    from playwright.sync_api import sync_playwright

    PLAYWRIGHT_AVAILABLE = True
except ImportError:
    PLAYWRIGHT_AVAILABLE = False

DESIGN_TOKEN_JS = """
() => {
  const colors = new Map();
  const bgColors = new Map();
  const fonts = new Map();
  const fontSizes = new Map();
  const radii = new Map();
  const shadows = new Map();
  const spacings = new Map();
  const cssVars = {};

  const inc = (map, val) => {
    if (!val) return;
    const v = val.trim();
    if (!v || v === 'none' || v === 'normal' || v === '0px' || v === 'rgba(0, 0, 0, 0)' || v === 'transparent') return;
    map.set(v, (map.get(v) || 0) + 1);
  };

  // Extract :root CSS custom properties
  try {
    for (const sheet of Array.from(document.styleSheets)) {
      let rules;
      try { rules = sheet.cssRules; } catch (e) { continue; }
      if (!rules) continue;
      for (const rule of Array.from(rules)) {
        if (rule.selectorText && (rule.selectorText.includes(':root') || rule.selectorText === 'html')) {
          for (const prop of Array.from(rule.style)) {
            if (prop.startsWith('--')) {
              const val = rule.style.getPropertyValue(prop).trim();
              if (val) cssVars[prop] = val;
            }
          }
        }
      }
    }
  } catch (e) {}

  const elements = Array.from(document.querySelectorAll('body, body *')).slice(0, 450);
  for (const el of elements) {
    const rect = el.getBoundingClientRect();
    if (rect.width === 0 && rect.height === 0) continue;
    const cs = window.getComputedStyle(el);
    inc(colors, cs.color);
    inc(bgColors, cs.backgroundColor);
    inc(fonts, cs.fontFamily);
    inc(fontSizes, cs.fontSize);
    inc(radii, cs.borderRadius);
    inc(shadows, cs.boxShadow);
    inc(spacings, cs.paddingTop);
    inc(spacings, cs.gap);
  }

  const top = (map, n = 20) =>
    Array.from(map.entries())
      .sort((a, b) => b[1] - a[1])
      .slice(0, n)
      .map(([value, count]) => ({ value, count }));

  return {
    text_colors: top(colors, 16),
    background_colors: top(bgColors, 16),
    font_families: top(fonts, 10),
    font_sizes: top(fontSizes, 14),
    border_radii: top(radii, 10),
    box_shadows: top(shadows, 8),
    spacings: top(spacings, 12),
    css_variables: cssVars,
  };
}
"""

FLATTEN_SHADOW_DOM_JS = """
() => {
  const walk = (root) => {
    const all = root.querySelectorAll('*');
    for (const el of all) {
      if (el.shadowRoot) {
        const tpl = document.createElement('template');
        tpl.setAttribute('shadowrootmode', 'open');
        tpl.innerHTML = el.shadowRoot.innerHTML;
        el.prepend(tpl);
        walk(el.shadowRoot);
      }
    }
  };
  try { walk(document); } catch (e) {}
  return '<!DOCTYPE html>\\n' + document.documentElement.outerHTML;
}
"""


class PlaywrightRenderer:
    """Reusable Chromium browser session with network interception & screenshot capture."""

    def __init__(
        self,
        headers: dict[str, str] | None = None,
        cookies_raw: str | None = None,
        timeout: int = DEFAULT_TIMEOUT,
    ):
        if not PLAYWRIGHT_AVAILABLE:
            raise RuntimeError("Playwright is not installed. Run `pip install playwright && playwright install chromium`.")
        self.headers = headers or {}
        self.cookies_raw = cookies_raw
        self.timeout_ms = timeout * 1000
        self._pw = None
        self._browser = None

    def __enter__(self):
        self._pw = sync_playwright().start()
        self._browser = self._pw.chromium.launch(headless=True)
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        if self._browser:
            try:
                self._browser.close()
            except Exception:
                pass
        if self._pw:
            try:
                self._pw.stop()
            except Exception:
                pass

    def render_page(
        self,
        url: str,
        capture_screenshots: bool = True,
        capture_design_tokens: bool = True,
        on_log: Callable[[str], None] | None = None,
    ) -> dict:
        captured_assets: dict[str, dict] = {}
        screenshots: dict[str, bytes] = {}
        raw_design: dict | None = None

        context = self._browser.new_context(
            viewport=VIEWPORTS["desktop"],
            user_agent=self.headers.get("User-Agent", DEFAULT_USER_AGENT),
            extra_http_headers={k: v for k, v in self.headers.items() if k.lower() != "user-agent"},
            ignore_https_errors=True,
        )

        if self.cookies_raw:
            pw_cookies = build_playwright_cookies(self.cookies_raw, url)
            if pw_cookies:
                try:
                    context.add_cookies(pw_cookies)
                except Exception:
                    pass

        page = context.new_page()
        page.set_default_timeout(self.timeout_ms)

        def handle_response(response):
            try:
                if response.status < 200 or response.status >= 300:
                    return
                res_type = response.request.resource_type
                if res_type not in ("stylesheet", "script", "image", "font", "media", "other"):
                    return
                norm = normalize_url(response.url)
                if not norm or norm in captured_assets:
                    return
                content_type = response.headers.get("content-type", "")
                if "text/html" in content_type.lower():
                    return
                body = response.body()
                if not body or len(body) > MAX_SINGLE_ASSET_BYTES:
                    return
                asset_type = classify_asset(norm, content_type)
                captured_assets[norm] = {
                    "content": body,
                    "content_type": content_type,
                    "asset_type": asset_type,
                }
            except Exception:
                pass

        page.on("response", handle_response)

        try:
            if on_log:
                on_log(f"Rendering {url} with Playwright Chromium...")
            try:
                page.goto(url, wait_until="networkidle", timeout=self.timeout_ms)
            except Exception:
                # Fallback for sites with persistent polling/websockets
                page.goto(url, wait_until="domcontentloaded", timeout=self.timeout_ms)
                page.wait_for_timeout(1800)

            final_url = page.url

            # Scroll through page to trigger lazy-loaded images & animations
            try:
                page.evaluate(
                    """async () => {
                        const step = 600;
                        const maxScroll = Math.min(document.body.scrollHeight, 12000);
                        for (let y = 0; y < maxScroll; y += step) {
                            window.scrollTo(0, y);
                            await new Promise(r => setTimeout(r, 120));
                        }
                        window.scrollTo(0, 0);
                    }"""
                )
                page.wait_for_timeout(600)
            except Exception:
                pass

            if capture_design_tokens:
                try:
                    raw_design = page.evaluate(DESIGN_TOKEN_JS)
                except Exception:
                    raw_design = None

            if capture_screenshots:
                try:
                    if on_log:
                        on_log("Capturing desktop screenshot (1440x900)...")
                    screenshots["desktop.png"] = page.screenshot(full_page=True, type="png")
                except Exception:
                    pass

            try:
                html_content = page.evaluate(FLATTEN_SHADOW_DOM_JS)
            except Exception:
                html_content = page.content()

            if capture_screenshots:
                try:
                    if on_log:
                        on_log("Capturing mobile screenshot (390x844)...")
                    page.set_viewport_size(VIEWPORTS["mobile"])
                    page.wait_for_timeout(400)
                    screenshots["mobile.png"] = page.screenshot(full_page=True, type="png")
                except Exception:
                    pass

            return {
                "html": html_content,
                "final_url": final_url,
                "assets": captured_assets,
                "screenshots": screenshots,
                "raw_design": raw_design,
            }
        finally:
            try:
                context.close()
            except Exception:
                pass
