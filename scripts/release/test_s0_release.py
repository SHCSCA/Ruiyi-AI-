"""Offline W19 controls. No real service, database, network, roster or vendor credentials."""
from hashlib import sha256
import io
import json
from pathlib import Path
import sys
from types import ModuleType
import unittest
from unittest.mock import MagicMock, Mock, patch
import zipfile

import control
import s0_diag as diag
import test_m11_units as units

PILOT=Path(__file__).resolve().parents[2]/"pilot"


def sha(text):
    return sha256(text.encode()).hexdigest()


class Bindings(unittest.TestCase):
    def setUp(self):
        # Reuse the in-memory systemd model with W19 paths and the real, reviewed new sources.
        u=self.fixture=units.ReleaseUnits()
        u.version=diag.TAG
        u.setUp()
        r=self.r=u.rollout
        h=self.h=u.host
        contents=self.data=u.contents
        old={}
        for name in diag.AFTER:
            contents[h.NEW/name]=(PILOT/name).read_text("utf8")
            if name in diag.BEFORE:
                contents[h.OLD/name]=contents[h.NEW/name] if name in diag.COMMON else "older "+name
                old[name]=sha(contents[h.OLD/name])
        contents[h.OLD/"release.json"]=json.dumps(dict(version=diag.PRIOR,files=old,commit=diag.PRIOR_COMMIT))
        contents[h.NEW/"release.json"]=json.dumps(dict(version=diag.TAG,files=diag.AFTER,base=diag.PRIOR_COMMIT))
        for name in (*u.m1.SERVICES,"rank"):
            u.metadata[u.backup(name)]=dict(mode=0o100600)
        pins=patch.multiple(diag,BEFORE=old,PRIOR_INDEX=sha(contents[h.OLD/"release.json"]))
        pins.start()
        self.addCleanup(pins.stop)
        self.assertIs(r.s0_diag,diag)
        h.CONFIG["diagnostic_signature"]="a"*64

    def test_two_way_rank_binding_and_no_manual_rank_call(self):
        self.r.before()
        self.r.activate()
        self.assertEqual(self.data[self.r.OVERRIDE],self.r._worker_text(self.h.NEW))
        self.r.restore()
        self.assertEqual(self.data[self.r.OVERRIDE],self.r._worker_text(self.h.OLD))
        self.assertEqual(self.fixture.fields[self.r.RANK+".service"]["WorkingDirectory"],str(self.h.OLD))
        for name in self.fixture.m1.SERVICES:
            self.assertEqual(self.fixture.fields[name]["WorkingDirectory"],str(self.h.OLD))
        self.assertFalse(any("ruiyi-w4" in str(c) for c in self.h.unit.call_args_list))
        self.h.owner.assert_not_called()

    def test_reject_script_manifest_tariff_and_roster_drift(self):
        for home,pins in ((self.h.OLD,diag.BEFORE),(self.h.NEW,diag.AFTER)):
            for name in (*pins,"release.json","v6_focus_members.private.json"):
                path=home/name
                with self.subTest(home=home,name=name),patch.dict(self.data,{path:self.data[path]+" "}):
                    if name=="release.json" and home==self.h.NEW:
                        self.data[path]=self.data[path].replace(diag.AFTER["w4_cache_job.py"],"a"*64)
                    with self.assertRaises(RuntimeError):
                        self.r.before()
        with patch.dict(self.fixture.metadata,{self.h.NEW/"w4_rank_diag.sql":dict(uid=1)}):
            with self.assertRaises(RuntimeError):
                self.r.before()
        with patch.dict(self.data,{self.h.SYSTEM/"w8-price":"drift"}),self.assertRaises(RuntimeError):
            self.r.before()
        self.h.unit.assert_not_called()

    def test_pre_drain_backup_guard_and_partial_restore(self):
        for name in (*self.fixture.m1.SERVICES,"rank"):
            path=self.fixture.backup(name)
            for source in ({path:dict(mode=0o100644)},{path:dict(uid=1)},{path:dict(target=self.h.NEW)}):
                with patch.dict(self.fixture.metadata,source),self.assertRaises(RuntimeError):
                    self.r.checkpoint()
            with patch.dict(self.data,{path:"tampered"}),self.assertRaises(RuntimeError):
                self.r.activate()
        self.h.unit.assert_not_called()
        n=self.fixture.m1.SERVICES[0]
        self.data[self.h.SYSTEM/n]=self.fixture.new[n]
        self.r.restore()
        self.assertEqual(self.data[self.h.SYSTEM/n],self.fixture.old[n])

    def test_prepared_requires_unmodified_alerting_and_domain_signature(self):
        r=self.r
        for name in ("m1_bootstrap.sql","m1_alerting.sql"):
            self.data[self.h.OLD/name]=self.data[self.h.NEW/name]=name
        size=dict(remaining_mib=100,tables=13,forced_rls=13)
        with (patch.object(r,"owner",MagicMock()),patch.object(r.m1,"_account",side_effect=lambda name:name),
              patch.object(r.m1,"_tables",return_value=size),patch.object(r.m1,"_stats",return_value={}),
              patch.object(r.m1,"_baseline",side_effect=[{"domains":4},{"domains":3}]),
              patch.object(diag,"provision",return_value={}) as ddl):
            with self.assertRaisesRegex(RuntimeError,"baseline drift"):
                r.prepare()
            self.assertEqual(ddl.call_count,1)
        self.h.unit.assert_not_called()

    def lanes(self):
        h=self.h
        h.RELEASES=h.NEW.parent
        h.SAFE="read-only"
        h.M1=h.M11=True
        h.PRIOR=diag.PRIOR
        h.PRIOR_COMMIT=diag.PRIOR_COMMIT
        h.PRIOR_LANE="ruiyi-w18"
        h.LANE="ruiyi-w19"
        h.SOCKET=type(h.NEW)("/run/ruiyi-w19/refresh.sock")
        for n in ("COLD","CYCLIC","HOURLY","JOB","OLDJOB","OLDREFRESH","OLDTODAY","OLDWEB",
                  "PORTS","REFRESH","REVIEWS","TODAY","WEB"):
            setattr(h,n,n)
        for n in ("cold_folder","confirm_site","folder","head","install","migrate","move_to",
                  "routed","socket_ready","warm"):
            setattr(h,n,Mock(return_value=True))
        h.event=lambda key,**values:dict(event=key,**values)
        h.CURRENT=Mock()
        h.CURRENT.resolve.return_value=h.NEW
        h.move_to.side_effect=lambda tag:setattr(h.CURRENT.resolve,"return_value",h.RELEASES/tag)
        h.STAGED=h.ETC/"stage"
        self.data[h.STAGED]=json.dumps(dict(index=sha(self.data[h.NEW/"release.json"]),units={}))
        c=MagicMock()
        c.SHARED=("shared",)
        c.ROLLBACK=h.ETC/"bindings"
        c.OLD_FILES=h.ETC/"files"
        self.data[c.ROLLBACK]=self.data[c.OLD_FILES]="{}"
        with patch.dict(sys.modules,host=h,m1_units=self.fixture.m1,m11_rollout=self.r,collectors=c):
            lane=units.load("lanes")
        lane.ensure=Mock()
        lane.focus_settings=Mock(return_value={"prior":"config"})
        lane.drain=Mock()
        lane.write=Mock()
        lane.ready=lambda name:name not in ("JOB.timer","TODAY.timer")
        lane.field=lambda *_:str(h.OLD)
        return lane

    def test_previous_socket_and_schedule_recovered_after_failed_cutover(self):
        self.r.activate()
        lane=self.lanes()
        self.h.CURRENT.resolve.return_value=self.h.RELEASES/self.h.SAFE
        with patch.object(lane.m1_units,"stop"),patch.object(lane,"protect") as fallback:
            receipt=lane.rollback_m1()
        self.assertEqual(receipt,dict(event="m1_rollback",release=diag.PRIOR,retained=True,https=True))
        fallback.assert_not_called()
        lane.socket_ready.assert_called_once_with(self.h.OLDREFRESH,type(self.h.NEW)("/run/ruiyi-w18/refresh.sock"))
        lane.collectors.restore.assert_called_once()
        self.assertEqual(self.data[self.r.OVERRIDE],self.r._worker_text(self.h.OLD))
        self.h.unit.assert_called_with("enable","--now",
            *[n+".timer" for n in (*lane.BASE,*lane.SHARED)],*lane.m1_units.TIMERS)

    def test_switch_cannot_drain_before_verified_recovery_snapshot(self):
        lane=self.lanes()
        lane.collectors.snapshot.side_effect=RuntimeError("snapshot failed")
        with patch.object(self.r,"_diagnostic") as audit,self.assertRaisesRegex(RuntimeError,"snapshot failed"):
            lane.switch()
        audit.assert_called_once()
        lane.drain.assert_not_called()
        self.h.unit.assert_not_called()
        lane.collectors.snapshot.side_effect=None
        events=[]
        lane.collectors.snapshot.side_effect=lambda x:events.append("snapshot")
        def interrupt(*args,**kwargs):
            events.append("drain")
            raise RuntimeError("drain failed")
        lane.drain.side_effect=interrupt
        with patch.object(lane,"protect",side_effect=lambda:events.append("protected")), \
                patch.object(self.r,"_diagnostic"),self.assertRaisesRegex(RuntimeError,"drain failed"):
            lane.switch()
        self.assertEqual(events,["snapshot","drain","protected"])


class Evidence(unittest.TestCase):
    def setUp(self):
        self.p=p=Mock()
        p.cfg=dict(certificate_sha256="b"*64,version=diag.TAG,december=False)
        p.m1=p.m11=True
        p.tag=diag.TAG
        p.base=diag.PRIOR_COMMIT
        p.out=Path("/evidence")
        self.index=dict(version=p.tag,base=p.base,receipts={"diag.json":"c"*64})
        self.result=dict(owner="postgres",force_rls=True,table=diag.TABLE,acl="ruiyi_pc_app:INSERT",
                         budget_bytes=diag.BUDGET,bytes=32768,signature="d"*64)
        self.records={"index.json":self.index,
                      "diag.json":dict(passed=True,result=dict(passed=True,diagnostic=self.result))}
        p.read=lambda n:self.records[n]
        self.c=control.Control(p)
        cert=ModuleType("m11_certificate")
        cert.configuration=Mock()
        cert.INDEX="index.json"
        for pin in (patch.dict(sys.modules,m11_certificate=cert),
                    patch.object(control,"digest",side_effect=lambda f:{"index.json":"b"*64,"diag.json":"c"*64}[f.name])):
            pin.start()
            self.addCleanup(pin.stop)

    def test_exact_fixture_pin_passed_to_remote_without_mutating_local_config(self):
        size,data=self.c.payload("switch").split(b"\n",1)
        self.assertEqual(int(size),len(data))
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            self.assertEqual(json.loads(z.read("settings.json"))["diagnostic_signature"],"d"*64)
            self.assertEqual(z.read("s0_diag.py"),Path(diag.__file__).read_bytes())
        self.assertNotIn("diagnostic_signature",self.p.cfg)

    def test_reject_unverified_diags_and_allow_recovery_without_table(self):
        for key,value in (("owner","ruiyi"),("signature","x"*64),("force_rls",False),
                          ("bytes",diag.BUDGET+1),("acl","extra"),("table","unknown")):
            with self.subTest(key=key),patch.dict(self.result,{key:value}),self.assertRaises(RuntimeError):
                self.c.payload("switch")
        self.index["receipts"]["diag.json"]="0"*64
        with self.assertRaisesRegex(RuntimeError,"evidence drift"):
            self.c.payload("state")
        self.c.payload("rollback_m1")
        self.c.payload("protect")


class Catalog(unittest.TestCase):
    def test_insert_only_owner_and_isolated_size_cap(self):
        good=[(True,"INSERT",True,False)]
        for flags,grants,ok in [((True,)*8+(diag.BUDGET,),good,True),
                                ((True,)*8+(diag.BUDGET+1,),good,False),
                                ((True,)*8+(123,),good*2,False),
                                ((True,)*8+(123,),[(True,"INSERT",True,True)],False),
                                ((True,)*8+(123,),[(True,"SELECT",True,False)],False)]+[
                ((True,)*i+(False,)+(True,)*(7-i)+(123,),good,False) for i in range(8)]:
            db=MagicMock()
            db.execute.return_value.fetchone.return_value=flags
            db.execute.return_value.fetchall.return_value=grants
            if ok:
                self.assertEqual(diag._permissions(db),diag.BUDGET)
            else:
                with self.assertRaises(RuntimeError):
                    diag._permissions(db)

    def test_no_ddl_on_mismatched_or_existing_objects(self):
        for pair in ((True,False),(False,True),(True,True),(False,False)):
            db=Mock()
            db.execute.return_value.fetchone.return_value=pair
            root=Path(diag.TAG)
            with (patch.object(diag,"_asset",return_value=b"reviewed"),patch.object(diag,"_parents",return_value="ruiyi"),
                  patch.object(diag,"checked",return_value={})):
                if pair[0]!=pair[1]:
                    with self.assertRaises(RuntimeError):
                        diag.provision(db,root,"fixture")
                else:
                    diag.provision(db,root,"fixture")
            self.assertEqual(db.execute.call_count,1 if any(pair) else 2)
            if not any(pair):
                db.execute.assert_called_with("reviewed")

    def test_catalog_hash_must_match_isolated_fixture(self):
        for owner,pin in (("postgres","a"*64),("ruiyi","b"*64)):
            with (patch.object(diag,"verify",return_value=dict(owner=owner,signature=pin)),
                  self.assertRaisesRegex(RuntimeError,"catalog mismatch")):
                diag.checked(Mock(),"a"*64)

    def test_unchanged_script_and_trigger_body_digests(self):
        for n,pin in diag.AFTER.items():
            with self.subTest(name=n):
                text=(PILOT/n).read_text("utf8")
                self.assertEqual(sha(text),pin)
                if n.endswith(".sql"):
                    self.assertEqual(sha(text.split("$limit$")[1]),diag.LIMIT_BODY)


if __name__=="__main__":
    unittest.main()
