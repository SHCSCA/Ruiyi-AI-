from datetime import date
from decimal import Decimal
from unittest.mock import patch, MagicMock
import json
import unittest

from fastapi import FastAPI
from fastapi.testclient import TestClient
from v6_metrics import InvalidEvidence
from v6_read import Filters, _facts
import v6_chat as chat
import v6_data_routes as data
import v6_audit_routes as audit
import v6_legacy as legacy


class Contract(unittest.TestCase):
    def setUp(self):
        self.app=FastAPI()
        for r in (chat.router,data.router,audit.router):
            self.app.include_router(r)
        self.client=TestClient(self.app)
        self.ctx={"store_id":"test","stage":"preview","release_id":3,"scope_id":"s",
                  "first":date(2026,11,1),"last":date(2026,12,13),"closed_through":date(2026,12,12),
                  "batches":{date(2026,12,6):"b"}}

    def test_closed_presets_match_the_pinned_version_while_today_advances(self):
        from datetime import datetime,timezone
        with patch.object(data,"connect") as conn,patch.object(data,"current",return_value=self.ctx):
            query=conn.return_value.__enter__.return_value.execute
            query.return_value.fetchone.return_value=(datetime(2026,12,14,9,tzinfo=timezone.utc),[])
            result=self.client.get("/api/v1/stores?release_id=3").json()["data"]
            self.assertEqual(result["periods"]["7d"],dict(start_date="2026-12-06",end_date="2026-12-12"))
            self.assertEqual(result["periods"]["30d"]["end_date"],"2026-12-12")
            self.assertEqual(result["periods"]["today"]["end_date"],"2026-12-14")
            self.assertEqual(result["periods"]["yesterday"]["end_date"],"2026-12-13")

    def test_period_badge_uses_exact_daily_inputs_including_old_checks(self):
        a,b=date(2026,12,6),date(2026,12,7)
        ctx=dict(self.ctx,batches={a:"day1",b:"day2"})
        same={"daily":{str(a):"day1",str(b):"day2"},"reference":"fresh"}
        self.assertTrue(audit._same_inputs(ctx,"period_v1",a,b,same))
        for stage,ok in (("preview",True),("verified",False),("",False),(None,True)):
            self.assertEqual(audit._same_inputs(ctx,"period_v1",a,b,dict(same,stage=stage)),ok)
        for docs in ({str(a):"other",str(b):"day2"},{str(a):"day1"},{}):
            self.assertFalse(audit._same_inputs(ctx,"period_v1",a,b,dict(same,daily=docs)))
        self.assertFalse(audit._same_inputs(ctx,"period_v1",a,b,dict(same,reference="day1")))
        self.assertTrue(audit._same_inputs(ctx,"daily_recheck_v1",a,a,dict(left="other",right="day1")))
        self.assertFalse(audit._same_inputs(ctx,"daily_recheck_v1",a,a,dict(left="other",right="day2")))
        self.assertIsNone(audit._same_inputs(ctx,"sp_campaign_reports_v1",a,b,{}))

    def test_check_list_and_drilldown_select_the_bound_stage_before_pagination(self):
        for stage in ("preview","verified"):
            ctx = dict(self.ctx, published="2026-12-14T00:00:00Z",stage=stage)
            with patch.object(audit,"connect") as conn,patch.object(audit,"current",return_value=ctx):
                query=conn.return_value.__enter__.return_value.execute
                query.return_value.fetchall.return_value=[(0,None)]
                query.return_value.fetchone.return_value=None
                self.assertEqual(self.client.get("/api/v2/audit/checks").status_code,200)
                self.assertEqual(self.client.get("/api/v2/audit/checks/other").status_code,404)
                for request in query.call_args_list:
                    sql,args=request.args
                    self.assertIn("kind<>'period_v1' OR inputs->>'stage' IS NULL OR inputs->>'stage'=%s",sql)
                    self.assertEqual(args[args.index(ctx["scope_id"])-1],stage)

    def test_product_summary_available_outside_first_page_without_private_fields(self):
        a,b=date(2026,12,6),date(2026,12,7)
        ctx=dict(self.ctx,batches={a:"a",b:"b"},published="2026-12-14T00:00:00Z")
        summary={"rows":20,"difference_count":0,"fields":["amount","spend","operator"],
                 "daily_totals":{"amount":"50.01","operator":"private-field"},"selected":"private-field",
                 "control_totals":{"amount":"50.01"}}
        with patch.object(audit,"connect") as conn,patch.object(audit,"current",return_value=ctx):
            q=conn.return_value.__enter__.return_value.execute
            for left,valid in [("a",True),("old",False)]:
                doc=dict(stage=ctx["stage"],daily={str(a):left,str(b):"b"},reference="c")
                q.return_value.fetchone.return_value=("period_v1",[],None,a,b,doc,summary)
                r=self.client.get("/api/v2/audit/checks/id?page=2")
                self.assertEqual(r.status_code,200)
                self.assertNotIn("private-field",r.text)
                item=r.json()["product_summary"]
                if valid:
                    self.assertEqual(item["fields"],["amount","spend"])
                    self.assertEqual(item["control_totals"]["amount"],"50.01")
                else:
                    self.assertIsNone(item)

    def test_ad_changes_separate_missing_and_attribution_without_losing_units(self):
        def item(n,clicks,cost,orders,units,sales):
            return dict(campaign_id=str(n),delta=dict(clicks=clicks,cost=cost,orders=orders,units=units,sales=sales))
        pair=dict(changed=[item(1,1,1,0,0,0),item(2,0,0,0,1,0),item(3,1,0,0,0,4),
                           item(4,1,2,1,0,None)],not_returned_right={"7":{"cost":0}})
        raw=dict(changed_campaigns=4,cost_difference_campaigns=2,cost_differences=["private"],
                 not_returned_right=1)
        cost,report=audit._ad_breakdown(pair,raw,"cost")
        self.assertEqual([x["campaign_id"] for x in cost],["1","4"])
        self.assertEqual(report["movement_counts"],dict(cost=2,traffic_only=1,attribution_only=1,both=1))
        self.assertNotIn("cost_differences",report)
        items,_=audit._ad_breakdown(pair,raw,"attribution_only")
        self.assertEqual(items,[pair["changed"][1]])
        self.assertEqual(audit._ad_breakdown(pair,raw,"not_returned_right")[0],[{"campaign_id":"7","reported":{"cost":0}}])
        with self.assertRaisesRegex(InvalidEvidence,"inconsistent_cost_count"):
            audit._ad_breakdown(pair,dict(raw,cost_difference_campaigns=3),"cost")

    def _sp_input(self):
        from v6_ad_compare import compare
        def row(cost,clicks=1):
            return dict(cost=Decimal(cost),clicks=clicks,orders=0,units=0,sales=Decimal("0.00"))
        amounts={"111":row("1.30",2),"222":row("1.20"),"333":row("0",0)}
        outcome,calculated=compare(dict(placement=amounts,product=amounts,
                                        keyword={"111":row("0.30")},target={"222":row("1.20")}))
        self.assertEqual(outcome,"different")
        selected={k:dict(source="extracted" if k in ("placement","product") else "response",
                    received_pt="2026-12-14T01:59:05+00:00",received=n,expected=n,pages=1,state="captured",
                    batch_id="secret",request={"token":"secret"}) for k,n in
                    (("placement",3),("product",3),("keyword",1),("target",1))}
        summary=dict(grain=dict(profile_id="secret",window_days=7),selected=selected,issues={},
                     totals=calculated["totals"],incomplete_metrics=False,debug="secret")
        return summary,calculated["comparisons"]["placement_minus_search"],calculated["differences"]

    def test_safe_sp_receipts_on_list_and_detail(self):
        summary,report,diffs=self._sp_input()
        day=date(2026,12,6)
        stamp="2026-12-14T03:00:00+00:00"
        ctx=dict(self.ctx,published=stamp)
        summary["totals"]["keyword"]["query"]="secret"
        report["reported_delta"]["profile_id"]="secret"
        report["batch_id"]="secret"
        diffs["placement_minus_search"]["changed"][0]["campaign_name"]="secret"
        with patch.object(audit,"connect") as db,patch.object(audit,"current",return_value=ctx):
            query=db.return_value.__enter__.return_value.execute
            query.return_value.fetchall.return_value=[(1,"a",day,day,audit.SP_KIND,"different",stamp,
                                                       summary,report["reported_delta"],1,None)]
            query.return_value.fetchone.return_value=(audit.SP_KIND,diffs,report,day,day,None,summary)
            listing=self.client.get("/api/v2/audit/checks?release_id=3")
            detail=self.client.get("/api/v2/audit/checks/a?release_id=3&subject=cost")
            for response in (listing,detail):
                self.assertEqual(response.status_code,200)
                self.assertNotIn("secret",response.text)
                self.assertNotIn("profile_id",response.text)
                self.assertNotIn("batch_id",response.text)
            item=listing.json()["items"][0]
            evidence=detail.json()["ad_evidence"]
            self.assertEqual(evidence,item["summary"])
            self.assertEqual(evidence["extracted"],["placement","product"])
            self.assertEqual(evidence["window_days"],7)
            self.assertEqual(evidence["sources"]["product"],dict(status="complete",source="extracted",
                             received=3,expected=3,pages=1,received_pt="2026-12-13T17:59:05-08:00"))
            self.assertEqual(evidence["sources"]["keyword"]["source"],"response")
            self.assertEqual(evidence["totals"]["search"]["cost"],"1.50")
            self.assertEqual(set(evidence["totals"]["target"]),set(audit.SP_FIELDS))
            self.assertEqual(detail.json()["detail_status"],"ready")
            self.assertEqual(detail.json()["items"][0]["campaign_id"],"111")
            for source in summary["selected"].values():
                source["source"]="response"
            all_raw=self.client.get("/api/v2/audit/checks/a?release_id=3").json()["ad_evidence"]
            self.assertEqual(all_raw["extracted"],[])
            self.assertTrue(all(x["source"]=="response" for x in all_raw["sources"].values()))

    def test_missing_incomplete_and_confirmed_empty_never_imply_a_zero_gap(self):
        day=date(2026,12,12)
        with patch.object(audit,"connect") as db,patch.object(audit,"current",return_value=dict(self.ctx,published="now")):
            query=db.return_value.__enter__.return_value.execute
            for expected in ("missing","empty","incomplete","bad_time"):
                summary,report,diffs=self._sp_input()
                last=summary["selected"]["target"]
                if expected=="missing":
                    del summary["selected"]["target"]
                    summary["issues"]["target"]="missing_batch"
                elif expected=="empty":
                    last.update(received=0,expected=0,state="empty")
                    summary["issues"]["target"]="batch_empty"
                elif expected=="bad_time":
                    last["received_pt"]="2026-12-13T18:00:01"
                else:
                    last["received"]=0
                query.return_value.fetchone.return_value=(audit.SP_KIND,diffs,report,day,day,None,summary)
                result=self.client.get("/api/v2/audit/checks/a?release_id=3").json()
                evidence=result["ad_evidence"]
                last=evidence["sources"]["target"]
                self.assertEqual(last["status"],"incomplete" if expected=="bad_time" else expected)
                if expected=="empty":
                    self.assertEqual(last["received"],0)
                if expected=="missing":
                    self.assertIsNone(last["received"])
                self.assertEqual(evidence["coverage"],"insufficient")
                self.assertTrue(all(v is None for v in evidence["totals"].values()))
                self.assertEqual(result["detail_status"],"unavailable")
                self.assertIsNone(result["subject_total"])
                self.assertEqual(result["items"],[])
                self.assertEqual(result["summary"],{})

    def test_filters_distinguish_empty_no_match_page_and_single_sided_zero(self):
        summary,report,diffs=self._sp_input()
        day=date(2026,12,12)
        with patch.object(audit,"connect") as db,patch.object(audit,"current",return_value=dict(self.ctx,published="now")):
            query=db.return_value.__enter__.return_value.execute
            query.return_value.fetchone.return_value=(audit.SP_KIND,diffs,report,day,day,None,summary)
            def detail(query):
                return self.client.get("/api/v2/audit/checks/a?release_id=3&"+query).json()
            no_hits=detail("subject=cost&search=zzz")
            self.assertEqual(no_hits["subject_total"],1)
            self.assertEqual(no_hits["total"],0)
            self.assertEqual(no_hits["detail_status"],"no_match")
            self.assertEqual(no_hits["summary"]["reported_delta"]["cost"],"1.00")
            self.assertEqual(detail("subject=attribution_only")["detail_status"],"empty")
            self.assertEqual(detail("subject=cost&page=2")["detail_status"],"page_empty")
            zero=detail("subject=not_returned_right")
            self.assertEqual(zero["items"][0]["reported"]["cost"],"0")
            self.assertNotIn("delta",zero["items"][0])
            self.assertEqual(audit._ad_status({"common_campaigns":0},"changed",0,0,1,10),"no_common")
            self.assertEqual(audit._ad_status({"common_campaigns":0},"not_returned_left",1,1,1,10),"ready")

    def test_incomplete_metrics_keep_known_values_and_missing_sets_fail_closed(self):
        summary,report,diffs=self._sp_input()
        summary["totals"]["placement"]["sales"]=None
        summary["grain"]["window_days"]=1
        safe=audit._ad_evidence(summary)
        self.assertEqual(safe["window_days"],1)
        self.assertTrue(safe["incomplete_metrics"])
        self.assertIsNone(safe["totals"]["placement"]["sales"])
        self.assertEqual(safe["totals"]["placement"]["cost"],Decimal("2.50"))
        pair=diffs["placement_minus_search"]
        with self.assertRaisesRegex(InvalidEvidence,"missing_unknown"):
            audit._ad_breakdown(pair,dict(report,unknown_campaigns=1),"unknown")
        with self.assertRaisesRegex(InvalidEvidence,"incomplete_one_sided"):
            audit._ad_breakdown(dict(pair,not_returned_right={}),report,"not_returned_right")
        pair["not_returned_right"]["333"]["cost"]=Decimal("1.00")
        with self.assertRaisesRegex(InvalidEvidence,"inconsistent_single_side_cost"):
            audit._ad_breakdown(pair,report,"not_returned_right")

    def test_right_side_is_selected_and_historical_check_sums_are_not_replaced(self):
        from v6_metrics import ADDITIVE
        db=MagicMock()
        day=date(2026,12,6)
        ctx=dict(self.ctx,sid=39,published="2026-12-14T04:00:00Z")
        def totals(batch,sales):
            values=dict.fromkeys(ADDITIVE,Decimal(0))
            values.update(amount=Decimal(1000),spend=Decimal(100),ad_sales_amount=Decimal(sales))
            return (batch,*[values[k] for k in ADDITIVE])
        db.execute.return_value.fetchall.return_value=[totals("b",500),totals("a",400)]
        pair=dict(left="a",right="b")
        side,both=audit._daily_both(db,ctx,day,pair)
        self.assertEqual(side,"right")
        self.assertEqual(both["left"]["acos"],25)
        self.assertEqual(both["right"]["acos"],20)
        self.assertIsNone(audit._daily_both(db,dict(ctx,batches={day:"new"}),day,pair)[0])
        db.execute.return_value.fetchall.return_value=[totals("b",500)]
        self.assertEqual(audit._daily_both(db,ctx,day,pair),("right",None))

    def test_interface_history_uses_both_cutoffs_and_store_binding(self):
        from datetime import datetime, timezone
        when=datetime(2026,12,14,4,tzinfo=timezone.utc)
        ctx=dict(self.ctx,sid=44,published=when)
        with patch.object(audit,'connect') as conn,patch.object(audit,'current',return_value=ctx):
            query=conn.return_value.__enter__.return_value.execute
            query.return_value.fetchall.return_value=[]
            query.return_value.fetchone.side_effect=[(False,False,False),(when,)]
            r=self.client.get('/api/v2/audit/interfaces?release_id=3&endpoint_id=53')
            self.assertFalse(r.json()['progress_available'])
            self.assertEqual(r.status_code,200)
            sql,args=query.call_args_list[1].args
            self.assertIn("b.sid=%s",sql)
            self.assertIn("b.received_at<=%s AND b.verified_at<=%s",sql)
            self.assertEqual(args[:5],(53,"test",44,when,when))

    def test_closed_day_counts_do_not_promote_extracted_or_partial_history(self):
        db=MagicMock()
        ctx=dict(self.ctx,sid=11,published='2026-12-14T06:00:00Z',first=date(2026,12,10))
        db.execute.return_value.fetchone.return_value=(3,2,1)
        self.assertEqual(data._closed_coverage(db,ctx),dict(days=3,native=2,matched=1))
        q=db.execute.call_args.args[0]
        self.assertIn("d.verified_at<=p.checked_at",q)
        self.assertIn("d.native AND d.after_close",q)
        for side in ("b","r"):
            self.assertIn(side+".page_count>0",q)
            self.assertIn(side+".received_at>=((d.report_date+1)::timestamp AT TIME ZONE 'America/Los_Angeles')",q)
        for wrong in ((2,2,1),(3,1,2)):
            db.execute.return_value.fetchone.return_value=wrong
            with self.assertRaisesRegex(InvalidEvidence,"incomplete_closed_day_inventory"):
                data._closed_coverage(db,ctx)
        self.assertEqual(data._closed_coverage(db,dict(ctx,closed_through=None)),dict(days=0,native=0,matched=0))

    def test_old_snapshot_never_reads_latest_task(self):
        from datetime import datetime, timezone
        when=datetime(2026,12,14,4,tzinfo=timezone.utc)
        ctx=dict(self.ctx,published=when,intraday=True,closed_through=None,batches={self.ctx["last"]:"old"})
        with patch.object(data,"connect") as conn,patch.object(data,"current",return_value=ctx), \
                patch.object(data,"readback",return_value={"release":4}) as reader:
            query=conn.return_value.__enter__.return_value.execute
            result=(when,None,1,"response",when)
            query.return_value.fetchone.side_effect=[result,result,("task",)]
            query.return_value.fetchall.return_value=[]
            old=self.client.get("/api/v2/sync?release_id=3")
            self.assertEqual(old.status_code,200)
            self.assertIsNone(old.json()["latest_task"])
            self.assertEqual(old.json()["server_today"],"2026-12-13")
            self.assertFalse(any("sys_capture_checkpoint" in c.args[0] for c in query.call_args_list))
            reader.assert_not_called()
            ctx["release_id"]=4
            self.assertEqual(self.client.get("/api/v2/sync").json()["latest_task"],{"release":4})
            latest=[c.args[0] for c in query.call_args_list if "sys_capture_checkpoint" in c.args[0]]
            self.assertEqual(len(latest),1)
            self.assertIn("q.phase='intraday'",latest[0])
            self.assertIn("ORDER BY q.slot DESC",latest[0])
            self.assertIn("q.report_date=%s",latest[0])
            self.assertIn("q.slot<=transaction_timestamp()",latest[0])
            reader.assert_called_once()

    def test_filter_scope_matches_across_metrics_and_directory(self):
        with patch.object(data,"connect"),patch.object(data,"current",return_value=self.ctx), \
                patch.object(data,"overview",return_value={}) as totals,patch.object(data,"products",return_value={}) as catalog:
            for endpoint,fn in (("metrics",totals),("products",catalog)):
                r=self.client.get(f"/api/v2/{endpoint}?category=shower&unassigned=true&release_id=3")
                self.assertEqual(r.status_code,200)
                self.assertEqual(fn.call_args.kwargs["category"],"shower")
                self.assertTrue(fn.call_args.kwargs["unassigned"])
                self.assertEqual(fn.call_args.args[3],3)

    def test_reject_ignored_or_shadowed_scope_before_query(self):
        with patch.object(data,"connect") as connect:
            for endpoint in ("metrics","products"):
                for query in ("category=tub&category=ALL","category=typo","categories=faucet",
                              "release_id=3&release_id=4","sku=X&sku=Y"):
                    with self.subTest(endpoint=endpoint,query=query):
                        self.assertEqual(self.client.get(f"/api/v2/{endpoint}?{query}").status_code,422)
            connect.assert_not_called()

    def test_store_day_revision_percentages_are_already_scaled(self):
        from v6_metrics import ADDITIVE
        from v6_reconcile import totals
        def snapshot(sales):
            row={**dict.fromkeys(ADDITIVE,Decimal(0)), "amount":Decimal('17664.94'),
                 "spend":Decimal('2104'), "ad_sales_amount":Decimal(sales)}
            return totals({"test":row})
        old,new=snapshot("9017.26"),snapshot("9262.72")
        report=data.revision_impact(old,new)
        self.assertEqual(report["acos"],dict(old="23.33",new="22.71",delta="-0.62"))
        self.assertEqual(report["tacos"]["delta"],"0.00")
        self.assertEqual(report["roas"],dict(old="4.29",new="4.40",delta="0.12"))
        self.assertEqual(data.revision_impact(new,old)["roas"]["delta"],"-0.12")
        self.assertEqual(data.revision_impact(snapshot("9262.71"),new)["acos"]["delta"],"0.00")
        self.assertEqual(data.revision_impact(old,snapshot("9010"))["acos"]["delta"],"0.02")
        self.assertEqual(report["ad_sales_amount"]["delta"],"245.46")
        self.assertIsNone(data.revision_impact(snapshot(0),new)["acos"]["delta"])
        with self.assertRaisesRegex(InvalidEvidence,"inconsistent_revision_summary"):
            data.revision_impact({**old,"acos":Decimal(".2333")},new)

    def test_filtered_revisions_cannot_display_store_totals(self):
        with patch.object(data,"connect") as db, patch.object(data,"current",return_value=self.ctx), \
                patch.object(data,"revision_days") as summary:
            db.return_value.__enter__.return_value.execute.return_value.fetchall.return_value=[
                (1,date(2026,12,6),"observation",{"asin":"TEST","field":"acos","left":"0.23","right":"0.22"})]
            r=self.client.get("/api/v2/releases/3/changes?child_asin=TEST")
            self.assertEqual(r.status_code,200)
            self.assertIsNone(r.json()["impact_scope"])
            self.assertEqual(r.json()["impacts"],[])
            summary.assert_not_called()
            summary.return_value=[dict(changed_fields=1)]
            r=self.client.get("/api/v2/releases/3/changes")
            self.assertEqual(r.json()["impact_scope"],"store_day")
            self.assertEqual(len(r.json()["impacts"]),1)
            summary.return_value=[]
            with self.assertRaisesRegex(InvalidEvidence,"incomplete_revision_history"):
                self.client.get("/api/v2/releases/3/changes")

    def test_live_task_rejects_history_and_unbound_scope(self):
        task="f"*64
        with patch.object(data,"connect") as connect, patch.object(data,"current",return_value=self.ctx), \
                patch.object(data,"readback",return_value={"status":"pending"}) as reply:
            db=connect.return_value.__enter__.return_value
            db.execute.return_value.fetchone.return_value=None
            for key in ("z"*64,task):
                self.assertEqual(self.client.get("/api/v2/sync/tasks/"+key).status_code,404)
            reply.assert_not_called()
            query,params=db.execute.call_args.args
            for clause in ("store_id=%s","scope_id=%s","endpoint=%s","phase='intraday'","task_key=%s"):
                self.assertIn(clause,query)
            self.assertEqual(params,("test","s",data.PERFORMANCE,task))
            db.execute.return_value.fetchone.return_value=(1,)
            self.assertEqual(self.client.get("/api/v2/sync/tasks/"+task).json(),{"status":"pending"})
            reply.assert_called_once_with(db,self.ctx,task)

    def test_admin_only_refresh(self):
        with patch.object(data,"connect") as connect:
            self.assertEqual(self.client.post("/api/v2/sync/refresh").status_code,403)
            connect.assert_not_called()

    def test_date_and_decimal_json(self):
        self.assertEqual(data.date_options(self.ctx,None,None),(date(2026,11,13),date(2026,12,12)))
        self.assertEqual(json.loads(data.response({"amount":Decimal("123.00050")}).body),
                         {"amount":"123.00050"})
        with self.assertRaisesRegex(InvalidEvidence,"outside_release_scope"):
            data.date_options(self.ctx,date(2026,10,1),None)

    def test_catalog_filters_before_aggregate_and_preserve_unassigned(self):
        release=MagicMock()
        filters=Filters.parse(["P"],None,None,False,True,"unclassified")
        sql,args=_facts(release,filters)
        self.assertIn("OR d.parent_asin IS NULL",sql)
        self.assertIn("v6.dim_parent_categories",sql)
        self.assertEqual(args[-2:],[["P"],"unclassified"])
        with self.assertRaises(InvalidEvidence):
            Filters.parse(None,None,None,False,True)
        with self.assertRaises(InvalidEvidence):
            Filters.parse(None,None,None,False,False,"unknown")

    def test_activity_roster_distinguishes_missing_evidence_from_zero_and_current_ledger(self):
        ctx=dict(self.ctx,sid=1)
        with patch.object(audit,"connect") as db, patch.object(audit,"current",return_value=ctx), \
                patch("v6_campaign_coverage.inspect") as inspect:
            db.return_value.__enter__.return_value.execute.return_value.fetchone.return_value=(False,0,True)
            inspect.side_effect=[InvalidEvidence("no_native_sp_roster"),dict(mode="staged",release=None)]
            result=self.client.get("/api/v2/audit/campaign-coverage?release_id=3")
            self.assertEqual(result.status_code,200)
            payload=result.json()
            self.assertFalse(payload["configured"])
            self.assertEqual(payload["release_id"],3)
            self.assertIsNone(payload["published"])
            self.assertEqual(payload["ledger"]["mode"],"staged")
            self.assertEqual([call.kwargs for call in inspect.call_args_list],[{"staged":False},{"staged":True}])
            db.return_value.__enter__.return_value.execute.return_value.fetchone.return_value=(True,0,False)
            result=self.client.get("/api/v2/audit/campaign-coverage?release_id=3")
            self.assertIsNone(result.json()["ledger"])
            self.assertFalse(result.json()["configured"])

    def test_zero_sales_raw_values_and_location(self):
        with patch.object(audit,"connect") as db, patch.object(audit,"current",return_value=self.ctx):
            cur=db.return_value.__enter__.return_value.execute.return_value
            cur.fetchall.return_value=[(1,"X","P",Decimal("0.12"),0,0,Decimal(1),Decimal(1),Decimal(0),3,7)]
            result=self.client.get("/api/v2/audit/zero-sales?release_id=3&day=2026-12-06")
        self.assertEqual(result.headers["cache-control"],"no-store")
        row=result.json()["items"][0]
        self.assertEqual(row["display"],dict(acos="100.00",tacos="100.00",roas="0.00"))
        self.assertEqual((row["source_page"],row["source_row"]),(3,7))

    def test_legacy_reason_digest_compatible_with_early_receipts(self):
        src=legacy.Source("fixture","sqlite",{},1,disposition="partial")
        original=legacy.summarize(src,[legacy.Item.rejected("f"*64,"store_mismatch")])
        self.assertNotIn("rejected_reasons",original.descriptor)
        changed=legacy.summarize(src,[legacy.Item.rejected("f"*64,"other")])
        self.assertNotEqual(original.content_sha256,changed.content_sha256)
        src.descriptor.update(rejected_reasons={"store_mismatch":1})
        latest=legacy.summarize(src,[legacy.Item.rejected("f"*64,"store_mismatch")])
        self.assertEqual(latest.content_sha256,original.content_sha256)
        self.assertEqual(latest.descriptor["rejected_reasons"],{"store_mismatch":1})


class Answers(unittest.TestCase):
    def test_dates_by_pacific_calendar(self):
        today=date(2026,12,13)
        pairs={"近 7 天":("2026-12-06","2026-12-12"),"昨天":("2026-12-12",)*2,
               "今天":("2026-12-13",)*2,"12/06":("2026-12-06",)*2,
               "2026-11-30 至 2026-12-06":("2026-11-30","2026-12-06"),
               "上月":("2026-11-01","2026-11-30"),"上周":("2026-11-30","2026-12-06")}
        for text,values in pairs.items():
            self.assertEqual(tuple(map(str,chat.interval(text,today,None))),values)
        for text in ("昨天和今天","下周","12/06 和 12/07","2026年","12/32","近 0 天"):
            with self.assertRaises(ValueError):chat.interval(text,today,None)

    def test_no_ad_mutations_or_guessed_metrics(self):
        self.assertTrue(chat.UNSUPPORTED.search("修改预算并查看广告花费"))
        self.assertTrue(chat.UNSUPPORTED.search("昨天利润和 ACOS"))
        self.assertIsNone(chat.UNSUPPORTED.search("最近 7 天的销售额和 ACOS"))
        self.assertEqual(chat._fmt(Decimal("1.005"),"%"),"1.01%")
        self.assertEqual(chat._fmt(None,"%"),"—")
