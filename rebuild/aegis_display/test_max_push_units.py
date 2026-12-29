"""The Aegis Max push monitor must never start another job, even on failure."""

import importlib.util
from pathlib import Path
import unittest

spec = importlib.util.spec_from_file_location("health_units", Path(__file__).with_name("health_units.py"))
health = importlib.util.module_from_spec(spec)
spec.loader.exec_module(health)


class Units(unittest.TestCase):
    def test_scope(self):
        release = "a" * 40
        dest = "/mnt/c/Users/example/AppData/Local/AegisMax/state/health.json"
        pair = health.units(release, dest)
        self.assertEqual(set(pair), {health.NAME + suffix for suffix in (".service", ".timer")})
        service = pair[health.NAME + ".service"].decode()
        self.assertIn("ConditionUser=stocker-testudo", service)
        self.assertIn("ConditionPathExists=!%h/testudo/max-switch.pending", service)
        self.assertIn("python -IB %h/testudo/display/" + release + "/max_health.py " + dest, service)
        self.assertFalse(any(key in service for key in ["Requires=", "Wants=", "EnvironmentFile=", "OnFailure="]))
        self.assertIn(b"OnCalendar=*-*-* *:*:24", pair[health.NAME + ".timer"])
        for rev, path in [(release, dest.replace("health", "view")), (release, dest.replace("example", "..")),
                          (release, dest.replace("example", "%n")), (release, dest.replace("AegisMax", "Other")),
                          (release, dest.replace("/mnt/c", "/mnt/d")), ("../", dest), ("a" * 39, dest)]:
            with self.subTest(rev=rev, path=path), self.assertRaises(ValueError):
                health.units(rev, path)


if __name__ == "__main__":
    unittest.main()
