"""A partial automatic run against real, rollback-only PostgreSQL tables.

The provider returns a 27-row D+14 first. D+1 and D+30 are unchanged. The oldest
day starts on the legacy side of the cutover; the remaining days use real
28-child origins. No server credentials or HTTP client are loaded.
"""
from contextlib import nullcontext
from datetime import timedelta
from decimal import Decimal
import json
import os
from unittest import TestCase
from unittest.mock import patch

import test_v6_focus_recheck as sample
import test_v6_focus_schema as demo
import v6_focus_recheck as r
import v6_focus_recheck_schema as ledger
from v6_metrics import PT, PERFORMANCE, bounds
from v6_release import days, manifest_hash
from v6_store import canonical, connect, digest


DAY=timedelta(days=1)
AGES=(3,8,15,30,60)
SCOPE=(demo.STORE,demo.SID,"4321")


def packet(spend,*,short=False):
    doc=json.loads(sample.document())
    for row in doc["data"]["list"]:
        row.update(amount=str(100*spend),spend=str(spend),ads_sp_cost=str(spend),
                   ad_sales_amount=str(5*spend),ads_sp_sales=str(5*spend),
                   acos="0.2000",tacos="0.0100",roas="5.00")
    if short:
        doc["data"]["list"].pop()
    return canonical(doc).encode()


class RecheckRetryPG(TestCase):
    def setUp(self):
        dsn=os.getenv("RUIYI_V6_INTEGRATION_DSN")
        if not dsn:
            self.skipTest("requires an empty local disposable test_* PostgreSQL database")
        name=demo._target(dsn)
        db=self.db=self.enterContext(connect(dsn))
        empty="SELECT current_database(),to_regnamespace('v6'),to_regnamespace('lx_source')"
        self.assertEqual(db.execute(empty).fetchone(),(name,None,None))
        self.addCleanup(lambda:self.assertEqual(db.execute(empty).fetchone(),(name,None,None)))
        # The outer transaction disposes of fixtures. Each real per-date
        # transaction in run() releases its own savepoint before the next RPC.
        self.enterContext(db.transaction(force_rollback=True))
        db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
        now=r.cap._clock(db)
        today=self.today=now.astimezone(PT).date()
        first=today-60*DAY
        stamp=bounds(first)[1]+demo.SECOND
        self.enterContext(patch.multiple(demo,OLD=first,OLD_AT=stamp))
        self.enterContext(patch.multiple(r.publication,FIRST=first,EFFECTIVE=first+DAY))
        demo._fixtures(db)
        db.execute("""ALTER TABLE lx_source.receipt ADD COLUMN object_name text,
              ADD COLUMN content bytea, ADD COLUMN byte_sha256 text,
              ADD COLUMN received_at timestamptz DEFAULT clock_timestamp()""")
        demo.schema.install(db)
        ledger.install(db,role=None)
        self.legacy=dict(store_id=demo.STORE,sid=demo.SID,stage="preview",release_id=demo.ANCHOR_ID,
                         published=stamp,batches={first:demo.ARCHIVE})
        db.execute("""INSERT INTO v6.focus_origin
          (store_id,sid,scope_id,batch_id,report_date,legacy_release_id,legacy_scope,received_at)
          VALUES(%s,%s,%s,%s,%s,%s,%s,%s)""",
          (demo.STORE,demo.SID,demo.SCOPE,demo.ARCHIVE,first,demo.ANCHOR_ID,demo.LEGACY,stamp))
        mapping={first:demo.ARCHIVE}
        seed=packet(1)
        for day in days(first+DAY,today):
            at=now if day==today else bounds(day)[1]
            attrs=r.cap._attrs(SCOPE,day,self.legacy,at,None,origin=r.cap.OPENAPI_ORIGIN)
            key,added=r.cap.receipt(db,demo.STORE,r.cap.OPENAPI_ORIGIN,PERFORMANCE,at,seed,attrs)
            self.assertTrue(added)
            _,rows=r.api.decode(SCOPE,day,r.api.query(demo.SID,day),seed)
            r.publication._store_rows(db,SCOPE,day,key,demo.SCOPE,at,rows)
            mapping[day]=key
        db.execute("""INSERT INTO v6.focus_manifest
            (store_id,sid,scope_id,legacy_release_id,first_day,effective_day,last_day,
             product_received_at,batches,manifest_sha256)
            VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s::jsonb,%s)""",
            (demo.STORE,demo.SID,demo.SCOPE,demo.ANCHOR_ID,first,first+DAY,today,now,
             canonical({str(day):key for day,key in mapping.items()}),
             manifest_hash("preview",demo.STORE,demo.SCOPE,mapping)))
        self.original=r.publication.head(db,self.legacy)
        self.today_rows=r._rows(db,self.original,today)
        self.requests=[]
        self.enterContext(patch.object(r.focus,"independent",return_value=False))
        self.enterContext(patch.object(r,"_capacity"))
        self.enterContext(patch.multiple(r.cap,_service=lambda db:None,_capacity=lambda db:None,
                                        _context=lambda *args:self.legacy,snapshot=lambda db:db.transaction()))
        self.enterContext(patch.object(r.job,"bound",return_value=SCOPE))
        self.enterContext(patch.multiple(r.job._Round,ready=lambda self:None,_before_rpc=lambda self:None,
                                        _clock=lambda window:r.cap._clock(window.db)))
        self.enterContext(patch.object(r.primary,"session",return_value=nullcontext()))
        self.enterContext(patch.object(r.primary,"current_primary",return_value=self))

    def read(self,sid,day,children,guard):
        self.assertEqual((sid,children),(demo.SID,sorted(r.focus.CHILDREN)))
        age=(self.today-day).days
        self.assertIn(age,r.CHECKPOINTS)
        guard()
        self.requests.append(age)
        short=age==r.CHECKPOINTS[-3] and self.requests.count(age)==1
        return r.api.query(sid,day),packet(1 if age==30 else age,short=short)

    def check_ledger(self,ages):
        db=self.db
        before=self.original
        rows=db.execute("""SELECT report_date,checkpoint,prior_release_id,release_id,
                       prior_batch_id,batch_id,source_sha256,changes
                   FROM v6.focus_recheck WHERE store_id=%s AND scope_id=%s AND run_day=%s
                   ORDER BY checked_at,release_id""",(demo.STORE,demo.SCOPE,self.today)).fetchall()
        self.assertEqual([v[1] for v in rows],ages)
        for day,age,old_id,new_id,old_batch,batch,sha,changes in rows:
            self.assertEqual(day,self.today-age*DAY)
            self.assertEqual((old_id,old_batch),(before["release_id"],before["batches"][day]))
            current=r.publication.head(db,self.legacy,new_id)
            self.assertEqual(current["product_received_at"],self.original["product_received_at"])
            self.assertEqual(current["batches"][day],batch)
            self.assertEqual([d for d,v in current["batches"].items() if before["batches"][d]!=v],
                             [] if age==30 else [day])
            expected=1 if age==30 else age
            self.assertEqual(sha,digest(packet(expected)))
            if age==30:
                self.assertEqual((new_id,batch,changes),(old_id,old_batch,{}))
            else:
                self.assertGreater(new_id,old_id)
                self.assertEqual(changes.keys(),r.focus.CHILDREN)
                self.assertTrue(all("spend" in fields for fields in changes.values()))
                self.assertEqual(db.execute("""SELECT content FROM lx_source.receipt
                           WHERE store_id=%s AND receipt_id=%s""",(demo.STORE,batch)).fetchone(),
                                 (packet(expected),))
            products=r._rows(db,current,day)
            self.assertEqual(len(products),28)
            self.assertEqual({p["child_asin"] for p in products},r.focus.CHILDREN)
            self.assertEqual({(p["amount"],p["spend"],p["ads_sp_cost"],p["ad_sales_amount"],
                               p["acos"],p["tacos"],p["roas"]) for p in products},
                             {(100*expected,expected,expected,5*expected,Decimal(".20"),Decimal(".01"),5)})
            before=current
        self.assertEqual(before,r.publication.head(db,self.legacy))
        self.assertEqual(r._rows(db,before,self.today),self.today_rows)
        self.assertEqual(r.publication.head(db,self.legacy,self.original["release_id"]),self.original)
        edits=sum(age!=30 for age in ages)
        self.assertEqual(db.execute("""SELECT (SELECT count(*) FROM v6.focus_manifest),
               (SELECT count(*) FROM lx_source.receipt), (SELECT count(*) FROM v6.focus_origin),
               (SELECT count(*) FROM v6.focus_item)""").fetchone(),
               (1+edits,60+edits,61+edits,28*(60+edits)))
        return before

    def test_partial_then_recheck_does_not_write_unchanged_days(self):
        day=self.today-14*DAY
        scheduled=[*range(1,15),30,60]
        changed=[*range(2,14),60]
        first=r.run(self.db)
        self.assertEqual(self.requests,scheduled)
        self.assertEqual(first["status"],"partial")
        self.assertEqual([item["day"] for item in first["days"]],
                         [str(self.today-age*DAY) for age in scheduled if age!=14])
        self.assertEqual(first["pending"],[str(day)])
        self.assertEqual([(v["day"],v["reason"]) for v in first["failures"]],
                         [(str(day),"incomplete_focus_products")])
        partial=self.check_ledger(changed)
        self.assertEqual(partial["batches"][day],self.original["batches"][day])
        self.assertEqual(r._rows(self.db,partial,day),r._rows(self.db,self.original,day))
        # Unchanged days remain read-only, so an explicit new invocation
        # verifies them again, without any duplicate ledger rows.
        self.assertEqual(r._plan(self.db,SCOPE,self.today,None)[2],
                         {self.today-k*DAY:k for k in (1,14,30)})

        second=r.run(self.db)
        self.assertEqual(self.requests,[*scheduled,1,14,30])
        self.assertEqual(second["status"],"revised")
        self.assertEqual([v["day"] for v in second["days"] if v["revised"]],[str(day)])
        final=self.check_ledger([*changed,14])
        self.assertEqual([d for d,k in final["batches"].items() if partial["batches"][d]!=k],[day])
        self.assertEqual(r.publication.head(self.db,self.legacy,partial["release_id"]),partial)

        third=r.run(self.db)
        self.assertEqual((third["status"],third["rows"]),("reviewed",56))
        self.assertEqual(self.requests,[*scheduled,1,14,30,1,30])
        self.assertEqual(self.check_ledger([*changed,14]),final)
