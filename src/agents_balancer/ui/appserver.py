"""`agents-balancer app-server`: the backend of the desktop app (Tauri shell).

The shell starts this process, reads one JSON line from its stdout
({"url", "panel", "port", "token"}), shows `panel` in the menu-bar popover and `url` in the main
window, and polls `/api/tray` for the icon. The process exits when its stdin closes, so it never
outlives the app.

While the app runs it also runs the watchdog loop, unless the watchdog service is installed (then the
service does it and we don't double up). The loop follows the config's `enforce` (dry-run by default).
"""
from __future__ import annotations

import json
import sys
import threading
import time

from .server import FORBIDDEN_PORT, create


def _service_running() -> bool:
    try:
        from .. import service
        return bool(service.unit_status(service.plan("watchdog"))["loaded"])
    except Exception:  # noqa: BLE001
        return False


def watchdog_loop(cfg: dict, stop: threading.Event) -> None:
    from .. import prefs
    from ..slots import Queue
    from ..watchdog import Watchdog
    wd = None
    interval = float(cfg["general"].get("poll_seconds", 10))
    last_check, external = 0.0, False
    try:
        while not stop.is_set():
            if time.time() - last_check > 60:
                external, last_check = _service_running(), time.time()
            if not external:
                if wd is None:
                    wd = Watchdog(Queue(cfg), enforce=prefs.enforce(cfg), log=lambda s: None)
                try:
                    want = prefs.enforce(cfg)  # the Settings switch takes effect on the next tick
                    if wd.enforce and not want:
                        wd.resume_all()
                    wd.enforce = want
                    r = wd.tick()
                    wd.sample(wd.last_snap)
                    if r["triggers"] and not r["action"]:
                        wd.q.log("watchdog-trigger", triggers=r["triggers"])
                except Exception as e:  # noqa: BLE001 - keep the app alive; the next tick retries
                    print(f"watchdog tick failed: {e}", file=sys.stderr, flush=True)
            stop.wait(interval)
    finally:
        if wd is not None:
            wd.resume_all()


def cmd_app_server(args, cfg) -> int:
    if args.port == FORBIDDEN_PORT:
        print(f"agents-balancer: port {FORBIDDEN_PORT} is reserved", file=sys.stderr)
        return 2
    if args.demo:
        from . import demo
        from .server import DashboardServer
        s = DashboardServer(demo.snapshot, demo.dispatch, port=args.port)
        args.no_watchdog = True
    else:
        s = create(cfg, port=args.port)
    if args.token:
        s.token = args.token
    s.start()
    if not args.demo:
        from ..notes import mark_app
        mark_app(True)
        s.app_notes = True
    base = f"http://127.0.0.1:{s.port}"
    print(json.dumps({"url": s.url, "panel": f"{base}/panel?token={s.token}", "port": s.port, "token": s.token}),
          flush=True)
    stop = threading.Event()
    wt = None
    if not args.no_watchdog:
        wt = threading.Thread(target=watchdog_loop, args=(cfg, stop), name="watchdog", daemon=True)
        wt.start()
    try:
        if args.forever:
            while True:
                time.sleep(3600)
        for _ in sys.stdin:  # the app never writes; EOF means it went away
            pass
    except KeyboardInterrupt:
        pass
    finally:
        stop.set()
        if wt is not None:
            wt.join(timeout=5)
        s.stop()
        if not args.demo:
            from ..notes import mark_app
            mark_app(False)
    return 0


def register(sub) -> None:
    p = sub.add_parser("app-server", help="backend for the desktop app: dashboard + panel + watchdog loop")
    p.add_argument("--port", type=int, default=0)
    p.add_argument("--token", help="fixed token (default: random)")
    p.add_argument("--no-watchdog", action="store_true", help="do not run the watchdog loop")
    p.add_argument("--demo", action="store_true", help="serve synthetic data (screenshots)")
    p.add_argument("--forever", action="store_true", help="ignore stdin (run until killed)")
    p.set_defaults(func=cmd_app_server)
