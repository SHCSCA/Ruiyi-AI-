"""Full synthetic single-product approval, including the real database read path."""
from datetime import timedelta
import os
from unittest import TestCase
from unittest.mock import patch

import test_v6_focus_schema as demo
import test_v6_focus_openapi as wire
import v6_focus_recheck as automatic
import v6_focus_recheck_schema as checks
import v6_manual_review_schema as review
import v6_manual_release_schema as views
import v6_manual_review_worker as worker
import v6_manual_review_store as store
import v6_focus_release as publication
from v6_metrics import InvalidEvidence,PT
from v6_store import canonical,connect,digest
from v6_release import manifest_hash,days

DAY=timedelta(days=1)


class ManualRound(TestCase):
    def setUp(self):
        dsn=os.getenv('RUIYI_V6_INTEGRATION_DSN')
        if not dsn:self.skipTest('requires disposable local PostgreSQL')
        demo._target(dsn)
        db=self.db=self.enterContext(connect(dsn))
        self.enterContext(db.transaction(force_rollback=True))
        now=store._time(db)
        today=now.astimezone(PT).date()
        self.day=today-100*DAY
        new=self.day+DAY
        midnight=demo.bounds(new)[0]
        self.enterContext(patch.multiple(demo,OLD=self.day,NEW=new,OLD_AT=midnight+demo.SECOND,
                                         NEW_AT=midnight+timedelta(minutes=3)))
        self.enterContext(patch.multiple(publication,FIRST=self.day,EFFECTIVE=new))
        demo._fixtures(db)
        db.execute(f"""ALTER TABLE lx_source.receipt ADD COLUMN object_name text,ADD COLUMN byte_sha256 text,
                 ADD COLUMN content bytea,ADD COLUMN received_at timestamptz DEFAULT clock_timestamp();
                 ALTER TABLE lx_source.receipt ADD CONSTRAINT receipt_origin_check CHECK ({review.ORIGIN_CHECK});
                 CREATE TABLE v6.sys_accounts (username text PRIMARY KEY,active boolean,role text);
                 INSERT INTO v6.sys_accounts VALUES('admin',true,'admin')""")
        demo.schema.install(db)
        demo.FocusSchema()._populate(db)
        checks.install(db,role=None)
        review.install(db,role=None)
        views.install(db,role=None)
        mapping={day:digest("seed"+str(day)) for day in days(self.day,today)}
        mapping[self.day]=demo.ARCHIVE
        db.execute("""INSERT INTO v6.focus_manifest
              (store_id,sid,scope_id,legacy_release_id,first_day,effective_day,last_day,
               product_received_at,batches,manifest_sha256) VALUES
              (%s,%s,%s,%s,%s,%s,%s,%s,%s::jsonb,%s)""",
            (demo.STORE,demo.SID,demo.SCOPE,demo.ANCHOR_ID,self.day,new,today,now,
             canonical({str(d):k for d,k in mapping.items()}),manifest_hash('preview',demo.STORE,demo.SCOPE,mapping)))
        self.scope=(demo.STORE,demo.SID,"4321")
        self.ctx=publication.head(db,dict(store_id=demo.STORE,sid=demo.SID,stage="preview"))

    def test_only_approved_child_can_replace_its_values(self):
        self.exercise(False)

    def test_only_approved_family_can_replace_its_values(self):
        self.exercise(True)

    def exercise(self,family):
        db,ctx,day=self.db,self.ctx,self.day
        chosen=demo.PAIRS[0]
        k=dict(parent=chosen[0] if family else None,child=None if family else chosen[1])
        created=store.create(db,ctx,"admin",**k,first=day,last=day)
        key=created["job_id"]
        request=worker._next(db,ctx)
        before=automatic._rows(db,ctx,day)
        params=wire.api.manual_query(demo.SID,day,**k)
        selected=store.members(request)
        doc=wire.document()
        rows=[r for r in doc["data"]["list"] if r["asins"][0]["asin"] in selected]
        for row in rows:
            row["sids"]=[demo.SID]
            for keyname in ("asins","parent_asins","price_list"):
                for x in row[keyname]:
                    if "sid" in x:x["sid"]=demo.SID
        raw=canonical(dict(code=0,data=dict(list=rows,total=len(rows)))).encode()
        worker._save_day(db,self.scope,ctx,request,day,store._time(db),params,raw)
        db.execute("SET CONSTRAINTS ALL IMMEDIATE")
        self.assertEqual(worker._seal(db,request),"preview")
        visible=store.get(db,ctx,"admin",key)
        self.assertEqual(set(change["child_asin"] for change in visible["changes"]),selected)
        self.assertEqual(publication.head(db,ctx),ctx)
        store.confirm(db,ctx,"admin",key,visible["token"])
        self.assertEqual(publication.head(db,ctx),ctx)
        approved=worker._next(db,ctx)
        self.assertEqual(approved["state"],"confirmed")
        with self.assertRaisesRegex(InvalidEvidence,"forced"),db.transaction(),patch.object(
                publication,"_verify_dates",side_effect=InvalidEvidence("forced")):
            worker._publish(db,self.scope,ctx,approved)
        self.assertEqual(publication.head(db,ctx),ctx)
        self.assertEqual(store.get(db,ctx,"admin",key)["state"],"confirmed")
        version=worker._publish(db,self.scope,ctx,approved)
        revised=publication.head(db,ctx)
        self.assertEqual(revised["release_id"],version)
        self.assertEqual(store.get(db,revised,"admin",key)["state"],"applied")
        self.assertEqual(automatic._rows(db,ctx,day),before)
        after=automatic._rows(db,revised,day)
        self.assertEqual(set(worker.compare(before,after)),selected)
        self.assertEqual(len(after),28)
        self.assertEqual([d for d,bid in revised["batches"].items() if ctx["batches"][d]!=bid],[day])
        self.assertTrue(all(a==b for a,b in zip(before,after) if a["child_asin"] not in selected))
