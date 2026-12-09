import os
import tempfile
import time
import unittest
from types import SimpleNamespace
from unittest import mock

from helpers import make_queue
from agents_balancer.slots import Queue
from agents_balancer import actions, metrics, night, priorities


def at(h, m=0, day=9):
    return time.mktime((2026, 12, day, h, m, 0, 0, 0, -1))


class NightTests(unittest.TestCase):
    def setUp(self):
        self._home = os.environ.get("AGENTS_BALANCER_HOME")
        os.environ["AGENTS_BALANCER_HOME"] = tempfile.mkdtemp(prefix="ab-night-")
        self.cfg = make_queue().cfg
        self.q = Queue(self.cfg)
        self.sig = []
        self.sess = SimpleNamespace(harness="claude-code", id="abc", pids=[4242])
        procs = {4242: SimpleNamespace(pid=4242, command="claude", children=[4243]),
                 4243: SimpleNamespace(pid=4243, command="cargo build", children=[])}
        self.p = [mock.patch.object(actions, "_find_session", lambda c, h, s: self.sess if s == "abc" else None),
                  mock.patch.object(metrics, "process_table", lambda: procs),
                  mock.patch.object(metrics, "pid_alive", lambda pid: True),
                  mock.patch.object(metrics, "descendants", lambda procs, pid: [4243] if pid == 4242 else [])]
        for x in self.p:
            x.start()

    def tearDown(self):
        for x in self.p:
            x.stop()
        if self._home is None:
            os.environ.pop("AGENTS_BALANCER_HOME", None)
        else:
            os.environ["AGENTS_BALANCER_HOME"] = self._home

    def signal(self, pids, resume):
        self.sig.append((tuple(pids), resume))

    def test_next_night(self):
        until, inside = night.next_night(self.cfg, at(18))
        self.assertEqual(until, at(1, day=10))
        self.assertFalse(inside)
        until, inside = night.next_night(self.cfg, at(0, 30))
        self.assertEqual(until, at(1))
        until, inside = night.next_night(self.cfg, at(3))
        self.assertTrue(inside)

    def test_send_and_wake_by_hand(self):
        r = night.send(self.cfg, "", "abc", now=at(18), signal_fn=self.signal)
        self.assertTrue(r["ok"], r)
        self.assertEqual(self.sig, [((4242,), False)])
        paused = self.q.read()["paused"]
        self.assertEqual(set(paused), {"4242", "4243"})
        self.assertTrue(all(p["manual"] and p["night"] == at(1, day=10) for p in paused.values()))
        self.assertEqual(list(night.asleep(self.q.read())), ["claude-code:abc"])
        r = night.wake(self.cfg, "claude-code", "abc", signal_fn=self.signal)
        self.assertTrue(r["ok"])
        self.assertEqual(self.sig[-1][1], True)
        self.assertEqual(self.q.read()["paused"], {})

    def test_refused_at_night_and_when_not_running(self):
        self.assertFalse(night.send(self.cfg, "", "abc", now=at(2), signal_fn=self.signal)["ok"])
        self.assertFalse(night.send(self.cfg, "", "nope", now=at(18), signal_fn=self.signal)["ok"])
        self.assertEqual(self.sig, [])
        self.assertFalse(night.wake(self.cfg, "", "abc", signal_fn=self.signal)["ok"])

    def test_tick_wakes_when_due_even_after_sleeping_through(self):
        night.send(self.cfg, "", "abc", now=at(18), signal_fn=self.signal)
        self.assertEqual(night.tick(self.cfg, now=at(23), signal_fn=self.signal), [])
        self.assertEqual(night.tick(self.cfg, now=at(9, day=10), signal_fn=self.signal), ["claude-code:abc"])
        self.assertEqual(self.q.read()["paused"], {})

    def test_night_window_follows_settings(self):
        priorities.set_away_prefs(self.cfg, night_from="23:00", night_to="06:00")
        until, _ = night.next_night(self.cfg, at(18))
        self.assertEqual(until, at(23))


if __name__ == "__main__":
    unittest.main()
