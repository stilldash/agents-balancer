import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class PackagingTests(unittest.TestCase):
    def test_physical_ram(self):
        from agents_balancer import config
        self.assertGreater(config.physical_ram_gb(), 0.5)


if __name__ == "__main__":
    unittest.main()
