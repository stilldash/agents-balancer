import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class PackagingTests(unittest.TestCase):
    def test_pi_extension_copy_in_package_is_current(self):
        # the wheel ships src/agents_balancer/assets/pi; the repo (pi package) uses integrations/pi
        a = (ROOT / "integrations" / "pi" / "agents-balancer.ts").read_text(encoding="utf-8")
        b = (ROOT / "src" / "agents_balancer" / "assets" / "pi" / "agents-balancer.ts").read_text(encoding="utf-8")
        self.assertEqual(a, b, "run: cp integrations/pi/agents-balancer.ts src/agents_balancer/assets/pi/")

    def test_opencode_plugin_copy_in_package_is_current(self):
        a = (ROOT / "integrations" / "opencode" / "agents-balancer.ts").read_text(encoding="utf-8")
        b = (ROOT / "src" / "agents_balancer" / "assets" / "opencode" / "agents-balancer.ts").read_text(encoding="utf-8")
        self.assertEqual(a, b, "run: cp integrations/opencode/agents-balancer.ts src/agents_balancer/assets/opencode/")

    def test_physical_ram(self):
        from agents_balancer import config
        self.assertGreater(config.physical_ram_gb(), 0.5)


if __name__ == "__main__":
    unittest.main()
