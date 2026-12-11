"""Kimi / Kimi Code CLI (experimental): ~/.kimi-code/sessions/ and legacy ~/.kimi/sessions/.

Modern Kimi Code CLI writes `$KIMI_CODE_HOME/sessions/wd_<proj>_<hash>/session_<uuid>/agents/main/wire.jsonl`
plus a sibling `state.json`. Legacy Kimi CLI writes `~/.kimi/sessions/<md5-cwd>/<uuid>/context.jsonl`
and maps project paths in `~/.kimi/kimi.json` (`work_dirs[].path`).
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path

from .adapter import Adapter, env_path
from .base import SessionInfo
from .common import Ctx, FileRef, Parser, clean_title, iter_wanted, json_line, list_files, looks_synthetic, parse_ts, project_of, text_of


class KimiParser(Parser):
    name = "kimi"
    version = 1

    def feed(self, st: dict, line: bytes) -> None:
        o = json_line(line)
        if not isinstance(o, dict):
            return
        ts = parse_ts(o.get("timestamp") or o.get("created_at"))
        if ts is not None:
            st["started"] = min(st["started"], ts) if "started" in st else ts
            st["last"] = max(st.get("last") or 0.0, ts)
        if "cwd" not in st and isinstance(o.get("cwd"), str) and o["cwd"]:
            st["cwd"] = o["cwd"]
        msg = o.get("message") if isinstance(o.get("message"), dict) else {}
        model = o.get("model") or msg.get("model")
        if isinstance(model, str) and model:
            st["model"] = model
        role = o.get("role") or msg.get("role") or o.get("type")
        if role in ("user", "USER_INPUT") and "title" not in st:
            txt = text_of(o.get("content") if "content" in o else msg.get("content"))
            if txt and not looks_synthetic(txt):
                st["title"] = clean_title(txt)


PARSER = KimiParser()


def _load_json(path: Path) -> dict:
    try:
        d = json.loads(path.read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def _work_dir_hashes(root: Path, hints: set[str]) -> dict[str, str]:
    paths = set(hints)
    for w in _load_json(root / "kimi.json").get("work_dirs") or ():
        if isinstance(w, dict) and isinstance(w.get("path"), str) and w["path"]:
            paths.add(w["path"])
    return {hashlib.md5(p.encode()).hexdigest(): p for p in paths}


def _session_parts(ref_path: Path) -> tuple[str, str, dict]:
    if ref_path.name == "wire.jsonl" and ref_path.parent.name == "main" and len(ref_path.parents) >= 3:
        sdir = ref_path.parents[2]
        meta = _load_json(sdir / "state.json")
        sid = str(meta.get("id") or sdir.name.removeprefix("session_"))
        return sid, sdir.parent.name, meta
    sdir = ref_path.parent
    meta = _load_json(sdir / "state.json")
    sid = str(meta.get("id") or sdir.name.removeprefix("session_"))
    return sid, sdir.parent.name, meta


class Kimi(Adapter):
    name = "kimi"
    experimental = True
    binaries = ("kimi", "kimi-cli")
    process_patterns = (r"(^|/)kimi$", r"(^|/)kimi-cli$", r"kimi-code")

    def default_roots(self) -> list[Path]:
        env = env_path("KIMI_CODE_HOME")
        return [env] if env else [Path.home() / ".kimi-code", Path.home() / ".kimi"]

    def is_root(self, p: Path) -> bool:
        s = p / "sessions"
        if not s.is_dir():
            return False
        if (p / "kimi.json").exists() or (p / "device_id").exists():
            return True
        try:
            return any(
                d.is_dir() and (d.name.startswith("wd_") or (len(d.name) == 32 and all(c in "0123456789abcdef" for c in d.name)))
                for d in s.iterdir()
            )
        except OSError:
            return False

    def files(self, roots: list[Path]) -> list[FileRef]:
        out: list[FileRef] = []
        for r in roots:
            out += list_files(
                r / "sessions",
                ".jsonl",
                max_depth=5,
                name_filter=lambda n: n in ("wire.jsonl", "context.jsonl"),
            )
        return out

    def scan(self, ctx: Ctx) -> list[SessionInfo]:
        roots = self.roots(ctx.cfg)
        hints = set(ctx.hint_dirs) | {os.getcwd()}
        all_files: list[FileRef] = []
        out: list[SessionInfo] = []
        for r in roots:
            hashes = _work_dir_hashes(r, hints)
            files = self.files([r])
            all_files += files
            for ref in iter_wanted(ctx, files):
                st = ctx.index.state(ref, PARSER)
                sid, bucket, meta = _session_parts(Path(ref.path))
                cwd = (meta.get("cwd") if isinstance(meta.get("cwd"), str) else None) or st.get("cwd") or hashes.get(bucket)
                title = clean_title(meta.get("title")) or st.get("title")
                model = (meta.get("model") if isinstance(meta.get("model"), str) else None) or st.get("model")
                last = max(st.get("last") or 0.0, ref.mtime or 0.0) or None
                out.append(SessionInfo(
                    harness=self.name,
                    id=sid,
                    cwd=cwd,
                    project=project_of(cwd),
                    title=title,
                    started=st.get("started"),
                    last_active=last,
                    model=model,
                    path=ref.path,
                ))
        ctx.index.forget_missing([str(r / "sessions") for r in roots], all_files)
        return out


ADAPTER = Kimi()
