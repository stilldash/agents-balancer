"""Test data: kept on this machine, sent to the developers only when shared.

Everything the balancer records stays in its home folder: machine samples (samples.log), queue and
watchdog events (events.log), load-test results. "Share test" packs them into one zip under
<home>/shares/ and, when a share address is set, sends it there. "Send automatically" does the same
once a day. Events carry the task name and the first 100 characters of each heavy command; no
transcripts, prompts or file contents are included. The home folder path and the user name are
replaced before anything is packed, and the machine is named by a random install id.

The developers run `agents-balancer receive` to collect shares: one folder per install id under
<home>/received/, each share unpacked next to its zip.

    [share]
    url = "http://<receiver>:47821/share"   # also AGENTS_BALANCER_SHARE_URL
    key = ""                                 # optional; must match the receiver's --key
"""
from __future__ import annotations

import getpass
import io
import json
import os
import platform
import re
import time
import urllib.request
import uuid
import zipfile
from pathlib import Path

from . import config as cfgmod
from . import prefs

PORT = 47821
DAYS = 7
MAX_LOG_BYTES = 8 * 2**20  # per log, newest part kept
MAX_UPLOAD = 64 * 2**20
FILES = ("samples.log.1", "samples.log", "events.log", "loadtest-results.jsonl", "loadtest.json")


def install_id() -> str:
    p = cfgmod.home() / "install-id"
    try:
        v = p.read_text(encoding="utf-8").strip()
        if re.fullmatch(r"[a-z0-9-]{8,40}", v):
            return v
    except OSError:
        pass
    v = f"{platform.system().lower()[:3]}-{uuid.uuid4().hex[:10]}"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(v + "\n", encoding="utf-8")
    return v


def settings(cfg: dict) -> dict:
    s = dict(cfg.get("share") or {})
    url = os.environ.get("AGENTS_BALANCER_SHARE_URL") or prefs.load().get("share_url") or s.get("url") or ""
    return {"url": url.strip(), "key": os.environ.get("AGENTS_BALANCER_SHARE_KEY") or s.get("key") or "",
            "auto": bool(prefs.load().get("share_auto", s.get("auto", False)))}


def _redactor():
    home = str(Path.home())
    user = ""
    try:
        user = getpass.getuser()
    except Exception:  # noqa: BLE001 - no user name: nothing to replace
        pass
    pairs = [(home, "~"), (home.replace("\\", "\\\\"), "~"), (home.replace("\\", "/"), "~")]
    rx = re.compile(r"(?i)\b" + re.escape(user) + r"\b") if len(user) >= 3 else None

    def red(text: str) -> str:
        for a, b in pairs:
            if a and a != "~":
                text = text.replace(a, b)
        return rx.sub("user", text) if rx else text
    return red


def _tail(path: Path, since: float) -> str:
    """The lines of a JSON-lines log newer than `since`, at most MAX_LOG_BYTES from the end."""
    try:
        with open(path, "rb") as f:
            f.seek(0, 2)
            start = max(0, f.tell() - MAX_LOG_BYTES)
            f.seek(start)
            lines = f.read().decode("utf-8", "replace").splitlines()[1 if start else 0:]
    except OSError:
        return ""
    keep = []
    for line in lines:
        try:
            t = json.loads(line).get("t", 0)
        except (ValueError, AttributeError):
            continue
        if not isinstance(t, (int, float)) or t >= since:
            keep.append(line)
    return "\n".join(keep) + ("\n" if keep else "")


def machine(cfg: dict) -> dict:
    from . import metrics
    from .service import integration_status
    snap = metrics.snapshot()
    from . import __version__ as ver
    try:
        integ = {k: bool(v) for k, v in integration_status().items()}
    except Exception:  # noqa: BLE001
        integ = {}
    return {"install": install_id(), "made_at": time.time(), "version": ver,
            "os": platform.system(), "os_release": platform.release(), "arch": platform.machine(),
            "ram_gb": round(cfgmod.physical_ram_gb(), 1), "cores": os.cpu_count(),
            "disk_free_gb": round(snap.disk_free_gb, 1) if getattr(snap, "disk_free_gb", None) is not None else None,
            "enforce": prefs.enforce(cfg), "integrations": integ,
            "config": {k: cfg.get(k) for k in ("general", "capacity", "gates")}}


def build(cfg: dict, days: int = DAYS) -> Path:
    """Pack the last `days` of test data into <home>/shares/<time>.zip and return its path."""
    home = cfgmod.home()
    red = _redactor()
    since = time.time() - days * 86400
    out = home / "shares"
    out.mkdir(parents=True, exist_ok=True)
    path = out / time.strftime("%Y%m%d-%H%M%S.zip")
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("machine.json", red(json.dumps(machine(cfg), indent=1, default=str)))
        for name in FILES:
            p = home / name
            if not p.exists():
                continue
            text = _tail(p, since) if name.endswith(".log") else p.read_text(encoding="utf-8", errors="replace")
            if text:
                z.writestr(name, red(text))
    return path


def send(cfg: dict, path: Path) -> dict:
    s = settings(cfg)
    if not s["url"]:
        return {"ok": False, "message": f"Saved {path.name}; no share address is set, so nothing was sent"}
    req = urllib.request.Request(s["url"], data=path.read_bytes(), method="POST",
                                 headers={"Content-Type": "application/zip", "X-AB-Install": install_id(),
                                          "X-AB-Key": s["key"], "X-AB-Name": path.name})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            ok = 200 <= r.status < 300
    except Exception as e:  # noqa: BLE001 - say what happened, never crash the caller
        return {"ok": False, "message": f"Saved {path.name}, but sending failed: {e}"}
    if ok:
        prefs.save(share_last=time.time())
    return {"ok": ok, "message": "Sent to the developers" if ok else f"Saved {path.name}, but the receiver refused it"}


def share(cfg: dict) -> dict:
    return send(cfg, build(cfg))


def maybe_auto(cfg: dict, every_s: float = 86400) -> dict | None:
    """Called from the watchdog loop: share once a day when "Send automatically" is on."""
    s = settings(cfg)
    if not (s["auto"] and s["url"]):
        return None
    if time.time() - float(prefs.load().get("share_last") or 0) < every_s:
        return None
    # a failed attempt waits an hour before the next one
    prefs.save(share_last=time.time() - every_s + 3600)
    return share(cfg)


def status(cfg: dict) -> dict:
    s = settings(cfg)
    home = cfgmod.home()
    first = None
    try:
        with open(home / "samples.log", encoding="utf-8") as f:
            first = json.loads(f.readline() or "{}").get("t")
    except (OSError, ValueError):
        pass
    return {"auto": s["auto"], "has_url": bool(s["url"]), "url": s["url"], "last": prefs.load().get("share_last"),
            "since": first, "install": install_id()}


# ---------------- receiver ----------------
def receiver(bind: str, port: int, key: str = "", root: Path | None = None):
    """An HTTP server that stores shares under `root`; call serve_forever() on it."""
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    root = root or cfgmod.home() / "received"
    root.mkdir(parents=True, exist_ok=True)

    class H(BaseHTTPRequestHandler):
        def log_message(self, fmt, *a):  # one short line per share instead of the default access log
            pass

        def _reply(self, code: int, body: str) -> None:
            data = body.encode()
            self.send_response(code)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            rows = []
            for d in sorted(p for p in root.iterdir() if p.is_dir()):
                zips = sorted(d.glob("*.zip"))
                rows.append(f"{d.name}  {len(zips)} shares, last {zips[-1].name if zips else '-'}")
            self._reply(200, "\n".join(rows) + "\n" if rows else "no shares yet\n")

        def do_POST(self):
            if self.path.rstrip("/") != "/share":
                return self._reply(404, "not found\n")
            if key and self.headers.get("X-AB-Key") != key:
                return self._reply(403, "wrong key\n")
            inst = self.headers.get("X-AB-Install") or ""
            n = int(self.headers.get("Content-Length") or 0)
            if not re.fullmatch(r"[a-z0-9-]{8,40}", inst) or not 0 < n <= MAX_UPLOAD:
                return self._reply(400, "bad request\n")
            data = self.rfile.read(n)
            try:
                z = zipfile.ZipFile(io.BytesIO(data))
                names = z.namelist()
            except zipfile.BadZipFile:
                return self._reply(400, "not a zip\n")
            d = root / inst
            d.mkdir(exist_ok=True)
            stamp = time.strftime("%Y%m%d-%H%M%S")
            (d / f"{stamp}.zip").write_bytes(data)
            unpacked = d / stamp
            unpacked.mkdir(exist_ok=True)
            for name in names:  # flat names only: nothing can land outside the folder
                if name in ("machine.json",) + FILES:
                    (unpacked / name).write_bytes(z.read(name))
            print(f"{time.strftime('%H:%M:%S')} share from {inst}: {len(data) // 1024} KB -> {unpacked}", flush=True)
            self._reply(200, "ok\n")

    srv = ThreadingHTTPServer((bind, port), H)
    srv.root = root  # type: ignore[attr-defined]
    return srv


def receive(bind: str, port: int, key: str = "", root: Path | None = None) -> None:
    srv = receiver(bind, port, key, root)
    print(f"receiving shares on http://{bind}:{port}/share into {srv.root}", flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


# ---------------- CLI ----------------
def cmd_share(args, cfg) -> int:
    if args.status:
        print(json.dumps(status(cfg), indent=1))
        return 0
    path = build(cfg, days=args.days)
    if args.no_send:
        print(path)
        return 0
    r = send(cfg, path)
    print(r["message"])
    return 0 if r["ok"] else 1


def cmd_receive(args, cfg) -> int:
    receive(args.bind, args.port, key=args.key or os.environ.get("AGENTS_BALANCER_SHARE_KEY", ""))
    return 0


def register(sub) -> None:
    p = sub.add_parser("share", help="pack this machine's test data and send it to the developers")
    p.add_argument("--days", type=int, default=DAYS)
    p.add_argument("--no-send", action="store_true", help="only write the zip and print its path")
    p.add_argument("--status", action="store_true")
    p.set_defaults(func=cmd_share)
    r = sub.add_parser("receive", help="collect shares from other machines (for developers)")
    r.add_argument("--bind", default="127.0.0.1", help="address to listen on, e.g. this machine's Tailscale IP")
    r.add_argument("--port", type=int, default=PORT)
    r.add_argument("--key", help="shares must carry this key")
    r.set_defaults(func=cmd_receive)
