"""Review badges stay local to selected children and the published version."""
from datetime import date, datetime, timedelta, timezone
import os
from unittest import TestCase
from unittest.mock import Mock, patch

import v6_focus as focus
import v6_review_history as history
from v6_metrics import PT
from v6_release import manifest_hash
from v6_store import canonical, connect, digest


DAY = date(2026, 12, 7)
STAMP = datetime(2026, 12, 14, 20, 43, 31, tzinfo=PT)
A, B, C = sorted(focus.CHILDREN)[:3]
OLD, NEW, LATEST = (digest(name) for name in ("old", "new", "latest"))
R = focus.MIN_RELEASE+4
T = timedelta(days=1)


def context(day=DAY, batch=NEW, release=R, published=STAMP+T*20):
    scope=focus.data_scope(42)
    return dict(stage="preview", store_id="GOTONOVO-US", sid=42, scope_id=scope,
                release_kind="focus",release_id=release,published=published,batches={day:batch},
                manifest_sha256=manifest_hash("preview","GOTONOVO-US",scope,{day:batch}))


def manual(members,changes):
    return (DAY, NEW, OLD, R-1, -1, STAMP+T, STAMP+T, STAMP, members, changes)


class ReviewDates(TestCase):
    def setUp(self):
        self.enterContext(patch.object(focus,"independent",return_value=True))
        self.db=Mock()

    def lookup(self,records,children=(A,B,C),*,batch=NEW,at=STAMP+T,ctx=None):
        self.db.execute.side_effect=[Mock(fetchone=lambda:(True,)),records]
        return history.read(self.db,ctx or context(batch=batch),[(DAY,batch,at,None)],set(children))

    def test_only_selected_changes_and_no_sibling_identifiers(self):
        item=self.lookup([manual([A],{A:["spend","amount"]})])[DAY]
        self.assertEqual(item,dict(checkpoint=-1,reviewed_at="2026-12-15T20:43:31-08:00",
                         oldest_at="2026-12-14T20:43:31-08:00",selected_at="2026-12-15T20:43:31-08:00",
                         scope_children=1, changed_children=1,changed_amount_children=1,
                         changed_metrics=["amount","spend"],mixed_source=True))
        self.assertNotIn(A,canonical(item))
        self.assertEqual(self.db.execute.call_count,2)
        sql,args=self.db.execute.call_args.args
        self.assertEqual(args["children"],[A,B,C])
        self.assertIn("h.checked_at<=%(published)s",sql)
        self.assertIn("h.release_id<=%(release)s",sql)
        self.assertIn("v6.focus_review_history",sql)
        self.assertNotIn("product_review_job",sql)
        self.assertNotIn("product_review_day",sql)

    def test_separate_amount_changes_from_click_or_exposure_corrections(self):
        changes={A:["spend","ad_sales_amount","clicks"],B:["impressions"],C:["ads_sp_cost"]}
        item=self.lookup([manual([A,B,C],changes)])[DAY]
        self.assertEqual((item["changed_children"],item["changed_amount_children"]),(3,1))

    def test_manual_only_changes_one_child_and_others_retain_their_timestamps(self):
        held=self.lookup([manual([],{})],children=(B,))[DAY]
        self.assertEqual((held["scope_children"],held["changed_children"],held["changed_metrics"]),(0,0,[]))
        self.assertIsNone(held["reviewed_at"])
        self.assertIsNone(held["checkpoint"])
        self.assertEqual(held["selected_at"],STAMP.isoformat())
        self.assertEqual(held["oldest_at"],held["selected_at"])
        self.assertFalse(held["mixed_source"])
        changed=self.lookup([manual([A],{A:["ads_sp_cost"]})],children=(A,))[DAY]
        self.assertEqual(changed["selected_at"],changed["oldest_at"])
        self.assertFalse(changed["mixed_source"])
        # A sibling explicitly included in the same family request was checked,
        # but kept its older observation because it had no differing fields.
        sibling=self.lookup([manual([B],{})],children=(B,))[DAY]
        self.assertEqual((sibling["scope_children"],sibling["changed_children"]),(1,0))
        self.assertEqual(sibling["selected_at"],STAMP.isoformat())
        self.assertEqual(sibling["reviewed_at"],(STAMP+T).isoformat())

    def test_multiple_manual_revisions_retain_exact_provenance_by_child(self):
        first=manual([A],{A:["spend"]})
        second=(DAY,LATEST,NEW,R,-1,STAMP+2*T,STAMP+2*T,STAMP+T,[B],{B:["amount"]})
        both=self.lookup([second,first],(A,B),batch=LATEST,at=STAMP+2*T)[DAY]
        self.assertEqual((both["oldest_at"],both["selected_at"]),((STAMP+T).isoformat(),(STAMP+2*T).isoformat()))
        self.assertEqual(both["changed_metrics"],["amount"])
        all_rows=self.lookup([second,first],batch=LATEST,at=STAMP+2*T)[DAY]
        self.assertTrue(all_rows["mixed_source"])
        self.assertEqual(all_rows["oldest_at"],STAMP.isoformat())

    def test_unrelated_approvals_carry_the_prior_check_and_do_not_leak_their_fields(self):
        # The later approval concerns a child outside each selection.
        # The SQL child filter therefore returns an empty scope for it.
        initial=manual([A],{A:["spend"]})
        other=(DAY,LATEST,NEW,R,-1,STAMP+2*T,STAMP+2*T,STAMP+T,[],{})
        family=next(children for children in focus.PAIRS.values() if A in children)
        for selected in ((A,),(A,C),family):
            before=self.lookup([initial],selected)[DAY]
            after=self.lookup([other,initial],selected,batch=LATEST,at=STAMP+2*T)[DAY]
            self.assertEqual(after,before)
            self.assertEqual(after["changed_metrics"],["spend"])
            self.assertEqual((after["checkpoint"],after["reviewed_at"]),(-1,(STAMP+T).isoformat()))
            self.assertEqual(after["scope_children"],1)
            self.assertEqual(after["mixed_source"],len(selected)>1)
        # Explicitly checking A without changing it is a new conclusion,
        # even though its value is still backed by its previous observation.
        checked=(*other[:8],[A],{})
        latest=self.lookup([checked,initial],(A,),batch=LATEST,at=STAMP+2*T)[DAY]
        self.assertEqual(latest["selected_at"],(STAMP+T).isoformat())
        self.assertEqual((latest["reviewed_at"],latest["changed_metrics"]),((STAMP+2*T).isoformat(),[]))

    def test_automatic_match_is_not_erased_by_a_later_unrelated_manual_change(self):
        initial=manual([A],{A:["spend"]})
        at=STAMP+2*T
        matched=(DAY,NEW,NEW,R-1,0,at,STAMP+T,STAMP+T,[A],{})
        other=(DAY,LATEST,NEW,R,-1,STAMP+3*T,STAMP+3*T,STAMP+T,[],{})
        latest=self.lookup([other,matched,initial],(A,),batch=LATEST,at=STAMP+3*T)[DAY]
        self.assertEqual((latest["reviewed_at"],latest["checkpoint"]),(at.isoformat(),0))
        self.assertEqual((latest["changed_children"],latest["changed_metrics"]),(0,[]))
        self.assertEqual(latest["selected_at"],(STAMP+T).isoformat())
        # A no-change check on the current combined batch supersedes both.
        newer=(DAY,LATEST,LATEST,R,15,STAMP+8*T,STAMP+3*T,STAMP+3*T,[A],{})
        result=self.lookup([newer,other,matched,initial],(A,),batch=LATEST,at=STAMP+3*T)[DAY]
        self.assertEqual((result["checkpoint"],result["reviewed_at"]),(15,(STAMP+8*T).isoformat()))
        self.assertEqual(result["selected_at"],latest["selected_at"])

    def test_an_older_check_must_belong_to_the_retained_batch_and_its_clock(self):
        other=(DAY,LATEST,NEW,R,-1,STAMP+2*T,STAMP+2*T,STAMP+T,[],{})
        previous=manual([A],{A:["amount"]})
        unrelated=(DAY,OLD,OLD,R-2,0,STAMP,STAMP,STAMP,[A],{})
        day=self.lookup([other,unrelated],(A,),batch=LATEST,at=STAMP+2*T)[DAY]
        self.assertIsNone(day["reviewed_at"])
        for malformed in ((*previous[:3],R,*previous[4:]),
                          (*previous[:5],STAMP,STAMP,*previous[7:])):
            self.assertEqual(self.lookup([other,malformed],(A,),batch=LATEST,at=STAMP+2*T),{})

    def test_automatic_match_does_not_move_oldest_time_or_inherit_an_earlier_difference(self):
        at=STAMP+8*T
        unchanged=(DAY,NEW,NEW,R,15,at,STAMP+T,STAMP,[A,B,C],{})
        self.assertEqual(self.lookup([unchanged,manual([A],{A:["spend"]})])[DAY],dict(
            checkpoint=15,reviewed_at=at.isoformat(),oldest_at=STAMP.isoformat(),
            selected_at=(STAMP+T).isoformat(),changed_children=0,changed_amount_children=0,scope_children=3,
            changed_metrics=[],mixed_source=True))
        changed=(DAY,LATEST,NEW,R,15,at,at,STAMP+T,[A,B,C],{B:["spend"],C:["spend","clicks"]})
        row=self.lookup([changed,manual([A],{A:["amount"]})],batch=LATEST,at=at)[DAY]
        self.assertEqual((row["oldest_at"],row["selected_at"]),(at.isoformat(),at.isoformat()))
        self.assertEqual(row["changed_metrics"],["clicks","spend"])
        self.assertEqual((row["scope_children"],row["changed_children"]),(3,2))
        self.assertFalse(row["mixed_source"])

    def test_wrong_release_or_missing_schema_and_unrelated_review_never_annotate_a_day(self):
        event=manual([A],{A:["amount"]})
        self.assertEqual(self.lookup([]),{})
        for args in (dict(ctx=context(release=R-2)),dict(ctx=context(published=STAMP)),dict(at=STAMP),
                     dict(batch=LATEST),dict(children=(B,))):
            with self.subTest(args=args):
                self.assertEqual(self.lookup([event],**args),{})
        self.db.reset_mock()
        for key in (dict(stage="verified"),dict(release_kind="legacy"),dict(sid=76),
                    dict(scope_id="wrong"),dict(manifest_sha256=digest("other"))):
            self.assertEqual(self.lookup([event],ctx={**context(),**key}),{})
        self.assertEqual(self.lookup([event],children=("B0ZZZZZZZZ",)),{})
        self.db.execute.assert_not_called()
        self.db.execute.side_effect=[Mock(fetchone=lambda:(False,))]
        self.assertEqual(history.read(self.db,context(),[(DAY,NEW,STAMP+T,None)],{A}),{})
        self.db.execute.assert_called_once_with(history._INSTALLED)


class IsolatedSQL(TestCase):
    def test_two_approved_children_on_one_day_keep_their_own_review_badges(self):
        import test_v6_manual_review_worker as suite
        case=suite.ManualRound()
        self.addCleanup(case.doCleanups)
        case.setUp()
        db,day=case.db,case.day
        original=case.ctx
        pairs=suite.demo.PAIRS
        a,b,c=[child for _,child in pairs[:3]]
        case.exercise(False)
        first=suite.publication.head(db,original)
        case.ctx=first
        db.execute("SET CONSTRAINTS ALL DEFERRED")
        with patch.object(suite.demo,"PAIRS",pairs[1:]+pairs[:1]):
            case.exercise(False)
        second=suite.publication.head(db,first)

        def lookup(ctx,child):
            bid=ctx["batches"][day]
            at,=db.execute("SELECT received_at FROM v6.focus_origin WHERE batch_id=%s",(bid,)).fetchone()
            return history.read(db,ctx,[(day,bid,at,None)],{child})

        with patch.object(focus,"active",return_value=True),patch.object(focus,"independent",return_value=True):
            self.assertEqual(lookup(original,a),{})
            checked=lookup(first,a)[day]
            self.assertEqual((checked["checkpoint"],checked["changed_children"]),(-1,1))
            self.assertTrue(checked["changed_metrics"])
            self.assertEqual(lookup(second,a)[day],checked)
            self.assertIsNone(lookup(first,b)[day]["reviewed_at"])
            self.assertEqual(lookup(second,b)[day]["changed_children"],1)
            self.assertEqual(lookup(second,c),lookup(first,c))
            self.assertIsNone(lookup(second,c)[day]["reviewed_at"])

    def test_pending_cancelled_confirmed_or_forked_are_not_visible(self):
        dsn=os.getenv("RUIYI_V6_INTEGRATION_DSN")
        if not dsn:
            self.skipTest("requires an isolated local test_* database")
        import test_v6_manual_release_schema as fx
        fx._target(dsn)
        with connect(dsn) as db,db.transaction(force_rollback=True),patch.object(focus,"independent",return_value=True):
            self.assertEqual(db.execute("SELECT to_regnamespace('v6'),to_regnamespace('lx_source')").fetchone(),
                             (None,None))
            fx._setup(db)
            fx.automatic.install(db,role=None)
            fx.manual.install(db,role=None)
            fx.views.install(db,role=None)
            orig={fx.OLD:fx.ARCHIVE,fx.AUTO:fx._origin(db,"prior",fx.STAMP-fx.SECOND,fx.AUTO)}
            initial=fx._version(db,0,None,orig)
            cancelled,cancelled_mapping=fx._preview(db,"cancelled",initial,orig,[fx.OLD])
            fx._state(db,cancelled,"cancelled")
            task,edits=fx._preview(db,"approved",initial,orig,[fx.OLD])
            prior=fx._version(db,1,initial,orig)
            approved=fx._version(db,2,prior,{**orig,**edits})
            sibling=next(c for c in sorted(focus.CHILDREN) if c!=fx.CHILD)
            def read(rid,children,day=fx.OLD):
                at,items,sha=db.execute("""SELECT published_at,batches,manifest_sha256 FROM v6.focus_manifest
                   WHERE release_id=%s""",(rid,)).fetchone()
                mapping={date.fromisoformat(k):v for k,v in items.items()}
                ctx=dict(store_id=fx.STORE,sid=fx.SID,scope_id=fx.SCOPE,release_id=rid,stage="preview",
                         release_kind="focus",published=at,batches=mapping,manifest_sha256=sha)
                received=db.execute("SELECT received_at FROM v6.focus_origin WHERE batch_id=%s",
                                    (mapping[day],)).fetchone()[0]
                return history.read(db,ctx,[(day,mapping[day],received,None)],children)
            self.assertEqual(read(approved,{fx.CHILD}),{})
            fx._state(db,task,"confirmed")
            self.assertEqual(read(approved,{fx.CHILD}),{})
            fx._state(db,task,"applied",result=approved)
            self.assertEqual(read(prior,{fx.CHILD}),{})
            later=fx._version(db,3,approved,{**orig,**edits})
            fork=fx._version(db,4,initial,{**orig,**edits})
            self.assertEqual(read(fork,{fx.CHILD}),{})
            self.assertEqual(read(later,{fx.CHILD}),read(approved,{fx.CHILD}))
            chosen=read(later,{fx.CHILD})[fx.OLD]
            self.assertEqual((chosen["scope_children"],chosen["changed_children"]),(1,1))
            self.assertEqual(chosen["changed_metrics"],["amount","spend"])
            other=read(later,{sibling})[fx.OLD]
            self.assertEqual((other["scope_children"],other["changed_children"]),(0,0))
            self.assertIsNone(other["reviewed_at"])
            self.assertFalse(other["mixed_source"])
            all_rows=read(later,{fx.CHILD,sibling})[fx.OLD]
            self.assertTrue(all_rows["mixed_source"])
            self.assertEqual(all_rows["selected_at"],chosen["oldest_at"])
            self.assertEqual(all_rows["oldest_at"],other["oldest_at"])
            # A post-publication no-change check must not leak into the
            # earlier version that happened to carry the same data.
            db.execute(fx.INSERT,(fx.STORE,fx.SID,fx.SCOPE,fx.AUTO,3,fx.RUN,fx.STAMP+240*fx.SECOND,
                later,later,orig[fx.AUTO],orig[fx.AUTO],fx.SHA,canonical({})))
            self.assertEqual(read(later,{sibling},fx.AUTO),{})
            following=fx._version(db,5,later,{**orig,**edits})
            unchanged=read(following,{sibling},fx.AUTO)[fx.AUTO]
            self.assertEqual((unchanged["checkpoint"],unchanged["changed_children"]),(3,0))
            self.assertEqual((unchanged["scope_children"],unchanged["mixed_source"]),(1,False))
            self.assertNotEqual(unchanged["oldest_at"],unchanged["reviewed_at"])
            db.execute("SET CONSTRAINTS ALL IMMEDIATE")
