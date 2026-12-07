import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
os.environ["AGENTS_BALANCER_FAKE_METRICS"] = "1,60,0,0,100"
os.environ["AGENTS_BALANCER_NO_NOTIFY"] = "1"
os.environ["AGENTS_BALANCER_NO_DISK_SCAN"] = "1"  # the snapshot must not walk the real disk in tests
os.environ.setdefault("AGENTS_BALANCER_FAKE_PRESENCE", "0,0")
# never read or write the real state folder from a test
os.environ.setdefault("AGENTS_BALANCER_HOME", tempfile.mkdtemp(prefix="ab-tests-"))
os.environ["AGENTS_BALANCER_CONFIG"] = str(ROOT / "tests" / "no-such-config.toml")

from agents_balancer import config as cfgmod  # noqa: E402
from agents_balancer.slots import Queue  # noqa: E402


def make_queue(**over):
    cfg = cfgmod.load()
    for section, vals in over.items():
        cfg[section].update(vals)
    home = Path(tempfile.mkdtemp(prefix="ns-test-"))
    return Queue(cfg, home=home)
