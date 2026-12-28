"""Replaying exact independent ad bytes across reviewed product revisions."""
from datetime import timedelta
from decimal import Decimal
import os
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

import test_v6_focus_sp_receipt as sp
import test_v6_group_archive as groups
import v6_focus as focus
import v6_focus_ad_lineage as lineage
import v6_group_sources as sources
from v6_metrics import InvalidEvidence
from v6_release import manifest_hash
from v6_store import connect, digest


LATEST = digest("new-product-observation")


def changed(ctx,day,at):
    ctx["batches"]={**ctx["batches"],day:LATEST}
    ctx.update(release_id=focus.MIN_RELEASE+4,published=at,
               manifest_sha256=manifest_hash("preview",ctx["store_id"],ctx["scope_id"],ctx["batches"]))


class Replay(TestCase):
    def bind(self,case,scope,day,original,now):
        changed(case.ctx,day,now)
        self.proofs=[]
        self.items=[(day,batch,p,c,Decimal("1.23") if batch==original else Decimal(0))
                    for batch in (original,LATEST)
                    for p in focus.PARENTS for c in sorted(focus.members(p))]
        previous=case.db.execute
        self.manual=False
        def execute(sql,args=None):
            if sql==lineage._HAS_HISTORY:
                return SimpleNamespace(fetchone=lambda:(self.manual,))
            if sql not in (lineage._LINEAGE,lineage._REVIEW_LINEAGE):
                return previous(sql,args)
            self.assertEqual(sql,lineage._REVIEW_LINEAGE if self.manual else lineage._LINEAGE)
            self.assertEqual(args,([day],[original],[LATEST],*scope[:2],case.ctx["scope_id"],
                                   case.ctx["release_id"],now,case.ctx["manifest_sha256"]))
            self.proofs.append(day)
            return list(self.items)
        self.enterContext(patch.object(case.db,"execute",side_effect=execute))

    def fixture(self,case):
        self.addCleanup(case.doCleanups)
        case.setUp()
        return case

    def test_changed_cost_replays_old_original_and_reports_difference_without_requery(self):
        case=self.fixture(sp.FocusSPReceipt())
        first=case.capture()
        before=case.lookup()
        self.bind(case,sp.SCOPE,sp.OLD,sp.BATCH,sp.NOW)
        case.prices[sp.KEY]=(LATEST,sp.NOW,Decimal("4.15"))
        self.assertEqual(case.lookup(),before)
        again=case.capture()
        self.assertEqual(again["receipts"],first["receipts"])
        self.assertEqual((again["status"],again["product"],again["independent"],again["created"]),
                         ("different","4.15","1.23",False))
        self.assertEqual(self.proofs,[sp.OLD,sp.OLD])
        case.reader._tool.assert_called_once()
        self.assertEqual(len(case.db.ledger),1)
        # A valid batch chain cannot substitute for the original positive seed.
        self.items=[(d,b,p,c,Decimal(0)) for d,b,p,c,v in self.items]
        with self.assertRaisesRegex(InvalidEvidence,"invalid_focus_sp_control"):
            case.lookup()

    def test_combined_history_only_allows_earlier_observation_for_verified_manual_reviews(self):
        case=self.fixture(sp.FocusSPReceipt())
        case.capture()
        before=case.lookup()
        self.bind(case,sp.SCOPE,sp.OLD,sp.BATCH,sp.NOW)
        case.prices[sp.KEY]=(LATEST,sp.NOW,Decimal("4.15"))
        self.manual=True
        self.assertEqual(case.lookup(),before)
        self.assertEqual(self.proofs,[sp.OLD])
        self.assertNotIn("checkpoint=-1",lineage._LINEAGE)
        self.assertIn("LEFT JOIN v6.focus_recheck k",lineage._LINEAGE)
        self.assertIn("LEFT JOIN v6.focus_review_history k",lineage._REVIEW_LINEAGE)
        self.assertIn("k.checkpoint=-1 AND k.checked_at<=a.stamp",lineage._REVIEW_LINEAGE)
        for statement in (lineage._LINEAGE,lineage._REVIEW_LINEAGE):
            self.assertIn("k.checked_at BETWEEN p.published_at AND a.stamp",statement)
            self.assertIn("k.prior_release_id=p.release_id",statement)
            self.assertIn("k.prior_batch_id=p.batches->>a.day::text",statement)

    def test_exact_roster_and_words_remain_bound_to_original_and_current_links(self):
        case=self.fixture(groups.GroupArchive())
        original=case.run_capture()
        old=case.read(groups.archive.ROSTER)[groups.KEY]
        self.bind(case,groups.SCOPE,groups.DAY,groups.BATCH,groups.NOW)
        case.prices={k:(LATEST,groups.NOW,Decimal(0)) for k in case.prices}
        self.assertEqual(case.read(groups.archive.ROSTER)[groups.KEY],old)
        self.assertEqual(self.proofs,[groups.DAY,groups.DAY])
        self.assertEqual(sources.choose(case.db,case.ctx,{},{}),{})
        self.assertEqual(sources.choose(case.db,case.ctx,{groups.KEY},{groups.DAY:object()}),{})
        saved=sources.choose(case.db,case.ctx,{groups.KEY},{})
        self.assertEqual(saved[groups.KEY].ids,original["proof"])
        self.assertEqual(len(self.proofs),3)
        self.assertEqual(case.reader._tool.call_count,2)
        # Recomputed outer hashes cannot bypass the original page manifest.
        case.rewrite(original["proof"][0],manifest=digest("other"))
        with self.assertRaises(InvalidEvidence):
            sources.choose(case.db,case.ctx,{groups.KEY},{})

    def test_reject_missing_ancestor_or_changed_parent_or_incomplete_current_scope(self):
        case=self.fixture(groups.GroupArchive())
        case.run_capture()
        self.bind(case,groups.SCOPE,groups.DAY,groups.BATCH,groups.NOW)
        saved=self.items
        d,b,p,c,v=saved[0]
        other=next(parent for parent in focus.PARENTS if parent!=p)
        for records in (saved[28:],saved[:-1],saved+[saved[0]],[(d,b,other,c,v),*saved[1:]]):
            self.items=records
            with self.assertRaisesRegex(InvalidEvidence,"invalid_focus_ad_lineage"):
                case.read(groups.archive.WORDS)
        self.items=saved
        with patch.dict(case.ctx,manifest_sha256=digest("wrong")),self.assertRaises(InvalidEvidence):
            case.read(groups.archive.WORDS)
        self.assertEqual(len(self.proofs),4)


class IsolatedSQL(TestCase):
    def test_manual_observation_before_intervening_unchanged_release_needs_final_approval(self):
        dsn=os.getenv("RUIYI_V6_INTEGRATION_DSN")
        if not dsn:
            self.skipTest("requires an empty local disposable test_* PostgreSQL database")
        import test_v6_manual_release_schema as fx
        fx._target(dsn)
        with connect(dsn) as db,db.transaction(force_rollback=True),patch.object(focus,"independent",return_value=True):
            self.assertEqual(db.execute("SELECT to_regnamespace('v6'),to_regnamespace('lx_source')").fetchone(),
                             (None,None))
            fx._setup(db)
            # The legacy day in the fixture uses the original store timestamps.
            db.execute("""UPDATE v6.dwd_product_performance_daily d SET captured_at=o.received_at
                FROM v6.focus_origin o WHERE d.batch_id=o.batch_id AND d.batch_id=%s""",(fx.ARCHIVE,))
            db.execute("""UPDATE v6.sys_batch b SET received_at=o.received_at,verified_at=o.verified_at
                FROM v6.focus_origin o WHERE b.batch_id=o.batch_id AND b.batch_id=%s""",(fx.ARCHIVE,))
            fx.automatic.install(db,role=None)
            fx.manual.install(db,role=None)
            fx.views.install(db,role=None)
            original={fx.OLD:fx.ARCHIVE}
            base=fx._version(db,0,None,original)
            job,changed=fx._preview(db,"manual",base,original,[fx.OLD])
            prior=fx._version(db,1,base,original)
            corrected=changed[fx.OLD]
            with db.cursor() as cur:
                cur.executemany("""INSERT INTO v6.focus_item
                     (fact_key,row_no,child_asin,parent_asin,seller_skus,raw_payload,ads_sp_cost)
                     VALUES(%s,%s,%s,%s,%s,'{"_focus_row_sha256":"test"}'::jsonb,%s)""",
                     [(digest("facts"+corrected),n,c,p,[c],1) for n,(c,p) in enumerate(
                         [(c,p) for p in focus.PARENTS for c in sorted(focus.members(p))],1)])
            result=fx._version(db,2,prior,changed)
            later=fx._version(db,3,result,changed)
            fork=fx._version(db,4,base,changed)
            def lookup(rid):
                stamp,items,sha=db.execute("""SELECT published_at,batches,manifest_sha256
                    FROM v6.focus_manifest WHERE release_id=%s""",(rid,)).fetchone()
                ctx=dict(release_id=rid,scope_id=fx.SCOPE,store_id=fx.STORE,sid=fx.SID,release_kind="focus",
                    stage="preview",published=stamp,batches={d:items[str(d)] for d in (fx.OLD,fx.RUN)},
                    first=fx.OLD,closed_through=fx.RUN-timedelta(days=1),manifest_sha256=sha)
                return lineage.controls(db,ctx,(fx.STORE,fx.SID,"123"),{(fx.OLD,fx.ARCHIVE,corrected)})
            with self.assertRaises(InvalidEvidence):
                lookup(result)
            fx._state(db,job,"confirmed")
            with self.assertRaises(InvalidEvidence):
                lookup(result)
            fx._state(db,job,"applied",result=result)
            self.assertEqual(lookup(result)[fx.OLD,fx.ARCHIVE][fx.CHILD],Decimal(1))
            self.assertEqual(lookup(later),lookup(result))
            with self.assertRaises(InvalidEvidence):
                lookup(fork)

    def test_two_corrections_and_intervening_publications_cannot_cross_a_fork(self):
        dsn=os.getenv("RUIYI_V6_INTEGRATION_DSN")
        if not dsn:
            self.skipTest("requires an empty local disposable test_* PostgreSQL database")
        import test_v6_focus_recheck_schema as fx
        fx._target(dsn)
        with connect(dsn) as db,db.transaction(force_rollback=True),patch.object(focus,"independent",return_value=True):
            self.assertEqual(db.execute("SELECT to_regnamespace('v6'),to_regnamespace('lx_source')").fetchone(),
                             (None,None))
            fx._fixtures(db)
            db.execute("ALTER TABLE lx_source.receipt ADD COLUMN object_name text, ADD COLUMN byte_sha256 text")
            fx.base.install(db)
            db.execute("""INSERT INTO v6.focus_origin
                (store_id,sid,scope_id,batch_id,report_date,legacy_release_id,legacy_scope,received_at,verified_at)
                VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
                (fx.STORE,fx.SID,fx.SCOPE,fx.ARCHIVE,fx.OLD,fx.ANCHOR_ID,fx.LEGACY,fx.OLD_AT,fx.OLD_AT+fx.SECOND))
            fx.ledger.install(db,role=None)
            def revise(previous,old,i,checkpoint):
                stamp=fx.STAMP+(10*i-5)*fx.SECOND
                label="reviewed-"+str(i)
                current=fx._origin(db,label,stamp)
                with db.cursor() as cur:
                    cur.executemany("""INSERT INTO v6.focus_item
                         (fact_key,row_no,child_asin,parent_asin,seller_skus,raw_payload,ads_sp_cost)
                         VALUES(%s,%s,%s,%s,%s,'{"_focus_row_sha256":"test"}'::jsonb,%s)""",
                         [(digest("fact "+label),n,c,p,[c],i+1) for n,(p,c) in enumerate(fx.PAIRS,1)])
                rid=fx._manifest(db,previous,current,i)
                db.execute(fx.INSERT,fx._entry(previous,rid,current,prior_batch_id=old,
                             checked_at=stamp,checkpoint=checkpoint,changes={c:["ads_sp_cost"] for _,c in fx.PAIRS}))
                return rid,current
            start=fx._manifest(db,None,fx.ARCHIVE,0)
            initial,a=revise(start,fx.ARCHIVE,1,8)
            intermediate=fx._manifest(db,initial,a,2)
            revision,b=revise(intermediate,a,3,0)
            final=fx._manifest(db,revision,b,4)
            fork=fx._manifest(db,initial,b,5)
            def check(release,origin,current):
                published,items,sha=db.execute("""SELECT published_at,batches,manifest_sha256 FROM v6.focus_manifest
                                                    WHERE release_id=%s""",(release,)).fetchone()
                ctx=dict(release_id=release,scope_id=fx.SCOPE,store_id=fx.STORE,sid=fx.SID,release_kind="focus",
                       stage="preview",published=published,batches={d:items[str(d)] for d in (fx.OLD,fx.RUN)},
                       first=fx.OLD,closed_through=fx.RUN-timedelta(days=1),manifest_sha256=sha)
                result=lineage.controls(db,ctx,(fx.STORE,fx.SID,"123"),{(fx.OLD,origin,current)})
                return result[fx.OLD,origin][fx.CHILD]
            self.assertEqual(check(final,fx.ARCHIVE,b),Decimal(1))
            self.assertEqual(check(final,a,b),Decimal(2))
            self.assertEqual(check(intermediate,fx.ARCHIVE,a),Decimal(1))
            with self.assertRaises(InvalidEvidence):
                check(intermediate,b,a)
            with self.assertRaises(InvalidEvidence):
                check(fork,fx.ARCHIVE,b)
