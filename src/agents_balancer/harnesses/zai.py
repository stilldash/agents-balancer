"""Z.ai / ZCode / GLM CLI (experimental): ~/.zcode/cli/ (rollout/*.jsonl, db/db.sqlite) and ~/.zai/sessions/."""
from __future__ import annotations

import sqlite3
from pathlib import Path

from .adapter import Adapter, env_path
from .base import SessionInfo
from .common import Ctx, FileRef, Parser, clean_title, iter_wanted, json_line, list_files, looks_synthetic, parse_ts, project_of, text_of


class ZaiParser(Parser):
    name = "zai"
    version = 1

    def feed(self, st: dict, line: bytes) -> None:
        o = json_line(line)
        if not isinstance(o, dict):
            return
        ts = parse_ts(o.get("timestamp") or o.get("created_at"))
        if ts is not None:
            st["started"] = min(st["started"], ts) if "started" in st else ts
            st["last"] = max(st.get("last") or 0.0, ts)
        if "id" not in st and isinstance(o.get("session_id") or o.get("sessionId"), str):
            st["id"] = o.get("session_id") or o.get("sessionId")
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


PARSER = ZaiParser()


def _db_sessions(db_path: Path) -> dict[str, dict]:
    if not db_path.is_file():
        return {}
    cols: list[str] = []
    rows: list[tuple] = []
    for suffix in ("?mode=ro", "?mode=ro&immutable=1"):
        con = None
        try:
            con = sqlite3.connect(f"{db_path.resolve().as_uri()}{suffix}", uri=True, timeout=0.2)
            cur = con.execute("SELECT * FROM sessions LIMIT 200")
            cols = [d[0] for d in cur.description or ()]
            rows = cur.fetchall()
            break
        except sqlite3.OperationalError:
            if suffix.endswith("immutable=1"):
                return {}
        except (sqlite3.Error, OSError):
            return {}
        finally:
            if con is not None:
                try:
                    con.close()
                except sqlite3.Error:
                    pass
    out: dict[str, dict] = {}
    for row in rows:
        d = dict(zip(cols, row))
        sid = d.get("id") or d.get("session_id")
        if not isinstance(sid, str) or not sid:
            continue
        cwd = d.get("cwd") or d.get("workspace") or d.get("project_dir")
        out[sid] = {
            "title": d.get("title") if isinstance(d.get("title"), str) else None,
            "cwd": cwd if isinstance(cwd, str) and cwd else None,
            "model": d.get("model") if isinstance(d.get("model"), str) and d.get("model") else None,
            "started": parse_ts(d.get("created_at")),
            "last": parse_ts(d.get("updated_at") or d.get("last_active")),
        }
    return out


class Zai(Adapter):
    name = "zai"
    experimental = True
    binaries = ("zcode", "zai", "glm")
    process_patterns = (r"(^|/)zcode$", r"(^|/)zai$", r"(^|/)zai-glm-cli$")

    def default_roots(self) -> list[Path]:
        env = env_path("ZCODE_HOME")
        return [env] if env else [Path.home() / ".zcode", Path.home() / ".zai"]

    def is_root(self, p: Path) -> bool:
        return ((p / "cli").is_dir()
                or ((p / "sessions").is_dir() and ((p / "history.json").exists() or p.name == ".zai")))

    def files(self, roots: list[Path]) -> list[FileRef]:
        out: list[FileRef] = []
        for r in roots:
            out += list_files(r / "cli" / "rollout", ".jsonl", max_depth=2)
            out += list_files(r / "sessions", ".jsonl", max_depth=3)
        return out

    def scan(self, ctx: Ctx) -> list[SessionInfo]:
        roots = self.roots(ctx.cfg)
        all_files: list[FileRef] = []
        scan_dirs: list[str] = []
        by_id: dict[str, SessionInfo] = {}
        for r in roots:
            db_path = r / "cli" / "db" / "db.sqlite"
            db_meta = _db_sessions(db_path)
            files = self.files([r])
            all_files += files
            scan_dirs += [str(r / "cli" / "rollout"), str(r / "sessions")]
            for ref in iter_wanted(ctx, files):
                st = ctx.index.state(ref, PARSER)
                stem = Path(ref.path).stem.removeprefix("model-io-sess_")
                sid = str(st.get("id") or stem)
                m = db_meta.get(sid) or {}
                cwd = m.get("cwd") or st.get("cwd")
                by_id[sid] = SessionInfo(
                    harness=self.name,
                    id=sid,
                    cwd=cwd,
                    project=project_of(cwd),
                    title=clean_title(m.get("title")) or st.get("title"),
                    started=st.get("started") or m.get("started"),
                    last_active=max(st.get("last") or 0.0, m.get("last") or 0.0, ref.mtime or 0.0) or None,
                    model=m.get("model") or st.get("model"),
                    path=ref.path,
                )
            for sid, m in db_meta.items():
                if sid in by_id:
                    continue
                last = m.get("last") or m.get("started")
                if (last or 0.0) < ctx.since_ts and sid not in ctx.force_ids:
                    continue
                cwd = m.get("cwd")
                by_id[sid] = SessionInfo(
                    harness=self.name,
                    id=sid,
                    cwd=cwd,
                    project=project_of(cwd),
                    title=clean_title(m.get("title")),
                    started=m.get("started"),
                    last_active=last,
                    model=m.get("model"),
                    path=str(db_path),
                )
        ctx.index.forget_missing(scan_dirs, all_files)
        return list(by_id.values())


ADAPTER = Zai()
