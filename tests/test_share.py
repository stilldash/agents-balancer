import json
import os
import tempfile
import threading
import time
import unittest
import zipfile
from pathlib import Path
from unittest import mock

import helpers  # noqa: F401  (sets up sys.path and fake metrics)
from agents_balancer import config as cfgmod
from agents_balancer import prefs, share


class ShareTests(unittest.TestCase):
    def setUp(self):
        self.home = Path(tempfile.mkdtemp(prefix="ab-share-"))
        self.env = mock.patch.dict(os.environ, {"AGENTS_BALANCER_HOME": str(self.home)})
        self.env.start()
        os.environ.pop("AGENTS_BALANCER_SHARE_URL", None)
        self.cfg = cfgmod.load()
        now = time.time()
        me = str(Path.home())
        (self.home / "samples.log").write_text(
            json.dumps({"t": now - 30 * 86400, "old": True}) + "\n" + json.dumps({"t": now, "free_pct": 40}) + "\n")
        (self.home / "events.log").write_text(json.dumps({"t": now, "event": "grant", "label": f"build: cd {me}/p && make"}) + "\n")

    def tearDown(self):
        self.env.stop()

    def test_build_keeps_recent_data_and_hides_the_home_folder(self):
        path = share.build(self.cfg)
        self.assertEqual(path.parent, self.home / "shares")
        z = zipfile.ZipFile(path)
        self.assertIn("machine.json", z.namelist())
        samples = z.read("samples.log").decode()
        self.assertNotIn('"old"', samples)
        self.assertIn("free_pct", samples)
        events = z.read("events.log").decode()
        self.assertNotIn(str(Path.home()), events)
        self.assertIn("~/p", events)
        m = json.loads(z.read("machine.json"))
        self.assertEqual(m["install"], share.install_id())
        self.assertNotIn(str(Path.home()), z.read("machine.json").decode())

    def test_without_an_address_nothing_is_sent(self):
        r = share.share(self.cfg)
        self.assertFalse(r["ok"])
        self.assertIn("no share address", r["message"])
        self.assertEqual(len(list((self.home / "shares").glob("*.zip"))), 1)

    def test_share_reaches_the_receiver(self):
        root = self.home / "received"
        srv = share.receiver("127.0.0.1", 0, key="k1", root=root)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            url = f"http://127.0.0.1:{srv.server_address[1]}/share"
            prefs.save(share_url=url)
            with mock.patch.dict(os.environ, {"AGENTS_BALANCER_SHARE_KEY": "wrong"}):
                self.assertFalse(share.share(self.cfg)["ok"])
            with mock.patch.dict(os.environ, {"AGENTS_BALANCER_SHARE_KEY": "k1"}):
                r = share.share(self.cfg)
            self.assertTrue(r["ok"], r)
            got = root / share.install_id()
            self.assertEqual(len(list(got.glob("*.zip"))), 1)
            unpacked = [p for p in got.iterdir() if p.is_dir()][0]
            self.assertTrue((unpacked / "machine.json").exists())
            self.assertTrue(prefs.load().get("share_last"))
        finally:
            srv.shutdown()

    def test_auto_waits_a_day(self):
        prefs.save(share_auto=True, share_url="http://127.0.0.1:9/share")
        with mock.patch.object(share, "share", return_value={"ok": True}) as s:
            self.assertIsNotNone(share.maybe_auto(self.cfg))
            self.assertIsNone(share.maybe_auto(self.cfg))  # a failed or done attempt is not retried at once
            self.assertEqual(s.call_count, 1)
        prefs.save(share_auto=False)
        self.assertIsNone(share.maybe_auto(self.cfg))


if __name__ == "__main__":
    unittest.main()
