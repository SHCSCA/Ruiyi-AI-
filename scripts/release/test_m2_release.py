"""Offline deployment control tests. No Linux service manager, credential source, PG or network."""
from contextlib import contextmanager
from hashlib import sha256
import importlib.util
from io import BytesIO
import json
from pathlib import Path, PurePosixPath
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
from zipfile import ZipFile

import m2_acl
from m1_version import M2_INITIAL, M2_BASE, M2_FILES, SENDER, binding, is_m2, validate
from promote import Promotion,need


HERE=Path(__file__).resolve().parent


def load(name):
    spec=importlib.util.spec_from_file_location(name,HERE/(name+".py"))
    module=importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def config():
    return dict(**binding(M2_INITIAL),base=M2_BASE,prior_commit=M2_BASE,delivery="OFF",
                intervals=[["Nov","2026-11-01","2026-11-30"],["Dec","2026-12-01","2026-12-28"]],
                certificate_sha256="1"*64,inventory_sha256="2"*64)


class M2Release(unittest.TestCase):
    def test_exact_lane(self):
        cfg=config()
        validate(cfg)
        p=Promotion(HERE,cfg)
        self.assertTrue(p.m1 and p.m11 and p.m2)
        self.assertEqual((cfg["lane"],cfg["port"],cfg["prior"],cfg["prior_lane"],cfg["prior_port"]),
                         ("ruiyi-w19",18779,"v2.0.2-m1","ruiyi-w18",18778))
        self.assertEqual(binding("v2.0.1-m2")["prior"],M2_INITIAL)
        self.assertFalse(is_m2("v2.0.2-m1"))

    def test_reject_unapproved_gate(self):
        for k,bad in dict(lane="ruiyi-w18",port=18778,delivery="SELF",base="a"*40,prior_commit="a"*40,
                          prior="v2.0.1-m1",prior_lane="ruiyi-w17",prior_port=18777,branch="feature/temp",
                          november=True,december=True,review_day="2026-12-30",intervals=[],
                          certificate_sha256="0",inventory_sha256=None,version="v2.0.00-m2").items():
            with self.subTest(field=k), self.assertRaises(RuntimeError):
                validate({**config(),k:bad})

    def test_sender_and_diagnostic_privilege_matrix(self):
        grants=m2_acl.expected()
        self.assertEqual(len(m2_acl.LEGACY),13)
        self.assertEqual(len(m2_acl.NEW),6)
        for n in m2_acl.LEGACY:
            self.assertFalse(grants[m2_acl.SENDER,n])
            self.assertFalse(grants[m2_acl.LOGIN,n])
        for n in m2_acl.NEW:
            self.assertEqual(grants[m2_acl.WEB,n],{"SELECT"})
            self.assertNotIn("DELETE",grants[m2_acl.SENDER,n])
            self.assertNotIn("DELETE",grants[m2_acl.APP,n])
        self.assertEqual(grants[m2_acl.APP,m2_acl.DIAG],{"INSERT"})
        self.assertEqual(grants[m2_acl.SENDER,"notify_route"],{"SELECT"})
        self.assertEqual(grants[m2_acl.SENDER,"notify_event"],{"SELECT","INSERT"})
        self.assertNotIn("heartbeat",m2_acl.UPDATES[m2_acl.APP,"notify_channel"])
        self.assertNotIn("daily_limit",m2_acl.UPDATES[m2_acl.SENDER,"notify_channel"])

    def test_packaging_scope(self):
        spec=importlib.util.spec_from_file_location("w6_release",HERE.parent/"w6_release.py")
        pack=importlib.util.module_from_spec(spec)
        spec.loader.exec_module(pack)
        self.assertTrue(all(pack.allowed(n) for n in M2_FILES))
        self.assertEqual(M2_FILES,pack.M2_REQUIRED|{pack.SENDER_UNIT})
        self.assertEqual(pack.SENDER_UNIT,"deploy/alerts/"+SENDER)
        for unsafe in ("deploy/alerts/ruiyi-alert-sender.timer","deploy/alerts/sender.conf",
                       "deploy/alerts/../alerts/"+SENDER,"provider.private.json","sender.env"):
            self.assertFalse(pack.allowed(unsafe))
        for required in M2_FILES:
            root=HERE.parents[1] if required.startswith("deploy/") else HERE.parents[1]/"pilot"
            self.assertTrue((root/required).is_file(),required)

        class MemoryZip(BytesIO):
            def read_bytes(self):
                return self.getvalue()

            def stat(self):
                return SimpleNamespace(st_size=len(self.getvalue()))

        class Destination:
            def __init__(self):
                self.data=MemoryZip()

            def __truediv__(self,name):
                return self.data

            def mkdir(self,**kwargs):
                pass

        out=Destination()
        info=pack.build(out,alerts=True,notifications=True)
        self.assertEqual(info["sha256"],sha256(out.data.getvalue()).hexdigest())
        with ZipFile(out.data) as archive:
            result=json.loads(archive.read("release.json"))
            files=result["files"]
            self.assertEqual(len(files),info["files"])
            self.assertEqual(set(archive.namelist()),set(files)|{"release.json"})
            self.assertEqual({n for n in files if n.startswith("deploy/")},pack.ALERT_UNITS|{pack.SENDER_UNIT})
            self.assertTrue(M2_FILES<=files.keys())
            expected={p.name for pattern in ("m2_*.py","m2_*.sql") for p in pack.PILOT.glob(pattern)}
            self.assertTrue(expected<=files.keys())
            for name,checksum in files.items():
                data=archive.read(name)
                self.assertLessEqual(len(data),500000)
                self.assertEqual(sha256(data).hexdigest(),checksum)
                root=pack.PILOT.parent if name.startswith("deploy/") else pack.PILOT
                source=(root/name).read_bytes()
                self.assertEqual(source if name.startswith("frontend/") else source.replace(b"\r\n",b"\n"),data)
            print("M2 in-memory release:",len(files),"files",info["sha256"],file=sys.stderr)


class LaneOrder(unittest.TestCase):
    def setUp(self):
        log=self.log=[]
        files={}
        self.current=None
        suite=self

        class Item(PurePosixPath):
            def resolve(self,strict=False):
                return suite.current if self==host.CURRENT else self

            def read_bytes(self):
                return self.read_text().encode()

            def read_text(self,encoding="utf8"):
                return files[self]

            def is_file(self):
                return self in files

            def is_socket(self):
                return True

            def stat(self):
                return SimpleNamespace(st_uid=0,st_mode=0o100644)

        self.host=host=SimpleNamespace(**{k:Mock() for k in
            ("capacity","cold_folder","confirm_site","digest","folder","head","install","migrate","owner",
             "root_check","run","runtime","socket_ready","wait_idle","warm")})
        host.COLD,host.SYSTEM,host.ETC=Item("/cold"),Item("/etc/systemd/system"),Item("/etc/ruiyi-v7")
        host.GATE,host.CURRENT,host.RELEASES=Item("/gate"),Item("/current"),Item("/releases")
        host.STAGED,host.SOCKET=Item("/staged"),Item("/run/ruiyi-w19/refresh.sock")
        host.CONFIG=config()
        host.TAG,host.PRIOR,host.PRIOR_COMMIT=M2_INITIAL,"v2.0.2-m1",M2_BASE
        host.LANE,host.PRIOR_LANE="ruiyi-w19","ruiyi-w18"
        host.OLD,host.NEW=host.RELEASES/host.PRIOR,host.RELEASES/host.TAG
        host.OLDWEB,host.OLDREFRESH,host.OLDTODAY,host.OLDJOB="old-web","old-refresh","old-today","old-project"
        host.WEB,host.REFRESH,host.TODAY,host.JOB="web","refresh","today","project"
        host.HOURLY,host.REVIEWS,host.CYCLIC,host.SAFE="hour","review",(),"safe"
        host.M1=host.M11=True
        host.PORTS={host.TAG:18779,host.PRIOR:18778}
        host.STORE="GOTONOVO-US"
        self.current=host.NEW
        host.field=lambda n,k="ActiveState": {"LoadState":"loaded","WorkingDirectory":str(host.OLD)}.get(k,"active")
        host.ready=lambda n:True
        host.check=need
        host.event=lambda name,**details: dict(event=name,**details)
        host.routed=lambda tag:self.current==host.RELEASES/tag
        host.unit=lambda *args:log.append("unit "+" ".join(args))
        def change(tag):
            log.append("move "+tag)
            self.current=host.RELEASES/tag
        def write(f,value,**kwargs):
            files[f]=value
            log.append("gate "+value)
        host.move_to,host.write=change,write
        files[host.OLD/"release.json"]=json.dumps({"commit":M2_BASE})
        files[host.GATE]="writable"
        collectors=SimpleNamespace(SHARED=(),ROLLBACK=Item("/backup"),OLD_FILES=Item("/inventory"),
            restore=lambda:log.append("collectors restored"),inventory=Mock())
        files[collectors.ROLLBACK]=files[collectors.OLD_FILES]="{}"
        legacy=SimpleNamespace(JOBS=("project","eval"),TIMERS=("projection.timer","evaluation.timer"),
             stop=lambda:log.append("M1 stop") or {})
        rollout=SimpleNamespace(restore=lambda:log.append("M1 restore"))
        notify=SimpleNamespace(quiesce=lambda phase:log.append("fence "+phase),
                               bind=lambda restore:log.append("sender retained" if restore else "bind"))
        with patch.dict(sys.modules,host=host,collectors=collectors,m1_units=legacy,m11_rollout=rollout,
                        m2_rollout=notify,httpx=Mock()):
            self.lanes=load("lanes")
            self.sender=load("m2_rollout")
        self.lanes.drain=lambda *args,**kw:log.append("drain")
        self.lanes.ensure=Mock()

    def test_pause_and_protect_fence_before_drain(self):
        self.lanes.pause()
        self.assertEqual(self.log[0],"fence pause")
        self.log.clear()
        result=self.lanes.protect()
        self.assertEqual(self.log[:3],["fence protect","gate readonly","M1 stop"])
        self.assertEqual(result["release"],"safe")

    def test_rollback_fence_and_no_restart(self):
        result=self.lanes.rollback_m1()
        self.assertEqual(self.log[:3],["fence rollback","gate readonly","M1 stop"])
        self.assertTrue(self.log.index("M1 restore")<self.log.index("move v2.0.2-m1"))
        self.assertTrue(self.log.index("sender retained")<self.log.index("move v2.0.2-m1"))
        self.assertNotIn(SENDER," ".join(self.log))
        self.assertEqual(self.current,self.host.OLD)
        self.assertTrue(result["retained"])

    def test_incomplete_fence_blocks_w18_rollback(self):
        self.lanes.m2_rollout.quiesce=Mock(side_effect=RuntimeError("fence"))
        with self.assertRaises(RuntimeError):
            self.lanes.rollback_m1()
        self.assertNotIn("move v2.0.2-m1",self.log)

    def test_db_failure_leaves_readonly_and_never_rearms(self):
        self.lanes.m2_rollout.quiesce=Mock(side_effect=RuntimeError("fence"))
        with self.assertRaises(RuntimeError):
            self.lanes.protect()
        self.assertIn("gate readonly",self.log)
        self.assertIn("move safe",self.log)
        self.assertNotIn("gate writable",self.log)

    def test_signed_sender_unit_is_off_and_isolated(self):
        r=self.sender
        template=HERE.parents[1]/"deploy"/"alerts"/SENDER
        text=template.read_text("utf8")
        r._member=Mock(return_value=text)
        self.assertIn("WorkingDirectory="+str(r.NEW),r.service_text())
        for unsafe in (text.replace("_MODE=OFF","_MODE=SELF"),text.replace("LoadCredentialEncrypted",
                       "LoadCredential"),text.replace("ProtectSystem=strict","ProtectSystem=no")):
            r._member.return_value=unsafe
            with self.assertRaises(RuntimeError):
                r.service_text()

    def test_generation_fence_counts_uncertain_only_once(self):
        r=self.sender
        log=self.log
        r.field=lambda n,k="ActiveState":{"FragmentPath":str(r.UNIT),"UnitFileState":"disabled"}.get(k,"inactive")
        r._member=Mock()
        r._sender=Mock()
        r._channel=Mock(side_effect=[dict(mode="SELF",epoch=8),
                         dict(mode="OFF",epoch=9,host_ready=False,outstanding=0)])
        @contextmanager
        def connection(login):
            log.append("db")
            yield Mock()
            log.append("commit")
        r.m1._local=connection
        stop=Mock(return_value=dict(mode="OFF",epoch=9,cancelled=7,unknown=1))
        r.Path=lambda p:SimpleNamespace(resolve=lambda:SimpleNamespace(parent=r.NEW))
        with patch.dict(sys.modules,m2_shutdown=SimpleNamespace(stop=stop,__file__="stop.py"),
                        m2_common=SimpleNamespace(__file__="common.py")):
            result=r.quiesce("rollback")
        self.assertEqual(self.log,["unit disable --now "+SENDER,"db","commit"])
        self.assertEqual((result["epoch"],result["cancelled"],result["uncertain"]),(9,7,1))
        stop.assert_called_once()

    def test_sender_web_boundary(self):
        web=self.sender.web("[Service]\nEnvironment=RUIYI_M1_ENABLED=1\n")
        self.assertIn("RUIYI_M2_ENABLED=1",web)
        with self.assertRaises(RuntimeError):
            self.sender.web("Environment=RUIYI_ALERT_MAX_MODE=SELF")


if __name__=="__main__":
    unittest.main()
