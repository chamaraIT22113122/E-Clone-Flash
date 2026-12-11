from collections import Counter
import json
import re

RGB_RE = re.compile(r"rgba?\(\s*(\d+)\s*,\s*(\d+)\s*,\s*(\d+)(?:\s*,\s*([\d.]+))?\s*\)", re.IGNORECASE)
HEX_COLOR_RE = re.compile(r"#(?:[0-9a-fA-F]{6}|[0-9a-fA-F]{3})\b")
FONT_FAMILY_RE = re.compile(r"font-family\s*:\s*([^;}{]+)", re.IGNORECASE)
CSS_VAR_RE = re.compile(r"(--[a-zA-Z0-9_-]+)\s*:\s*([^;}{]+)")


def rgb_to_hex(color_str: str) -> str | None:
    if not color_str:
        return None
    s = color_str.strip()
    if s.startswith("#"):
        if len(s) == 4:
            return f"#{s[1]*2}{s[2]*2}{s[3]*2}".lower()
        if len(s) == 7:
            return s.lower()
        return None
    m = RGB_RE.match(s)
    if not m:
        return None
    r, g, b = int(m.group(1)), int(m.group(2)), int(m.group(3))
    alpha = float(m.group(4)) if m.group(4) is not None else 1.0
    if alpha == 0.0:
        return None
    return f"#{max(0, min(255, r)):02x}{max(0, min(255, g)):02x}{max(0, min(255, b)):02x}"


def extract_design_tokens_from_css(css_texts: list[str]) -> dict:
    """Fallback static CSS token extraction when Playwright computed styles aren't available."""
    colors: Counter[str] = Counter()
    fonts: Counter[str] = Counter()
    css_vars: dict[str, str] = {}

    for css in css_texts:
        for hex_c in HEX_COLOR_RE.findall(css):
            norm = rgb_to_hex(hex_c)
            if norm:
                colors[norm] += 1
        for m in RGB_RE.finditer(css):
            norm = rgb_to_hex(m.group(0))
            if norm:
                colors[norm] += 1
        for m in FONT_FAMILY_RE.finditer(css):
            val = m.group(1).strip().strip("'\"")
            if val and not val.startswith("var("):
                fonts[val] += 1
        for name, val in CSS_VAR_RE.findall(css):
            if len(css_vars) < 120:
                css_vars[name.strip()] = val.strip()

    return {
        "text_colors": [{"value": c, "count": n} for c, n in colors.most_common(12)],
        "background_colors": [],
        "font_families": [{"value": f, "count": n} for f, n in fonts.most_common(8)],
        "font_sizes": [],
        "border_radii": [],
        "box_shadows": [],
        "spacings": [],
        "css_variables": css_vars,
    }


def build_design_tokens(raw_design: dict | None = None, css_texts: list[str] | None = None) -> dict:
    """Normalize Playwright computed styles or CSS fallback into a structured design-tokens object."""
    source = raw_design or extract_design_tokens_from_css(css_texts or [])

    palette_counter: Counter[str] = Counter()
    text_colors = []
    for item in source.get("text_colors", []):
        hx = rgb_to_hex(item["value"])
        if hx:
            palette_counter[hx] += item.get("count", 1)
            text_colors.append({"hex": hx, "raw": item["value"], "count": item.get("count", 1)})

    bg_colors = []
    for item in source.get("background_colors", []):
        hx = rgb_to_hex(item["value"])
        if hx:
            palette_counter[hx] += item.get("count", 1)
            bg_colors.append({"hex": hx, "raw": item["value"], "count": item.get("count", 1)})

    # Deduplicate hex entries while preserving order
    def dedupe_hex(entries):
        seen = set()
        out = []
        for e in entries:
            if e["hex"] not in seen:
                seen.add(e["hex"])
                out.append(e)
        return out

    font_families = []
    for item in source.get("font_families", []):
        primary = item["value"].split(",")[0].strip().strip("'\"")
        font_families.append({"primary": primary, "stack": item["value"], "count": item.get("count", 1)})

    return {
        "palette": [{"hex": hx, "count": cnt} for hx, cnt in palette_counter.most_common(16)],
        "text_colors": dedupe_hex(text_colors)[:10],
        "background_colors": dedupe_hex(bg_colors)[:10],
        "font_families": font_families[:8],
        "font_sizes": source.get("font_sizes", [])[:12],
        "border_radii": source.get("border_radii", [])[:8],
        "box_shadows": source.get("box_shadows", [])[:6],
        "spacings": source.get("spacings", [])[:10],
        "css_variables": dict(list((source.get("css_variables") or {}).items())[:80]),
    }


def generate_tailwind_config(tokens: dict) -> str:
    """Generate a ready-to-use tailwind.config.js from extracted design tokens."""
    colors = {}
    for idx, item in enumerate(tokens.get("palette", [])[:10], start=1):
        key = "primary" if idx == 1 else ("secondary" if idx == 2 else f"brand-{idx}")
        colors[key] = item["hex"]

    font_family = {}
    for idx, item in enumerate(tokens.get("font_families", [])[:4]):
        stack = [p.strip().strip("'\"") for p in item["stack"].split(",") if p.strip()]
        key = "sans" if idx == 0 else ("display" if idx == 1 else f"custom-{idx}")
        font_family[key] = stack

    border_radius = {}
    for idx, item in enumerate(tokens.get("border_radii", [])[:5], start=1):
        border_radius[f"site-{idx}"] = item["value"]

    box_shadow = {}
    for idx, item in enumerate(tokens.get("box_shadows", [])[:4], start=1):
        box_shadow[f"site-{idx}"] = item["value"]

    config_obj = {
        "theme": {
            "extend": {
                "colors": colors,
                "fontFamily": font_family,
                "borderRadius": border_radius,
                "boxShadow": box_shadow,
            }
        }
    }
    body = json.dumps(config_obj, indent=2)
    return f"/** @type {{import('tailwindcss').Config}} */\nmodule.exports = {body};\n"


def generate_ai_summary(
    root_url: str,
    pages: list[dict],
    tokens: dict,
    components: dict,
    assets_summary: dict,
) -> str:
    """Create a concise Markdown overview designed to feed directly into AI coding agents."""
    root_meta = pages[0]["metadata"] if pages else {}
    lines = [
        f"# Site Analysis: {root_meta.get('title') or root_url}",
        "",
        f"- **Source URL:** {root_url}",
        f"- **Pages Archived:** {len(pages)}",
        f"- **Total Assets:** {sum(assets_summary.values())} ({', '.join(f'{k}: {v}' for k, v in assets_summary.items() if v)})",
    ]
    if root_meta.get("description"):
        lines.append(f"- **Description:** {root_meta['description']}")
    lines.append("")

    # Pages list
    lines.append("## Archived Pages")
    for p in pages:
        t = p["metadata"].get("title") or p["local_path"]
        lines.append(f"- `{p['local_path']}` — {t} ({p['url']})")
    lines.append("")

    # Headings outline
    headings = root_meta.get("headings") or []
    if headings:
        lines.append("## Content Outline (Root Page)")
        for h in headings[:25]:
            indent = "  " * (int(h["level"][1]) - 1)
            lines.append(f"{indent}- **{h['level'].upper()}**: {h['text']}")
        lines.append("")

    # Design Tokens
    lines.append("## Design System Tokens")
    palette = tokens.get("palette") or []
    if palette:
        lines.append("### Color Palette")
        lines.append(", ".join(f"`{c['hex']}`" for c in palette[:12]))
        lines.append("")

    fonts = tokens.get("font_families") or []
    if fonts:
        lines.append("### Typography")
        for f in fonts[:5]:
            lines.append(f"- **{f['primary']}** (`{f['stack']}`)")
        lines.append("")

    radii = tokens.get("border_radii") or []
    if radii:
        lines.append("### Border Radii")
        lines.append(", ".join(f"`{r['value']}`" for r in radii[:6]))
        lines.append("")

    # UI Components
    if components:
        lines.append("## Detected UI Components")
        for kind, items in components.items():
            if not items:
                continue
            lines.append(f"### {kind.title()} ({len(items)})")
            for idx, comp in enumerate(items[:3], start=1):
                preview = comp.get("text_preview") or "(no text)"
                classes = " ".join(comp.get("classes") or [])
                lines.append(f"- **#{idx}** `<{comp['tag']}>` class=`{classes}` — {preview[:120]}")
        lines.append("")

    lines.append("---")
    lines.append("*Generated by WebTwin v2 — see `design/design-tokens.json`, `design/tailwind.config.js`, and `ai/components.json` for full structured data.*")
    return "\n".join(lines) + "\n"
