"""Campaign observations require independent product, configuration and timing evidence."""
from dataclasses import replace
from datetime import timedelta
from unittest import TestCase
from unittest.mock import MagicMock,patch

import test_v6_focus_settings as source
import v6_campaigns as campaigns
import v6_directory_budget as budget
import v6_focus as focus
import v6_focus_timing as timing
import v6_product_terms as linked
from v6_metrics import InvalidEvidence,PT
from v6_store import canonical,digest


CID,GID,PROFILE=source.CID,source.GID,source.PROFILE
DAY,PREVIOUS=source.DAY,source.PRIOR
SECOND="991"
AT=source.STAMP.astimezone(PT).isoformat(timespec="seconds")


class DirectoryBudget(TestCase):
    def setUp(self):
        case=self.case=source.Settings()
        self.addCleanup(case.doCleanups)
        case.setUp()
        self.q=campaigns.Options(store_id=source.SHOP,profile_id=PROFILE,ad_type="SP",
               parent_asin=source.PARENT,child_asin=source.CHILD,release_id=source.RELEASE,
               start_date=PREVIOUS,end_date=DAY)
        self.ctx=case.ctx
        self.extra={}
        self.links={(DAY,CID,GID):([source.CHILD],[source.CHILD])}
        self.refs={DAY:replace(case.refs[PREVIOUS],day=DAY)}
        case.links.side_effect=None
        case.links.return_value=self.links,self.refs,self.extra
        self.sample=dict(observed_at=AT,phase="snapshot",source="lingxing-mcp",
                         serving_status="CAMPAIGN_OUT_OF_BUDGET",base_budget="20.00")
        self.timing=self.enterContext(patch.object(timing,"directory_templates",create=True,return_value={CID:self.sample}))
        original=case.execute
        def execute(sql,args=None):
            if sql!=budget._BATCH_ROWS:
                return original(sql,args)
            bid,requested=args
            ep=next(i for i in (48,50) if digest(str(i))==bid)
            rows=case.data[ep]
            return [(str(r["campaign_id"]),1,n,len(rows),case.at[ep],canonical(r))
                    for n,r in enumerate(rows,1) if str(r["campaign_id"]) in requested]
        self.sql=self.enterContext(patch.object(case,"execute",side_effect=execute))

    def attach(self,ids=(CID,),sources=None,q=None):
        case=self.case
        q=q or self.q
        if sources is None:
            sources=campaigns.snapshots(case,self.ctx,q,endpoint_ids={48,50})
        rows=[dict(campaign_id=cid,ad_type="SP",ad_group_id=None,profile_id=PROFILE,
                   snapshot=dict(budget=dict(amount=None)),metrics=dict(spend="93.26")) for cid in ids]
        budget.attach(case,self.ctx,q,q.start_date,q.end_date,sources,rows)
        for row in rows:
            self.assertEqual(row["metrics"],{"spend":"93.26"})
            self.assertIsNone(row["snapshot"]["budget"]["amount"])
        return [r["budget_context"] for r in rows]

    def test_distinct_contract_keeps_only_two_amounts_and_separate_page_times(self):
        self.case.at[48]=source.EARLIER
        row,=self.attach()
        self.assertEqual(row,dict(release_id=source.RELEASE,profile_id=PROFILE,campaign_id=CID,
                   currency="USD",timezone=PT.key,day=str(DAY),source="lingxing-openapi",
                   observed_at=source.EARLIER.astimezone(PT).isoformat(timespec="seconds"),
                   daily_budget="21.051",template=self.sample))
        self.timing.assert_called_once_with(self.case,self.ctx,source.SCOPE,DAY,{CID})
        self.assertEqual(self.case.links.call_args.kwargs,dict(campaign_wide=True,campaign_ids={CID}))
        self.assertFalse(any(k in str(row) for k in ("portfolio_id","sku","user_name","receipt_id")))
        self.timing.side_effect=InvalidEvidence("corrupt_timing_page")
        second,=self.attach()
        self.assertEqual(second,dict(row,template=None))

    def test_campaign_veto_and_different_day_do_not_spread_to_other_rows(self):
        case=self.case
        case.data[48].append(dict(case.data[48][0],campaign_id=SECOND,daily_budget="0"))
        case.data[50].append(source.row(ad_id=199,campaign_id=SECOND,asin=source.CHILD))
        # A paused ad linked to a non-pilot child disqualifies the entire campaign.
        case.data[50].append(source.row(ad_id=23,ad_group_id=42,state="archived",asin=source.FOREIGN))
        self.links[PREVIOUS,SECOND,GID]=([source.CHILD],[source.CHILD])
        self.refs[PREVIOUS]=case.refs[PREVIOUS]
        with patch("v6_timing_roster.confirmed",return_value={}) as roster:
            first,second=self.attach((CID,SECOND))
            roster.assert_called_once_with(case,self.ctx,source.SCOPE,DAY)
        self.assertIsNone(first)
        self.assertEqual(second["daily_budget"],"0")
        self.assertIsNone(second["template"])
        self.timing.assert_not_called()
        self.assertEqual(sum(c.args[0]==budget._BATCH_ROWS for c in self.sql.call_args_list),2)
        self.assertEqual(case.links.call_count,1)
        with patch("v6_timing_roster.confirmed",return_value={SECOND:{(GID,"123",source.CHILD)}}):
            self.timing.return_value={SECOND:self.sample}
            _,authorized=self.attach((CID,SECOND))
            self.assertEqual(authorized["template"],self.sample)
            self.timing.assert_called_once_with(case,self.ctx,source.SCOPE,DAY,{SECOND})

    def test_wrong_manifest_wrong_dates_and_snapshot_only_cannot_authorize(self):
        with patch.dict(self.ctx,manifest_sha256=digest("wrong")):
            self.assertEqual(self.attach(),[None])
        with patch.dict(self.case.at,{48:source.STAMP+timedelta(seconds=8)}):
            self.assertEqual(self.attach(),[None])
        with patch.dict(self.case.at,{48:source.STAMP-timedelta(days=1)}):
            self.assertEqual(self.attach(),[None])
        self.assertEqual(self.attach(q=replace(self.q,end_date=PREVIOUS)),[None])
        self.assertEqual(self.attach(q=replace(self.q,ad_group_id=GID)),[None])
        self.links.clear()
        self.assertEqual(self.attach(),[None])
        self.timing.assert_not_called()

    def test_unknown_sibling_or_invalid_page_cannot_enable_a_budget(self):
        for which,key,v in [(50,"ad_id",21),(50,"asin",None),(50,"sid",9),
                            (50,"profile_id","9999"),(50,"currency_code","CAD"),
                            (48,"sponsored_type","sd"),(48,"daily_budget",-1)]:
            with self.subTest(key=key),patch.dict(self.case.data[which][-1],{key:v}):
                self.assertEqual(self.attach(),[None])
        self.case.broken.add(48)
        self.assertEqual(self.attach(),[None])
        self.case.broken.clear()
        self.case.source[50]="extracted"
        self.assertEqual(self.attach(),[None])
        self.timing.assert_not_called()

    def test_only_selected_publication_days_can_supply_supplemental_product_proof(self):
        self.refs[DAY]=replace(self.refs[DAY],state="missing")
        self.extra[DAY]=dict(capture_id=digest("cap"),manifest_sha256=digest("seal"),
           row_count=3,first_seen=source.EARLIER,last_seen=source.STAMP)
        self.assertIsNotNone(self.attach()[0])
        for changes in (dict(targeted_children=[source.CHILD]),dict(partial=True),dict(pending=True),
                        dict(last_seen=self.ctx["published"]+timedelta(seconds=1))):
            with patch.dict(self.extra[DAY],changes):
                self.assertEqual(self.attach(),[None])

    def test_batched_report_checks_all_dates_and_siblings_before_filtering(self):
        q=self.q
        db=MagicMock()
        inventory={(day,linked.PRODUCT,""):replace(self.refs[DAY],day=day) for day in (DAY,PREVIOUS)}
        def row(day,cid):
            return day,cid,GID,True,[source.CHILD],[source.CHILD]
        records=[row(PREVIOUS,CID),row(DAY,CID),row(DAY,SECOND),
                 (DAY,CID,"999",False,[source.FOREIGN],None)]
        self.ctx.update(intraday=True,closed_through=PREVIOUS)
        def with_clock(sql,*_):
            if "SELECT (clock_timestamp()" in sql:
                return MagicMock(fetchone=lambda:(DAY,))
            return db.execute.return_value
        db.execute.side_effect=with_clock
        db.execute.return_value=records
        with patch.object(linked,"select_batches",return_value=inventory),patch("v6_mcp_product.selected",return_value={}):
            def query(opts=q,ids=None,wide=True):
                return linked.focus_links(db,self.ctx,PROFILE,[PREVIOUS,DAY],opts,
                                   campaign_wide=wide,campaign_ids=ids)[0]
            self.assertEqual(set(query(ids={CID,SECOND})),{(DAY,SECOND,GID)})
            sql,args=db.execute.call_args.args
            self.assertIn("WHERE cid=ANY",sql)
            self.assertNotIn("WHERE child_asin=ANY",sql)
            self.assertEqual(args["campaign_ids"],sorted([CID,SECOND]))
            db.execute.return_value=records[::-1]
            self.assertEqual(set(query(ids={CID,SECOND})),{(DAY,SECOND,GID)})
            for bad in (set(),{""},{CID,"outside"},{str(n+1) for n in range(201)}):
                with self.assertRaises(InvalidEvidence):
                    query(ids=bad)
            with self.assertRaises(InvalidEvidence):
                query(ids={CID},wide=False)
            db.execute.return_value=[records[0],records[-1]]
            self.assertEqual(query(replace(q,campaign_id=CID)),{})
