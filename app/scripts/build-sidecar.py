"""Build the bundled agents-balancer CLI (PyInstaller, one folder) into src-tauri/resources/agents-balancer/.

    python3 app/scripts/build-sidecar.py            # uses `uv` if present, else the current python + pip

One folder (not one file) because hooks run this CLI on every tool call and a one-file build would
unpack itself each time. The app starts `agents-balancer app-server` from this folder, and the hooks
it installs point here too.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

APP = Path(__file__).resolve().parents[1]
ROOT = APP.parent
OUT = APP / "src-tauri" / "resources"
WORK = APP / "build-sidecar"
SEP = ";" if os.name == "nt" else ":"
sys.path.insert(0, str(ROOT / "src"))
from agents_balancer.cli import EXTENSIONS  # noqa: E402


def main() -> int:
    entry = WORK / "entry.py"
    WORK.mkdir(parents=True, exist_ok=True)
    entry.write_text("import sys\nfrom agents_balancer.cli import main\nsys.exit(main())\n", encoding="utf-8")
    pkg = ROOT / "src" / "agents_balancer"
    args = [
        "--noconfirm", "--clean", "--onedir", "--console", "--name", "agents-balancer",
        "--distpath", str(OUT), "--workpath", str(WORK / "work"), "--specpath", str(WORK),
        "--paths", str(ROOT / "src"),
        "--collect-submodules", "agents_balancer",
        # The CLI imports its subcommand modules with importlib, which PyInstaller cannot see.
        *[x for m in EXTENSIONS for x in ("--hidden-import", f"agents_balancer.{m}")],
        "--add-data", f"{pkg / 'ui' / 'static'}{SEP}agents_balancer/ui/static",
        "--add-data", f"{pkg / 'assets'}{SEP}agents_balancer/assets",
        "--exclude-module", "tkinter", "--exclude-module", "webview", "--exclude-module", "pystray",
        "--exclude-module", "PIL",
        str(entry),
    ]
    if shutil.which("uv") and not os.environ.get("NO_UV"):
        py = os.environ.get("SIDECAR_PYTHON", "3.13")
        cmd = ["uv", "run", "--no-project", "--python", py, "--with", "pyinstaller>=6.11", "--with", "psutil>=5.9",
               "pyinstaller", *args]
    else:
        cmd = [sys.executable, "-m", "PyInstaller", *args]
    print(" ".join(cmd), flush=True)
    # --collect-submodules imports the package in a child process: it has to find src/ too.
    env = {**os.environ, "PYTHONPATH": str(ROOT / "src") + os.pathsep + os.environ.get("PYTHONPATH", "")}
    subprocess.run(cmd, check=True, cwd=ROOT, env=env)
    exe = OUT / "agents-balancer" / ("agents-balancer.exe" if os.name == "nt" else "agents-balancer")
    out = subprocess.run([str(exe), "--version"], capture_output=True, text=True)
    print(f"built {exe}: {out.stdout.strip() or out.stderr.strip()}")
    # Every subcommand the app and the hooks rely on must be in the bundle.
    for sub in ("app-server", "loadtest", "install", "hook", "dashboard"):
        r = subprocess.run([str(exe), sub, "--help"], capture_output=True, text=True)
        if r.returncode != 0:
            print(f"bundled CLI is missing `{sub}`:\n{r.stderr}", file=sys.stderr)
            return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
