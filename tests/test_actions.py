import os
import subprocess
import sys
import tempfile
import time
import unittest

from helpers import cfgmod
from agents_balancer import actions, metrics
from agents_balancer.harnesses.base import SessionInfo


def state(pid):
    return subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True).stdout.strip()


@unittest.skipIf(sys.platform == "win32", "uses ps")
class PauseResumeTests(unittest.TestCase):
    def test_pause_and_resume_heavy_child_only(self):
        os.environ["AGENTS_BALANCER_HOME"] = tempfile.mkdtemp(prefix="ab-act-")
        cfg = cfgmod.load()
        child = subprocess.Popen([sys.executable, "-c", "import time\nwhile True: time.sleep(0.1)"])
        try:
            time.sleep(0.3)
            sess = SessionInfo(harness="test", id="s1", live=True, pids=[os.getpid()])
            proc = metrics.Proc(pid=child.pid, ppid=os.getpid(), rss_mb=10, cpu=0, age_s=1, state="S", command="python busy")
            orig = actions._find_session, actions._heavy_children
            actions._find_session = lambda c, h, i: sess
            actions._heavy_children = lambda c, pids: [proc]
            try:
                r = actions.pause_session(cfg, "test", "s1")
                self.assertTrue(r["ok"], r)
                time.sleep(0.2)
                self.assertTrue(state(child.pid).startswith("T"), state(child.pid))
                self.assertNotIn("T", state(os.getpid())[:1])
                r = actions.resume_session(cfg, "test", "s1")
                self.assertTrue(r["ok"], r)
                time.sleep(0.2)
                self.assertFalse(state(child.pid).startswith("T"))
            finally:
                actions._find_session, actions._heavy_children = orig
        finally:
            child.kill()
            child.wait()


if __name__ == "__main__":
    unittest.main()
