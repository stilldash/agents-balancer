"""Write latest.json for the app's updater from a release's signed bundles, and upload it.

The three build jobs run in parallel, so letting each of them update latest.json loses platforms
(the last upload wins). This runs once, after every build has uploaded its bundle and .sig.

    python .github/scripts/updater_json.py <owner/repo> <release id> <tag> <version>
"""
from __future__ import annotations

import json
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

# Updater platform keys -> how to recognize the bundle's file name.
PLATFORMS = {
    "darwin-aarch64": lambda n: n.endswith(".app.tar.gz") and "aarch64" in n,
    "darwin-aarch64-app": lambda n: n.endswith(".app.tar.gz") and "aarch64" in n,
    "darwin-x86_64": lambda n: n.endswith(".app.tar.gz") and ("x64" in n or "x86_64" in n),
    "darwin-x86_64-app": lambda n: n.endswith(".app.tar.gz") and ("x64" in n or "x86_64" in n),
    "windows-x86_64": lambda n: n.endswith("-setup.exe"),
    "windows-x86_64-nsis": lambda n: n.endswith("-setup.exe"),
    "linux-x86_64": lambda n: n.endswith(".AppImage"),
    "linux-x86_64-appimage": lambda n: n.endswith(".AppImage"),
    "linux-x86_64-deb": lambda n: n.endswith(".deb"),
}


def gh(*args: str) -> bytes:
    return subprocess.run(["gh", *args], check=True, capture_output=True).stdout


def main(repo: str, release_id: str, tag: str, version: str) -> int:
    assets = json.loads(gh("api", "--paginate", f"repos/{repo}/releases/{release_id}/assets"))
    by_name = {a["name"]: a for a in assets}
    platforms = {}
    for key, match in PLATFORMS.items():
        bundle = next((n for n in by_name if match(n) and n + ".sig" in by_name), None)
        if not bundle:
            continue
        sig = gh("api", "-H", "Accept: application/octet-stream",
                 f"repos/{repo}/releases/assets/{by_name[bundle + '.sig']['id']}").decode().strip()
        platforms[key] = {"signature": sig,
                          "url": f"https://github.com/{repo}/releases/download/{tag}/{bundle}"}
    if not platforms:
        print("no signed bundles in the release; latest.json not written")
        return 0
    doc = {"version": version, "notes": f"Agents Balancer {version}",
           "pub_date": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), "platforms": platforms}
    if "latest.json" in by_name:
        gh("api", "-X", "DELETE", f"repos/{repo}/releases/assets/{by_name['latest.json']['id']}")
    with tempfile.TemporaryDirectory() as d:
        p = Path(d) / "latest.json"
        p.write_text(json.dumps(doc, indent=2))
        gh("api", "-X", "POST", "-H", "Content-Type: application/json", "--input", str(p),
           f"https://uploads.github.com/repos/{repo}/releases/{release_id}/assets?name=latest.json")
    print("latest.json:", ", ".join(sorted(platforms)))
    return 0


if __name__ == "__main__":
    sys.exit(main(*sys.argv[1:5]))
