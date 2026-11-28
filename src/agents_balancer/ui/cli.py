"""CLI commands for the UI: `app`, `tray`, `dashboard` (registered via cli.EXTENSIONS)."""
from __future__ import annotations

import sys
import webbrowser

from .server import FORBIDDEN_PORT


def cmd_dashboard(args, cfg) -> int:
    from . import server as srv
    if args.port == FORBIDDEN_PORT:
        print(f"agents-balancer: port {FORBIDDEN_PORT} is reserved; use another or 0 (random)", file=sys.stderr)
        return 2
    if args.demo:
        from . import demo
        s = srv.DashboardServer(demo.snapshot, demo.dispatch, port=args.port, verbose=args.verbose)
    else:
        s = srv.create(cfg, port=args.port, verbose=args.verbose)
    print(f"agents-balancer dashboard: {s.url}", flush=True)
    print("Ctrl-C to stop.", flush=True)
    if not args.no_open:
        webbrowser.open(s.url)
    try:
        s.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        s.server_close()
    return 0


def cmd_app(args, cfg) -> int:
    from . import app
    if args.port == FORBIDDEN_PORT:
        print(f"agents-balancer: port {FORBIDDEN_PORT} is reserved", file=sys.stderr)
        return 2
    return app.run(cfg, url=args.url, port=args.port)


def cmd_tray(args, cfg) -> int:
    from . import tray
    return tray.run(cfg, show_title=not args.no_title)


def register(sub) -> None:
    d = sub.add_parser("dashboard", help="serve the dashboard on 127.0.0.1 (random port by default)")
    d.add_argument("--port", type=int, default=0, help="port (default 0 = random; 8765 is not allowed)")
    d.add_argument("--no-open", action="store_true", help="do not open the browser")
    d.add_argument("--verbose", action="store_true", help="log HTTP requests")
    d.add_argument("--demo", action="store_true", help="serve synthetic data (screenshots, UI work)")
    d.set_defaults(func=cmd_dashboard)

    a = sub.add_parser("app", help="open the agents-balancer window (pywebview, else the browser)")
    a.add_argument("--port", type=int, default=0)
    a.add_argument("--url", help="attach to an already running dashboard (used by the tray)")
    a.set_defaults(func=cmd_app)

    t = sub.add_parser("tray", help="run the menu-bar / tray icon only")
    t.add_argument("--no-title", action="store_true", help="macOS: icon only, no text in the menu bar")
    t.set_defaults(func=cmd_tray)
