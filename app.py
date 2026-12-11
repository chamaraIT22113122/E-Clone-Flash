from webtwin import create_app
from webtwin.config import DEFAULT_PORT
from webtwin.renderer import PLAYWRIGHT_AVAILABLE

app = create_app()


def main():
    print("\n" + "=" * 72)
    print("WebTwin v2 — Website Archiver, Design System & AI Bundle Extractor")
    print(f"Engine: {'Playwright Chromium (Network Interception)' if PLAYWRIGHT_AVAILABLE else 'Fast HTTP Fallback'}")
    print(f"Open in browser: http://127.0.0.1:{DEFAULT_PORT}")
    print("=" * 72 + "\n")
    app.run(host="127.0.0.1", port=DEFAULT_PORT, debug=False, threaded=True)


if __name__ == "__main__":
    main()
