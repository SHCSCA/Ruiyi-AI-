"""Offline test of the collector's existing read grants and three-day SP roster."""
from dataclasses import astuple
from datetime import date, timedelta
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch
import re

from lx_collect_routes import Job, PATHS
from lx_contract import V3_VERSION, strict_loads
import v6_ad_routes as ads
import v6_focus as focus
import v6_focus_negative_roster as subject
from v6_metrics import InvalidEvidence, VERSION, bounds
from v6_release import manifest_hash
from v6_store import canonical, digest, scope_of


SHOP, SID, PROFILE = "GOTONOVO-US", 37, "320012345678999999"
TODAY = date(2026,12,21)
DAY = timedelta(days=1)
AT = bounds(TODAY)[0]+timedelta(hours=1)
NOW = AT+timedelta(minutes=5)
CID, GID, AD = "910000000000011", "920000000000012", "9500123456876543"
SECOND = "9007199254740995"
CHILD, SIBLING, FOREIGN = "B0QA000014", "B0QA000015", "B0ZZZZZZZZ"
V3 = VERSION+"+"+V3_VERSION


def identity(ep, day):
    job = Job(ep, SID, str(day), PROFILE)
    scope = dict(scope_of(job.path,job.filters),profile_id=PROFILE)
    return digest(str(ep)+str(day)), scope, digest(canonical(scope)), job.request(1000,1,0,None)


class Roster(TestCase):
    def setUp(self):
        self.enterContext(patch.object(focus, "active", return_value=True))
        self.enterContext(patch.object(focus, "independent", return_value=True))
        self.ctx = dict(store_id=SHOP,sid=SID,scope_id=focus.data_scope(SID),stage="preview",
                        release_id=focus.MIN_RELEASE+1,release_kind="focus",first=TODAY-3*DAY,
                        last=TODAY,closed_through=TODAY-DAY,published=AT+timedelta(minutes=1),
                        batches={TODAY-i*DAY:digest("p"+str(i)) for i in range(4)})
        self.ctx["manifest_sha256"] = manifest_hash("preview",SHOP,self.ctx["scope_id"],self.ctx["batches"])
        self.times = {48:AT,50:AT}
        self.config = {48:[(CID,None,None,None,"enabled")],50:[(CID,GID,AD,CHILD,"enabled")]}
        self.reports = {TODAY:[(CID,GID,AD,CHILD,True,True)]}
        self.sql = []
        self.bad_setting = self.bad_projection = self.truncated = self.bad_scope = False

    def execute(self, sql, args):
        self.sql.append(sql)
        allowed={"sys_batch","ods_response","ods_record","ods_record_resolved","sys_contract",
                 "dwd_ad_product_daily","focus_manifest"}
        self.assertTrue(set(re.findall(r"v6\.([a-z_]+)",sql)) <= allowed)
        self.assertNotIn("lx_source.",sql)
        if "SELECT b.endpoint,b.batch_id,b.scope" in sql:
            self.assertEqual(set(args[2]),{PATHS[48],PATHS[50]})
            self.assertEqual(args[3:],(self.ctx["published"],self.ctx["published"],PROFILE,PROFILE))
            records=[]
            for ep,items in self.config.items():
                bid,scope,sig,_=identity(ep,TODAY)
                records.append((PATHS[ep],bid,scope,sig,None,self.times[ep],V3,"response",
                                "captured" if items else "empty",1,len(items),len(items),True))
            return SimpleNamespace(fetchall=lambda:records)
        if "WITH chosen AS" in sql:
            records=[]
            for ep,items in self.config.items():
                bid,_,_,query=identity(ep,TODAY)
                n=len(items)
                records.append((bid,1,query,n,n,n,n,not self.bad_setting,self.times[ep]))
            return SimpleNamespace(fetchall=lambda:records)
        if sql == subject._SETTINGS:
            self.assertNotIn("AND a->>'asin'", sql)
            self.assertNotIn("lower(a->>'state')",sql)
            return [(identity(ep,TODAY)[0],1,n,len(items),self.times[ep],PROFILE,*entry,True)
                    for ep,items in self.config.items() for n,entry in enumerate(items,1)]
        if "FROM v6.sys_batch" in sql:
            self.assertEqual(args,(SHOP,SID,[PATHS[6]],TODAY,TODAY-2*DAY,self.ctx["published"],self.ctx["published"]))
            result=[]
            for day,entries in self.reports.items():
                if not TODAY-2*DAY<=day<=TODAY:
                    continue
                bid,scope,sig,_=identity(6,day)
                b=ads.Candidate(bid,PATHS[6],digest("bad") if self.bad_scope else sig,scope,SID,"USD",V3,AT,
                                "response","captured" if entries else "empty",True,len(entries),len(entries),1,False)
                result.append((*astuple(b),day,day))
            return result
        if "SELECT batch_id,page_no,request,total" in sql:
            return [(identity(6,d)[0],1,identity(6,d)[3],len(items),len(items),AT)
                    for d,items in self.reports.items() if identity(6,d)[0] in args[0]]
        if "SELECT p.bid,count(*)" in sql:
            selected={item["bid"] for item in strict_loads(args[0])}
            return [(identity(6,d)[0],len(items),not self.bad_projection)
                    for d,items in self.reports.items() if identity(6,d)[0] in selected]
        self.assertEqual(sql,subject._REPORTS)
        self.assertEqual(args[3:6],(SHOP,SID,PROFILE))
        result=[]
        for d,bid,sig in zip(*args[:3],strict=True):
            for cid,gid,ad,asin,active,ok in self.reports[d]:
                result.append((d,bid,sig,cid,gid,ad,asin,AT,active,ok))
        return result[:-1] if self.truncated else result

    def roster(self,now=NOW):
        return subject.roster(self,self.ctx,PROFILE,now)

    def test_real_selectors_return_only_verified_campaigns_and_stable_proofs(self):
        output=self.roster()
        self.assertEqual(set(output),{CID})
        self.assertRegex(output[CID],"^[a-f0-9]{64}$")
        self.assertEqual(output,self.roster(NOW+timedelta(minutes=4)))
        self.config[50].append((CID,GID,"9",SIBLING,"paused"))
        revised=self.roster()
        self.assertEqual(set(revised),{CID})
        self.assertNotEqual(revised[CID],output[CID])
        self.config[50].reverse()
        self.assertEqual(revised,self.roster())

    def test_any_paused_or_unknown_sibling_blocks_only_that_campaign(self):
        self.config[48].append((SECOND,None,None,None,"enabled"))
        self.config[50].append((SECOND,"13","14",CHILD,"enabled"))
        self.reports[TODAY].append((SECOND,"13","14",CHILD,True,True))
        for state in ("enabled","paused","archived"):
            for asin in (None,FOREIGN,"","B0QA000018"):
                self.config[50].append((CID,"31","32",asin,state))
                self.assertEqual(set(self.roster()),{SECOND})
                self.config[50].pop()

    def test_every_recent_source_can_veto_even_if_the_row_had_zero_traffic(self):
        for age in range(3):
            d=TODAY-age*DAY
            self.reports.setdefault(d,[]).append((CID,"21","22",FOREIGN,False,True))
            self.assertEqual(self.roster(),{})
            self.reports[d].pop()
        self.reports[TODAY-3*DAY]=[(CID,"21","22",FOREIGN,True,True)]
        self.assertEqual(set(self.roster()),{CID})

    def test_only_enabled_campaigns_with_a_verified_recent_ad_are_candidates(self):
        for state in (None,"paused","archived"):
            self.config[48]=[(CID,None,None,None,state)]
            self.assertEqual(self.roster(),{})
        self.config[48]=[(CID,None,None,None,"ENABLED")]
        self.reports={}
        self.assertEqual(self.roster(),{})
        self.reports={TODAY:[]}
        self.assertEqual(self.roster(),{})
        self.reports={TODAY-2*DAY:[(CID,GID,AD,CHILD,True,True)]}
        self.assertEqual(set(self.roster()),{CID})
        self.reports[TODAY-2*DAY]=[(CID,GID,AD,CHILD,True,False)]
        self.assertEqual(self.roster(),{})

    def test_stale_clock_missing_snapshot_or_bad_page_produces_no_jobs(self):
        self.assertEqual(self.roster(bounds(TODAY)[1]),{})
        self.assertFalse(self.sql)
        for ep in (48,50):
            self.times[ep]-=DAY
            self.assertEqual(self.roster(),{})
            self.times[ep]+=DAY
        self.bad_setting=True
        self.assertEqual(self.roster(),{})
        self.bad_setting=False
        del self.config[50]
        self.assertEqual(self.roster(),{})

    def test_bad_release_incomplete_report_or_projection_is_not_a_positive_proof(self):
        for key in ("truncated","bad_scope","bad_projection"):
            setattr(self,key,True)
            with self.assertRaises(InvalidEvidence):
                self.roster()
            setattr(self,key,False)
        self.ctx["manifest_sha256"]=digest("other")
        with self.assertRaises(InvalidEvidence):
            self.roster()
