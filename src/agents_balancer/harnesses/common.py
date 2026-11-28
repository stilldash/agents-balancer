"""Shared helpers for harness adapters: time parsing, file listing, the incremental parse cache.

The cache (`<home>/cache/harness-index.json`) maps a log file path to the parser state after the
last byte that was read. A file whose (mtime, size) did not change is not opened again; a file
that only grew (agent logs are append-only) is read from the saved offset. Very large files that
were never seen are read head + tail only and marked partial.
"""
from __future__ import annotations

import json
import os
import re
import tempfile
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Iterable, Iterator

INDEX_VERSION = 1
BIG_FILE_BYTES = 256 * 2**20     # first read of a larger file: head + tail only
HEAD_BYTES = 2 * 2**20
TAIL_BYTES = 8 * 2**20
TITLE_MAX = 80

UUID_RX = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")


def parse_ts(v) -> float | None:
    """ISO-8601 string, epoch seconds or epoch milliseconds -> epoch seconds."""
    if v is None or v == "":
        return None
    if isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        return float(v) / 1000.0 if v > 1e11 else float(v)
    if isinstance(v, str):
        s = v.strip()
        if re.fullmatch(r"\d+(\.\d+)?", s):
            return parse_ts(float(s))
        try:
            d = datetime.fromisoformat(s.replace("Z", "+00:00") if s.endswith("Z") else s)
        except ValueError:
            return None
        if d.tzinfo is None:
            d = d.replace(tzinfo=timezone.utc)
        return d.timestamp()
    return None


def hour_key(ts: float) -> str:
    return str(int(ts // 3600 * 3600))


def clean_title(text) -> str | None:
    if not isinstance(text, str):
        return None
    t = " ".join(text.split())
    if not t:
        return None
    return t if len(t) <= TITLE_MAX else t[: TITLE_MAX - 1] + "…"


def text_of(content) -> str | None:
    """First text of a chat message `content` (string or list of blocks)."""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        for b in content:
            if isinstance(b, dict) and b.get("type") in ("text", "input_text") and isinstance(b.get("text"), str):
                return b["text"]
    return None


def looks_synthetic(text: str) -> bool:
    """Injected context rather than something a person typed (tags, AGENTS.md dumps, caveats)."""
    s = text.lstrip()
    return (not s or s.startswith("<") or s.startswith("# AGENTS.md") or s.startswith("Caveat:")
            or s.startswith("[Request interrupted"))


def project_of(cwd: str | None) -> str | None:
    if not cwd:
        return None
    p = cwd.rstrip("/\\")
    for marker in ("/.claude/worktrees/", "/.worktrees/", "/worktrees/"):
        if marker in p:
            p = p.split(marker, 1)[0]
            break
    return os.path.basename(p) or p or None


def add_bucket(state: dict, ts: float | None, model: str | None, vals: Iterable[int]) -> None:
    """state['h'][hour][model] += [in, out, cache_read, cache_write] (+ cost when given)."""
    if ts is None:
        return
    h = state.setdefault("h", {}).setdefault(hour_key(ts), {})
    row = h.setdefault(model or "unknown", [0, 0, 0, 0])
    for i, v in enumerate(vals):
        if i >= len(row):
            row.append(0)
        row[i] += v or 0


def iso_day(ts: float) -> str:
    return time.strftime("%Y-%m-%d", time.localtime(ts))


@dataclass
class FileRef:
    path: str
    mtime: float
    size: int


def list_files(root: Path | str, suffix: str = ".jsonl", max_depth: int = 4,
               name_filter: Callable[[str], bool] | None = None) -> list[FileRef]:
    """All files under root with the suffix, up to max_depth below it. Never follows symlinked dirs."""
    out: list[FileRef] = []
    root = str(root)

    def walk(d: str, depth: int) -> None:
        try:
            it = os.scandir(d)
        except OSError:
            return
        with it:
            for e in it:
                try:
                    if e.is_dir(follow_symlinks=False):
                        if depth < max_depth:
                            walk(e.path, depth + 1)
                    elif e.name.endswith(suffix) and (name_filter is None or name_filter(e.name)):
                        st = e.stat()
                        out.append(FileRef(e.path, st.st_mtime, st.st_size))
                except OSError:
                    continue
    walk(root, 1)
    return out


def atomic_write_json(path: Path, data, indent: int | None = None) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix="." + path.name, dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=indent, separators=None if indent else (",", ":"))
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


class Parser:
    """Incremental line parser. Subclasses keep all state in a JSON-serialisable dict."""
    name = "base"
    version = 1

    def new_state(self) -> dict:
        return {}

    def feed(self, st: dict, line: bytes) -> None:  # pragma: no cover - interface
        raise NotImplementedError


class Index:
    """Per-file parse cache keyed by path, valid for (mtime, size)."""

    def __init__(self, path: Path | None):
        self.path = path
        self.files: dict[str, dict] = {}
        self.dirty = False
        self.seen: set[str] = set()
        self.stats = {"hit": 0, "grow": 0, "full": 0, "partial": 0}
        if path is not None:
            try:
                with open(path, encoding="utf-8", errors="replace") as f:
                    data = json.load(f)
                if data.get("version") == INDEX_VERSION and isinstance(data.get("files"), dict):
                    self.files = data["files"]
            except (OSError, ValueError):
                pass

    @classmethod
    def default(cls) -> "Index":
        from .. import config
        return cls(config.home() / "cache" / "harness-index.json")

    def state(self, ref: FileRef, parser: Parser) -> dict:
        key = ref.path
        self.seen.add(key)
        e = self.files.get(key)
        tag = f"{parser.name}/{parser.version}"
        if e and e.get("p") == tag and e.get("m") == ref.mtime and e.get("s") == ref.size:
            self.stats["hit"] += 1
            return e["st"]
        if e and e.get("p") == tag and not e.get("partial") and ref.size > e.get("s", 0) >= e.get("o", 0):
            st, offset = e["st"], e["o"]
            self.stats["grow"] += 1
        else:
            st, offset = parser.new_state(), 0
            self.stats["full"] += 1
        partial = False
        try:
            with open(ref.path, "rb") as f:
                if offset == 0 and ref.size > BIG_FILE_BYTES:
                    partial = True
                    self.stats["partial"] += 1
                    self._feed_range(f, parser, st, 0, HEAD_BYTES, skip_first=False)
                    offset = self._feed_range(f, parser, st, ref.size - TAIL_BYTES, None, skip_first=True)
                else:
                    offset = self._feed_range(f, parser, st, offset, None, skip_first=False)
        except OSError:
            return st
        if partial:
            st["partial"] = True
        self.files[key] = {"p": tag, "m": ref.mtime, "s": ref.size, "o": offset, "st": st,
                           **({"partial": True} if partial else {})}
        self.dirty = True
        return st

    def computed(self, ref: FileRef, tag: str, fn: Callable[[], dict]) -> dict:
        """Cache an arbitrary computation over a file or directory, valid for (mtime, size)."""
        self.seen.add(ref.path)
        e = self.files.get(ref.path)
        if e and e.get("p") == tag and e.get("m") == ref.mtime and e.get("s") == ref.size:
            self.stats["hit"] += 1
            return e["st"]
        self.stats["full"] += 1
        try:
            st = fn()
        except Exception:
            st = {}
        self.files[ref.path] = {"p": tag, "m": ref.mtime, "s": ref.size, "o": ref.size, "st": st, "partial": True}
        self.dirty = True
        return st

    @staticmethod
    def _feed_range(f, parser: Parser, st: dict, start: int, length: int | None, skip_first: bool) -> int:
        f.seek(start)
        pos = start
        if skip_first:
            pos += len(f.readline())
        end = None if length is None else start + length
        for line in f:
            if not line.endswith(b"\n"):
                break  # incomplete last line: read it next time
            pos += len(line)
            try:
                parser.feed(st, line)
            except Exception:
                pass  # unknown or broken line: never fail the whole file
            if end is not None and pos >= end:
                break
        return pos

    def forget_missing(self, roots: Iterable[str], listed: Iterable[FileRef] = ()) -> None:
        """Drop entries under scanned roots whose files are gone (not in this listing)."""
        self.seen.update(f.path for f in listed)
        roots = tuple(r.rstrip("/\\") + sep for r in roots for sep in {"/", os.sep})
        for k in list(self.files):
            if k not in self.seen and k.startswith(roots):
                del self.files[k]
                self.dirty = True

    def save(self) -> None:
        if not self.dirty or self.path is None:
            return
        try:
            atomic_write_json(self.path, {"version": INDEX_VERSION, "files": self.files})
            self.dirty = False
        except OSError:
            pass


@dataclass
class Ctx:
    """What one scan needs: config, cache, time window and hints from live processes."""
    cfg: dict
    index: Index
    since_ts: float
    now: float = field(default_factory=time.time)
    force_ids: set[str] = field(default_factory=set)
    hint_dirs: set[str] = field(default_factory=set)

    def wanted(self, ref: FileRef) -> bool:
        if ref.mtime >= self.since_ts:
            return True
        if self.force_ids:
            name = os.path.basename(ref.path)
            return any(i in name or i in ref.path for i in self.force_ids)
        return False

    def harness_cfg(self, name: str) -> dict:
        h = self.cfg.get("harnesses") if isinstance(self.cfg.get("harnesses"), dict) else {}
        v = h.get(name)
        return v if isinstance(v, dict) else {}

    def extra_roots(self) -> list[Path]:
        h = self.cfg.get("harnesses") if isinstance(self.cfg.get("harnesses"), dict) else {}
        return [Path(os.path.expanduser(str(r))) for r in (h.get("extra_roots") or [])]


def iter_wanted(ctx: Ctx, files: list[FileRef]) -> Iterator[FileRef]:
    for ref in files:
        if ctx.wanted(ref):
            yield ref


def json_line(line: bytes):
    try:
        return json.loads(line)
    except ValueError:
        return None
