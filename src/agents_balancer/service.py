"""Autostart and integration installer, cross-platform.

    agents-balancer service install|uninstall|status [--enforce] [--print]
        the watchdog at login:
        macOS launchd user agent (~/Library/LaunchAgents/<label>.plist),
        Linux systemd --user unit (~/.config/systemd/user/<label>.service),
        Windows Task Scheduler logon task running `pythonw -m agents_balancer watchdog`
        (falls back to a hidden-window script in the Startup folder when the task can't be created).
    agents-balancer install [--only claude,pi,service] [--enforce] [--print]
    agents-balancer uninstall [--print]
        Claude Code hooks, pi extension and the service. Removed files go to the OS trash
        (Windows: renamed to *.bak).

Env overrides (tests use them): HOME, CLAUDE_SETTINGS, PI_EXT_DIR, AGENTS_BALANCER_LABEL.
Rendering (`plan`) is pure: it builds file contents and the commands to run without running them.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import quote
from xml.sax.saxutils import escape

from . import config as cfgmod
from .harnesses.hermes import hermes_home
from . import integrations_agents, integrations_claude

DEFAULT_LABEL = "dev.agents-balancer.watchdog"
PKG_DIR = Path(__file__).resolve().parent


def current_os() -> str:
    if sys.platform == "darwin":
        return "macos"
    if os.name == "nt":
        return "windows"
    return "linux"


def label(kind: str = "watchdog") -> str:
    base = os.environ.get("AGENTS_BALANCER_LABEL") or DEFAULT_LABEL
    if kind == "watchdog":
        return base
    return (base[: -len(".watchdog")] if base.endswith(".watchdog") else base) + "." + kind


def _home() -> Path:
    return Path.home()


def claude_settings_path() -> Path:
    return Path(os.environ.get("CLAUDE_SETTINGS") or _home() / ".claude" / "settings.json").expanduser()


def pi_ext_dir() -> Path:
    return Path(os.environ.get("PI_EXT_DIR") or _home() / ".pi" / "agent" / "extensions").expanduser()


def opencode_plugin_dir() -> Path:
    return Path(os.environ.get("OPENCODE_PLUGIN_DIR") or _home() / ".config" / "opencode" / "plugins").expanduser()


# ---------------------------------------------------------------- how to start ourselves
def _from_checkout() -> bool:
    """True when the package is imported from a source tree rather than site-packages."""
    return not any(p in ("site-packages", "dist-packages") for p in PKG_DIR.parts)


def frozen() -> bool:
    """True inside the desktop app's bundled CLI (PyInstaller)."""
    return bool(getattr(sys, "frozen", False))


def self_argv() -> list[str]:
    """argv prefix that runs this very CLI again (bundled binary, or this interpreter)."""
    if frozen():
        return [sys.executable]
    return [sys.executable, "-m", "agents_balancer"]


def entry_command(osname: str | None = None) -> tuple[list[str], dict[str, str]]:
    """(argv prefix, extra env) that runs the CLI from a service manager."""
    osname = osname or current_os()
    if frozen():
        return [sys.executable], {}
    if osname == "windows":
        exe = Path(sys.executable)
        w = exe.with_name("pythonw.exe")
        return [str(w if w.exists() else exe), "-m", "agents_balancer"], {}
    found = shutil.which("agents-balancer")
    if found:
        return [found], {}
    env = {"PYTHONPATH": str(PKG_DIR.parent)} if _from_checkout() else {}
    return [sys.executable, "-m", "agents_balancer"], env


def _shell_quote(s: str) -> str:
    return f'"{s}"' if any(c in s for c in " \t'&()") else s


def hook_command() -> str:
    """Command Claude Code runs for its hooks. Forward slashes work in both cmd and Git Bash on Windows."""
    if frozen():
        return f'"{Path(sys.executable).as_posix()}" hook claude'
    found = shutil.which("agents-balancer")
    if found:
        return f"{_shell_quote(Path(found).as_posix())} hook claude"
    return f"{_shell_quote(Path(sys.executable).as_posix())} -m agents_balancer hook claude"


# ---------------------------------------------------------------- units
@dataclass
class Unit:
    kind: str                     # "watchdog" | "tray"
    label: str
    os: str
    argv: list[str]
    env: dict[str, str]
    path: Path | None = None      # file we write (plist / unit / task xml)
    content: str | None = None
    install_cmds: list[list[str]] = field(default_factory=list)
    uninstall_cmds: list[list[str]] = field(default_factory=list)
    after_remove_cmds: list[list[str]] = field(default_factory=list)
    status_cmd: list[str] | None = None
    encoding: str = "utf-8"
    fallback_path: Path | None = None  # Windows Startup-folder script if the task can't be created
    fallback_content: str | None = None


def _log_path(kind: str) -> Path:
    return cfgmod.home() / f"{kind}.log"


def _service_env(extra: dict[str, str]) -> dict[str, str]:
    env = {"AGENTS_BALANCER_HOME": str(cfgmod.home()), "AGENTS_BALANCER_CONFIG": str(cfgmod.config_path())}
    env.update(extra)
    return env


PLIST_TEMPLATE = """<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>@LABEL@</string>
  <key>ProgramArguments</key>
  <array>
    <string>@BIN@</string>
    <string>watchdog</string>
    @MODE_ARG@
  </array>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><true/>
  <key>ProcessType</key><string>Background</string>
  <key>Nice</key><integer>5</integer>
  <key>StandardOutPath</key><string>@LOG@</string>
  <key>StandardErrorPath</key><string>@LOG@</string>
  <key>EnvironmentVariables</key>
  <dict>
    <key>PATH</key><string>/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin</string>
    <key>AGENTS_BALANCER_HOME</key><string>@STATE@</string>
    <key>AGENTS_BALANCER_CONFIG</key><string>@CONF@</string>
  </dict>
</dict>
</plist>
"""


def render_launchd(lbl: str, prefix: list[str], sub_args: list[str], env: dict[str, str], log: Path) -> str:
    """Fill PLIST_TEMPLATE. `prefix` is the program (one or more argv items),
    `sub_args` the subcommand and its options (["watchdog", "--dry-run"])."""
    s = PLIST_TEMPLATE
    strings = lambda items, ind: ("\n" + ind).join(f"<string>{escape(x)}</string>" for x in items)  # noqa: E731
    s = s.replace("<string>@BIN@</string>", strings(prefix, "    "))
    s = s.replace("<string>watchdog</string>", strings(sub_args[:1], "    "))
    s = s.replace("@MODE_ARG@", strings(sub_args[1:], "    "))
    extra = "".join(f"\n    <key>{escape(k)}</key><string>{escape(v)}</string>" for k, v in env.items()
                    if k not in ("AGENTS_BALANCER_HOME", "AGENTS_BALANCER_CONFIG"))
    s = s.replace("<key>AGENTS_BALANCER_CONFIG</key><string>@CONF@</string>",
                  "<key>AGENTS_BALANCER_CONFIG</key><string>@CONF@</string>" + extra)
    for k, v in {"@LABEL@": lbl, "@LOG@": str(log), "@STATE@": env["AGENTS_BALANCER_HOME"],
                 "@CONF@": env["AGENTS_BALANCER_CONFIG"]}.items():
        s = s.replace(k, escape(v))
    return s


def _systemd_quote(arg: str) -> str:
    arg = arg.replace("%", "%%").replace("$", "$$")
    if any(c in arg for c in ' \t"\'\\;'):
        arg = '"' + arg.replace("\\", "\\\\").replace('"', '\\"') + '"'
    return arg


def render_systemd(kind: str, argv: list[str], env: dict[str, str]) -> str:
    gui = kind == "tray"
    lines = ["[Unit]", f"Description=agents-balancer {kind}"]
    if gui:
        lines += ["PartOf=graphical-session.target", "After=graphical-session.target"]
    lines += ["", "[Service]", "Type=simple", "ExecStart=" + " ".join(_systemd_quote(a) for a in argv),
              "Restart=always" if not gui else "Restart=on-failure", "RestartSec=10"]
    if not gui:
        lines += ["Nice=5", "KillSignal=SIGTERM", "TimeoutStopSec=20"]  # SIGTERM -> watchdog resumes what it paused
    lines += [f'Environment="{k}={v}"'.replace("%", "%%") for k, v in env.items()]
    lines += ["", "[Install]", f"WantedBy={'graphical-session.target' if gui else 'default.target'}", ""]
    return "\n".join(lines)


def render_task_xml(kind: str, argv: list[str], user: str | None) -> str:
    """Task Scheduler definition: logon trigger for this user, no battery or 72 h run-time limits
    (the `schtasks /SC ONLOGON` defaults would stop the watchdog on battery and after three days)."""
    uid = f"<UserId>{escape(user)}</UserId>" if user else ""
    return f"""<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <RegistrationInfo><Description>agents-balancer {kind}</Description></RegistrationInfo>
  <Triggers><LogonTrigger><Enabled>true</Enabled>{uid}</LogonTrigger></Triggers>
  <Principals><Principal id="Author">{uid}<LogonType>InteractiveToken</LogonType><RunLevel>LeastPrivilege</RunLevel></Principal></Principals>
  <Settings>
    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>
    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>
    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>
    <ExecutionTimeLimit>PT0S</ExecutionTimeLimit>
    <RestartOnFailure><Interval>PT1M</Interval><Count>999</Count></RestartOnFailure>
    <Priority>7</Priority>
  </Settings>
  <Actions Context="Author"><Exec><Command>{escape(argv[0])}</Command><Arguments>{escape(subprocess.list2cmdline(argv[1:]))}</Arguments></Exec></Actions>
</Task>
"""


def render_startup_vbs(argv: list[str]) -> str:
    cmd = subprocess.list2cmdline(argv).replace('"', '""')
    return f'CreateObject("WScript.Shell").Run "{cmd}", 0, False\r\n'


def plan(kind: str, enforce: bool = False, osname: str | None = None) -> Unit:
    """Everything needed to install `kind` ("watchdog" | "tray") on `osname`, without side effects."""
    osname = osname or current_os()
    lbl = label(kind)
    prefix, extra = entry_command(osname)
    sub_args = ["watchdog", "--enforce" if enforce else "--dry-run"] if kind == "watchdog" else ["tray"]
    argv = prefix + sub_args
    env = _service_env(extra)
    home = _home()
    if osname == "macos":
        uid = os.getuid() if hasattr(os, "getuid") else 501
        path = home / "Library" / "LaunchAgents" / f"{lbl}.plist"
        return Unit(kind, lbl, osname, argv, env, path, render_launchd(lbl, prefix, sub_args, env, _log_path(kind)),
                    install_cmds=[["launchctl", "bootout", f"gui/{uid}/{lbl}"],
                                  ["launchctl", "bootstrap", f"gui/{uid}", str(path)]],
                    uninstall_cmds=[["launchctl", "bootout", f"gui/{uid}/{lbl}"]],
                    status_cmd=["launchctl", "print", f"gui/{uid}/{lbl}"])
    if osname == "linux":
        name = f"{lbl}.service"
        cfg_home = Path(os.environ.get("XDG_CONFIG_HOME") or home / ".config")
        path = cfg_home / "systemd" / "user" / name
        sc = ["systemctl", "--user"]
        return Unit(kind, lbl, osname, argv, env, path, render_systemd(kind, argv, env),
                    install_cmds=[sc + ["daemon-reload"], sc + ["enable", name], sc + ["restart", name]],
                    uninstall_cmds=[sc + ["disable", "--now", name]],
                    after_remove_cmds=[sc + ["daemon-reload"]],
                    status_cmd=sc + ["is-active", "--quiet", name])
    # windows
    user = os.environ.get("USERNAME")
    if user and os.environ.get("USERDOMAIN"):
        user = os.environ["USERDOMAIN"] + "\\" + user
    path = cfgmod.home() / f"{lbl}.task.xml"
    appdata = Path(os.environ.get("APPDATA") or home / "AppData" / "Roaming")
    startup = appdata / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup" / f"{lbl}.vbs"
    return Unit(kind, lbl, osname, argv, env, path, render_task_xml(kind, argv, user), encoding="utf-16",
                install_cmds=[["schtasks", "/Create", "/F", "/TN", lbl, "/XML", str(path)],
                              ["schtasks", "/Run", "/TN", lbl]],
                uninstall_cmds=[["schtasks", "/End", "/TN", lbl], ["schtasks", "/Delete", "/F", "/TN", lbl]],
                status_cmd=["schtasks", "/Query", "/TN", lbl],
                fallback_path=startup, fallback_content=render_startup_vbs(argv))


# ---------------------------------------------------------------- side effects
def _run(cmd: list[str]) -> subprocess.CompletedProcess:
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.SubprocessError) as e:
        return subprocess.CompletedProcess(cmd, 127, "", str(e))


def to_trash(path: Path, osname: str | None = None, log=print) -> Path | None:
    """Move a file (or symlink) to the OS trash; Windows: rename to *.bak. Returns the new location."""
    path = Path(path)
    if not (path.exists() or path.is_symlink()):
        return None
    osname = osname or current_os()
    stamp = time.strftime("%Y%m%d-%H%M%S")
    if osname == "windows":
        dest = path.with_name(path.name + ".bak")
        if dest.exists() or dest.is_symlink():
            dest = path.with_name(f"{path.name}.bak-{stamp}")
        path.rename(dest)
    elif osname == "macos":
        trash = _home() / ".Trash"
        trash.mkdir(parents=True, exist_ok=True)
        dest = trash / path.name
        if dest.exists() or dest.is_symlink():
            dest = trash / f"{path.name}.{stamp}"
        shutil.move(str(path), str(dest))
    else:  # freedesktop.org trash spec
        base = Path(os.environ.get("XDG_DATA_HOME") or _home() / ".local" / "share") / "Trash"
        (base / "files").mkdir(parents=True, exist_ok=True)
        (base / "info").mkdir(parents=True, exist_ok=True)
        name, n = path.name, 1
        while (base / "files" / name).exists() or (base / "files" / name).is_symlink() \
                or (base / "info" / f"{name}.trashinfo").exists():
            n += 1
            name = f"{path.name}.{n}"
        (base / "info" / f"{name}.trashinfo").write_text(
            f"[Trash Info]\nPath={quote(str(path.absolute()))}\nDeletionDate={time.strftime('%Y-%m-%dT%H:%M:%S')}\n")
        dest = base / "files" / name
        shutil.move(str(path), str(dest))
    log(f"  trashed {path} -> {dest}")
    return dest


def _write(path: Path, content: str, encoding: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding=encoding, newline="")


def install_unit(u: Unit, dry_run: bool = False, run=None, log=print) -> bool:
    run = run or _run
    if dry_run:
        if u.path:
            log(f"  would: write {u.path}")
        for c in u.install_cmds:
            log(f"  would: {subprocess.list2cmdline(c)}")
        return True
    if u.path and u.content is not None:
        _write(u.path, u.content, u.encoding)
    cfgmod.home().mkdir(parents=True, exist_ok=True)
    ok = True
    for i, c in enumerate(u.install_cmds):
        r = run(c)
        # launchctl bootout of a label that isn't loaded fails; that's expected
        if r.returncode != 0 and not (u.os == "macos" and i == 0):
            ok = False
            log(f"  {u.kind}: `{subprocess.list2cmdline(c)}` failed: {(r.stderr or r.stdout).strip()[:200]}")
            break
    if not ok and u.fallback_path and u.fallback_content:
        _write(u.fallback_path, u.fallback_content, "utf-8")
        log(f"  {u.kind}: task scheduler unavailable; starts at login via {u.fallback_path}")
        return True
    if ok:
        log(f"  {u.kind}: {_describe(u)} installed ({' '.join(u.argv[-2:]) if u.kind == 'watchdog' else 'tray'})")
    return ok


def uninstall_unit(u: Unit, dry_run: bool = False, run=None, log=print) -> None:
    run = run or _run
    present = bool(u.path and (u.path.exists() or u.path.is_symlink()))
    if dry_run:
        for c in u.uninstall_cmds:
            log(f"  would: {subprocess.list2cmdline(c)}")
        if present:
            log(f"  would: trash {u.path}")
        return
    stopped = False
    for c in u.uninstall_cmds:
        stopped = run(c).returncode == 0 or stopped
    if present:
        to_trash(u.path, u.os, log=log)
    if u.fallback_path and u.fallback_path.exists():
        present = True
        to_trash(u.fallback_path, u.os, log=log)
    for c in u.after_remove_cmds:
        run(c)
    if present or stopped:
        log(f"  {u.kind}: {_describe(u)} removed")


def unit_status(u: Unit, run=None) -> dict:
    run = run or _run
    installed = bool(u.path and u.path.exists()) or bool(u.fallback_path and u.fallback_path.exists())
    r = run(u.status_cmd) if u.status_cmd else None
    if u.os == "windows":
        installed = installed or bool(r and r.returncode == 0)
    return {"kind": u.kind, "label": u.label, "manager": _describe(u), "file": str(u.path) if u.path else None,
            "installed": installed, "loaded": bool(r and r.returncode == 0)}


def _describe(u: Unit) -> str:
    return {"macos": f"launchd agent {u.label}", "linux": f"systemd --user unit {u.label}.service",
            "windows": f"scheduled task {u.label}"}[u.os]


def _resume_leftovers(cfg: dict, log=print) -> None:
    """After stopping the watchdog: resume anything it recorded as paused. On POSIX the watchdog does
    this itself on SIGTERM; a Windows task is ended with TerminateProcess, so its cleanup never runs."""
    try:
        from . import metrics, procctl
        from .slots import Queue
        q = Queue(cfg)
        paused = q.read()["paused"]
        if not paused:
            return
        procs = metrics.process_table()
        for pid, info in paused.items():
            if not info.get("dry_run"):
                procctl.resume(list(reversed([int(pid)] + metrics.descendants(procs, int(pid)))))
                log(f"  resumed pid {pid} left paused by the watchdog")
            q.unmark_paused(int(pid))
    except Exception as e:  # never block an uninstall on this
        log(f"  note: could not check paused processes: {e}")


# ---------------------------------------------------------------- pi extension
def extension_source(kind: str = "pi") -> Path | None:
    p = PKG_DIR / "assets" / kind / "agents-balancer.ts"
    return p if p.exists() else None


def pi_extension_source() -> Path | None:
    return extension_source("pi")


def _ext_dir(kind: str) -> Path:
    return pi_ext_dir() if kind == "pi" else opencode_plugin_dir()


EXT_NOTE = {"pi": "Orca's pi uses the same directory; /reload in open sessions", "opencode": "restart OpenCode"}


PIN_MARK = "const PINNED_BIN"


def pinned_pi_extension(src: Path, exe: str | None = None) -> str:
    """The pi extension with the bundled CLI's absolute path filled in."""
    import json as _json
    text = src.read_text(encoding="utf-8")
    line = f"{PIN_MARK}: string | undefined = undefined;"
    return text.replace(line, f"{PIN_MARK}: string | undefined = {_json.dumps(exe or sys.executable)};", 1)


HERMES_MANIFEST = "name: agents-balancer\nversion: '1.0.0'\ndescription: Queue heavy tools with Agents Balancer\n"


def hermes_plugin() -> Path:
    return hermes_home() / "plugins" / "agents-balancer"


def hermes_owned() -> bool:
    path = hermes_plugin()
    try:
        return (not path.is_symlink() and not (path / "plugin.yaml").is_symlink()
                and not (path / "__init__.py").is_symlink() and (path / "plugin.yaml").read_text(encoding="utf-8") == HERMES_MANIFEST
                and (path / "__init__.py").read_text(encoding="utf-8").startswith("# Managed by Agents Balancer."))
    except (OSError, UnicodeError):
        return False


def hermes_toggle(enable, log):
    action = "enable" if enable else "disable"
    cli = shutil.which("hermes") or str(Path.home() / ".local/bin/hermes")
    try:
        subprocess.run([cli, "plugins", action, "agents-balancer"], check=True, timeout=90,
                       stdin=subprocess.DEVNULL, capture_output=True)
        return True
    except (OSError, subprocess.SubprocessError) as exc:
        log(f"  Hermes: cannot {action} plugin: {exc}")
        return False


def configure_hermes(enable, dry_run, log):
    path = hermes_plugin()
    manifest, plugin = path / "plugin.yaml", path / "__init__.py"
    if not enable and not plugin.exists() and not manifest.exists():
        return True
    if path.is_symlink() or ((plugin.exists() or manifest.exists() or plugin.is_symlink() or manifest.is_symlink())
                             and not hermes_owned()):
        log(f"  Hermes: refusing to replace unmanaged plugin at {path}")
        return False
    log(f"  Hermes: {'enable' if enable else 'disable'} {path}; restart Hermes afterwards")
    if dry_run:
        return True
    if enable:
        argv = self_argv()
        if not frozen() and _from_checkout():
            argv = [sys.executable, "-c", f"import sys; sys.path.insert(0, {str(PKG_DIR.parent)!r}); "
                    "from agents_balancer.cli import main; sys.exit(main())"]
        text = (PKG_DIR / "assets/hermes-plugin.txt").read_text(encoding="utf-8").replace("@CLI@", repr(argv))
        previous = plugin.read_bytes() if plugin.exists() else None
        path.mkdir(parents=True, exist_ok=True)
        plugin.write_text(text, encoding="utf-8")
        manifest.write_text(HERMES_MANIFEST, encoding="utf-8")
        if hermes_toggle(True, log):
            return True
        if previous is not None:
            plugin.write_bytes(previous)
            return False
    elif not hermes_toggle(False, log):
        return False
    manifest.unlink()
    plugin.unlink()
    try:
        path.rmdir()
    except OSError:  # e.g. __pycache__; never remove unrelated files
        pass
    return not enable


def integration_status() -> dict:
    """Which integrations are installed: {claude, codex, gemini, cursor, pi, opencode, service} -> bool."""
    out = {c: False for c in COMPONENTS}
    try:
        st = _json_load(claude_settings_path())
        out["claude"] = any(integrations_claude.is_ours(h.get("command", ""))
                            for groups in (st.get("hooks") or {}).values() for g in groups for h in g.get("hooks", []))
    except Exception:  # noqa: BLE001 - a broken settings file means "not installed"
        pass
    for a in integrations_agents.AGENTS:
        out[a] = integrations_agents.installed(a)
    out["hermes"] = hermes_owned()
    out["pi"] = (pi_ext_dir() / "agents-balancer.ts").exists()
    out["opencode"] = (opencode_plugin_dir() / "agents-balancer.ts").exists()
    try:
        u = plan("watchdog")
        out["service"] = bool(u.path and u.path.exists())
    except Exception:  # noqa: BLE001
        pass
    return out


def _json_load(path: Path) -> dict:
    import json as _json
    try:
        return _json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}


def install_ext(kind: str, dry_run: bool = False, log=print, osname: str | None = None) -> bool:
    """Install the pi extension or the OpenCode plugin (kind: pi | opencode)."""
    osname = osname or current_os()
    src = extension_source(kind)
    if src is None:
        log(f"  {kind}: extension source not found (install from a source checkout)")
        return False
    dest = _ext_dir(kind) / "agents-balancer.ts"
    note = EXT_NOTE[kind]
    if frozen():  # desktop app: copy with the bundled CLI's path pinned
        text = pinned_pi_extension(src)
        if dest.exists() and not dest.is_symlink() and dest.read_text(encoding="utf-8") == text:
            log(f"  {kind}: {dest} already up to date")
            return True
        if dry_run:
            log(f"  would: write {dest} (pinned to {sys.executable})")
            return True
        dest.parent.mkdir(parents=True, exist_ok=True)
        if dest.exists() or dest.is_symlink():
            to_trash(dest, osname, log=log)
        dest.write_text(text, encoding="utf-8")
        log(f"  {kind}: {dest} ({note})")
        return True
    link = osname != "windows"  # symlinks need extra privileges on Windows
    if link and dest.is_symlink() and dest.resolve() == src.resolve():
        log(f"  {kind}: {dest} already up to date")
        return True
    if not link and dest.exists() and not dest.is_symlink() and dest.read_bytes() == src.read_bytes():
        log(f"  {kind}: {dest} already up to date")
        return True
    if dry_run:
        log(f"  would: symlink {dest} -> {src}" if link else f"  would: copy {src} to {dest}")
        return True
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.exists() or dest.is_symlink():
        to_trash(dest, osname, log=log)
    if link:
        dest.symlink_to(src)
    else:
        shutil.copy2(src, dest)
    log(f"  {kind}: {dest} ({note})")
    return True


def uninstall_ext(kind: str, dry_run: bool = False, log=print, osname: str | None = None) -> None:
    dest = _ext_dir(kind) / "agents-balancer.ts"
    src = extension_source(kind)
    ours = dest.is_symlink() or (dest.exists() and src is not None and dest.read_bytes() == src.read_bytes())
    if not ours and dest.exists():  # a copy the desktop app wrote, with its CLI path pinned
        ours = any(line.startswith(PIN_MARK) and not line.rstrip().endswith("= undefined;")
                   for line in dest.read_text(encoding="utf-8", errors="replace").splitlines()[:40])
    if not ours:
        return
    if dry_run:
        log(f"  would: trash {dest}")
        return
    to_trash(dest, osname, log=log)


def install_pi(dry_run: bool = False, log=print, osname: str | None = None) -> bool:
    return install_ext("pi", dry_run, log, osname)


def uninstall_pi(dry_run: bool = False, log=print, osname: str | None = None) -> None:
    uninstall_ext("pi", dry_run, log, osname)


def install_component(c: str, dry_run: bool = False, log=print) -> bool:
    """Install one agent integration (not the service). Returns False on failure."""
    if c == "claude":
        integrations_claude.apply("install", claude_settings_path(), hook_command(), dry_run=dry_run, log=log)
        return True
    if c == "hermes":
        return configure_hermes(True, dry_run, log)
    if c in integrations_agents.AGENTS:
        integrations_agents.apply(c, "install", integrations_agents.command_for(c, hook_command()), dry_run=dry_run, log=log)
        return True
    if c in ("pi", "opencode"):
        return install_ext(c, dry_run, log)
    raise ValueError(c)


def uninstall_component(c: str, dry_run: bool = False, log=print) -> None:
    if c == "claude":
        if claude_settings_path().exists():
            integrations_claude.apply("uninstall", claude_settings_path(), dry_run=dry_run, log=log)
    elif c == "hermes":
        if not configure_hermes(False, dry_run, log):
            raise RuntimeError("Could not disconnect Hermes")
    elif c in integrations_agents.AGENTS:
        if integrations_agents.path_for(c).exists():
            integrations_agents.apply(c, "uninstall", dry_run=dry_run, log=log)
    elif c in ("pi", "opencode"):
        uninstall_ext(c, dry_run, log)
    else:
        raise ValueError(c)


# ---------------------------------------------------------------- commands
AGENT_COMPONENTS = ("claude", "codex", "antigravity", "gemini", "cursor", "hermes", "kimi", "qwen", "zai", "pi", "opencode")
COMPONENTS = AGENT_COMPONENTS + ("service",)
DEFAULT_COMPONENTS = ("claude", "pi", "service")  # `install` with no --only
ALIASES = {"watchdog": "service", "cli": None}


def _components(only: str | None) -> list[str]:
    out = []
    for c in (only or ",".join(DEFAULT_COMPONENTS)).split(","):
        c = c.strip()
        c = ALIASES.get(c, c)
        if not c:
            continue
        if c not in COMPONENTS:
            raise SystemExit(f"agents-balancer install: unknown component {c!r} (choose from {', '.join(COMPONENTS)})")
        if c not in out:
            out.append(c)
    return out


def service_install(enforce: bool, dry_run: bool, log=print, run=None) -> int:
    run = run or _run
    ok = install_unit(plan("watchdog", enforce), dry_run, run=run, log=log)
    return 0 if ok else 1


def service_uninstall(cfg: dict, dry_run: bool, log=print, run=None) -> int:
    run = run or _run
    for kind in ("tray", "watchdog"):  # "tray": the old Python tray icon, removed if an old install left it
        u = plan(kind)
        if kind == "tray" and not unit_status(u, run=run)["installed"]:
            continue
        uninstall_unit(u, dry_run, run=run, log=log)
    if not dry_run:
        _resume_leftovers(cfg, log=log)
    return 0


def cmd_service(args, cfg) -> int:
    if args.action == "install":
        return service_install(args.enforce, args.dry_run)
    if args.action == "uninstall":
        return service_uninstall(cfg, args.dry_run)
    for kind in ("watchdog",):
        st = unit_status(plan(kind))
        state = ("running" if st["loaded"] else "installed, not running") if st["installed"] else "not installed"
        print(f"{kind}: {st['manager']}: {state}" + (f" ({st['file']})" if st["installed"] and st["file"] else ""))
    return 0


def cmd_install(args, cfg) -> int:
    comps = _components(args.only)
    print(f"agents-balancer install ({','.join(comps)})" + (" [print only]" if args.dry_run else ""))
    rc = 0
    for c in comps:
        if c != "service" and not install_component(c, args.dry_run):
            rc = 1
    if "service" in comps:
        rc = service_install(args.enforce, args.dry_run) or rc
    print("done. Check with: agents-balancer status" if not args.dry_run else "nothing changed (--print)")
    return rc


def cmd_uninstall(args, cfg) -> int:
    print("agents-balancer uninstall" + (" [print only]" if args.dry_run else ""))
    service_uninstall(cfg, args.dry_run)  # stopping the watchdog resumes anything it paused
    for c in AGENT_COMPONENTS:
        uninstall_component(c, args.dry_run)
    print(f"done (config and state in {cfgmod.home()} are kept)")
    return 0


def register(sub) -> None:
    s = sub.add_parser("service", help="start the watchdog at login: launchd / systemd --user / Task Scheduler")
    s.add_argument("action", choices=["install", "uninstall", "status"])
    s.add_argument("--enforce", action="store_true", help="watchdog really pauses/kills (default: dry-run)")
    s.add_argument("--print", dest="dry_run", action="store_true", help="show what would change, change nothing")
    s.set_defaults(func=cmd_service)

    i = sub.add_parser("install", help="wire agent hooks (Claude Code, Codex, Antigravity, Gemini, Cursor, Hermes, Kimi, Qwen, GLM, pi, OpenCode) and the service")
    i.add_argument("--only", help=f"comma list of {','.join(COMPONENTS)} (default: {','.join(DEFAULT_COMPONENTS)})")
    i.add_argument("--enforce", action="store_true")
    i.add_argument("--print", dest="dry_run", action="store_true")
    i.set_defaults(func=cmd_install)

    u = sub.add_parser("uninstall", help="reverse `install`; removed files go to the trash")
    u.add_argument("--print", dest="dry_run", action="store_true")
    u.set_defaults(func=cmd_uninstall)
