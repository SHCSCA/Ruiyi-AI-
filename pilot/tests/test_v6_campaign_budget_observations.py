"""Campaign day snapshots. Synthetic data only; rollback-only local PG optional."""
from dataclasses import replace
from datetime import date, timedelta
from types import SimpleNamespace
import os
from unittest import TestCase
from unittest.mock import patch

from fastapi import HTTPException

from lx_collect_routes import PATHS
import v6_campaign_budget_observations as hourly
import v6_campaigns as campaigns
import v6_focus as focus
import v6_focus_settings as settings
from v6_metrics import InvalidEvidence, bounds
from v6_queue import Task
from v6_release import manifest_hash
from v6_store import canonical, connect, digest, scope_of
from test_v6_focus_schema import _target
from test_v6_focus_settings import SHOP,SID,PROFILE,SCOPE,CHILD,PARENT,FOREIGN,CID,GID,RELEASE


DAY = date(2026,12,21)
HOUR = timedelta(hours=1)
SECOND = timedelta(seconds=1)


def campaign(**extra):
    return dict(dict(profile_id=int(PROFILE), campaign_id=int(CID), daily_budget="17.0001",
                     state="enabled", serving_status="ELIGIBLE", bidding={"strategy":"manual"}), **extra)


def ad(asin=CHILD, **extra):
    return dict(dict(profile_id=PROFILE,campaign_id=CID,ad_group_id=GID,ad_id=71,asin=asin,
                     sku="not public",state="enabled"),**extra)


class Observations(TestCase):
    def setUp(self):
        self.enterContext(patch.object(focus,"independent",return_value=True))
        self.enterContext(patch.object(focus,"active",return_value=True))
        self.enterContext(patch.object(settings,"bound",return_value=SCOPE))
        self.enterContext(patch.object(settings,"_members",side_effect=self.members))
        self.info=SimpleNamespace(dbname=settings.DATABASE)
        self.start()

    def start(self,day=DAY,published=None):
        self.day=day
        self.lo,self.hi=bounds(day)
        self.ctx=dict(store_id=SHOP,scope_id=focus.data_scope(SID),sid=SID,stage="preview",
                      first=day,last=day,published=published or self.hi-SECOND,release_id=RELEASE,
                      release_kind="focus",batches={day:digest("published")})
        self.ctx["manifest_sha256"]=manifest_hash("preview",SHOP,self.ctx["scope_id"],self.ctx["batches"])
        self.q=campaigns.Options(store_id=SHOP,profile_id=PROFILE,campaign_id=CID,release_id=RELEASE,
            ad_type="SP",parent_asin=PARENT,child_asin=CHILD,start_date=day,end_date=day)
        self.headers=[]
        self.pages=[]
        self.calls=[]

    def members(self,db,ctx,q,start,end):
        self.assertEqual((start,end),(self.day,self.day))
        return {(self.day,c):p for p in focus.PARENTS for c in focus.members(p)
                if q.category=="ALL" and campaigns._matches(q,c,p)},{}

    def add(self,hour,ep,records=None,seconds=3):
        if records is None:
            records=[campaign()] if ep==48 else [ad()]
        path=PATHS[ep]
        meta=dict(scope_of(path,{"sid":SID}),profile_id=PROFILE)
        scope_id=digest(canonical(meta))
        slot=self.lo+hour*HOUR+seconds*SECOND
        task=Task(SHOP,path,scope_id,self.day,"intraday",slot)
        bid=digest(task.task_key+str(len(self.headers)))
        at=slot+timedelta(minutes=8 if ep==48 else 9,microseconds=777)
        pages=[]
        # One row per page to distinguish the activity's actual page clock
        # from the last page of a valid, approved receipt.
        for i,row in enumerate(records,1):
            out=[[1,canonical(row)]] if str(row.get("campaign_id"))==CID else None
            pages.append([bid,i,dict(sid=SID,offset=i-1,length=1),1,len(records),1,1,
                          str(row["profile_id"])==PROFILE,at+(i-1)*SECOND,out])
        end=pages[-1][-2]
        header=[slot,path,scope_id,task.task_key,bid,end+2*SECOND,meta,end,end+SECOND,
                "ad-current",len(pages),len(records),True]
        self.headers.append(header)
        self.pages.extend(pages)
        return header,pages

    def pair(self,hour=0,amounts=None,products=None):
        return self.add(hour,48,amounts),self.add(hour,50,products)

    def execute(self,sql,args):
        self.calls.append(sql)
        if sql==hourly._HEADERS:
            self.assertEqual(args["day"],self.day)
            self.assertEqual((args["store"],args["sid"]),(SHOP,SID))
            return [h for h in self.headers if h[5]<=args["cutoff"] and h[2] in args["scopes"]]
        self.assertEqual(sql,hourly._PAGES)
        self.assertEqual((args["campaign"],args["profile"]),(CID,PROFILE))
        return [p for p in self.pages if p[0] in args["batches"]]

    def read(self,**kwargs):
        return hourly.read(self,self.ctx,SCOPE,replace(self.q,**kwargs),self.day)

    def test_batch_query_day_membership_page_clocks_and_original_decimal(self):
        for h in reversed(range(24)):
            self.pair(h,[campaign(daily_budget="1.0001" if h==2 else "19.93"),
                         campaign(campaign_id=9371)], [ad(),ad(ad_id=72,state="archived")])
        data=self.read()
        self.assertEqual(self.calls,[hourly._HEADERS,hourly._PAGES])
        self.assertEqual(data["status"],"ready")
        self.assertEqual(len(data["observations"]),24)
        self.assertEqual(data["observations"][2],dict(observed_at="2026-12-21T02:08:03.000777-08:00",
            roster_at="2026-12-21T02:09:04.000777-08:00",daily_budget="1.0001"))
        self.assertNotRegex(str(data),r"not public|9371|profile_id|ad_group|slot|sku|asin")
        self.assertEqual(data,self.read())
        self.assertRegex(data["evidence_id"],r"^[0-9a-f]{64}$")
        self.assertNotEqual(data["evidence_id"],self.read(window=14)["evidence_id"])
        self.pages[0][-1][0][1]=canonical(campaign(daily_budget="5"))
        self.assertNotEqual(data["evidence_id"],self.read()["evidence_id"])

    def test_each_slot_needs_a_complete_pair_including_archived_siblings(self):
        self.pair(0)
        self.pair(1,products=[ad(),ad(FOREIGN,ad_id=72,state="archived")])
        self.pair(2,products=[ad(),ad(ad_id=73,asin=None)])
        self.pair(3,products=[ad(),ad()])
        self.pair(4,amounts=[campaign(),campaign()])
        self.pair(5,products=[ad(next(x for x in focus.CHILDREN if x!=CHILD))])
        self.pair(6,amounts=[campaign(daily_budget=None)])
        self.pair(7,amounts=[campaign(daily_budget="-5")])
        self.pair(8,amounts=[campaign(campaignId=4)])
        self.pair(9,products=[ad(sid=4)])
        self.pair(10,products=[ad(currency_code="CAD")])
        self.pair(11,amounts=[campaign(daily_budget=0)])
        self.pair(12,products=[ad(profileId=196)])
        self.pair(13,products=[ad(sponsored_type="sd")])
        result=self.read()
        self.assertEqual(result["status"],"partial")
        self.assertEqual([r["daily_budget"] for r in result["observations"]],["17.0001","0"])
        self.assertEqual(self.read(category="shower")["status"],"unavailable")

    def test_slots_cannot_fill_another_slot_or_hide_duplicate_entries(self):
        self.add(0,48)
        self.add(1,50)
        self.add(2,48)
        self.add(2,50,seconds=4)
        self.pair(3)
        self.add(3,50)
        self.add(4,48,seconds=3599)
        self.add(4,50,seconds=3599)
        self.pair(5)
        self.headers[-1][3]=self.headers[-2][3]
        self.pair(6)
        self.headers[-1][6]["zone"]="UTC"
        self.pair(7)
        self.headers[-1][-1]=False
        self.pair(8)
        self.pages[-1][2]["offset"]=999
        self.pair(9)
        self.pages[-1][5]=0
        self.pair(10)
        self.headers[-1][8]+=HOUR
        self.pair(11)
        self.pages[-1][-2]-=HOUR
        self.assertEqual(self.read(),dict(status="unavailable",observations=[],evidence_id=None))

    def test_repeated_and_missing_pacific_hours_are_not_naive_clock_hours(self):
        for day,n in ((date(2026,3,8),23),(date(2026,11,1),25)):
            self.start(day)
            for hour in range(n):
                self.pair(hour)
            result=self.read()
            self.assertEqual(result["status"],"ready")
            clocks=[v["observed_at"][11:] for v in result["observations"]]
            self.assertEqual(len(set(clocks)),n)
            if n==25:
                self.assertEqual(clocks[1:3],["01:08:03.000777-07:00","01:08:03.000777-08:00"])
            else:
                self.assertTrue(all(not t.startswith("02:") for t in clocks))

    def test_receipts_after_publish_and_current_hour(self):
        self.pair(0)
        self.pair(1)
        self.ctx["published"]=self.headers[1][5]
        self.assertEqual(self.read()["status"],"ready")
        self.ctx["published"]-=timedelta(microseconds=1)
        self.assertEqual(self.read()["status"],"unavailable")
        self.ctx["published"]=self.headers[3][5]-timedelta(microseconds=1)
        self.assertEqual(self.read()["status"],"partial")
        self.assertEqual(len(self.read()["observations"]),1)

    def test_invalid_store_profile_date_or_publication_cannot_reach_captures(self):
        for kw in (dict(profile_id="18"),dict(ad_type="SB"),dict(campaign_id=PROFILE),
                   dict(ad_group_id=GID),dict(child_asin=FOREIGN),dict(release_id=RELEASE+1)):
            with self.assertRaises((InvalidEvidence,HTTPException)):
                self.read(**kw)
        self.ctx["manifest_sha256"]=digest("changed")
        with self.assertRaises(InvalidEvidence):
            self.read()
        self.assertEqual(self.calls,[])

    def test_isolated_pg_paired_receipts_and_reuse(self):
        dsn=os.getenv("RUIYI_V6_INTEGRATION_DSN")
        if not dsn:
            self.skipTest("requires a disposable test PostgreSQL database")
        name=_target(dsn)
        self.pair(0,products=[ad(),ad(ad_id=72,state="archived")])
        self.pair(1,products=[ad(),ad(ad_id=72,state="archived")])
        self.ctx["published"]=self.lo+HOUR+timedelta(minutes=40)
        expected=self.read()
        first_roster=self.headers[1][4]
        second_roster=self.headers[3][4]
        with connect(dsn) as db,db.transaction(force_rollback=True),patch.object(settings,"DATABASE",name):
            self.assertEqual(db.execute("SELECT current_database(),to_regnamespace('v6')").fetchone(),(name,None))
            db.execute("""CREATE SCHEMA v6;
                CREATE TABLE v6.sys_capture_checkpoint(store_id text,task_key text,report_date date,
                  endpoint text,phase text,status text,slot timestamptz,completed_at timestamptz,
                  scope_id text,last_batch text,lease_id uuid,last_error text,page_no integer,
                  next_offset bigint,expected_rows bigint);
                CREATE TABLE v6.sys_batch(batch_id text,store_id text,sid bigint,scope_id text,
                  scope jsonb,endpoint text,source_kind text,currency text,first_day date,last_day date,
                  contract_version text,page_count integer,expected_rows bigint,received_rows bigint,
                  state text,issues jsonb,received_at timestamptz,verified_at timestamptz);
                CREATE TABLE v6.ods_response(batch_id text,page_no integer,request jsonb,row_count bigint,
                  total bigint,observed_at timestamptz);
                CREATE TABLE v6.ods_record(batch_id text,page_no integer,row_no integer,raw_payload jsonb)""")
            for slot,path,scope_id,key,bid,completed,scope,last,verified,version,pages,n,_ in self.headers:
                db.execute("""INSERT INTO v6.sys_capture_checkpoint VALUES
                    (%s,%s,%s,%s,'intraday','captured',%s,%s,%s,%s,NULL,NULL,%s,%s,%s)""",
                    (SHOP,key,DAY,path,slot,completed,scope_id,bid,pages,n,n))
                db.execute("""INSERT INTO v6.sys_batch VALUES
                    (%s,%s,%s,%s,%s::jsonb,%s,'response','USD',%s,%s,%s,%s,%s,%s,'captured',
                     '{"blocking":[]}'::jsonb,%s,%s)""",
                    (bid,SHOP,SID,scope_id,canonical(scope),path,DAY,DAY,version,pages,n,n,last,verified))
            for bid,no,query,n,total,_,_,_,at,records in self.pages:
                db.execute("INSERT INTO v6.ods_response VALUES (%s,%s,%s::jsonb,%s,%s,%s)",
                           (bid,no,canonical(query),n,total,at))
                for ordinal,payload in records:
                    db.execute("INSERT INTO v6.ods_record VALUES (%s,%s,%s,%s::jsonb)",
                               (bid,no,ordinal,payload))

            def read():
                return hourly.read(db,self.ctx,SCOPE,self.q,DAY)

            result=read()
            self.assertEqual(result["status"],"ready")
            self.assertEqual(result["observations"],expected["observations"])
            with db.transaction(force_rollback=True):
                db.execute("""UPDATE v6.ods_record SET raw_payload=raw_payload||%s::jsonb
                              WHERE batch_id=%s AND page_no=2""",(canonical({"asin":FOREIGN}),first_roster))
                reduced=read()
                self.assertEqual(reduced["status"],"partial")
                self.assertEqual(reduced["observations"],expected["observations"][1:])
            with db.transaction(force_rollback=True):
                db.execute("UPDATE v6.sys_capture_checkpoint SET completed_at=%s WHERE last_batch=%s",
                           (self.ctx["published"]+timedelta(microseconds=1),second_roster))
                self.assertEqual(read()["observations"],expected["observations"][:1])
            with db.transaction(force_rollback=True):
                db.execute("UPDATE v6.sys_batch SET expected_rows=99 WHERE endpoint=%s",(PATHS[48],))
                self.assertEqual(read()["status"],"unavailable")
            # Verify the reader resolves logical rows but retains the
            # OBSERVATION's page clock, not the earlier owner's.
            db.execute("""CREATE TABLE v6.ods_setting_reference(batch_id text,owner_id text);
                CREATE VIEW v6.ods_record_resolved AS
                SELECT * FROM v6.ods_record UNION ALL
                SELECT s.batch_id,o.page_no,o.row_no,o.raw_payload
                FROM v6.ods_record o JOIN v6.ods_setting_reference s ON s.owner_id=o.batch_id""")
            db.execute("DELETE FROM v6.ods_record WHERE batch_id=%s",(second_roster,))
            db.execute("INSERT INTO v6.ods_setting_reference VALUES (%s,%s)",(second_roster,first_roster))
            self.assertEqual(read(),result)
            db.execute("DELETE FROM v6.ods_response WHERE batch_id=%s AND page_no=2",(second_roster,))
            self.assertEqual(read()["observations"],expected["observations"][:1])
