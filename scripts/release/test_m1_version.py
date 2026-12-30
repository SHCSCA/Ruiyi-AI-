"""Local, network-free regression tests for maintenance release classification."""
from pathlib import Path
import unittest

from m1_version import binding, is_m1, is_maintenance, number, prior_commit, validate
from promote import Promotion
from run import check


def config(tag):
    return dict(**binding(tag), base="c"*40, prior_commit="d"*40,
                certificate_sha256="1"*64, inventory_sha256="2"*64,
                intervals=[["Nov","2026-11-01","2026-11-30"],["Dec","2026-12-01","2026-12-28"]],
                december=False, november=False, review_day=None)


class VersionGate(unittest.TestCase):
    def test_maintenance_and_lane(self):
        for n in (1, 2, 3, 9, 10, 100):
            with self.subTest(n=n):
                tag=f"v2.0.{n}-m1"
                cfg=config(tag)
                p=Promotion(Path("."),cfg)
                self.assertTrue(p.m11 and p.m1 and is_m1(tag) and is_maintenance(tag))
                self.assertEqual(cfg["prior"],f"v2.0.{n-1}-m1")
                self.assertEqual(cfg["lane"],f"ruiyi-w{16+n}")
                self.assertEqual(cfg["port"],18776+n)
                self.assertEqual(cfg["prior_lane"],f"ruiyi-w{15+n}")
                self.assertEqual(cfg["prior_port"],18775+n)
                validate(cfg)

    def test_initial_and_other_versions(self):
        self.assertEqual(number("v2.0.0-m1"),0)
        self.assertFalse(is_maintenance("v2.0.0-m1"))
        self.assertTrue(is_m1("v2.0.0-m1"))
        for version in ("v2.0.2-m2","v1.2.4-hotfix.3","v2.0.1-hotfix.1","v2.0.2"):
            self.assertFalse(is_m1(version))
            self.assertFalse(is_maintenance(version))
        with self.assertRaises(RuntimeError):
            validate({"version":"v2.0.0-m1","prior":"v2.0.1-m1"})

    def test_bad_versions_never_take_the_ordinary_lane(self):
        for tag in ("v2.0.02-m1","v2.00.2-m1","v02.0.2-m1","v2.0.999999-m1",
                    "v2.0.99999-m1","v2.0.2-m01","v2.0.-2-m1","v2.0.2-m1/foo"):
            with self.subTest(tag=tag), self.assertRaises(RuntimeError):
                check(dict(config("v2.0.2-m1"),version=tag))

    def test_guard_every_pair_and_pin(self):
        valid=config("v2.0.2-m1")
        variants=dict(port=18779,lane="ruiyi-w19",prior="v2.0.0-m1",prior_port=18776,
                      prior_lane="ruiyi-w16",branch="feature/other",intervals=[],
                      november=True,december=True,review_day="2026-12-28",
                      certificate_sha256="a"*63,inventory_sha256="z"*64,prior_commit="c"*39)
        for name,value in variants.items():
            with self.subTest(name=name), self.assertRaises(RuntimeError):
                validate({**valid,name:value})

    def test_git_and_deployed_bases(self):
        old=config("v2.0.1-m1")
        old.pop("prior_commit")
        self.assertEqual(prior_commit(old),old["base"])
        w18=config("v2.0.2-m1")
        self.assertNotEqual(w18["base"],prior_commit(w18))
        self.assertEqual(prior_commit(w18),w18["prior_commit"])
        w18.pop("prior_commit")
        with self.assertRaises(RuntimeError):
            prior_commit(w18)


if __name__=="__main__":
    unittest.main()
