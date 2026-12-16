"""Disk almost full: what uses the disk, what is safe to clear, and clearing it into the Trash.

status(cfg) is what the panel shows. It is cheap: the sizes come from a background scan that runs at
most every `disk.refresh_minutes` (every hour while plenty is free), and the snapshot never waits for
it. The scan walks the project folders, the system and app folders and the cache candidates below with
a time budget, so big disks give approximate numbers instead of a slow panel.

Candidates ("safe to clear"):
  xcode_derived_data  ~/Library/Developer/Xcode/DerivedData (Xcode rebuilds it)
  rust_targets        target/ of Cargo projects untouched for `disk.stale_days` (cargo rebuilds it)
  package_caches      npm, uv, pip and Homebrew download caches (downloaded again when needed)
  ios_simulators      simulators unavailable or not booted for `disk.simulator_days` (never a booted one)

"Checked with your sessions": a candidate inside a project where a live agent session works or a
heavy lease runs is kept and listed with the reason. The rules are applied again right before
clearing. Clearing only moves folders to the Trash (simulators are removed with `xcrun simctl delete`);
nothing is ever deleted with rm.
"""
from __future__ import annotations

import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import threading
import time
from datetime import datetime
from pathlib import Path
from urllib.parse import quote

from . import config as cfgmod

GB = 2**30
DEFAULTS = {"warn_gb": 20, "stale_days": 14, "simulator_days": 60, "refresh_minutes": 10, "project_roots": []}
PROJECT_DIRS = ("Projects", "projects", "Developer", "code", "Code", "src", "dev", "repos", "work", "git", "GitHub")
# not searched for Cargo projects (big and never a project root); worktree folders are searched
SKIP_DIRS = {"node_modules", "target", "venv", ".venv", "__pycache__", "dist", "build", ".build", "DerivedData",
             "Pods", ".git", ".cache"}
HIDDEN_OK = {".claude", ".worktrees"}
WORKTREE_MARKERS = ("/.claude/worktrees/", "/.worktrees/", "/worktrees/")
BUDGET_S = {"projects": 60.0, "system": 30.0, "candidates": 60.0}
TITLES = {"xcode_derived_data": "Xcode build data", "rust_targets": "Rust build folders",
          "package_caches": "Package caches", "ios_simulators": "Unused iOS simulators"}
BREAKDOWN = (("projects", "Projects"), ("system", "System and apps"), ("caches", "Build caches"), ("other", "Other"))
# a running heavy command that uses a cache keeps it
CACHE_TOOLS = {"npm": r"\b(npm|npx|pnpm|yarn)\b", "uv": r"\b(uv|uvx)\b", "pip": r"\bpip3?\b",
               "Homebrew": r"\bbrew\b"}
SIMULATOR_TOOLS = r"\b(xcodebuild|simctl|swift (build|test))\b"
REASON_LEASE = "A build is running there"
REASON_SESSION = "An agent session is working there"
REASON_INSTALL = "An install is running"

AGENT_PROMPT = (
    "My disk is almost full. Find more space I can free on this computer: large folders, old build "
    "outputs, caches, old downloads, unused simulators, virtual machines and disk images. Show me the "
    "biggest ones first with their sizes and what each one is. Ask me before touching each folder, one "
    "at a time. Never delete anything: only move what I approve to the Trash. Leave alone anything an "
    "agent session or a build is using right now.")


def settings(cfg: dict) -> dict:
    return {**DEFAULTS, **(cfg.get("disk") or {})}


def _home() -> Path:
    return Path(os.path.expanduser("~"))


def _norm(p) -> str:
    return os.path.normcase(os.path.realpath(str(p)))


def _within(child, parent) -> bool:
    c, p = _norm(child), _norm(parent)
    return c == p or c.startswith(p.rstrip(os.sep) + os.sep)


def _project_dir(cwd: str | None) -> str | None:
    if not cwd:
        return None
    p = cwd.replace("\\", "/").rstrip("/")
    for m in WORKTREE_MARKERS:
        if m in p:
            return p.split(m, 1)[0]
    return p or None


def _key(name: str) -> str:
    return re.sub(r"[^a-z0-9]", "", (name or "").lower())


# ---------------- sizes ----------------
class _Budget:
    def __init__(self, seconds: float):
        self.deadline = time.monotonic() + seconds
        self.cut = False

    def over(self) -> bool:
        if time.monotonic() > self.deadline:
            self.cut = True
        return self.cut


def du(path, budget: _Budget | None = None, seen: set | None = None) -> int:
    """Bytes allocated under `path` (symlinks not followed, hard links counted once)."""
    seen = set() if seen is None else seen
    total = 0
    try:
        st = os.lstat(path)
    except OSError:
        return 0
    if not os.path.isdir(path) or os.path.islink(path):
        return _alloc(st)
    stack = [str(path)]
    while stack:
        if budget and budget.over():
            break
        d = stack.pop()
        try:
            with os.scandir(d) as it:
                for e in it:
                    try:
                        if e.is_dir(follow_symlinks=False):
                            stack.append(e.path)
                            continue
                        st = e.stat(follow_symlinks=False)
                    except OSError:
                        continue
                    if st.st_nlink > 1:
                        k = (st.st_dev, st.st_ino)
                        if k in seen:
                            continue
                        seen.add(k)
                    total += _alloc(st)
        except OSError:
            continue
    return total


def _alloc(st) -> int:
    blocks = getattr(st, "st_blocks", None)
    return blocks * 512 if blocks is not None else st.st_size


def last_touch(path, depth: int = 2) -> float:
    """Newest mtime of `path` and what lies up to `depth` levels below it."""
    best = 0.0
    stack = [(str(path), 0)]
    while stack:
        d, k = stack.pop()
        try:
            best = max(best, os.stat(d, follow_symlinks=False).st_mtime)
        except OSError:
            continue
        if k >= depth:
            continue
        try:
            with os.scandir(d) as it:
                for e in it:
                    try:
                        if e.is_dir(follow_symlinks=False):
                            stack.append((e.path, k + 1))
                        else:
                            best = max(best, e.stat(follow_symlinks=False).st_mtime)
                    except OSError:
                        pass
        except OSError:
            pass
    return best


# ---------------- where things are ----------------
def project_roots(cfg: dict, sessions=()) -> list[Path]:
    """Folders that hold projects: configured ones (or ~/Projects, ~/Developer ...) plus the projects
    of known sessions that live elsewhere."""
    h = _home()
    conf = settings(cfg)["project_roots"]
    cands = [Path(os.path.expanduser(p)) for p in conf] if conf else [h / n for n in PROJECT_DIRS]
    for s in sessions or ():
        p = _project_dir(s.get("cwd"))
        if p and not _within(h, p):
            cands.append(Path(p))
    out: list[Path] = []
    ids: set = set()
    for p in cands:
        try:
            st = p.stat()
        except OSError:
            continue
        if not p.is_dir() or (st.st_dev, st.st_ino) in ids:  # ~/Projects and ~/projects on macOS
            continue
        ids.add((st.st_dev, st.st_ino))
        out.append(p)
    return [p for p in out if not any(q is not p and _within(p, q) for q in out)]


def cargo_targets(roots, max_depth: int = 5) -> list[Path]:
    """target/ folders next to a Cargo.toml under `roots`."""
    out, seen = [], set()
    for root in roots:
        stack = [(str(root), 0)]
        while stack:
            d, depth = stack.pop()
            try:
                names = os.listdir(d)
            except OSError:
                continue
            t = os.path.join(d, "target")
            if "Cargo.toml" in names and "target" in names and os.path.isdir(t) and not os.path.islink(t):
                if _norm(t) not in seen:
                    seen.add(_norm(t))
                    out.append(Path(t))
            if depth >= max_depth:
                continue
            for n in names:
                if n in SKIP_DIRS or (n.startswith(".") and n not in HIDDEN_OK):
                    continue
                p = os.path.join(d, n)
                if os.path.isdir(p) and not os.path.islink(p):
                    stack.append((p, depth + 1))
    return out


def package_caches() -> list[tuple[str, Path]]:
    h = _home()
    c = [("npm", h / ".npm" / "_cacache"), ("uv", h / ".cache" / "uv"), ("uv", h / "Library" / "Caches" / "uv"),
         ("pip", h / ".cache" / "pip"), ("pip", h / "Library" / "Caches" / "pip"),
         ("Homebrew", h / "Library" / "Caches" / "Homebrew"), ("Homebrew", h / ".cache" / "Homebrew")]
    local = os.environ.get("LOCALAPPDATA")
    if os.name == "nt" and local:
        c += [("npm", Path(local) / "npm-cache" / "_cacache"), ("pip", Path(local) / "pip" / "Cache"),
              ("uv", Path(local) / "uv" / "cache")]
    out, seen = [], set()
    for name, p in c:
        if p.is_dir() and not p.is_symlink() and _norm(p) not in seen:
            seen.add(_norm(p))
            out.append((name, p))
    return out


def derived_data() -> Path:
    return _home() / "Library" / "Developer" / "Xcode" / "DerivedData"


def _run_simctl(args: list[str]) -> dict:
    # Only with simulators present: on a Mac without Xcode, xcrun would offer to install the tools.
    if sys.platform != "darwin" or not (_home() / "Library" / "Developer" / "CoreSimulator" / "Devices").is_dir():
        return {}
    try:
        r = subprocess.run(["xcrun", "simctl", *args], capture_output=True, text=True, timeout=30)
        return json.loads(r.stdout or "{}") if r.returncode == 0 and "-j" in args else {"ok": r.returncode == 0}
    except (OSError, ValueError, subprocess.SubprocessError):
        return {}


def simulators(simctl=None) -> list[dict]:
    """Every simulator device: udid, name, state, available, runtime, path, last_used."""
    data = (simctl or _run_simctl)(["list", "-j", "devices"]) or {}
    out = []
    for runtime, devs in (data.get("devices") or {}).items():
        for d in devs or []:
            dp = d.get("dataPath") or ""
            path = str(Path(dp).parent) if dp else ""
            used = 0.0
            when = d.get("lastBootedAt")
            if when:
                try:
                    used = datetime.fromisoformat(str(when).replace("Z", "+00:00")).timestamp()
                except ValueError:
                    used = 0.0
            if not used and dp:
                used = last_touch(dp, depth=1)
            out.append({"udid": d.get("udid", ""), "name": d.get("name", ""), "state": d.get("state", ""),
                        "available": d.get("isAvailable", True) is not False, "runtime": runtime,
                        "path": path, "last_used": used})
    return out


# ---------------- scan ----------------
def scan(cfg: dict, sessions=(), simctl=None, now: float | None = None) -> dict:
    """The slow part: sizes and candidates. Keep rules are applied later, by status() and clean()."""
    now = now or time.time()
    s = settings(cfg)
    h = _home()
    roots = project_roots(cfg, sessions)
    cut = False
    cands: list[dict] = []
    b = _Budget(BUDGET_S["candidates"])

    dd = derived_data()
    if dd.is_dir():
        items = []
        for e in sorted(dd.iterdir()):
            if e.is_dir() and not e.is_symlink():
                m = re.match(r"^(.+)-[a-z]{20,}$", e.name)
                items.append({"path": str(e), "bytes": du(e, b), "kind": "derived",
                              "project": m.group(1) if m else ""})
        cands.append({"id": "xcode_derived_data", "items": items})

    stale = now - s["stale_days"] * 86400
    items = []
    for t in cargo_targets(roots):
        touched = last_touch(t)
        if touched and touched < stale:
            proj = t.parent
            items.append({"path": str(t), "bytes": du(t, b), "kind": "project", "project": proj.name,
                          "project_dir": str(proj), "touched": touched})
    cands.append({"id": "rust_targets", "items": items})

    cands.append({"id": "package_caches", "items": [{"path": str(p), "bytes": du(p, b), "kind": "cache", "tool": n}
                                                    for n, p in package_caches()]})

    old = now - s["simulator_days"] * 86400
    items = []
    for d in simulators(simctl):
        if d["state"] == "Booted" or not d["path"]:
            continue
        if not d["available"] or (d["last_used"] and d["last_used"] < old):
            items.append({"path": d["path"], "bytes": du(d["path"], b), "kind": "simulator", "udid": d["udid"],
                          "name": d["name"], "unavailable": not d["available"]})
    cands.append({"id": "ios_simulators", "items": items})
    cut |= b.cut

    seen: set = set()
    b = _Budget(BUDGET_S["projects"])
    projects = sum(du(r, b, seen) for r in roots)
    # stale targets count as build caches, not as projects
    projects -= sum(i["bytes"] for c in cands if c["id"] == "rust_targets" for i in c["items"])
    cut |= b.cut
    b = _Budget(BUDGET_S["system"])
    system = sum(du(p, b, seen) for p in _system_dirs(h))
    cut |= b.cut
    caches = sum(i["bytes"] for c in cands for i in c["items"])
    return {"t": now, "candidates": [c for c in cands if c["items"]], "approximate": cut,
            "bytes": {"projects": max(0, projects), "system": system, "caches": caches},
            "full_in_days": full_in_days(), "roots": [str(r) for r in roots]}


def _system_dirs(h: Path) -> list[Path]:
    if sys.platform == "darwin":
        ds = ["/Applications", "/Library", "/opt/homebrew", "/usr/local", str(h / "Applications")]
    elif os.name == "nt":
        root = os.environ.get("SystemDrive", "C:") + "\\"
        ds = [root + "Program Files", root + "Program Files (x86)", root + "Windows", root + "ProgramData"]
    else:
        ds = ["/usr", "/opt", "/var/lib", "/snap"]
    out = []
    try:
        hdev = os.stat(h).st_dev
    except OSError:
        hdev = None
    for d in ds:
        try:
            st = os.stat(d)
        except OSError:
            continue
        # APFS volumes of one container share free space, so on macOS every folder counts
        if sys.platform == "darwin" or st.st_dev == hdev:
            out.append(Path(d))
    return out


def full_in_days(home: Path | None = None, window_s: float = 3 * 86400) -> int | None:
    """Days until the disk is full at the rate free space fell in the watchdog's samples (None: not falling)."""
    home = home or cfgmod.home()
    pts = []
    for name in ("samples.log.1", "samples.log"):
        try:
            with open(home / name, "rb") as f:
                f.seek(0, 2)
                f.seek(max(0, f.tell() - 4 * 2**20))
                lines = f.read().decode("utf-8", "replace").splitlines()
        except OSError:
            continue
        for line in lines:
            try:
                r = json.loads(line)
                pts.append((float(r["t"]), float(r["disk_free_gb"])))
            except (ValueError, KeyError, TypeError, AttributeError):
                continue
    if not pts:
        return None
    end = max(t for t, _ in pts)
    pts = sorted(p for p in pts if p[0] >= end - window_s)
    if len(pts) < 10 or pts[-1][0] - pts[0][0] < 6 * 3600:
        return None
    n = len(pts)
    mt = sum(t for t, _ in pts) / n
    mf = sum(f for _, f in pts) / n
    var = sum((t - mt) ** 2 for t, _ in pts)
    slope = sum((t - mt) * (f - mf) for t, f in pts) / var * 86400 if var else 0.0  # GB per day
    if slope > -0.05:
        return None
    days = pts[-1][1] / -slope
    return max(0, round(days)) if days <= 365 else None


# ---------------- cache ----------------
_lock = threading.Lock()
_state: dict = {"raw": None, "running": False, "started": 0.0}


def refresh(cfg: dict, sessions=(), simctl=None) -> dict:
    """Scan now and keep the result."""
    raw = scan(cfg, sessions, simctl)
    with _lock:
        _state["raw"] = raw
    return raw


def _kick(cfg: dict, sessions) -> None:
    with _lock:
        if _state["running"]:
            return
        _state["running"] = True
        _state["started"] = time.time()

    def run():
        try:
            refresh(cfg, sessions)
        except Exception:  # noqa: BLE001 - a failed scan only means older numbers
            pass
        finally:
            with _lock:
                _state["running"] = False
    threading.Thread(target=run, name="disk-scan", daemon=True).start()


def rescan(cfg: dict, sessions=()) -> dict:
    """Start a scan in the background now (the panel's "check again")."""
    if os.environ.get("AGENTS_BALANCER_NO_DISK_SCAN"):
        return {"ok": False, "message": "Disk scans are off"}
    _kick(cfg, list(sessions or ()))
    return {"ok": True, "message": "Checking the disk"}


# ---------------- keep rules ----------------
def active(cfg: dict, sessions=None, leases=None) -> list[dict]:
    """Where work happens right now: heavy leases first, then live agent sessions."""
    if sessions is None:
        try:
            from . import harnesses
            sessions = [x.to_dict() for x in harnesses.sessions(cfg, since_s=3600, live_only=True)]
        except Exception:  # noqa: BLE001
            sessions = []
    if leases is None:
        try:
            from .slots import Queue
            leases = Queue(cfg).read().get("leases") or {}
        except Exception:  # noqa: BLE001
            leases = {}
    by_id = {str(x.get("id")): x for x in sessions or ()}
    out = []
    for lease in (leases.values() if isinstance(leases, dict) else leases):
        key = str(lease.get("session") or "")
        sess = by_id.get(key.split(":", 1)[-1]) if key else None
        cwd = lease.get("cwd") or (sess or {}).get("cwd") or ""
        harness = (sess or {}).get("harness") or {"cc": "claude-code", "pi": "pi", "codex": "codex", "cx": "codex",
                                                  "ag": "antigravity", "gm": "gemini", "cu": "cursor",
                                                  "hm": "hermes", "km": "kimi", "qw": "qwen", "za": "zai",
                                                  "oc": "opencode"}.get(
            key.split(":", 1)[0], key.split(":", 1)[0] if ":" in key else "")
        out.append({"project": lease.get("project") or os.path.basename(_project_dir(cwd) or ""), "cwd": cwd,
                    "harness": harness, "label": lease.get("label") or "", "reason": REASON_LEASE, "lease": True})
    for x in sessions or ():
        if x.get("live") and x.get("cwd"):
            out.append({"project": x.get("project") or os.path.basename(_project_dir(x["cwd"]) or ""),
                        "cwd": x["cwd"], "harness": x.get("harness") or "", "label": "", "reason": REASON_SESSION,
                        "lease": False})
    return out


def _keep(item: dict, acts: list[dict], roots=()) -> dict | None:
    """The first piece of current work that needs `item`, or None."""
    h = _home()
    for a in acts:
        k = item["kind"]
        if k == "project":
            pdir = item["project_dir"]
            if a["cwd"]:
                own = _project_dir(a["cwd"]) or ""
                broad = _within(h, own) or any(_within(r, own) for r in roots)
                if _within(a["cwd"], pdir) or (not broad and _within(pdir, own)):
                    return a
            elif a["project"] and _key(a["project"]) == _key(item["project"]):
                return a
        elif k == "derived":
            if item["project"] and a["project"] and _key(a["project"]) == _key(item["project"]):
                return a
        elif k == "cache":
            if a["lease"] and re.search(CACHE_TOOLS.get(item["tool"], r"$^"), a["label"]):
                return {**a, "reason": REASON_INSTALL}
        elif k == "simulator":
            if a["lease"] and re.search(SIMULATOR_TOOLS, a["label"]):
                return a
    return None


def _detail(cid: str, items: list[dict], s: dict) -> str:
    n = len(items)
    if cid == "xcode_derived_data":
        p = sum(1 for i in items if i["project"]) or n
        return f"{p} project{'s' * (p != 1)}"
    if cid == "rust_targets":
        return f"target/ in {n} project{'s' * (n != 1)} untouched for {s['stale_days']}+ days"
    if cid == "package_caches":
        return ", ".join(dict.fromkeys(i["tool"] for i in items))
    if cid == "ios_simulators":
        return f"{n} simulator{'s' * (n != 1)} unavailable or not used for {s['simulator_days']}+ days"
    return ""


def _split(raw: dict, acts: list[dict]) -> tuple[list[dict], list[dict]]:
    """Candidates with the kept items taken out, and what was kept and why."""
    cands, kept = [], {}
    roots = raw.get("roots") or ()
    for c in raw.get("candidates") or []:
        keep_items = []
        for i in c["items"]:
            a = _keep(i, acts, roots)
            if a is None:
                keep_items.append(i)
                continue
            k = (c["id"], a["project"], a["harness"], a["reason"])
            row = kept.setdefault(k, {"candidate": c["id"], "project": a["project"] or i.get("project") or "",
                                      "harness": a["harness"], "reason": a["reason"], "bytes": 0, "paths": []})
            row["bytes"] += i["bytes"]
            row["paths"].append(i["path"])
        if keep_items:
            cands.append({**c, "items": keep_items})
    return cands, list(kept.values())


def _public(c: dict, s: dict) -> dict:
    b = sum(i["bytes"] for i in c["items"])
    return {"id": c["id"], "title": TITLES.get(c["id"], c["id"]), "detail": _detail(c["id"], c["items"], s),
            "bytes": b, "gb": round(b / GB, 1), "paths": [i["path"] for i in c["items"]]}


def status(cfg: dict, sessions=None, leases=None) -> dict:
    """The disk screen. Never scans in the caller's thread; starts a background scan when stale."""
    s = settings(cfg)
    try:
        u = shutil.disk_usage(_home())
        total, free = u.total, u.free
    except OSError:
        total = free = 0
    free_gb = free / GB
    low = free_gb < float(s["warn_gb"])
    with _lock:
        raw, running = _state["raw"], _state["running"]
    every = float(s["refresh_minutes"]) * 60 * (1 if low else 6)
    if not running and (raw is None or time.time() - raw["t"] > every) \
            and not os.environ.get("AGENTS_BALANCER_NO_DISK_SCAN"):
        _kick(cfg, [x for x in (sessions or ())])
        running = True
    out = {"total_gb": round(total / GB, 1), "free_gb": round(free_gb, 1), "used_gb": round((total - free) / GB, 1),
           "warn_gb": s["warn_gb"], "low": low, "full_in_days": None, "breakdown": [], "candidates": [],
           "safe_bytes": 0, "safe_gb": 0.0, "kept": [], "scanned_at": None, "scanning": running,
           "approximate": False}
    if raw is None:
        return out
    acts = active(cfg, sessions if sessions is not None else [], leases)
    cands, kept = _split(raw, acts)
    pub = [_public(c, s) for c in cands]
    b = dict(raw["bytes"])
    b["other"] = max(0, (total - free) - b["projects"] - b["system"] - b["caches"])
    out.update({"full_in_days": raw.get("full_in_days"), "scanned_at": raw["t"], "approximate": raw["approximate"],
                "breakdown": [{"id": k, "title": t, "bytes": b[k], "gb": round(b[k] / GB, 1)} for k, t in BREAKDOWN],
                "candidates": pub, "safe_bytes": sum(c["bytes"] for c in pub),
                "safe_gb": round(sum(c["bytes"] for c in pub) / GB, 1), "kept": kept})
    return out


# ---------------- trash ----------------
def trash_dir() -> Path | None:
    """Where moved folders go. AGENTS_BALANCER_TRASH overrides (tests); None means the Windows Recycle Bin."""
    if os.environ.get("AGENTS_BALANCER_TRASH"):
        return Path(os.environ["AGENTS_BALANCER_TRASH"])
    if sys.platform == "darwin":
        return _home() / ".Trash"
    if os.name == "nt":
        return None
    return Path(os.environ.get("XDG_DATA_HOME") or _home() / ".local" / "share") / "Trash"


def _unique(d: Path, name: str, info: Path | None = None) -> Path:
    def free(p: Path) -> bool:
        return not os.path.lexists(p) and not (info and os.path.lexists(info / (p.name + ".trashinfo")))
    p = d / name
    if free(p):
        return p
    stamp = time.strftime("%H.%M.%S")
    for i in range(1, 1000):
        p = d / (f"{name} {stamp}" if i == 1 else f"{name} {stamp} {i}")
        if free(p):
            return p
    raise OSError(f"no free name for {name} in the Trash")


def _rename(src: Path, dest: Path) -> None:
    # same disk only: a move across disks would be a copy followed by a delete
    if os.stat(src, follow_symlinks=False).st_dev != os.stat(dest.parent).st_dev:
        raise OSError(f"{src} is on another disk than the Trash")
    os.rename(src, dest)


def trash_plain(path: Path, d: Path, name: str) -> Path:
    d.mkdir(parents=True, exist_ok=True)
    dest = _unique(d, name)
    _rename(path, dest)
    return dest


def trash_xdg(path: Path, base: Path, name: str) -> Path:
    """freedesktop.org Trash: files/<name> plus info/<name>.trashinfo, so file managers can restore it."""
    files, info = base / "files", base / "info"
    files.mkdir(parents=True, exist_ok=True)
    info.mkdir(parents=True, exist_ok=True)
    dest = _unique(files, name, info)
    ti = info / (dest.name + ".trashinfo")
    ti.write_text("[Trash Info]\nPath=" + quote(os.path.abspath(path)) + "\nDeletionDate="
                  + time.strftime("%Y-%m-%dT%H:%M:%S") + "\n", encoding="utf-8")
    try:
        _rename(path, dest)
    except OSError:
        ti.unlink(missing_ok=True)
        raise
    return dest


def _trash_windows(path: Path) -> None:
    ps = ("Add-Type -AssemblyName Microsoft.VisualBasic; "
          "[Microsoft.VisualBasic.FileIO.FileSystem]::DeleteDirectory($env:AB_TRASH_PATH, "
          "'OnlyErrorDialogs', 'SendToRecycleBin')")
    r = subprocess.run(["powershell", "-NoProfile", "-Command", ps], env={**os.environ, "AB_TRASH_PATH": str(path)},
                       capture_output=True, text=True, timeout=600)
    if r.returncode != 0 or path.exists():
        raise OSError((r.stderr or "the Recycle Bin refused it").strip()[:200])


def move_to_trash(path: Path, name: str | None = None) -> str:
    """Move `path` to the Trash and say where it went. Never deletes."""
    path = Path(path)
    name = name or path.name
    d = trash_dir()
    if os.environ.get("AGENTS_BALANCER_TRASH") or sys.platform == "darwin":
        return str(trash_plain(path, d, name))
    if d is None:
        _trash_windows(path)
        return "Recycle Bin"
    return str(trash_xdg(path, d, name))


def _safe(path: str, roots=()) -> bool:
    """Only folders below home, never home itself or a project root."""
    h = _home()
    p = Path(path)
    if not p.is_absolute() or not os.path.lexists(p) or not _within(p, h) or _within(h, p):
        return False
    return not any(_within(r, p) for r in roots)


# ---------------- clean ----------------
def clean(cfg: dict, ids, *, sessions=None, leases=None, simctl=None) -> dict:
    """Move the chosen candidates to the Trash after checking the sessions again. Returns freed bytes."""
    ids = [str(i) for i in (ids or [])]
    if not ids:
        return {"ok": False, "message": "Nothing chosen", "freed_bytes": 0, "freed_gb": 0.0, "moved": [], "kept": []}
    with _lock:
        raw = _state["raw"]
    if raw is None:
        raw = refresh(cfg, sessions or (), simctl)
    s = settings(cfg)
    acts = active(cfg, sessions, leases)
    roots = raw.get("roots") or ()
    stale = time.time() - s["stale_days"] * 86400
    freed, moved, kept, errors, gone = 0, [], [], [], set()
    devices = None
    for c in raw.get("candidates") or []:
        if c["id"] not in ids:
            continue
        for i in c["items"]:
            a = _keep(i, acts, roots)
            if a is not None:
                kept.append({"candidate": c["id"], "project": a["project"] or i.get("project") or "",
                             "harness": a["harness"], "reason": a["reason"], "path": i["path"]})
                continue
            if i["kind"] == "project" and last_touch(i["path"]) >= stale:
                kept.append({"candidate": c["id"], "project": i["project"], "harness": "",
                             "reason": "Used again since the check", "path": i["path"]})
                continue
            try:
                if i["kind"] == "simulator":
                    if devices is None:
                        devices = {d["udid"]: d for d in simulators(simctl)}
                    d = devices.get(i["udid"])
                    if d is None or d["state"] == "Booted":
                        kept.append({"candidate": c["id"], "project": i.get("name", ""), "harness": "",
                                     "reason": "The simulator is running", "path": i["path"]})
                        continue
                    if not (simctl or _run_simctl)(["delete", i["udid"]]).get("ok"):
                        raise OSError("xcrun simctl delete failed")
                    where = "removed with simctl"
                else:
                    if not _safe(i["path"], roots):
                        raise OSError("not a folder the balancer clears")
                    name = f"{i['project']} target" if i["kind"] == "project" else Path(i["path"]).name
                    where = move_to_trash(Path(i["path"]), name)
            except (OSError, subprocess.SubprocessError) as e:
                errors.append({"path": i["path"], "error": str(e)[:200]})
                continue
            freed += i["bytes"]
            moved.append({"path": i["path"], "to": where, "bytes": i["bytes"]})
            gone.add(i["path"])
    with _lock:
        if _state["raw"] is not None:
            for c in _state["raw"]["candidates"]:
                c["items"] = [i for i in c["items"] if i["path"] not in gone]
            _state["raw"]["bytes"]["caches"] = max(0, _state["raw"]["bytes"]["caches"] - freed)
    gb = round(freed / GB, 1)
    msg = f"Moved {gb} GB to the Trash" if moved else "Nothing was moved"
    if kept:
        msg += f"; kept {len(kept)} in use"
    if errors:
        msg += f"; {len(errors)} could not be moved"
    return {"ok": bool(moved) or not errors, "message": msg, "freed_bytes": freed, "freed_gb": gb,
            "moved": moved, "kept": kept, "errors": errors}


# ---------------- cleanup agent ----------------
def agent_command() -> str:
    return "cd ~ && claude " + shlex.quote(AGENT_PROMPT)


def cleanup_agent(cfg: dict | None = None) -> dict:
    """Open a new Claude Code session in a terminal that suggests more to clear, asking before each folder."""
    cmd = agent_command()
    try:
        if sys.platform == "darwin":
            # A .command file opened with `open` runs in Terminal without asking to control Terminal.
            script = cfgmod.home() / "cleanup-agent.command"
            script.parent.mkdir(parents=True, exist_ok=True)
            script.write_text("#!/bin/zsh -l\n" + cmd + "\n", encoding="utf-8")
            script.chmod(0o700)
            subprocess.run(["open", str(script)], check=True, capture_output=True, timeout=20)
        elif os.name == "nt":
            subprocess.Popen(["cmd", "/c", "start", "", "cmd", "/k", "claude", AGENT_PROMPT],
                             cwd=str(_home()))
        else:
            for term, args in (("x-terminal-emulator", ["-e"]), ("gnome-terminal", ["--"]), ("konsole", ["-e"]),
                               ("xterm", ["-e"])):
                if shutil.which(term):
                    subprocess.Popen([term, *args, "sh", "-lc", cmd], start_new_session=True)
                    break
            else:
                return {"ok": False, "message": f"No terminal found; run: {cmd}"}
    except (OSError, subprocess.SubprocessError) as e:
        return {"ok": False, "message": f"Could not open a terminal ({e}); run: {cmd}"}
    return {"ok": True, "message": "Opened Claude Code in a terminal"}


# ---------------- CLI ----------------
def _print(st: dict) -> None:
    eta = f", full in about {st['full_in_days']} days" if st.get("full_in_days") is not None else ""
    print(f"Disk: {st['free_gb']} GB free of {st['total_gb']} GB{eta}")
    for b in st["breakdown"]:
        print(f"  {b['title']:<18}{b['gb']:>8} GB")
    if st["candidates"]:
        print("Safe to clear:")
        for c in st["candidates"]:
            print(f"  {c['id']:<20}{c['gb']:>7} GB  {c['title']}: {c['detail']}")
    else:
        print("Nothing is safe to clear.")
    if st["kept"]:
        print("Kept (checked with your sessions):")
        for k in st["kept"]:
            who = f" ({k['harness']})" if k["harness"] else ""
            print(f"  {k['project']}{who}: {k['reason']}")


def cmd_disk(args, cfg) -> int:
    from . import harnesses
    try:
        sess = [x.to_dict() for x in harnesses.sessions(cfg, since_s=2 * 86400)]
    except Exception:  # noqa: BLE001
        sess = []
    if args.action == "clean":
        r = clean(cfg, args.ids, sessions=[x for x in sess if x.get("live")])
        print(json.dumps(r, indent=1) if args.json else r["message"])
        return 0 if r["ok"] else 1
    refresh(cfg, sess)
    st = status(cfg, sessions=[x for x in sess if x.get("live")])
    if args.json:
        print(json.dumps(st, indent=1))
    else:
        _print(st)
    return 0


def register(sub) -> None:
    p = sub.add_parser("disk", help="what uses the disk and what is safe to clear; `disk clean <id>...` "
                                    "moves candidates to the Trash")
    p.add_argument("action", nargs="?", choices=["clean"], help="move the given candidates to the Trash")
    p.add_argument("ids", nargs="*", help="candidate ids: " + ", ".join(TITLES))
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_disk)
