"""Native #10 term coverage. No network or user accounts."""
from dataclasses import replace
from datetime import timedelta
import os
from types import SimpleNamespace
from unittest import TestCase, skipUnless
from unittest.mock import patch

import test_v6_coverage_terms as existing
from test_v6_group_archive import CHILD, CID, DAY, GID, KEY, NOW, OTHER, OUTSIDE, SCOPE
from test_v6_group_cutoff import LATER
from v6_ad_routes import Batch, PRODUCT, QUERY
import v6_coverage_terms as coverage
from v6_metrics import InvalidEvidence,bounds
from v6_store import canonical,digest

ALT="91"
NEXT=existing.NEXT
LINK=existing.LINK
SECOND=timedelta(seconds=1)
SHOP,SID,PROFILE=SCOPE


def ref(day,kind,n,at=NOW):
    return Batch(day,QUERY if kind else PRODUCT,kind,"captured" if n else "empty",
        batch_id=digest(str(day)+kind),scope_id=digest(kind+"-scope"),source="response",
        rows=n,contract_version="v3",received_at=at,first_received_at=at)


class NativeTerms(TestCase):
    def setUp(self):
        fx=self.fx=existing.TermDays()
        self.addCleanup(fx.doCleanups)
        fx.setUp()
        self.data=fx.data
        self.data["refs"][DAY]=ref(DAY,"",42)
        self.rows={}
        self.results=[]
        self.alter=lambda rows:rows
        self.db=SimpleNamespace(execute=self.execute)
        self.pair={(DAY,QUERY,k):ref(DAY,k,10,NOW-i*SECOND)
                   for i,k in enumerate(("keyword","target"))}
        self.select=self.enterContext(patch.object(coverage.ads,"select_batches",return_value=self.pair))

    def execute(self,sql,args):
        if sql!=coverage._NATIVE_COUNTS:
            return self.fx.execute(sql,args)
        self.assertIn("i.store_id=%s AND i.sid=%s AND i.profile_id=%s",sql)
        self.assertIn("i.campaign_id=w.cid AND i.ad_group_id=w.gid",sql)
        self.assertIn("i.batch_id=b.bid AND i.scope_id=b.scope AND i.target_type=b.kind",sql)
        self.assertIn("i.ad_type='SP'",sql)
        self.assertIn("i.source_report='SP_QUERY_WORD'",sql)
        self.assertIn("i.report_date=w.day",sql)
        self.assertNotIn("query_raw",sql)
        self.assertEqual(args[7:10],SCOPE)
        self.results.append(args)
        out=[(d,c,g,k,b,s,self.rows.get((d,c,g,k),0))
             for d,c,g in zip(*args[:3],strict=True)
             for stamp,k,b,s in zip(*args[3:7],strict=True) if stamp==d]
        return iter(self.alter(out))

    def read(self,common=None,through=LATER):
        return coverage.daily(self.db,self.fx.ctx,SCOPE,[DAY,NEXT],self.data,common,through=through)

    def test_one_group_two_shards_counts_only_matching_rows_and_no_shadow_read(self):
        self.data["links"][DAY,CID,ALT]=LINK
        self.rows[(*KEY,"keyword")]=2
        self.rows[(*KEY,"target")]=3
        self.fx.fx.account.side_effect=AssertionError("must not read shadow account")
        d=self.read()
        self.select.assert_called_once_with(self.db,self.fx.ctx,DAY,DAY,PROFILE,[QUERY])
        self.assertEqual(d[DAY],dict(source="openapi",received_at=NOW,rows=5,partial=False,
                  linked=2,with_rows=1,empty=0,no_match=1,missing=0,intraday=False))
        self.assertIsNone(d[NEXT]["received_at"])
        self.assertIsNone(d[NEXT]["rows"])
        self.assertFalse(self.fx.calls or self.fx.fx.fx.db.calls)
        self.assertEqual(self.read({DAY:existing.common(DAY,1234)})[DAY],d[DAY])
        self.assertTrue(not self.fx.calls)
        for secret in (PROFILE,digest("target-scope"),"query_raw",CHILD,OTHER):
            self.assertNotIn(secret,str(d))

    def test_native_query_and_authorized_shared_mcp_roster_are_independent(self):
        self.data["refs"][DAY]=Batch(DAY,PRODUCT,"")
        self.data["supplemental"]={DAY:dict(capture_id=digest("sp"),manifest_sha256=digest("m"),
                                            first_seen=NOW,last_seen=NOW,row_count=23)}
        self.data["blocked_days"]={DAY}
        card=self.read()[DAY]
        self.assertEqual((card["source"],card["with_rows"],card["no_match"],card["partial"]),
                         ("openapi",0,1,True))
        self.select.reset_mock()
        self.data["supplemental"][DAY]["targeted_children"]=1
        self.assertEqual(self.read()[DAY]["source"],"group")
        self.select.assert_not_called()
        self.data.pop("supplemental")
        self.data["group_roster"]={KEY:self.fx.fx.fx.read(coverage.archive.ROSTER)[KEY]}
        self.assertEqual(self.read()[DAY]["source"],"group")
        self.select.assert_not_called()

    def test_two_empty_shards_override_mcp_single_empty_does_not_imply_empty(self):
        self.data["links"][DAY,CID,ALT]=LINK
        for k in ("keyword","target"):
            self.pair[DAY,QUERY,k]=ref(DAY,k,0)
        card=self.read({DAY:existing.common(DAY,200)})[DAY]
        self.assertEqual((card["source"],card["linked"],card["rows"],card["empty"],card["no_match"]),
                         ("openapi",2,0,2,0))
        self.assertEqual(self.results,[])
        self.pair[DAY,QUERY,"target"]=ref(DAY,"target",17)
        other=self.read()[DAY]
        self.assertEqual((other["empty"],other["no_match"],other["rows"]),(0,2,0))
        self.assertEqual(self.results[-1][4],["target"])
        self.assertFalse(self.fx.calls or self.fx.fx.fx.db.calls)

    def test_missing_stale_or_extracted_shards_never_contribute(self):
        key=DAY,QUERY,"target"
        original=self.pair[key]
        common={DAY:existing.common(DAY,100)}
        self.fx.common=common
        self.fx.counts[KEY]=7
        self.rows[(*KEY,"keyword")]=4
        for change in (dict(state="missing"),dict(state="intraday_only"),dict(source="extracted")):
            self.pair[key]=replace(original,**change)
            self.assertEqual(self.read(common)[DAY],dict(source="account",received_at=NOW,rows=7,
                linked=1,with_rows=1,no_match=0,empty=0,missing=0,partial=False,intraday=False))
        del self.pair[key]
        self.assertEqual(self.read()[DAY]["rows"],201)
        self.data["links"]={(DAY,CID,"404"):LINK}
        card=self.read()[DAY]
        self.assertEqual((card["source"],card["missing"],card["rows"]),(None,1,None))
        self.assertFalse(self.results)

    def test_only_uncovered_days_read_common_reports(self):
        self.data["links"][NEXT,CID,GID]=LINK
        self.data["refs"][NEXT]=ref(NEXT,"",10)
        self.fx.common[NEXT]=existing.common(NEXT,7)
        self.fx.counts[NEXT,CID,GID]=4
        self.fx.fx.account.return_value=self.fx.common
        actual=self.read()
        self.fx.fx.account.assert_called_once_with(self.db,SCOPE,[NEXT])
        self.assertEqual((actual[DAY]["source"],actual[NEXT]["source"],actual[NEXT]["rows"]),("openapi","account",4))
        self.assertEqual(self.fx.calls[0][0],[NEXT])

    def test_intraday_identified_by_pacific_dates(self):
        current=bounds(DAY)[0]+timedelta(hours=1)
        for kind in ("keyword","target"):
            self.pair[DAY,QUERY,kind]=ref(DAY,kind,2,current)
        self.assertEqual(self.read()[DAY]["source"],"group")
        self.fx.ctx["published"]=current
        self.data["refs"][DAY]=ref(DAY,"",1,current)
        self.rows[(*KEY,"keyword")]=1
        card=coverage.daily(self.db,self.fx.ctx,SCOPE,[DAY,NEXT],self.data,None,through=current)[DAY]
        self.assertTrue(card["intraday"])
        self.assertEqual(card["source"],"openapi")

    def test_outside_products_uncalibrated_rows_or_pin_changes_do_not_broaden(self):
        self.data["links"][KEY]=([OUTSIDE,CHILD],[CHILD])
        with self.assertRaises(InvalidEvidence):
            self.read()
        self.select.assert_not_called()
        self.data["links"][KEY]=LINK
        key=DAY,QUERY,"target"
        original=self.pair[key]
        for bad in (dict(day=NEXT),dict(variant="keyword"),dict(endpoint=PRODUCT),dict(state="conflict"),
                    dict(contract_version="other"),dict(state="unprojected"),
                    dict(received_at=NOW+SECOND),dict(scope_id=self.pair[DAY,QUERY,"keyword"].scope_id),
                    dict(first_received_at=bounds(DAY)[0]),dict(batch_id=self.pair[DAY,QUERY,"keyword"].batch_id)):
            self.pair[key]=replace(original,**bad)
            with self.assertRaises(InvalidEvidence):
                self.read()
        self.pair[key]=original
        for change in (lambda rows:rows[:-1],lambda rows:rows+rows,
                       lambda rows:[(*rows[0][:4],digest("other"),*rows[0][5:]),rows[1]],
                       lambda rows:[(*rows[0][:-1],11),rows[1]],
                       lambda rows:[(*rows[0][:2],"999",*rows[0][3:]),rows[1]]):
            self.alter=change
            with self.assertRaises(InvalidEvidence):
                self.read()

    def test_projection_conflict_is_not_masked_by_a_missing_peer_or_a_good_mcp_report(self):
        self.pair.pop((DAY,QUERY,"keyword"))
        for state in ("unprojected","conflict"):
            k=DAY,QUERY,"target"
            self.pair[k]=replace(self.pair[k],state=state)
            with self.assertRaises(InvalidEvidence):
                self.read({DAY:existing.common(DAY,123)})
        self.assertFalse(self.fx.calls)
        self.assertFalse(self.fx.fx.fx.db.calls)

    @skipUnless(os.getenv("RUIYI_V6_INTEGRATION_DSN"),"local disposable test_* database only")
    def test_parameterized_postgres_query_counts_authorized_business_grain(self):
        from v6_store import connect
        from test_v6_focus_schema import _target
        dsn=os.environ["RUIYI_V6_INTEGRATION_DSN"]
        name=_target(dsn)
        with connect(dsn) as db,db.transaction(force_rollback=True):
            db.execute("SET TRANSACTION READ ONLY")
            self.assertEqual(db.execute("SELECT current_database()").fetchone(),(name,))
            rows=[]
            for kind in ("keyword","target"):
                selected=self.pair[DAY,QUERY,kind]
                base=dict(store_id=SHOP,sid=SID,profile_id=PROFILE,ad_type="SP",source_report="SP_QUERY_WORD",
                         campaign_id=CID,ad_group_id=GID,batch_id=selected.batch_id,scope_id=selected.scope_id,
                         target_type=kind,report_date=str(DAY))
                rows.append(base)
                for patch_value in (dict(store_id="other"),dict(sid=99),dict(profile_id="8"),dict(ad_type="SB"),
                                    dict(campaign_id="5"),dict(ad_group_id="55"),dict(batch_id="wrong"),
                                    dict(target_type="other"),dict(scope_id="stale"),dict(report_date=str(NEXT))):
                    rows.append({**base,**patch_value})
            class Synthetic:
                def execute(self,sql,args):
                    assert sql==coverage._NATIVE_COUNTS
                    query="""WITH item AS (SELECT * FROM jsonb_to_recordset(%s::jsonb)
                        AS rec(store_id text,sid bigint,profile_id text,ad_type text,source_report text,
                               campaign_id text,ad_group_id text,batch_id text,scope_id text,target_type text,
                               report_date date)) """
                    return db.execute(query+sql.replace('v6.dwd_ad_search_term_daily','item'),(canonical(rows),*args))
            self.db=Synthetic()
            self.data["links"][DAY,CID,ALT]=LINK
            card=self.read()[DAY]
            self.assertEqual((card["rows"],card["with_rows"],card["no_match"]),(2,1,1))
