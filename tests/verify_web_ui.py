# -*- coding: utf-8 -*-
"""Verify WebView2 Liquid Glass host binary, assets, auth token guard, and API endpoints."""
import json
import os
import sys
import threading
import urllib.error
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "src"))

import web_ui  # noqa: E402


def main():
    assert os.path.isfile(os.path.join(ROOT, "host", "bin", "GlassHost.exe")), "GlassHost.exe missing"
    for f in ("index.html", "app.css", "app.js", "design-tokens.css"):
        assert os.path.isfile(os.path.join(ROOT, "src", "ui", f)), f"ui/{f} missing"
    for f in ("asta-sans-400.woff2", "asta-sans-500.woff2", "asta-sans-600.woff2"):
        assert os.path.isfile(os.path.join(ROOT, "src", "ui", "fonts", f)), f"fonts/{f} missing"
    with open(os.path.join(ROOT, "src", "ui", "app.css"), "r", encoding="utf-8") as cf:
        app_css = cf.read()
    assert "height: 100vh;" in app_css, ".shell must bound height to 100vh for overflow scrolling"
    assert "overflow-y: auto;" in app_css and "min-height: 0;" in app_css, ".view must scroll cleanly when content exceeds viewport"
    assert ".view[hidden]" in app_css, ".view[hidden] must force display: none"
    assert ".modal-box:hover" in app_css, ".modal-box:hover must override .lg-card:hover glow"
    for needle in (".hp-icon-btn", ".hp-row-right", "margin-left: -0.04em", "padding-left: 102px",
                   ".cat-sub-drawer", "grid-template-rows: 0fr", ".author-grid", ".author-row"):
        assert needle in app_css, f"app.css missing {needle}"
    assert "grid-column: 1 / -1;" not in app_css, ".cat-row-wrap should expand vertically in place"
    with open(os.path.join(ROOT, "src", "ui", "index.html"), "r", encoding="utf-8") as hf:
        index_html = hf.read()
    for needle in ("cat-dist-section", "author-rank-section", "author-grid", "report-live-banner", "btn-report-close",
                   "btn-gaps-close", "btn-cat-filter", "input-keyword", "cat-filter-pop",
                   "export-tip-pop", "gap-wrap", "phase-row", "state-countdown"):
        assert needle in index_html, f"index.html missing {needle}"
    assert "btn-dot" not in index_html, "action buttons should not carry status green dot"
    assert "btn-report-copy" not in index_html and "btn-report-patch" not in index_html, "bottom report buttons should be removed"
    assert "btn-gaps-copy" not in index_html and "btn-gaps-work" not in index_html, "secondary gaps modal buttons should be removed"

    srv, port, tok, _ctrl = web_ui.create_server()
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        # 1. Static index injects token
        html = urllib.request.urlopen(f"http://127.0.0.1:{port}/index.html", timeout=5).read().decode("utf-8")
        assert "__APP_TOKEN__" in html, "token not injected"

        # 2. Missing token -> 403
        try:
            urllib.request.urlopen(f"http://127.0.0.1:{port}/api/state", timeout=5)
            raise AssertionError("expected 403 without token")
        except urllib.error.HTTPError as e:
            assert e.code == 403, f"expected 403 got {e.code}"

        # 3. Valid token -> /api/state, /api/gaps, /api/settings/status
        for ep in ("/api/state", "/api/gaps", "/api/settings/status"):
            req = urllib.request.Request(
                f"http://127.0.0.1:{port}{ep}",
                headers={"X-Auth-Token": tok},
            )
            data = json.loads(urllib.request.urlopen(req, timeout=5).read().decode("utf-8"))
            assert isinstance(data, dict), f"{ep} did not return dict"
        print("PASS verify_web_ui (all checks ok)")
    finally:
        srv.shutdown()
        srv.server_close()


if __name__ == "__main__":
    main()
