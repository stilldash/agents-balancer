"""App window: pywebview (extra `app`) pointing at the local dashboard, else the default browser."""
from __future__ import annotations

import sys
import threading
import webbrowser

INSTALL_HINT = "pip install 'agents-balancer[app]'"


def run(cfg: dict, url: str | None = None, port: int = 0) -> int:
    """Open the window. With `url` (from the tray) reuse that server; otherwise start our own."""
    server = None
    if url is None:
        from . import server as srv
        server = srv.create(cfg, port=port)
        url = server.url
    try:
        import webview
    except ImportError:
        webview = None
    if webview is None:
        print(f"pywebview not installed ({INSTALL_HINT}); opening the browser instead.", file=sys.stderr)
        print(f"agents-balancer dashboard: {url}", flush=True)
        webbrowser.open(url)
        if server is None:
            return 0
        try:
            server.serve_forever()  # until Ctrl-C
        except KeyboardInterrupt:
            pass
        finally:
            server.server_close()
        return 0
    if server is not None:
        server.start()
    try:
        webview.create_window("agents-balancer", url, width=1180, height=800, min_size=(400, 560))
        webview.start()  # blocks on the main thread until the window closes
    finally:
        if server is not None:
            threading.Thread(target=server.stop, daemon=True).start()
    return 0
