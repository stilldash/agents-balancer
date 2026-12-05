"""Platform layer: locking, metrics, procctl, service/installer generation.

Only processes spawned by these tests are ever signalled. Service tests render files into temp dirs
and record the commands that would run; nothing is loaded into launchd/systemd/Task Scheduler.
"""
import contextlib
import io
import json
import os
import plistlib
import subprocess
import sys
import tempfile
import time
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path
from unittest import mock

from helpers import ROOT
from agents_balancer import cli, integrations_claude, locking, metrics, procctl, service

POSIX = os.name == "posix"
SLEEPER = "import time\nwhile True: time.sleep(0.05)"
IGNORE_TERM = "import signal, time\nsignal.signal(signal.SIGTERM, signal.SIG_IGN)\nprint('ready', flush=True)\nwhile True: time.sleep(0.05)"


def wait_until(fn, timeout=3.0):
    end = time.time() + timeout
    while time.time() < end:
        if fn():
            return True
        time.sleep(0.05)
    return fn()


def proc_state(pid):
    p = metrics.process_table().get(pid)
    return p.state if p else ""


# ---------------------------------------------------------------- locking
class LockingTests(unittest.TestCase):
    def test_exclusive_across_processes(self):
        d = Path(tempfile.mkdtemp(prefix="ab-lock-"))
        lock = d / "sub" / "x.lock"
        child = subprocess.Popen(
            [sys.executable, "-c",
             "import sys, time; sys.path.insert(0, sys.argv[2]); from agents_balancer.locking import locked\n"
             "with locked(sys.argv[1]):\n print('held', flush=True); time.sleep(0.8)",
             str(lock), str(ROOT / "src")], stdout=subprocess.PIPE, text=True)
        try:
            self.assertEqual(child.stdout.readline().strip(), "held")
            t = time.time()
            with locking.locked(lock) as f:
                waited = time.time() - t
                self.assertFalse(f.closed)
            self.assertGreaterEqual(waited, 0.4)
        finally:
            child.wait(timeout=10)
            child.stdout.close()

    def test_reacquire_after_release(self):
        lock = Path(tempfile.mkdtemp(prefix="ab-lock-")) / "y.lock"
        for _ in range(3):
            with locking.locked(lock):
                pass
        self.assertTrue(lock.exists())


# ---------------------------------------------------------------- metrics (live, current OS)
class LiveMetricsTests(unittest.TestCase):
    def test_snapshot_ranges(self):
        with mock.patch.dict(os.environ):
            os.environ.pop("AGENTS_BALANCER_FAKE_METRICS", None)
            s = metrics.snapshot()
        self.assertIn(s.pressure, (0, 1, 2, 4))
        self.assertTrue(0 <= s.free_pct <= 100)
        self.assertGreaterEqual(s.swap_gb, 0)
        self.assertIn(s.thermal, (-1, 0, 1, 2, 3))
        self.assertGreater(s.disk_free_gb, 0)
        self.assertEqual(set(s.as_dict()), {"t", "pressure", "free_pct", "swap_gb", "thermal", "disk_free_gb"})
        if sys.platform.startswith("linux") or sys.platform == "darwin":
            self.assertNotEqual(s.pressure, 0)

    def test_fake_metrics_env(self):
        with mock.patch.dict(os.environ, {"AGENTS_BALANCER_FAKE_METRICS": "4,3,1.5,2,7"}):
            s = metrics.snapshot()
        self.assertEqual((s.pressure, s.free_pct, s.swap_gb, s.thermal, s.disk_free_gb), (4, 3, 1.5, 2, 7))

    def check_table(self, procs):
        me = procs.get(os.getpid())
        self.assertIsNotNone(me)
        self.assertEqual(me.ppid, os.getppid())
        self.assertGreater(me.rss_mb, 1)
        self.assertGreaterEqual(me.age_s, 0)
        self.assertIn("python", me.command.lower())
        parent = procs.get(os.getppid())
        if parent:
            self.assertIn(os.getpid(), parent.children)

    def test_process_table(self):
        self.check_table(metrics.process_table())

    @unittest.skipUnless(POSIX, "ps fallback is POSIX only")
    def test_ps_fallback(self):
        if not metrics.shutil.which("ps"):
            self.skipTest("ps not installed")
        with mock.patch.object(metrics, "psutil", None):
            self.check_table(metrics.process_table())

    @unittest.skipUnless(sys.platform.startswith("linux"), "Linux only")
    def test_proc_fallback(self):
        with mock.patch.object(metrics, "psutil", None), mock.patch.object(metrics, "_procs_ps", lambda: None):
            self.check_table(metrics.process_table())

    @unittest.skipIf(metrics.psutil is None, "psutil not installed")
    def test_psutil_table(self):
        procs = metrics._procs_psutil()
        for p in procs.values():
            if p.ppid in procs and p.ppid != p.pid:
                procs[p.ppid].children.append(p.pid)
        self.check_table(procs)

    def test_footprint_and_liveness(self):
        fp = metrics.footprint_mb(os.getpid())
        if fp is None:
            self.assertTrue(os.name == "nt" and metrics.psutil is None)
        else:
            self.assertGreater(fp, 1)
        self.assertTrue(metrics.pid_alive(os.getpid()))
        p = subprocess.Popen([sys.executable, "-c", "pass"])
        p.wait()
        self.assertFalse(metrics.pid_alive(p.pid))
        self.assertFalse(metrics.pid_alive(0))


# ---------------------------------------------------------------- Linux parsers (fixtures, any OS)
MEMINFO = """MemTotal:       16000000 kB
MemFree:          500000 kB
MemAvailable:    4000000 kB
Buffers:          100000 kB
Cached:          3000000 kB
SwapCached:         1000 kB
SwapTotal:       8388608 kB
SwapFree:        6291456 kB
HugePages_Total:       0
"""
PSI_CALM = "some avg10=0.00 avg60=0.10 avg300=0.05 total=123\nfull avg10=0.00 avg60=0.00 avg300=0.00 total=10\n"
PSI_WARN = "some avg10=12.50 avg60=4.00 avg300=1.00 total=99999\nfull avg10=3.00 avg60=1.00 avg300=0.20 total=5000\n"
PSI_CRIT = "some avg10=60.00 avg60=40.00 avg300=10.00 total=9\nfull avg10=25.10 avg60=9.00 avg300=2.00 total=9\n"
STATUS = """Name:\tpython3
State:\tS (sleeping)
Pid:\t4242
PPid:\t1
VmPeak:\t  300000 kB
VmRSS:\t  204800 kB
VmSwap:\t   51200 kB
Threads:\t1
"""
STAT = "4242 (weird) name) T 77 4242 77 0 -1 4194560 100 0 0 0 5 1 0 0 20 0 1 0 123456 1000 50 18446744073709551615"


class LinuxParserTests(unittest.TestCase):
    def test_meminfo(self):
        mi = metrics.parse_meminfo(MEMINFO)
        self.assertEqual(mi["MemTotal"], 16000000)
        self.assertEqual(mi["HugePages_Total"], 0)
        self.assertEqual(metrics.linux_free_pct(mi), 25)
        self.assertAlmostEqual(metrics.linux_swap_gb(mi), 2.0)
        old = {k: v for k, v in mi.items() if k != "MemAvailable"}  # pre-3.14 kernel
        self.assertEqual(metrics.linux_free_pct(old), 22)  # 3.6M / 16M = 22.5 -> 22
        self.assertEqual(metrics.linux_free_pct({}), 100)

    def test_psi_pressure(self):
        self.assertEqual(metrics.parse_psi(PSI_WARN)["some"]["avg10"], 12.5)
        self.assertEqual(metrics.linux_pressure(PSI_CALM, 40), 1)
        self.assertEqual(metrics.linux_pressure(PSI_WARN, 40), 2)
        self.assertEqual(metrics.linux_pressure(PSI_CRIT, 40), 4)
        self.assertEqual(metrics.linux_pressure(PSI_CALM, 4), 4)  # available < 5% is critical
        # no PSI (old kernel / disabled): derived from available %
        self.assertEqual(metrics.linux_pressure("", 50), 1)
        self.assertEqual(metrics.linux_pressure("", 8), 2)
        self.assertEqual(metrics.linux_pressure("", 3), 4)

    def test_footprint_from_status(self):
        self.assertEqual(metrics.parse_proc_status(STATUS)["VmRSS"], 204800)
        self.assertAlmostEqual(metrics.linux_footprint_mb(STATUS), 250.0)
        self.assertIsNone(metrics.linux_footprint_mb("Name:\tkthreadd\nState:\tS\n"))

    def test_proc_stat(self):
        self.assertEqual(metrics.parse_proc_stat(STAT), ("T", 77, 123456))
        self.assertIsNone(metrics.parse_proc_stat("garbage"))

    def test_thermal_levels(self):
        trips = [("active", 60000), ("passive", 85000), ("critical", 105000)]
        self.assertEqual(metrics.linux_thermal([]), -1)
        self.assertEqual(metrics.linux_thermal([(45000, trips)]), 0)
        self.assertEqual(metrics.linux_thermal([(65000, trips)]), 1)
        self.assertEqual(metrics.linux_thermal([(45000, trips), (90000, trips)]), 2)  # worst zone wins
        self.assertEqual(metrics.linux_thermal([(106000, trips)]), 3)
        # zones without (valid) trip points: absolute thresholds
        self.assertEqual(metrics.linux_thermal([(50000, [("critical", 0)])]), 0)
        self.assertEqual(metrics.linux_thermal([(80000, [])]), 1)
        self.assertEqual(metrics.linux_thermal([(96000, [])]), 3)

    def test_read_thermal_zones(self):
        base = Path(tempfile.mkdtemp(prefix="ab-thermal-"))
        z = base / "thermal_zone0"
        z.mkdir()
        (z / "temp").write_text("88000\n")
        (z / "trip_point_0_type").write_text("passive\n")
        (z / "trip_point_0_temp").write_text("85000\n")
        (z / "trip_point_1_type").write_text("critical\n")
        (z / "trip_point_1_temp").write_text("105000\n")
        (base / "cooling_device0").mkdir()
        zones = metrics.read_thermal_zones(str(base))
        self.assertEqual(zones, [(88000, [("passive", 85000), ("critical", 105000)])])
        self.assertEqual(metrics.linux_thermal(zones), 2)
        self.assertEqual(metrics.read_thermal_zones(str(base / "missing")), [])


# ---------------------------------------------------------------- procctl (own children only)
class ProcctlTests(unittest.TestCase):
    def setUp(self):
        self.kids = []

    def tearDown(self):
        for k in self.kids:
            if k.poll() is None:
                procctl.resume([k.pid])
                k.kill()
                k.wait()
            if k.stdout:
                k.stdout.close()

    def spawn(self, code=SLEEPER, **kw):
        p = subprocess.Popen([sys.executable, "-c", code], **kw)
        self.kids.append(p)
        return p

    @unittest.skipIf(os.name == "nt" and metrics.psutil is None, "needs psutil on Windows")
    def test_suspend_resume(self):
        p = self.spawn()
        time.sleep(0.3)
        self.assertEqual(procctl.suspend([p.pid]), [p.pid])
        self.assertTrue(wait_until(lambda: proc_state(p.pid).startswith("T")), proc_state(p.pid))
        self.assertEqual(procctl.resume([p.pid]), [p.pid])
        self.assertTrue(wait_until(lambda: not proc_state(p.pid).startswith("T")), proc_state(p.pid))

    @unittest.skipIf(os.name == "nt" and metrics.psutil is None, "needs psutil on Windows")
    def test_terminate_gracefully(self):
        p = self.spawn()
        time.sleep(0.2)
        procctl.suspend([p.pid])  # a stopped process must still go away
        self.assertEqual(procctl.terminate([p.pid], grace=5), [])
        p.wait(timeout=5)
        self.assertFalse(metrics.pid_alive(p.pid))

    @unittest.skipUnless(POSIX, "SIGTERM can't be ignored on Windows")
    def test_terminate_escalates_to_kill(self):
        p = self.spawn(IGNORE_TERM, stdout=subprocess.PIPE, text=True)
        self.assertEqual(p.stdout.readline().strip(), "ready")
        t = time.time()
        self.assertEqual(procctl.terminate([p.pid], grace=0.5), [p.pid])
        self.assertLess(time.time() - t, 4)
        self.assertEqual(p.wait(timeout=5), -9)

    def test_vanished_pids_are_skipped(self):
        p = self.spawn("pass")
        p.wait()
        self.assertEqual(procctl.suspend([p.pid]), [])
        self.assertEqual(procctl.resume([p.pid]), [])
        self.assertEqual(procctl.terminate([p.pid], grace=0.1), [])
        self.assertFalse(procctl.set_priority(p.pid, "low"))

    @unittest.skipUnless(POSIX, "nice values are POSIX")
    def test_set_priority_nice(self):
        p = self.spawn()
        base = os.getpriority(os.PRIO_PROCESS, p.pid)
        self.assertTrue(procctl.set_priority(p.pid, "low"))
        self.assertEqual(os.getpriority(os.PRIO_PROCESS, p.pid), max(base, 10))
        self.assertTrue(procctl.set_priority(p.pid, "high"))  # can't lower nice without privileges: kept
        # 0 when privileged (root with CAP_SYS_NICE), otherwise unchanged
        self.assertIn(os.getpriority(os.PRIO_PROCESS, p.pid), {0, max(base, 10)})
        self.assertTrue(procctl.set_priority(p.pid, "background"))
        self.assertEqual(os.getpriority(os.PRIO_PROCESS, p.pid), 19)
        with self.assertRaises(ValueError):
            procctl.set_priority(p.pid, "turbo")

    @unittest.skipUnless(os.name == "nt" and metrics.psutil is not None, "Windows only")
    def test_set_priority_windows(self):  # pragma: no cover
        p = self.spawn()
        self.assertTrue(procctl.set_priority(p.pid, "background"))
        self.assertEqual(metrics.psutil.Process(p.pid).nice(), metrics.psutil.IDLE_PRIORITY_CLASS)


# ---------------------------------------------------------------- service / installer
class Recorder:
    def __init__(self, rc=0):
        self.calls, self.rc = [], rc

    def __call__(self, cmd):
        self.calls.append(cmd)
        return subprocess.CompletedProcess(cmd, self.rc, "", "")


class ServiceTests(unittest.TestCase):
    def setUp(self):
        self.home = Path(tempfile.mkdtemp(prefix="ab-home-"))
        env = {"HOME": str(self.home), "USERPROFILE": str(self.home), "APPDATA": str(self.home / "AppData"),
               "AGENTS_BALANCER_LABEL": "test.agents-balancer.watchdog",
               "AGENTS_BALANCER_HOME": str(self.home / "state"),
               "CLAUDE_SETTINGS": str(self.home / "claude" / "settings.json"),
               "PI_EXT_DIR": str(self.home / "pi-ext"), "XDG_CONFIG_HOME": "", "XDG_DATA_HOME": ""}
        self.env = mock.patch.dict(os.environ, env)
        self.env.start()
        self.addCleanup(self.env.stop)
        self.log = []

    def test_labels(self):
        self.assertEqual(service.label(), "test.agents-balancer.watchdog")
        self.assertEqual(service.label("tray"), "test.agents-balancer.tray")

    def test_launchd_plist(self):
        u = service.plan("watchdog", enforce=True, osname="macos")
        self.assertEqual(u.path, self.home / "Library" / "LaunchAgents" / "test.agents-balancer.watchdog.plist")
        pl = plistlib.loads(u.content.encode())
        self.assertEqual(pl["Label"], "test.agents-balancer.watchdog")
        self.assertEqual(pl["ProgramArguments"], u.argv)
        self.assertEqual(pl["ProgramArguments"][-2:], ["watchdog", "--enforce"])
        self.assertTrue(pl["KeepAlive"])
        self.assertEqual(pl["EnvironmentVariables"]["AGENTS_BALANCER_HOME"], str(self.home / "state"))
        tray = plistlib.loads(service.plan("tray", osname="macos").content.encode())
        self.assertEqual(tray["Label"], "test.agents-balancer.tray")
        self.assertEqual(tray["ProgramArguments"][-1], "tray")

    def test_launchd_multi_arg_prefix(self):
        with mock.patch.object(service.shutil, "which", lambda n: None):
            u = service.plan("watchdog", osname="macos")
        pl = plistlib.loads(u.content.encode())
        self.assertEqual(pl["ProgramArguments"], [sys.executable, "-m", "agents_balancer", "watchdog", "--dry-run"])
        self.assertIn("PYTHONPATH", pl["EnvironmentVariables"])  # running from the checkout

    def test_systemd_unit(self):
        u = service.plan("watchdog", osname="linux")
        self.assertEqual(u.path, self.home / ".config" / "systemd" / "user" / "test.agents-balancer.watchdog.service")
        lines = u.content.splitlines()
        exec_line = next(l for l in lines if l.startswith("ExecStart="))
        self.assertTrue(exec_line.endswith("watchdog --dry-run"))
        self.assertIn("WantedBy=default.target", lines)
        self.assertIn("Restart=always", lines)
        self.assertTrue(any(l.startswith('Environment="AGENTS_BALANCER_HOME=') for l in lines))
        self.assertIn(["systemctl", "--user", "enable", "test.agents-balancer.watchdog.service"], u.install_cmds)
        tray = service.plan("tray", osname="linux").content
        self.assertIn("WantedBy=graphical-session.target", tray)
        self.assertEqual(service._systemd_quote("/a b/c%d"), '"/a b/c%%d"')

    def test_windows_task(self):
        u = service.plan("watchdog", enforce=True, osname="windows")
        self.assertEqual(u.argv[1:], ["-m", "agents_balancer", "watchdog", "--enforce"])
        ns = {"t": "http://schemas.microsoft.com/windows/2004/02/mit/task"}
        root = ET.fromstring(u.content.replace('encoding="UTF-16"', ""))
        self.assertIsNotNone(root.find("t:Triggers/t:LogonTrigger", ns))
        self.assertEqual(root.find("t:Settings/t:DisallowStartIfOnBatteries", ns).text, "false")
        self.assertEqual(root.find("t:Settings/t:ExecutionTimeLimit", ns).text, "PT0S")
        self.assertEqual(root.find("t:Actions/t:Exec/t:Arguments", ns).text, "-m agents_balancer watchdog --enforce")
        self.assertEqual(u.install_cmds[0][:5], ["schtasks", "/Create", "/F", "/TN", "test.agents-balancer.watchdog"])
        self.assertIn("agents_balancer watchdog --enforce", u.fallback_content)
        self.assertTrue(str(u.fallback_path).endswith(os.path.join("Startup", "test.agents-balancer.watchdog.vbs")))

    def test_install_and_uninstall_unit_with_recorded_commands(self):
        for osname in ("macos", "linux", "windows"):
            with self.subTest(osname=osname):
                u = service.plan("watchdog", osname=osname)
                rec = Recorder()
                self.assertTrue(service.install_unit(u, run=rec, log=self.log.append))
                self.assertTrue(u.path.exists())
                self.assertEqual(rec.calls, u.install_cmds)
                self.assertTrue(service.unit_status(u, run=rec)["installed"])
                service.uninstall_unit(u, run=rec, log=self.log.append)
                self.assertFalse(u.path.exists())

    def test_windows_falls_back_to_startup_folder(self):
        u = service.plan("watchdog", osname="windows")
        self.assertTrue(service.install_unit(u, run=Recorder(rc=1), log=self.log.append))
        self.assertTrue(u.fallback_path.exists())
        service.uninstall_unit(u, run=Recorder(rc=1), log=self.log.append)
        self.assertFalse(u.fallback_path.exists())
        self.assertTrue(u.fallback_path.with_name(u.fallback_path.name + ".bak").exists())

    def test_print_mode_writes_and_runs_nothing(self):
        u = service.plan("watchdog", osname=service.current_os())
        rec = Recorder()
        service.install_unit(u, dry_run=True, run=rec, log=self.log.append)
        self.assertEqual(rec.calls, [])
        self.assertFalse(u.path.exists())
        self.assertTrue(any("would:" in l for l in self.log))

    def test_trash(self):
        for osname, where in (("macos", self.home / ".Trash"),
                              ("linux", self.home / ".local" / "share" / "Trash" / "files")):
            f = self.home / f"victim-{osname}.txt"
            for _ in range(2):  # second one gets a distinct name
                f.write_text("x")
                dest = service.to_trash(f, osname, log=self.log.append)
                self.assertFalse(f.exists())
                self.assertEqual(dest.parent, where)
        info = list((self.home / ".local" / "share" / "Trash" / "info").iterdir())
        self.assertEqual(len(info), 2)
        self.assertIn("Path=", info[0].read_text())
        f = self.home / "w.txt"
        f.write_text("x")
        self.assertEqual(service.to_trash(f, "windows", log=self.log.append), self.home / "w.txt.bak")

    def test_hook_command(self):
        cmd = service.hook_command()
        self.assertTrue(integrations_claude.is_ours(cmd), cmd)
        with mock.patch.object(service.shutil, "which", lambda n: None):
            cmd = service.hook_command()
        self.assertIn("-m agents_balancer hook claude", cmd)
        self.assertTrue(integrations_claude.is_ours(cmd))
        self.assertTrue(integrations_claude.is_ours('"C:/Program Files/py/Scripts/agents-balancer.exe" hook claude'))
        self.assertFalse(integrations_claude.is_ours("my-own-hook claude"))

    def run_cli(self, *argv):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = cli.main(list(argv))
        return rc, out.getvalue()

    def test_install_uninstall_claude_and_pi(self):
        settings = Path(os.environ["CLAUDE_SETTINGS"])
        settings.parent.mkdir(parents=True)
        original = {"model": "x", "hooks": {"Stop": [{"hooks": [{"type": "command", "command": "mine"}]}]}}
        settings.write_text(json.dumps(original))
        rc, out = self.run_cli("install", "--only", "claude,pi", "--print")
        self.assertEqual(rc, 0)
        self.assertEqual(json.loads(settings.read_text()), original)
        self.assertFalse((self.home / "pi-ext").exists())
        for _ in range(2):  # idempotent
            rc, out = self.run_cli("install", "--only", "claude,pi")
            self.assertEqual(rc, 0, out)
        s = json.loads(settings.read_text())
        self.assertEqual(s["model"], "x")
        self.assertEqual(len(s["hooks"]["PreToolUse"]), 1)
        self.assertTrue(integrations_claude.is_ours(s["hooks"]["PreToolUse"][0]["hooks"][0]["command"]))
        ext = self.home / "pi-ext" / "agents-balancer.ts"
        self.assertTrue(ext.exists())
        self.assertEqual(ext.read_bytes(), (ROOT / "integrations" / "pi" / "agents-balancer.ts").read_bytes())
        # uninstall: only the claude/pi parts exist; the service part is planned with a recorder
        with mock.patch.object(service, "_run", Recorder(rc=1)):
            rc, out = self.run_cli("uninstall")
        self.assertEqual(rc, 0, out)
        self.assertEqual(json.loads(settings.read_text()), original)
        self.assertFalse(ext.exists() or ext.is_symlink())

    def test_claude_install_removes_old_statusline_tap(self):
        settings = Path(os.environ["CLAUDE_SETTINGS"])
        settings.parent.mkdir(parents=True)
        mine = {"type": "command", "command": "bash ~/.claude/my line.sh", "padding": 0}
        tap = dict(mine, command="\"/opt/ab bin/agents-balancer\" statusline --chain 'bash ~/.claude/my line.sh'")
        settings.write_text(json.dumps({"model": "x", "statusLine": tap}))
        rc, out = self.run_cli("install", "--only", "claude")
        self.assertEqual(rc, 0, out)
        s = json.loads(settings.read_text())
        self.assertEqual(s["statusLine"], mine)  # the user's own line is back
        self.assertTrue(integrations_claude.is_ours(s["hooks"]["PreToolUse"][0]["hooks"][0]["command"]))
        # a tap without --chain (there was no status line before) is dropped; none is added
        settings.write_text(json.dumps({"statusLine": {"type": "command", "command": "agents-balancer statusline"}}))
        self.assertEqual(self.run_cli("install", "--only", "claude")[0], 0)
        self.assertNotIn("statusLine", json.loads(settings.read_text()))
        self.assertNotIn("statusLine", integrations_claude.merged({}, "install", "agents-balancer hook claude"))

    def test_statusline_chain_gets_same_stdin(self):
        from agents_balancer.harnesses import statusline
        payload = json.dumps({"session_id": "s1", "rate_limits": {"five_hour": {"used_percentage": 42}}}).encode()
        out = io.StringIO()
        rc = statusline.run({}, stdin=io.BytesIO(payload), stdout=out,
                            chain=f'"{sys.executable}" -c "import sys; print(len(sys.stdin.read()))"')
        self.assertEqual((rc, out.getvalue().strip()), (0, str(len(payload))))
        out = io.StringIO()  # no chain, broken input, failing command: never an error
        self.assertEqual(statusline.run({}, stdin=io.BytesIO(b"\xff"), stdout=out), 0)
        self.assertEqual(statusline.run({}, stdin=io.BytesIO(b""), stdout=out, chain="exit 3"), 0)
        self.assertEqual(out.getvalue(), "")

    def test_install_uninstall_other_agents_keeps_user_hooks(self):
        env = {"CODEX_HOOKS": self.home / "codex" / "hooks.json", "GEMINI_SETTINGS": self.home / "gemini" / "settings.json",
               "CURSOR_HOOKS": self.home / "cursor" / "hooks.json", "OPENCODE_PLUGIN_DIR": self.home / "oc-plugins"}
        mine = {"codex": {"hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": [{"type": "command", "command": "guard"}]}]}},
                "gemini": {"theme": "x", "hooks": {"BeforeTool": [{"matcher": "write_file", "hooks": [{"type": "command", "command": "g"}]}]}},
                "cursor": {"version": 1, "hooks": {"beforeShellExecution": [{"command": "mine.sh"}]}}}
        for k, v in mine.items():
            p = env[{"codex": "CODEX_HOOKS", "gemini": "GEMINI_SETTINGS", "cursor": "CURSOR_HOOKS"}[k]]
            p.parent.mkdir(parents=True)
            p.write_text(json.dumps(v))
        with mock.patch.dict(os.environ, {k: str(v) for k, v in env.items()}):
            for _ in range(2):  # idempotent
                rc, out = self.run_cli("install", "--only", "codex,gemini,cursor,opencode")
                self.assertEqual(rc, 0, out)
            st = service.integration_status()
            self.assertTrue(all(st[a] for a in ("codex", "gemini", "cursor", "opencode")), st)
            codex = json.loads(env["CODEX_HOOKS"].read_text())
            self.assertEqual(len(codex["hooks"]["PreToolUse"]), 2)
            self.assertTrue(codex["hooks"]["PreToolUse"][1]["hooks"][0]["command"].endswith("hook codex"))
            gem = json.loads(env["GEMINI_SETTINGS"].read_text())
            self.assertEqual(gem["hooks"]["BeforeTool"][1]["hooks"][0]["timeout"], 3600 * 1000)
            cur = json.loads(env["CURSOR_HOOKS"].read_text())
            self.assertTrue(cur["hooks"]["beforeShellExecution"][1]["command"].endswith("hook cursor"))
            self.assertTrue((env["OPENCODE_PLUGIN_DIR"] / "agents-balancer.ts").exists())
            with mock.patch.object(service, "_run", Recorder(rc=1)):
                rc, out = self.run_cli("uninstall")
            self.assertEqual(rc, 0, out)
            for k, name in (("codex", "CODEX_HOOKS"), ("gemini", "GEMINI_SETTINGS"), ("cursor", "CURSOR_HOOKS")):
                self.assertEqual(json.loads(env[name].read_text()), mine[k])
            self.assertFalse((env["OPENCODE_PLUGIN_DIR"] / "agents-balancer.ts").exists())

    def test_install_rejects_unknown_component(self):
        with self.assertRaises(SystemExit):
            service._components("claude,nope")
        self.assertEqual(service._components("cli,watchdog,pi"), ["service", "pi"])

    def test_service_print_runs_nothing(self):
        rec = Recorder()
        with mock.patch.object(service, "_run", rec):
            rc, out = self.run_cli("service", "install", "--with-tray", "--print")
        self.assertEqual(rc, 0)
        self.assertEqual(rec.calls, [])
        self.assertIn("would:", out)
        self.assertFalse(service.plan("watchdog").path.exists())


if __name__ == "__main__":
    unittest.main()
