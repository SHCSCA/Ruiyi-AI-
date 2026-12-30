"""Exercise the W16/W17 systemd checks against in-memory Linux files and unit properties."""
import importlib.util
from pathlib import Path, PurePosixPath
import sys
from types import ModuleType, SimpleNamespace
import unittest
from unittest.mock import MagicMock, Mock, patch

from m1_version import binding


HERE = Path(__file__).resolve().parent


def load(name):
    spec = importlib.util.spec_from_file_location(name, HERE / (name + ".py"))
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def check(ok, reason):
    if not ok:
        raise RuntimeError(reason)


class ReleaseUnits(unittest.TestCase):
    version = "v2.0.1-m1"

    def setUp(self):
        contents, metadata = {}, {}
        self.contents, self.metadata = contents, metadata

        class File(PurePosixPath):
            def read_text(self, encoding="utf8"):
                return contents[self]

            def read_bytes(self):
                return contents[self].encode()

            def resolve(self, strict=False):
                return metadata.get(self, {}).get("target", self)

            def is_file(self):
                return self in contents

            exists = is_file

            def is_symlink(self):
                return self.resolve() != self

            def stat(self):
                attrs = metadata.get(self, {})
                return SimpleNamespace(st_mode=attrs.get("mode", 0o100644), st_uid=attrs.get("uid", 0))

        host = self.host = ModuleType("host")
        host.SYSTEM = File("/etc/systemd/system")
        host.ETC = File("/etc/ruiyi-v7")
        host.TAG = self.version
        host.CONFIG = binding(host.TAG)
        host.OLD = File("/opt/ruiyi/releases") / host.CONFIG["prior"]
        host.NEW = File("/opt/ruiyi/releases") / host.TAG
        host.CURRENT = host.OLD
        host.GATE = File("/opt/ruiyi/state/gate")
        contents[host.GATE] = "writable"
        host.STORE = "test"
        self.fields = {}
        host.field = lambda name, key: self.fields[name][key]
        host.check = check
        host.ready = Mock(return_value=True)
        host.wait_idle = Mock()
        host.unit = Mock(side_effect=self.unit)
        host.write = self.write
        for name in ("root_check", "run", "runtime", "digest", "owner", "capacity"):
            setattr(host, name, Mock())
        # Never import the deployment host, read settings.json, or require Unix packages.
        dependencies = {key: ModuleType(key) for key in ("pwd", "grp", "psycopg")}
        with patch.dict(sys.modules, host=host, **dependencies):
            self.m1 = load("m1_units")
            self.rollout = load("m11_rollout")
        if self.rollout.INITIAL:
            self.rollout.rank_guard = Mock()
        else:
            self.setup_rank()
        self.old, self.new = {}, {}
        for name in (*self.m1.SERVICES, *self.m1.TIMERS):
            raw = (HERE.parents[1] / "deploy/alerts" / name).read_text("utf8")
            contents[host.OLD / "deploy/alerts" / name] = raw
            self.old[name] = raw.replace("@RELEASE@", str(host.OLD))
            self.new[name] = raw.replace("@RELEASE@", str(host.NEW))
            contents[host.SYSTEM / name] = self.old[name]
            self.fields[name] = dict(FragmentPath=str(host.SYSTEM / name), LoadState="loaded", DropInPaths="")
            if name in self.m1.SERVICES:
                contents[self.backup(name)] = self.old[name]
        self.m1._files = Mock(return_value=self.new)
        self.unit("daemon-reload")

    def setup_rank(self):
        from hashlib import sha256
        r = self.rollout
        self.host.digest = r.digest = lambda raw: sha256(raw).hexdigest()
        r.ALLOWED = {self.host.SYSTEM / "w8-price": r.digest(b"guard")}
        self.contents[self.host.SYSTEM / "w8-price"] = "guard"
        self.contents[r.OVERRIDE] = r._worker_text(self.host.OLD)
        self.contents[self.host.ETC/(self.host.TAG+"-rank.previous")] = self.contents[r.OVERRIDE]
        for n in ("w4_cache_job.py","w8_rank_backfill.py","w4_xiyou_client.py","v6_focus_members.private.json"):
            self.contents[self.host.OLD / n] = self.contents[self.host.NEW / n] = n
        self.fields[r.RANK+".service"] = dict(User="ruiyi-pilot", ExecStart="w8_price_cap",
            DropInPaths=str(r.OVERRIDE.parent/"60-rank-cost.conf")+" "+str(r.OVERRIDE))

    def backup(self, name):
        return self.host.ETC / (self.host.TAG + "-" + name + ".previous")

    def write(self, path, text, *, mode, replace=False):
        self.assertEqual(path in self.contents, replace)
        self.contents[path] = text
        self.metadata[path] = dict(mode=mode)

    def unit(self, command, *args):
        if command == "daemon-reload":
            r = self.rollout
            if not r.INITIAL:
                self.fields[r.RANK+".service"]["WorkingDirectory"] = self.contents[r.OVERRIDE].split("=")[1].strip()
            for name in self.m1.SERVICES:
                text = self.contents[self.host.SYSTEM / name]
                for line in text.splitlines():
                    key, _, value = line.partition("=")
                    if key in ("User", "WorkingDirectory"):
                        self.fields[name][key] = value

    def test_before_activation_and_restore(self):
        self.assertEqual(self.rollout.before(), (self.new, self.old))
        self.rollout.activate()
        self.assertEqual(self.m1._installed(), self.new)
        for name in self.m1.SERVICES:
            self.assertEqual(self.fields[name]["WorkingDirectory"], str(self.host.NEW))
        self.rollout.restore()
        for name in self.m1.SERVICES:
            self.assertEqual(self.fields[name]["WorkingDirectory"], str(self.host.OLD))
            self.assertEqual(self.contents[self.host.SYSTEM / name], self.old[name])

    def test_crossed_and_unrelated_directories(self):
        for expected, files, other in ((self.host.OLD, self.old, self.host.NEW),
                                       (self.host.NEW, self.new, self.host.OLD)):
            for name in self.m1.SERVICES:
                self.contents[self.host.SYSTEM / name] = files[name]
                self.unit("daemon-reload")
                self.m1._verified(files, name, expected_release=expected)
                for wrong in (str(other), "/opt/ruiyi/current", "", str(expected) + "-copy"):
                    with self.subTest(name=name, expected=expected, wrong=wrong):
                        self.fields[name]["WorkingDirectory"] = wrong
                        with self.assertRaises(RuntimeError):
                            self.m1._verified(files, name, expected_release=expected)

    def test_untrusted_expected_directory_cannot_authorize_itself(self):
        name = self.m1.SERVICES[0]
        third = self.host.NEW.parent / "other"
        self.fields[name]["WorkingDirectory"] = str(third)
        with self.assertRaises(RuntimeError):
            self.m1._verified(self.old, name, expected_release=third)

    def test_other_identity_and_file_guards(self):
        for expected, files in ((self.host.OLD, self.old), (self.host.NEW, self.new)):
            for name in files:
                path = self.host.SYSTEM / name
                self.contents[path] = files[name]
                self.unit("daemon-reload")
                changes = [(self.fields[name], "FragmentPath", "/elsewhere/" + name),
                           (self.fields[name], "DropInPaths", "foreign.conf"),
                           (self.fields[name], "LoadState", "masked"),
                           (self.contents, path, files[name] + "# drift"),
                           (self.metadata, path, {"mode": 0o666}),
                           (self.metadata, path, {"uid": 1}),
                           (self.metadata, path, {"target": self.host.ETC / name})]
                if name in self.m1.SERVICES:
                    changes.append((self.fields[name], "User", "root"))
                for mapping, key, value in changes:
                    with self.subTest(name=name, expected=expected, key=key, value=str(value)[:20]):
                        with patch.dict(mapping, {key: value}), self.assertRaises(RuntimeError):
                            self.m1._verified(files, name, expected_release=expected)

    def test_before_rejects_premature_new_directory(self):
        self.fields[self.m1.SERVICES[1]]["WorkingDirectory"] = str(self.host.NEW)
        with self.assertRaises(RuntimeError):
            self.rollout.before()
        self.host.unit.assert_not_called()

    def test_activation_rechecks_after_drain(self):
        name = self.m1.SERVICES[0]
        self.host.wait_idle.side_effect = lambda job: self.fields[name].update(WorkingDirectory=str(self.host.NEW))
        with self.assertRaises(RuntimeError):
            self.rollout.activate()
        self.assertEqual(self.contents[self.host.SYSTEM / name], self.old[name])

    def test_activation_rejects_stale_reload(self):
        self.host.unit.side_effect = None
        with self.assertRaises(RuntimeError):
            self.rollout.activate()
        self.host.unit.assert_called_with("daemon-reload")

    def test_restore_rejects_stale_reload(self):
        self.rollout.activate()
        self.host.unit.reset_mock()
        self.host.unit.side_effect = None
        with self.assertRaises(RuntimeError):
            self.rollout.restore()
        self.host.unit.assert_called_once_with("daemon-reload")

    def test_restore_rejects_changed_backup(self):
        self.rollout.activate()
        name = self.m1.SERVICES[0]
        self.contents[self.backup(name)] += "# drift"
        with self.assertRaises(RuntimeError):
            self.rollout.restore()
        self.assertEqual(self.contents[self.host.SYSTEM / name], self.new[name])


class SubsequentUnits(ReleaseUnits):
    version = "v2.0.2-m1"

    def test_first_event_with_real_stats_and_audit_shapes(self):
        m,r=self.m1,self.rollout
        db=MagicMock()
        db.execute.side_effect=[
            [],Mock(fetchall=lambda:[("head",1)]),Mock(fetchone=lambda:(30,4,0,0,56,0)),
            [("rank","waiting","P1",4)],
            Mock(fetchall=lambda:[(n,True,True,1,False) for n in m.TABLES]),
            Mock(fetchall=lambda:[("rank","rank_feed","waiting",4,4),("term","waste","normal",26,26)])
        ]
        m._local=MagicMock()
        m._local.return_value.__enter__.return_value=db
        m._restricted=Mock()
        m.capacity.return_value=dict(used_mib=1,remaining_mib=2,disk_free_mib=3)
        proof=dict(**m._stats(),**m._tables(db),first={n:"success" for n in m.SERVICES})
        receipt=dict(event="m11_first",at="now",**r.first_receipt(proof))
        self.assertEqual(receipt["pending_sync"],4)
        self.assertEqual(receipt["audit_pending_sync"],4)
        self.assertEqual(receipt["tables"],13)

    def test_first_receipt_rejects_collisions_and_mismatches(self):
        for detail in ({"pending_sync":4},{"name":"shadow"},{"event":"shadow"},{"at":"shadow"},
                       {"audit_pending_sync":3}):
            with self.subTest(detail=detail), patch.object(self.rollout,"audit",return_value=detail):
                with self.assertRaises(RuntimeError):
                    self.rollout.first_receipt({"pending_sync":4})

    def test_rank_directory_rebound_and_restored(self):
        r = self.rollout
        self.assertEqual(r.RANK_DIR, self.host.OLD)
        r.activate()
        self.assertEqual(self.contents[r.OVERRIDE], r._worker_text(self.host.NEW))
        r.restore()
        self.assertEqual(self.contents[r.OVERRIDE], r._worker_text(self.host.OLD))
        self.assertEqual(self.fields[r.RANK+".service"]["WorkingDirectory"], str(self.host.OLD))

    def test_reject_rank_override_and_code_drift(self):
        r = self.rollout
        changes = [(self.contents, r.OVERRIDE, r._worker_text(self.host.NEW)),
                   (self.metadata, r.OVERRIDE, {"uid": 1}),
                   (self.metadata, r.OVERRIDE, {"mode": 0o666}),
                   (self.metadata, r.OVERRIDE, {"target": self.host.ETC / "foreign"}),
                   (self.contents, self.host.NEW / "w4_cache_job.py", "drift"),
                   (self.contents, self.host.SYSTEM / "w8-price", "changed"),
                   (self.fields[r.RANK+".service"], "DropInPaths", "extra.conf"),
                   (self.fields[r.RANK+".service"], "WorkingDirectory", str(self.host.NEW))]
        for mapping, key, value in changes:
            with self.subTest(key=key), patch.dict(mapping, {key:value}), self.assertRaises(RuntimeError):
                r.before()
        self.contents.pop(r.OVERRIDE)
        with self.assertRaises(RuntimeError):
            r.before()
        self.host.unit.assert_not_called()

    def test_rank_override_backup_required(self):
        r = self.rollout
        self.contents[self.host.ETC/(self.host.TAG+"-rank.previous")] = "drift"
        with self.assertRaises(RuntimeError):
            r.activate()
        self.assertEqual(self.contents[r.OVERRIDE], r._worker_text(self.host.OLD))
        with self.assertRaises(RuntimeError):
            r.restore()


if __name__ == "__main__":
    unittest.main()
