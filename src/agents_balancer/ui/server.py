"""Local backend for the desktop app's panel: stdlib ThreadingHTTPServer bound to 127.0.0.1.

Every request must carry the per-run token (``?token=…`` or the ``X-AB-Token`` header) and a
loopback Host header, so other local web pages (CSRF, DNS rebinding) cannot read or drive it.

Routes:
  GET  /panel          the menu-bar panel (ui/static/panel.html), used by the desktop app; / serves it too
  GET  /api/tray       {state, icon, tooltip, notes} for the menu-bar icon
  GET  /api/snapshot   the read model (api.snapshot), cached for ~2 s
  POST /api/action     {"action": name, "args": {...}} -> actions.<name>(cfg, **args);
"""
from __future__ import annotations

import hmac
import functools
import json
import re
import secrets
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable
from urllib.parse import parse_qs, urlsplit

FORBIDDEN_PORT = 8765
HOST = "127.0.0.1"
TOKEN_HEADER = "X-AB-Token"
STATIC = Path(__file__).resolve().parent / "static"
MAX_BODY = 64 * 1024
LOGO_MARK = b"/*LOGOS*/{}"


@functools.lru_cache(maxsize=1)
def logos_json() -> bytes:
    """Agent logos (ui/static/agents/*.svg, from lobe-icons) as a JS object literal, inlined into pages."""
    out = {}
    for p in sorted((STATIC / "agents").glob("*.svg")):
        svg = re.sub(r"<title>.*?</title>", "", p.read_text(encoding="utf-8"), flags=re.S)
        out[p.stem.removesuffix("-color")] = svg
    return json.dumps(out).replace("</", "<\\/").encode()


PAGES = {"/": "panel.html", "/panel": "panel.html"}

Provider = Callable[[], dict]
Dispatcher = Callable[[str, dict], dict]


class CachedProvider:
    """Calls `fn` at most once per `ttl` seconds; concurrent callers share one scan."""

    def __init__(self, fn: Provider, ttl: float = 2.0, on_invalidate: Callable[[], None] | None = None):
        self.fn, self.ttl, self.on_invalidate = fn, ttl, on_invalidate
        self._lock = threading.Lock()
        self._value: dict | None = None
        self._at = 0.0

    def __call__(self) -> dict:
        with self._lock:
            if self._value is None or time.monotonic() - self._at >= self.ttl:
                self._value = self.fn()
                self._at = time.monotonic()
            return self._value

    def invalidate(self) -> None:
        with self._lock:
            self._value = None
        if self.on_invalidate:
            self.on_invalidate()


# ---------------- actions ----------------
def _bool_or_none(v: Any) -> bool | None:
    if v is None or v == "auto":
        return None
    if isinstance(v, str):
        return v.lower() in ("1", "true", "on", "yes")
    return bool(v)


def pause_all(cfg: dict, snap: dict | None = None, resume: bool = False) -> dict:
    """Pause (or resume) the heavy work of every live session."""
    from .. import actions
    if snap is None:
        from .. import api
        snap = api.snapshot(cfg)
    fn = actions.resume_session if resume else actions.pause_session
    targets = [s for s in snap.get("sessions") or [] if s.get("live") and (resume or s.get("heavy"))]
    if not targets:
        return {"ok": True, "message": "no live sessions with heavy work"}
    msgs, ok = [], True
    for s in targets:
        r = fn(cfg, s.get("harness", ""), s.get("id", ""))
        ok = ok and bool(r.get("ok"))
        msgs.append(f"{s.get('project') or s.get('id')}: {r.get('message', '')}")
    return {"ok": ok, "message": "; ".join(msgs)}


def _loadtest():
    from .. import loadtest
    return loadtest


def _disk():
    from .. import disk
    return disk


def _captured(fn) -> tuple[list[str], object]:
    lines: list[str] = []
    r = fn(lambda *x: lines.append(" ".join(str(i) for i in x).strip()))
    return lines, r


def connect(components: str = "claude,pi") -> dict:
    """Install the hooks for the chosen agents (and optionally the watchdog service) from the UI."""
    from .. import service
    comps = [c.strip() for c in components.split(",") if c.strip()]
    bad = [c for c in comps if c not in service.COMPONENTS]
    if bad:
        return {"ok": False, "message": f"unknown component {bad[0]!r}"}
    msgs, ok = [], True
    for c in comps:
        if c == "service":
            lines, r = _captured(lambda log: service.service_install(False, False, log=log))
            ok = ok and r == 0
        else:
            lines, r = _captured(lambda log, c=c: service.install_component(c, log=log))
            ok = ok and bool(r)
        msgs += lines
    return {"ok": ok, "message": "; ".join(m for m in msgs if m) or "connected"}


def disconnect(cfg: dict) -> dict:
    from .. import service
    msgs: list[str] = []
    log = lambda *x: msgs.append(" ".join(str(i) for i in x).strip())  # noqa: E731
    service.service_uninstall(cfg, False, log=log)
    for c in service.AGENT_COMPONENTS:
        service.uninstall_component(c, log=log)
    return {"ok": True, "message": "; ".join(m for m in msgs if m) or "disconnected"}


def disconnect_agent(cfg: dict, component: str) -> dict:
    """Remove one agent's hooks or the login service."""
    from .. import service
    msgs: list[str] = []
    log = lambda *x: msgs.append(" ".join(str(i) for i in x).strip())  # noqa: E731
    if component in service.AGENT_COMPONENTS:
        service.uninstall_component(component, log=log)
    elif component == "service":
        service.service_uninstall(cfg, False, log=log)
    else:
        return {"ok": False, "message": f"unknown component {component!r}"}
    return {"ok": True, "message": "; ".join(m for m in msgs if m) or f"{component} disconnected"}


def _take_notes(server) -> list[dict]:
    """Notifications for the desktop app to show; only the real backend has them (not demo, not tests)."""
    if not getattr(server, "app_notes", False):
        return []
    from .. import notes
    return notes.take()


def _set_share(a: dict) -> dict:
    from .. import prefs
    ch: dict = {}
    if "auto" in a:
        ch["share_auto"] = bool(a["auto"])
    if "url" in a:
        ch["share_url"] = str(a["url"] or "").strip()
    prefs.save(**ch)
    if ch.get("share_auto") is not None:
        return {"ok": True, "message": "Test data is sent once a day" if ch["share_auto"] else "Test data stays on this computer"}
    return {"ok": True, "message": "Address saved"}


def _set_limits(cfg: dict, a: dict) -> dict:
    from .. import config as cfgmod, prefs
    lim = dict(prefs.load().get("limits") or {})
    for k in ("hold_mem_pct", "max_sessions", "disk_warn"):
        if k in a:
            lim[k] = a[k]
    if a.get("max_sessions") == "auto":
        lim.pop("max_sessions", None)
        cfg["general"]["max_active_sessions"] = cfgmod.DEFAULTS["general"]["max_active_sessions"]
    prefs.save(limits=lim)
    cfgmod.apply_limits(cfg, lim)
    return {"ok": True, "message": "Limits saved"}


def close_idle_sessions(cfg: dict, ids: list | None, min_quiet_s: float = 600) -> dict:
    """Free the sessions the user picked in the panel. Without ids: every live session quiet for 10+ minutes.
    Claude Code sessions go through claude_sessions (never one that works or has background work; the
    desktop app reopens them); other agents get SIGTERM, so their chats stay on disk and can be resumed."""
    import os
    import signal
    import time as _t
    from .. import api, claude_sessions, harnesses
    now = _t.time()
    snap_q = api.queue(cfg)
    sessions = api.mark_working(snap_q, [s.to_dict() for s in harnesses.sessions(cfg, since_s=86400)], now)
    want = set(map(str, ids)) if ids else None
    picked = [s for s in sessions if s.get("live") and (want is None or str(s.get("id")) in want)
              and (want is not None or now - (s.get("last_active") or now) >= min_quiet_s)]
    claude = [s for s in picked if s.get("harness") == "claude-code"]
    res = {"unloaded": [], "skipped": [], "freed_mb": 0}
    if claude:
        claude_sessions.annotate(cfg, claude_sessions.queue_flags(snap_q, claude), now=now)
        res = claude_sessions.unload(cfg, [str(s["id"]) for s in claude], sessions=claude)
    closed, freed = len(res["unloaded"]), float(res["freed_mb"])
    for s in picked:
        if s.get("harness") in ("claude-code", "antigravity", "hermes") or s.get("working"):
            continue
        for pid in s.get("pids") or []:
            try:
                os.kill(int(pid), signal.SIGTERM)
            except (OSError, ValueError):
                continue
        closed += 1
        freed += s.get("mem_mb") or 0
    if not closed:
        why = "; ".join(f"{x.get('title') or x['id']}: {x['why']}" for x in res["skipped"][:2])
        return {"ok": False, "message": "No idle sessions to free" + (f" ({why})" if why else "")}
    msg = f"Freed {closed} session{'s' if closed != 1 else ''}, about {freed / 1024:.1f} GB"
    if res["skipped"]:
        msg += f"; {len(res['skipped'])} kept (busy)"
    return {"ok": True, "message": msg}


def _set_unload_prefs(cfg: dict, a: dict) -> dict:
    from .. import claude_sessions
    keys = ("auto_unload", "idle_minutes", "only_under_memory_pressure", "include_pinned", "allow", "deny")
    return claude_sessions.save_settings(cfg, **{k: a[k] for k in keys if k in a})


def make_dispatcher(cfg: dict, provider: Provider | None = None) -> Dispatcher:
    """Map UI action names onto actions.* (the same functions the CLI and MCP use)."""

    def dispatch(name: str, args: dict) -> dict:
        from .. import actions
        a = args or {}
        table: dict[str, Callable[[], dict]] = {
            "set_priority": lambda: actions.set_priority(cfg, str(a["target"]), str(a["level"])),
            "clear_priority": lambda: actions.clear_priority(cfg, str(a["target"])),
            "pause_session": lambda: actions.pause_session(cfg, str(a["harness"]), str(a["session_id"])),
            "resume_session": lambda: actions.resume_session(cfg, str(a["harness"]), str(a["session_id"])),
            "release_lease": lambda: actions.release_lease(cfg, str(a["lease_id"])),
            "night_send": lambda: __import__("agents_balancer.night", fromlist=["x"]).send(
                cfg, str(a.get("harness") or ""), str(a["session"])),
            "night_wake": lambda: __import__("agents_balancer.night", fromlist=["x"]).wake(
                cfg, str(a.get("harness") or ""), str(a["session"])),
            "set_away_mode": lambda: actions.set_away_mode(cfg, _bool_or_none(a.get("on"))),
            "set_enforce": lambda: __import__("agents_balancer.prefs", fromlist=["x"]).set_enforce(
                cfg, bool(a.get("on"))),
            "set_order": lambda: actions.set_order(cfg, list(a["projects"])),
            "set_away_prefs": lambda: actions.set_away_prefs(
                cfg, **{k: a.get(k) for k in ("on_lock", "idle_min", "notify", "run_when_idle",
                                         "night", "night_from", "night_to")}),
            "pause_all": lambda: pause_all(cfg, provider() if provider else None),
            "resume_all": lambda: pause_all(cfg, provider() if provider else None, resume=True),
            "connect": lambda: connect(str(a.get("components") or "claude,pi")),
            "disconnect": lambda: disconnect(cfg),
            "disconnect_agent": lambda: disconnect_agent(cfg, str(a["component"])),
            "loadtest_start": lambda: _loadtest().start_background(
                int(a.get("agents") or 4), int(a.get("tasks") or 3), float(a["gb"]) if a.get("gb") else None,
                float(a.get("seconds") or 15), "baseline" if a.get("mode") == "baseline" else "balanced"),
            "loadtest_stop": lambda: _loadtest().stop_running(),
            "share_test": lambda: __import__("agents_balancer.share", fromlist=["x"]).share(cfg),
            "set_share": lambda: _set_share(a),
            "set_limits": lambda: _set_limits(cfg, a),
            "close_idle_sessions": lambda: close_idle_sessions(cfg, a.get("ids")),
            "set_unload_prefs": lambda: _set_unload_prefs(cfg, a),
            "disk_clean": lambda: _disk().clean(cfg, [str(x) for x in (a.get("ids") or [])]),
            "disk_scan": lambda: _disk().rescan(cfg),
            "disk_cleanup_agent": lambda: _disk().cleanup_agent(cfg),
            "onboard": lambda: __import__("agents_balancer.onboard", fromlist=["x"]).start(cfg),
            "close_leftovers": lambda: __import__("agents_balancer.today", fromlist=["x"]).close_leftovers(
                cfg, a.get("ids"), a.get("pids")),
        }
        if name == "set_priority" and a.get("level") not in actions.LEVELS:
            return {"ok": False, "message": f"unknown level {a.get('level')!r}"}
        if name not in table:
            return {"ok": False, "message": f"unknown action {name!r}"}
        return table[name]()

    return dispatch


def safe_dispatch(dispatch: Dispatcher, name: str, args: dict) -> dict:
    try:
        r = dispatch(name, args)
    except ImportError as e:
        return {"ok": False, "message": f"not available yet: {e}"}
    except KeyError as e:
        return {"ok": False, "message": f"missing argument {e.args[0]!r}"}
    except Exception as e:  # noqa: BLE001 - report any failure to the UI instead of a 500
        return {"ok": False, "message": f"{type(e).__name__}: {e}"}
    if not isinstance(r, dict):
        return {"ok": bool(r), "message": str(r)}
    r.setdefault("ok", False)
    r.setdefault("message", "")
    return r


# ---------------- HTTP ----------------
class Handler(BaseHTTPRequestHandler):
    server: "DashboardServer"
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *a):  # quiet by default
        if self.server.verbose:
            super().log_message(fmt, *a)

    def _send(self, code: int, body: bytes, ctype: str, extra: dict | None = None):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Frame-Options", "DENY")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _json(self, code: int, obj: Any):
        self._send(code, json.dumps(obj, default=str).encode(), "application/json; charset=utf-8")

    def _authorized(self) -> bool:
        host = (self.headers.get("Host") or "").rsplit(":", 1)[0].strip("[]").lower()
        if host not in ("127.0.0.1", "localhost", "::1"):
            return False
        q = parse_qs(urlsplit(self.path).query)
        given = self.headers.get(TOKEN_HEADER) or (q.get("token") or [""])[0]
        return hmac.compare_digest(given.encode(), self.server.token.encode())

    def do_GET(self):
        path = urlsplit(self.path).path
        if not self._authorized():
            return self._json(403, {"ok": False, "message": "forbidden: missing or wrong token"})
        page = PAGES.get(path)
        if page:
            try:
                body = (STATIC / page).read_bytes()
                if LOGO_MARK in body:
                    body = body.replace(LOGO_MARK, logos_json())
            except OSError:
                return self._json(500, {"ok": False, "message": f"{page} missing"})
            csp = ("default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; "
                   "connect-src 'self'; img-src 'self' data:; base-uri 'none'; form-action 'none'; "
                   "frame-ancestors 'none'")
            return self._send(200, body, "text/html; charset=utf-8", {"Content-Security-Policy": csp})
        if path == "/api/tray":
            try:
                from . import model
                snap = (self.server.tray_provider or self.server.provider)()
                return self._json(200, {"state": model.icon_state(snap), "icon": model.tray_state(snap),
                                        "tooltip": model.status_line(snap), "notes": _take_notes(self.server)})
            except Exception as e:  # noqa: BLE001
                return self._json(500, {"ok": False, "message": f"tray failed: {type(e).__name__}: {e}"})
        if path == "/api/snapshot":
            try:
                return self._json(200, self.server.provider())
            except Exception as e:  # noqa: BLE001
                return self._json(500, {"ok": False, "message": f"snapshot failed: {type(e).__name__}: {e}"})
        return self._json(404, {"ok": False, "message": "not found"})

    do_HEAD = do_GET

    def do_POST(self):
        path = urlsplit(self.path).path
        if not self._authorized():
            return self._json(403, {"ok": False, "message": "forbidden: missing or wrong token"})
        if path != "/api/action":
            return self._json(404, {"ok": False, "message": "not found"})
        try:
            n = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            n = -1
        if n < 0 or n > MAX_BODY:
            return self._json(413, {"ok": False, "message": "bad body size"})
        try:
            req = json.loads(self.rfile.read(n) or b"{}")
            if not isinstance(req, dict) or not isinstance(req.get("args", {}), dict):
                raise ValueError("expected {action, args}")
        except ValueError as e:
            return self._json(400, {"ok": False, "message": f"bad request: {e}"})
        name = str(req.get("action", ""))
        res = safe_dispatch(self.server.dispatch, name, req.get("args") or {})
        for p in (self.server.provider, self.server.tray_provider):
            if hasattr(p, "invalidate"):
                p.invalidate()
        return self._json(200, res)


class DashboardServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, provider: Provider, dispatch: Dispatcher, port: int = 0,
                 token: str | None = None, verbose: bool = False, tray_provider: Provider | None = None):
        if port == FORBIDDEN_PORT:
            raise ValueError(f"port {FORBIDDEN_PORT} is reserved; pick another or use 0 (random)")
        self.provider, self.dispatch, self.tray_provider = provider, dispatch, tray_provider
        self.token = token or secrets.token_urlsafe(24)
        self.verbose = verbose
        self._thread: threading.Thread | None = None
        super().__init__((HOST, port), Handler)

    def handle_error(self, request, client_address):
        import sys
        if isinstance(sys.exc_info()[1], (ConnectionResetError, BrokenPipeError, TimeoutError)):
            return  # browser closed a keep-alive connection
        super().handle_error(request, client_address)

    @property
    def port(self) -> int:
        return self.server_address[1]

    @property
    def url(self) -> str:
        return f"http://{HOST}:{self.port}/?token={self.token}"

    def start(self) -> "DashboardServer":
        """Serve in a daemon thread (for the tray and the app window)."""
        self._thread = threading.Thread(target=self.serve_forever, name="agents-balancer-dashboard", daemon=True)
        self._thread.start()
        return self

    def stop(self) -> None:
        self.shutdown()
        self.server_close()


def default_provider(cfg: dict, ttl: float = 2.0) -> CachedProvider:
    from .. import api
    return CachedProvider(lambda: api.snapshot(cfg), ttl=ttl, on_invalidate=api.invalidate)


def tray_provider(cfg: dict, ttl: float = 2.0) -> CachedProvider:
    from .. import api
    return CachedProvider(lambda: api.tray(cfg), ttl=ttl)


def create(cfg: dict, port: int = 0, verbose: bool = False) -> DashboardServer:
    provider = default_provider(cfg)
    return DashboardServer(provider, make_dispatcher(cfg, provider), port=port, verbose=verbose,
                           tray_provider=tray_provider(cfg))
