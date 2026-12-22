"""Product term coverage. Use synthetic exact-group bytes and scoped count projections."""
from datetime import timedelta
import os
from types import SimpleNamespace
from unittest import TestCase, skipUnless
from unittest.mock import patch

import test_v6_empty_group_terms as example
from test_v6_group_archive import CHILD, CID, DAY, GID, KEY, NOW, OTHER, OUTSIDE, SCOPE
from test_v6_group_cutoff import CUT, LATER
from v6_ad_routes import Batch, PRODUCT
import v6_coverage_terms as coverage
from v6_metrics import InvalidEvidence, bounds
from v6_store import digest

SHOP,SID,PROFILE=SCOPE
EMPTY,MISSING,NEXT=example.EMPTY,example.MISSING,example.NEXT
LINK=([CHILD,OTHER],[CHILD])


def common(day,n,at=NOW):
    return (digest("batch"+str(day)),digest("manifest"+str(day)),at,n,
            "intraday" if at<bounds(day)[1] else "ready" if n else "empty")


class TermDays(TestCase):
    def setUp(self):
        fx=self.fx=example.EmptyGroupTerms()
        self.addCleanup(fx.doCleanups)
        fx.setUp()
        self.db=SimpleNamespace(execute=self.execute)
        self.ctx=fx.ctx
        self.data=dict(product=dict(child_asin=CHILD),links={KEY:LINK},
                       refs={d:Batch(d,PRODUCT,"","captured") for d in [DAY,NEXT]})
        self.common={}
        self.counts={}
        self.calls=[]
        self.alter=lambda rows:rows

    def execute(self,sql,args):
        if sql!=coverage._COUNTS:
            return self.fx.execute(sql,args)
        self.assertEqual(tuple(args[4:]),SCOPE)
        self.assertIn("b.report_day=w.day AND b.capture_id=w.bid",sql)
        self.assertIn("i.ad_type='SP'",sql)
        self.assertIn("i.campaign_id=w.cid AND i.group_id=w.gid",sql)
        self.assertNotIn("query_raw",sql)
        self.calls.append(args)
        rows=[]
        for day,cid,gid,bid in zip(*args[:4],strict=True):
            self.assertEqual(bid,self.common[day][0])
            rows.append((day,cid,gid,*self.common[day][:4],self.counts.get((day,cid,gid),0)))
        return iter(self.alter(rows))

    def daily(self,*,through=LATER,scope=SCOPE):
        return coverage.daily(self.db,self.ctx,scope,[DAY,NEXT],self.data,self.common,through=through)

    def test_verified_empty_mixed_with_two_page_primary_and_one_missing(self):
        self.data["links"].update({(DAY,CID,EMPTY):LINK,(DAY,CID,MISSING):LINK})
        earlier=self.daily(through=CUT)
        self.assertEqual(earlier[DAY],dict(source="group",received_at=example.EARLY,
            linked=3,with_rows=0,empty=1,no_match=0,missing=2,rows=0,partial=True,intraday=False))
        current=self.daily()
        self.assertEqual(current[DAY],dict(source="group",received_at=NOW,
            linked=3,with_rows=1,empty=1,no_match=0,missing=1,rows=201,partial=True,intraday=False))
        self.assertEqual(earlier,self.daily(through=CUT))
        self.assertEqual(self.calls,[])
        self.assertNotIn("group_rows",self.data)
        self.assertNotIn("group_words",self.data)
        self.assertNotIn(CHILD,str(current))
        self.assertNotIn("shower",str(current).lower())

    def test_common_all_groups_one_query_and_no_unrelated_row_count(self):
        sibling=(DAY,CID,EMPTY)
        another=(NEXT,CID,GID)
        self.data["links"].update({sibling:LINK,another:LINK})
        self.common.update({DAY:common(DAY,3456),NEXT:common(NEXT,0)})
        self.counts[KEY]=9
        actual=self.daily()
        self.assertEqual(actual[DAY],dict(source="account",received_at=NOW,linked=2,
                    with_rows=1,empty=0,no_match=1,missing=0,rows=9,partial=False,intraday=False))
        self.assertEqual(actual[NEXT],dict(source="account",received_at=NOW,linked=1,
                    with_rows=0,empty=1,no_match=0,missing=0,rows=0,partial=False,intraday=False))
        self.assertEqual(len(self.calls),1)
        self.assertFalse(self.fx.fx.db.calls)
        self.assertNotIn("3456",str(actual))
        self.assertNotIn(self.common[DAY][0],str(actual))
        self.counts.clear()
        card=self.daily()[DAY]
        self.assertEqual((card["no_match"],card["rows"],card["empty"]),(2,0,0))

    def test_no_link_or_missing_report_never_carries_an_account_clock(self):
        self.common[NEXT]=common(NEXT,555)
        self.data["links"]={(DAY,CID,MISSING):LINK}
        self.data["blocked_days"]={NEXT}
        self.assertEqual(self.daily(),{
            DAY:dict(source=None,received_at=None,linked=1,with_rows=0,empty=0,no_match=0,
                     missing=1,rows=None,partial=False,intraday=False),
            NEXT:dict(source=None,received_at=None,linked=0,with_rows=0,empty=0,no_match=0,
                      missing=0,rows=None,partial=True,intraday=False)})
        self.assertFalse(self.calls)
        self.data["blocked_days"].clear()
        self.assertFalse(self.daily()[NEXT]["partial"])
        self.data["refs"][NEXT]=Batch(NEXT,PRODUCT,"")
        self.assertTrue(self.daily()[NEXT]["partial"])

    def test_intraday_status_is_independent_of_targeted_roster_or_blocked_siblings(self):
        early=bounds(DAY)[0]+timedelta(hours=1)
        self.common[DAY]=common(DAY,0,early)
        self.data["refs"][DAY]=Batch(DAY,PRODUCT,"")
        self.data["group_roster"]={KEY:self.fx.fx.read(coverage.archive.ROSTER)[KEY]}
        self.assertEqual(self.daily()[DAY],dict(source="account",received_at=early,linked=1,with_rows=0,
                    empty=1,no_match=0,missing=0,rows=0,partial=True,intraday=True))
        self.data.pop("group_roster")
        self.data["supplemental"]={DAY:dict(row_count=1)}
        self.assertFalse(self.daily()[DAY]["partial"])
        self.data["blocked_days"]={DAY}
        self.assertTrue(self.daily()[DAY]["partial"])

    def test_untrusted_links_scope_and_overlaps_are_refused(self):
        for advertised,chosen in (([CHILD,OUTSIDE],[CHILD]),([OTHER],[CHILD]),([CHILD],[OTHER]),([CHILD],[])):
            self.data["links"][KEY]=(advertised,chosen)
            with self.assertRaises(InvalidEvidence):
                self.daily()
        self.data["links"][KEY]=LINK
        with self.assertRaises(InvalidEvidence):
            self.daily(scope=(SHOP,SID,"999"))
        with self.assertRaises(InvalidEvidence):
            self.daily(through=NOW.replace(tzinfo=None))
        original=self.fx.fx.read(coverage.archive.WORDS)[KEY]
        with patch.object(coverage.sources,"choose",return_value={KEY:original}):
            with self.assertRaises(InvalidEvidence):
                self.daily(through=NOW-timedelta(seconds=1))
            self.common[DAY]=common(DAY,0)
            with self.assertRaises(InvalidEvidence):
                self.daily()

    def test_missing_duplicate_wrong_day_counts_and_malformed_time_fail_closed(self):
        self.common[DAY]=common(DAY,1)
        for change in (lambda r:[],lambda r:r+r,lambda r:[(NEXT,*r[0][1:])],
                       lambda r:[(*r[0][:-1],2)],lambda r:[(*r[0][:-1],True)],
                       lambda r:[(*r[0][:4],digest("different"),*r[0][5:])]):
            self.alter=change
            with self.assertRaises(InvalidEvidence):
                self.daily()
        self.alter=lambda r:r
        self.data["links"][DAY,CID,EMPTY]=LINK
        self.counts={k:1 for k in self.data["links"]}
        with self.assertRaises(InvalidEvidence):
            self.daily()
        self.counts.clear()
        self.common[DAY]=(*self.common[DAY][:4],"empty")
        with self.assertRaises(InvalidEvidence):
            self.daily()
        self.common[DAY]=common(DAY,1,NOW+timedelta(hours=1))
        with self.assertRaises(InvalidEvidence):
            self.daily()

    @skipUnless(os.getenv("RUIYI_V6_INTEGRATION_DSN"),"local disposable test_* database only")
    def test_pg_count_statement_ignores_other_groups_accounts_channels_and_dates(self):
        from v6_store import connect
        from test_v6_focus_schema import _target
        dsn=os.environ["RUIYI_V6_INTEGRATION_DSN"]
        name=_target(dsn)
        with connect(dsn) as db,db.transaction(force_rollback=True):
            db.execute("SET TRANSACTION READ ONLY")
            self.assertEqual(db.execute("SELECT current_database()").fetchone(),(name,))
            # Substitute inline synthetic relations while keeping the actual
            # count statement and all seven scope/array parameters intact.
            class Synthetic:
                def execute(self,sql,args):
                    assert sql==coverage._COUNTS
                    sql=sql.replace("lx_source.term_item","item").replace("lx_source.term_batch","batch")
                    query="""WITH batch(store_id,sid,profile_id,report_day,capture_id,manifest_sha256,
                                         first_seen,last_seen,sealed_at,row_count) AS (
                                  VALUES (%s::text,%s::bigint,%s::text,%s::date,%s::text,%s::text,
                                          %s::timestamptz,%s::timestamptz,%s::timestamptz,3)),
                        item(store_id,capture_id,ad_type,campaign_id,group_id) AS (
                          SELECT store_id,capture_id,'SP',%s::text,%s::text FROM batch UNION ALL
                          SELECT store_id,capture_id,'SB',%s::text,%s::text FROM batch UNION ALL
                          SELECT store_id,capture_id,'SP','999','999' FROM batch UNION ALL
                          SELECT 'other',capture_id,'SP',%s::text,%s::text FROM batch UNION ALL
                          SELECT store_id,'other','SP',%s::text,%s::text FROM batch)
                    """
                    return db.execute(query+sql,(*SCOPE,DAY,*common(DAY,3)[:2],NOW,NOW,NOW,
                                                 CID,GID,CID,GID,CID,GID,CID,GID,*args))
            self.db=Synthetic()
            self.data["links"][DAY,CID,EMPTY]=LINK
            self.common[DAY]=common(DAY,3)
            out=self.daily()[DAY]
            self.assertEqual((out["with_rows"],out["no_match"],out["rows"]),(1,1,1))
