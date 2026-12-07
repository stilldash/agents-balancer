import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import helpers  # noqa: F401  (sets up sys.path, fake metrics, no background disk scans)
from agents_balancer import config as cfgmod
from agents_balancer import disk
from agents_balancer.ui import server

DAY = 86400


def write(p: Path, size: int = 4096) -> Path:
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(b"x" * size)
    return p


def age(root: Path, days: float) -> None:
    """Set the mtime of `root` and everything below it to `days` ago."""
    t = time.time() - days * DAY
    for dirpath, dirs, files in os.walk(root):
        for n in files:
            os.utime(os.path.join(dirpath, n), (t, t))
    for dirpath, dirs, files in sorted(os.walk(root), key=lambda x: -len(x[0])):
        os.utime(dirpath, (t, t))


def cargo_project(root: Path, name: str, days: float) -> Path:
    p = root / name
    write(p / "Cargo.toml", 10)
    write(p / "target" / "CACHEDIR.TAG", 10)
    write(p / "target" / "debug" / "deps" / f"lib{name}.rlib", 64 * 1024)
    age(p / "target", days)
    return p


class DiskTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="ab-disk-"))
        self.h = self.tmp / "home"
        self.trash = self.tmp / "trash"
        self.state = self.tmp / "state"
        self.h.mkdir()
        self.env = mock.patch.dict(os.environ, {"HOME": str(self.h), "USERPROFILE": str(self.h),
                                                "AGENTS_BALANCER_HOME": str(self.state),
                                                "AGENTS_BALANCER_TRASH": str(self.trash),
                                                # Windows finds pip and other caches through these
                                                "LOCALAPPDATA": str(self.h / "AppData" / "Local"),
                                                "APPDATA": str(self.h / "AppData" / "Roaming")})
        self.env.start()
        self.sysdirs = mock.patch.object(disk, "_system_dirs", return_value=[])  # never walk /Applications
        self.sysdirs.start()
        disk._state.update(raw=None, running=False)
        self.cfg = cfgmod.load()
        self.projects = self.h / "Projects"
        self.old = cargo_project(self.projects, "oldrust", 30)
        self.fresh = cargo_project(self.projects, "freshrust", 2)
        self.busy = cargo_project(self.projects, "busyrust", 30)
        write(self.projects / "notrust" / "target" / "out.bin")  # no Cargo.toml: not a Cargo target
        dd = self.h / "Library" / "Developer" / "Xcode" / "DerivedData"
        write(dd / "MyApp-abcdefghijklmnopqrstuvwxyz" / "Build" / "x.o", 32 * 1024)
        write(dd / "Other-zyxwvutsrqponmlkjihgfedcba" / "Build" / "y.o", 32 * 1024)
        write(self.h / ".npm" / "_cacache" / "index" / "a", 8 * 1024)
        write(self.h / ".cache" / "uv" / "wheels" / "b", 8 * 1024)

    def tearDown(self):
        self.env.stop()
        self.sysdirs.stop()
        disk._state.update(raw=None, running=False)

    def raw(self, simctl=None):
        return disk.refresh(self.cfg, sessions=[], simctl=simctl or (lambda args: {}))

    def cand(self, st, cid):
        return next((c for c in st["candidates"] if c["id"] == cid), None)

    def test_candidates_are_found(self):
        self.raw()
        st = disk.status(self.cfg, sessions=[], leases={})
        ids = {c["id"] for c in st["candidates"]}
        self.assertEqual(ids, {"xcode_derived_data", "rust_targets", "package_caches"})
        dd = self.cand(st, "xcode_derived_data")
        self.assertEqual(dd["detail"], "2 projects")
        self.assertGreater(dd["bytes"], 0)
        pc = self.cand(st, "package_caches")
        self.assertEqual(pc["detail"], "npm, uv")
        self.assertEqual(len(pc["paths"]), 2)
        self.assertEqual([b["id"] for b in st["breakdown"]], ["projects", "system", "caches", "other"])
        self.assertEqual(st["safe_bytes"], sum(c["bytes"] for c in st["candidates"]))
        self.assertFalse(st["scanning"])  # AGENTS_BALANCER_NO_DISK_SCAN in tests
        json.dumps(st)

    def test_rust_targets_need_14_days_without_use(self):
        self.raw()
        rt = self.cand(disk.status(self.cfg, sessions=[], leases={}), "rust_targets")
        paths = {Path(p).parent.name for p in rt["paths"]}
        self.assertEqual(paths, {"oldrust", "busyrust"})
        self.assertIn("untouched for 14+ days", rt["detail"])
        self.assertTrue(rt["detail"].startswith("target/ in 2 projects"))
        # a build that wrote into target/debug/deps yesterday makes it fresh again
        write(self.old / "target" / "debug" / "deps" / "new.rmeta")
        self.raw()
        rt = self.cand(disk.status(self.cfg, sessions=[], leases={}), "rust_targets")
        self.assertEqual({Path(p).parent.name for p in rt["paths"]}, {"busyrust"})

    def test_worktree_targets_are_found(self):
        cargo_project(self.projects / "app" / ".claude" / "worktrees", "wt1", 20)
        self.raw()
        rt = self.cand(disk.status(self.cfg, sessions=[], leases={}), "rust_targets")
        self.assertIn("wt1", {Path(p).parent.name for p in rt["paths"]})

    def test_projects_with_a_lease_or_a_live_session_are_kept(self):
        self.raw()
        leases = {"l1": {"session": "cc:s1", "project": "busyrust", "cwd": str(self.busy), "label": "rust: cargo build"}}
        st = disk.status(self.cfg, sessions=[], leases=leases)
        rt = self.cand(st, "rust_targets")
        self.assertEqual({Path(p).parent.name for p in rt["paths"]}, {"oldrust"})
        self.assertEqual(st["kept"][0]["project"], "busyrust")
        self.assertEqual(st["kept"][0]["reason"], disk.REASON_LEASE)
        self.assertEqual(st["kept"][0]["harness"], "claude-code")

        sess = [{"id": "s2", "harness": "codex", "live": True, "cwd": str(self.old / "src"), "project": "oldrust"},
                {"id": "s3", "harness": "pi", "live": False, "cwd": str(self.busy), "project": "busyrust"}]
        st = disk.status(self.cfg, sessions=sess, leases={})
        rt = self.cand(st, "rust_targets")
        self.assertEqual({Path(p).parent.name for p in rt["paths"]}, {"busyrust"})  # s3 is not live
        self.assertEqual([(k["project"], k["harness"], k["reason"]) for k in st["kept"]],
                         [("oldrust", "codex", disk.REASON_SESSION)])

    def test_a_session_in_home_or_the_projects_folder_keeps_nothing(self):
        self.raw()
        sess = [{"id": "a", "harness": "claude-code", "live": True, "cwd": str(self.h)},
                {"id": "b", "harness": "claude-code", "live": True, "cwd": str(self.projects)}]
        rt = self.cand(disk.status(self.cfg, sessions=sess, leases={}), "rust_targets")
        self.assertEqual(len(rt["paths"]), 2)

    def test_derived_data_and_caches_follow_running_work(self):
        self.raw()
        leases = {"l1": {"session": "", "project": "MyApp", "cwd": "", "label": "build: xcodebuild -scheme MyApp"},
                  "l2": {"session": "", "project": "web", "cwd": "", "label": "js: npm install"}}
        st = disk.status(self.cfg, sessions=[], leases=leases)
        self.assertEqual(self.cand(st, "xcode_derived_data")["detail"], "1 project")
        self.assertEqual(self.cand(st, "package_caches")["detail"], "uv")
        reasons = {k["candidate"]: k["reason"] for k in st["kept"]}
        self.assertEqual(reasons["package_caches"], disk.REASON_INSTALL)

    def test_clean_moves_to_the_trash_and_deletes_nothing(self):
        self.raw()
        leases = {"l1": {"session": "", "project": "busyrust", "cwd": str(self.busy), "label": "rust: cargo test"}}
        r = disk.clean(self.cfg, ["rust_targets", "package_caches"], sessions=[], leases=leases)
        self.assertTrue(r["ok"], r)
        self.assertGreater(r["freed_bytes"], 0)
        self.assertFalse((self.old / "target").exists())
        self.assertTrue((self.busy / "target" / "debug" / "deps" / "libbusyrust.rlib").exists())
        self.assertTrue((self.fresh / "target").exists())
        self.assertTrue((self.h / "Library" / "Developer" / "Xcode" / "DerivedData").exists())  # not chosen
        self.assertTrue((self.trash / "oldrust target" / "debug" / "deps" / "liboldrust.rlib").exists())
        self.assertTrue((self.trash / "_cacache" / "index" / "a").exists())
        self.assertTrue((self.trash / "uv" / "wheels" / "b").exists())
        self.assertEqual([k["project"] for k in r["kept"]], ["busyrust"])
        self.assertEqual(r["freed_bytes"], sum(m["bytes"] for m in r["moved"]))
        # the cached screen forgets what was moved
        st = disk.status(self.cfg, sessions=[], leases=leases)
        self.assertIsNone(self.cand(st, "package_caches"))

    def test_clean_rechecks_sessions_and_use(self):
        self.raw()
        write(self.old / "target" / "debug" / "deps" / "touched.rmeta")  # used again after the scan
        sess = [{"id": "x", "harness": "claude-code", "live": True, "cwd": str(self.busy)}]
        r = disk.clean(self.cfg, ["rust_targets"], sessions=sess, leases={})
        self.assertEqual(r["freed_bytes"], 0)
        self.assertTrue((self.old / "target").exists() and (self.busy / "target").exists())
        self.assertEqual({k["reason"] for k in r["kept"]}, {"Used again since the check", disk.REASON_SESSION})
        self.assertFalse(self.trash.exists())

    def test_same_names_in_the_trash_do_not_collide(self):
        a = write(self.tmp / "a" / "_cacache" / "f")
        b = write(self.tmp / "b" / "_cacache" / "f")
        d1 = disk.trash_plain(a.parent, self.trash, "_cacache")
        d2 = disk.trash_plain(b.parent, self.trash, "_cacache")
        self.assertNotEqual(d1, d2)
        self.assertTrue((d1 / "f").exists() and (d2 / "f").exists())

    @unittest.skipIf(os.name == "nt", "freedesktop Trash paths are POSIX paths")
    def test_linux_trash_writes_trashinfo(self):
        src = write(self.tmp / "proj" / "target" / "f").parent
        dest = disk.trash_xdg(src, self.tmp / "xdg", "target")
        self.assertEqual(dest, self.tmp / "xdg" / "files" / "target")
        self.assertTrue((dest / "f").exists())
        info = (self.tmp / "xdg" / "info" / "target.trashinfo").read_text()
        self.assertIn("Path=" + str(self.tmp / "proj" / "target").replace(" ", "%20"), info)
        self.assertIn("DeletionDate=", info)

    def test_paths_outside_home_are_never_moved(self):
        self.assertFalse(disk._safe(str(self.tmp / "trash")))
        self.assertFalse(disk._safe(str(self.h)))
        self.assertFalse(disk._safe(str(self.projects), roots=[self.projects]))
        self.assertTrue(disk._safe(str(self.old / "target"), roots=[self.projects]))

    def test_simulators_skip_booted_and_recent_ones(self):
        devs = self.h / "Library" / "Developer" / "CoreSimulator" / "Devices"
        data = {}
        for udid, state, days, avail in (("OLD", "Shutdown", 90, True), ("BOOT", "Booted", 90, True),
                                         ("NEW", "Shutdown", 3, True), ("GONE", "Shutdown", 1, False)):
            write(devs / udid / "data" / "f", 16 * 1024)
            age(devs / udid, days)
            data.setdefault("com.apple.CoreSimulator.SimRuntime.iOS-17-0", []).append(
                {"udid": udid, "name": udid.lower(), "state": state, "isAvailable": avail,
                 "dataPath": str(devs / udid / "data")})
        calls = []

        def simctl(args):
            calls.append(args)
            return {"devices": data} if args[0] == "list" else {"ok": True}
        self.raw(simctl)
        st = disk.status(self.cfg, sessions=[], leases={})
        sims = self.cand(st, "ios_simulators")
        self.assertEqual({Path(p).name for p in sims["paths"]}, {"OLD", "GONE"})
        # booted since the scan: left alone
        data["com.apple.CoreSimulator.SimRuntime.iOS-17-0"][0]["state"] = "Booted"
        r = disk.clean(self.cfg, ["ios_simulators"], sessions=[], leases={}, simctl=simctl)
        self.assertIn(["delete", "GONE"], calls)
        self.assertNotIn(["delete", "OLD"], calls)
        self.assertNotIn(["delete", "BOOT"], calls)
        self.assertEqual([k["reason"] for k in r["kept"]], ["The simulator is running"])

    def test_full_in_days_from_samples(self):
        self.state.mkdir(parents=True, exist_ok=True)
        now = time.time()
        rows = [{"t": now - 2 * DAY + i * 3600, "disk_free_gb": 50 - i * (10 / 24)} for i in range(49)]
        (self.state / "samples.log").write_text("\n".join(json.dumps(r) for r in rows) + "\n")
        self.assertEqual(disk.full_in_days(), 3)  # 30 GB left, 10 GB a day
        rows = [{"t": now - DAY + i * 3600, "disk_free_gb": 50} for i in range(25)]
        (self.state / "samples.log").write_text("\n".join(json.dumps(r) for r in rows) + "\n")
        self.assertIsNone(disk.full_in_days())

    def test_status_before_the_first_scan_is_empty_and_cheap(self):
        st = disk.status(self.cfg, sessions=[], leases={})
        self.assertEqual(st["candidates"], [])
        self.assertIsNone(st["scanned_at"])
        self.assertGreater(st["total_gb"], 0)

    def test_status_starts_one_background_scan(self):
        with mock.patch.dict(os.environ, {"AGENTS_BALANCER_NO_DISK_SCAN": ""}), \
                mock.patch.object(disk, "refresh") as ref:
            st = disk.status(self.cfg, sessions=[], leases={})
            self.assertTrue(st["scanning"])
            for _ in range(100):
                if not disk._state["running"]:
                    break
                time.sleep(0.01)
            ref.assert_called_once()

    def test_ui_actions(self):
        self.raw()
        dispatch = server.make_dispatcher(self.cfg)
        with mock.patch.object(disk, "active", return_value=[]):
            r = server.safe_dispatch(dispatch, "disk_clean", {"ids": ["package_caches"]})
        self.assertTrue(r["ok"], r)
        self.assertTrue((self.trash / "uv").exists())
        with mock.patch.object(disk, "cleanup_agent", return_value={"ok": True, "message": "x"}) as ca:
            self.assertTrue(server.safe_dispatch(dispatch, "disk_cleanup_agent", {})["ok"])
            ca.assert_called_once()
        self.assertIn("Trash", disk.AGENT_PROMPT)
        self.assertNotIn('"', disk.AGENT_PROMPT)

    def test_cli_registers(self):
        from agents_balancer import cli
        ap = cli.build_parser()
        args = ap.parse_args(["disk", "clean", "rust_targets", "package_caches"])
        self.assertEqual((args.action, args.ids), ("clean", ["rust_targets", "package_caches"]))
        args = ap.parse_args(["disk", "--json"])
        self.assertEqual((args.action, args.json, args.func), (None, True, disk.cmd_disk))


if __name__ == "__main__":
    unittest.main()
