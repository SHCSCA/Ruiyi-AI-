"""Offline checks of pinned overview/ledger reads under the four-parent scope."""
import csv
from datetime import timedelta
from decimal import Decimal
import io
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

import test_v6_overview_routes as base
import v6_focus as focus
import v6_overview_routes as routes


PARENT="B0QA000018"
CHILD="B0QA000014"
OTHER="B0QA000032"
SECOND=sorted(focus.members(OTHER))[0]
DAY=timedelta(days=1)


class FocusedViews(TestCase):
    def setUp(self):
        self.active=self.enterContext(patch.object(focus,"active",return_value=True))
        self.actual_overview=routes.v6_read.overview
        self.case=base.CompatibleViews()
        self.addCleanup(self.case.doCleanups)
        self.case.setUp()
        self.case.members=[(PARENT,CHILD,"faucet",1,True)]
        self.client=self.case.client
        self.cache=self.enterContext(patch("v6_pc_pages.ownership",side_effect=AssertionError("whole-store ownership")))
        self.case.products.side_effect=self.page

    def page(self,*args,**options):
        data=self.case.page(*args,**options)
        for item in data["items"]:
            child=options["level"]=="child"
            item.update(parent_asin=PARENT,child_asin=CHILD if child else None,
                        group_key="child:"+CHILD if child else "parent:"+PARENT)
        return data

    def test_all_card_trend_contribution_and_ledger_entry_points_reject_wrong_scope(self):
        for path in ("overview/summary-cards","overview/trend","overview/category-contribution",
                     "overview/parent-contribution","overview/today","overview/action-center",
                     "daily/period-logs","daily/period-logs?export=csv","daily/snapshot",
                     "daily/export","daily/anomalies"):
            for filters in (dict(parent_asin=base.PARENT),dict(child_asin=base.CHILD),
                            dict(parent_asin=PARENT,child_asin=SECOND)):
                with self.subTest(path=path,filters=filters):
                    url="/api/v1/"+path.split("?")[0]
                    if "?" in path:
                        filters["export"]="csv"
                    reply=self.client.get(url,params=filters)
                    self.assertEqual(reply.status_code,403)
                    self.assertNotIn(CHILD,reply.text)
        self.case.connect.assert_not_called()

    def test_summary_prior_membership_and_ledger_use_matching_scope(self):
        data=self.case.get("overview/summary-cards",**base.CLOSED,paired=True)
        self.assertEqual((data["focus_active"],data["focus_parent_count"],data["focus_child_count"]),(True,4,28))
        self.assertEqual((data["parent_count"],data["child_count"]),(1,1))
        self.assertEqual(data["parents"],[dict(parent_asin=PARENT,category="faucet")])
        metrics={card["metric"]:card["value"] for card in data["cards"]}
        self.assertEqual([metrics[k] for k in ("sales","spend","ad_sales","acos","tacos","roas")],
                         ["400.250","17.0","68","25.00","4.25","4.00"])
        self.assertEqual(self.case.overview.call_count,2)
        for call in self.case.overview.call_args_list:
            self.assertEqual(call.kwargs["parent_asin"],sorted(focus.PARENTS))
        trend=self.case.get("overview/trend",**base.CLOSED)
        self.assertEqual(trend["series"]["sales"],data["series"]["sales"])
        today=self.case.get("overview/today")
        self.assertEqual(today["ready_children"],1)
        log=self.case.get("daily/period-logs",**base.CLOSED)
        self.assertEqual([x["sales"] for x in log["items"]],["200.125","200.125"])
        items=self.case.get("overview/parent-contribution",**base.CLOSED)["items"]
        self.assertEqual([i["parent_asin"] for i in items],[PARENT])
        categories=self.case.get("overview/category-contribution",**base.CLOSED)["categories"]
        self.assertEqual([x["category"] for x in categories],["faucet"])
        SQL=[c.args[0] for c in self.case.db.execute.call_args_list if "range_agg" in c.args[0]]
        self.assertTrue(SQL)
        self.assertTrue(all(focus.SQL_FOCUS("d") in sql for sql in SQL))
        self.cache.assert_not_called()
        both=self.case.get("overview/summary-cards",parent_asin=PARENT.lower(),child_asin=CHILD.lower(),
                           start_date=str(base.YESTERDAY),end_date=str(base.YESTERDAY))
        self.assertEqual((both["parent_asin"],both["child_asin"]),(PARENT,CHILD))
        self.assertEqual(both["sources"]["acos"],"lingxing")

    def test_snapshot_and_both_export_types_are_bound_to_authorized_items(self):
        summary=self.client.get("/api/v1/daily/period-logs",params=dict(base.CLOSED,export="csv"))
        self.assertEqual(summary.status_code,200)
        def rows(reply):
            return list(csv.DictReader(io.StringIO(reply.content.decode("utf-8-sig"))))
        self.assertEqual([r["ROAS"] for r in rows(summary)],["4.00","4.00"])
        self.assertIn("28",rows(summary)[0]["统计范围"])
        report=self.case.get("daily/snapshot")
        reply=self.client.get("/api/v1/daily/export",params={"revision":report["export_revision"]})
        self.assertEqual(reply.status_code,200)
        row,=rows(reply)
        self.assertEqual((row["父 ASIN"],row["子 ASIN"],row["销售额"]),(PARENT,CHILD,"200.125"))
        self.assertEqual(row["统计范围"],rows(summary)[0]["统计范围"])
        self.assertEqual(self.case.products.call_args.kwargs["parent_asin"],sorted(focus.PARENTS))
        self.assertEqual(reply.headers["etag"],'"'+report["export_revision"]+'"')

    def test_all_28_members_and_prior_use_pair_sql_before_read_model_ratios(self):
        read=routes.v6_read
        self.case.overview.side_effect=self.actual_overview
        self.case.members=[(p,c,"faucet",1,True) for p in focus.PARENTS for c in focus.members(p)]
        def release(db,store,scope,release_id,start,end,stage):
            meta=dict(currency="USD",days=1,is_intraday=False,captured_at="2026-12-01T00:03:00-08:00",
                      source_updated_at=None,stage=stage)
            return read.Release(store,scope,release_id,start,end,80,{start:"selected"},meta)
        def query(sql,params=()):
            if read._STATS not in sql:
                return self.case.read_metadata(sql,params)
            self.assertIn(focus.SQL_FOCUS("d"),sql)
            self.assertEqual(params[-1],sorted(focus.PARENTS))
            current=params[3]==base.YESTERDAY
            values=dict.fromkeys(read.FIELDS,0)
            values.update(n=28,days=1,amount=Decimal("560" if current else "280"),
                          spend=Decimal(28),ads_sp_cost=Decimal(28),ad_sales_amount=Decimal(112),
                          acos=Decimal(99),tacos=Decimal(99),roas=Decimal(99))
            return SimpleNamespace(fetchall=lambda:[(day,*(values[k] for k in read._KEYS))
                                                    for day in (None,params[3])])
        self.case.db.execute.side_effect=query
        with patch.object(read,"_release",side_effect=release), \
             patch("v6_pc_pages.aggregate_rows",side_effect=AssertionError("full-store aggregation")):
            args=dict(start_date=str(base.YESTERDAY),end_date=str(base.YESTERDAY))
            report=self.case.get("overview/summary-cards",**args)
            self.assertEqual((report["parent_count"],report["child_count"]),(4,28))
            self.assertEqual(set(report["category_revisions"]),focus.PARENTS)
            self.assertEqual(report["receipts"][0]["child_count"],28)
            self.assertEqual(report["series"]["sales"],dict(current=["560"],previous=["280"]))
            log=self.case.get("daily/period-logs",**args)["items"][0]
            for key,value in (("sales","560"),("spend","28"),("acos","25.00"),("tacos","5.00"),("roas","4.00")):
                self.assertEqual(report["series"][key]["current"],[value])
                self.assertEqual(log[key],value)
        self.cache.assert_not_called()

    def test_stale_ownership_or_product_result_never_leaks_metadata_or_money(self):
        for parent,child in ((PARENT,SECOND),(None,CHILD),(base.PARENT,base.CHILD)):
            self.case.members=[(parent,child,"shower",10,True)]
            reply=self.client.get("/api/v1/overview/summary-cards",params=base.CLOSED)
            self.assertEqual(reply.status_code,503)
            self.assertNotIn(child,reply.text)
        self.case.overview.assert_not_called()
        self.case.members=[(PARENT,CHILD,"faucet",1,True)]
        self.case.products.side_effect=self.case.page
        for path in ("daily/export","daily/snapshot","overview/parent-contribution"):
            reply=self.client.get("/api/v1/"+path)
            self.assertEqual(reply.status_code,503)
            self.assertNotIn(base.CHILD,reply.text)
            self.assertNotIn("200.125",reply.text)

    def test_detail_page_revalidates_day_assignment_even_within_the_same_parent(self):
        older=base.YESTERDAY-DAY
        sibling=next(x for x in focus.members(PARENT) if x!=CHILD)
        self.case.members=[(PARENT,CHILD,"faucet",1,[[older,older]]),
                           (PARENT,sibling,"faucet",1,[[base.YESTERDAY,base.YESTERDAY]])]
        reply=self.client.get("/api/v1/daily/period-logs",params=dict(base.CLOSED,compare_base="t2"))
        self.assertEqual(reply.status_code,503)
        self.assertNotIn(CHILD,reply.text)
        self.assertNotIn(sibling,reply.text)

    def use_independent_release(self,manual=()):
        ctx=self.case.context
        ctx.update(release_kind="focus",release_id=focus.MIN_RELEASE,scope_id=focus.data_scope(ctx["sid"]),
                   published=self.case.clock)
        self.enterContext(patch.object(base,"IDENTITY",(ctx["store_id"],ctx["scope_id"],ctx["release_id"])))
        sources=focus.product_endpoints(ctx)
        self.source_days={day:("lingxing_mcp",sources[1]) if day>=base.YESTERDAY
                          else ("response",sources[0]) for day in ctx["batches"]}
        tables=focus.tables(ctx)
        def query(sql,params=()):
            if "range_agg" in sql:
                self.assertIn(tables.days,sql)
                self.assertIn(tables.facts,sql)
                self.assertIn(focus.SQL_FOCUS("d"),sql)
            if "b.received_at" not in sql:
                return self.case.read_metadata(sql,params)
            self.assertIn(tables.days,sql)
            self.assertIn(tables.batches,sql)
            self.assertIn(focus.product_test(ctx,"b"),sql)
            self.assertEqual(params[:3],base.IDENTITY)
            rows=[(day,ctx["batches"][day],self.case.clock,None,*self.source_days[day],day in manual)
                  for day,_ in base.v6_read._spans(params[3],params[4],"day") if day in self.source_days]
            return SimpleNamespace(fetchall=lambda:rows)
        self.case.db.execute.side_effect=query
        return sources

    def test_independent_cutover_has_one_origin_per_receipt_and_export_row(self):
        old,new=self.use_independent_release()
        data=self.case.get("overview/summary-cards",**base.CLOSED)
        self.assertEqual((data["release_kind"],data["source_kind"]),("focus","mixed"))
        self.assertEqual(data["source_days"],{"response":1,"lingxing_mcp":1})
        self.assertEqual([r["source_endpoint"] for r in data["receipts"]],[old,new])
        self.assertEqual([r["source_endpoint"] for r in data["previous_receipts"]],[old,old])
        self.assertEqual(data["source_endpoint"],old+" + "+new)
        day=self.case.get("overview/summary-cards",date_preset="yesterday")
        self.assertEqual((day["source_kind"],day["source_endpoint"]),("lingxing_mcp",new))
        self.assertEqual(day["previous_receipts"][0]["source_endpoint"],old)
        self.assertEqual(self.case.get("overview/today")["source_endpoint"],new)
        self.assertEqual(self.case.get("daily/snapshot")["source_endpoint"],new)
        log=self.case.get("daily/period-logs",**base.CLOSED)
        self.assertEqual([i["source_endpoint"] for i in log["items"]],[new,old])
        self.assertEqual([i["source_kind"] for i in log["items"]],["lingxing_mcp","response"])
        for path in ("overview/parent-contribution","overview/category-contribution","overview/trend"):
            self.assertEqual(self.case.get(path,**base.CLOSED)["source_kind"],"mixed")
        def export(path,params):
            reply=self.client.get("/api/v1/daily/"+path,params=params)
            self.assertEqual(reply.status_code,200)
            return list(csv.DictReader(io.StringIO(reply.content.decode("utf-8-sig"))))
        period=export("period-logs",dict(base.CLOSED,export="csv"))
        self.assertEqual([r["来源接口"] for r in period],[new,old])
        self.assertEqual([r["原件类型"] for r in period],["lingxing_mcp","response"])
        detail,=export("export",dict(report_date=str(base.YESTERDAY)))
        self.assertEqual((detail["子 ASIN"],detail["来源接口"]),(CHILD,new))
        self.assertFalse(any("v6.sys_release_day" in c.args[0] for c in self.case.db.execute.call_args_list))
        self.cache.assert_not_called()

    def test_manual_single_child_edit_keeps_sibling_provenance_in_ledger_and_exports(self):
        day=base.YESTERDAY
        api,mcp=self.use_independent_release(manual={day})
        self.source_days[day]="lingxing_openapi",api
        self.case.members.append((OTHER,SECOND,"shower",2,True))
        now=self.case.clock
        observations={CHILD:routes.Observation(now,None,"lingxing_openapi",api),
                      SECOND:routes.Observation(now-DAY,None,"lingxing_mcp",mcp)}
        def by_child(db,ctx,manual,selected):
            self.assertEqual(manual,{day:now})
            return {day:{child:observations[child] for _,child in selected}}
        self.enterContext(patch.object(routes,"by_child",side_effect=by_child))
        def report_rows(*args,**options):
            report=self.case.report(*args,**options)
            if not options.get("child_asin") and options.get("parent_asin")==sorted(focus.PARENTS):
                for row in [report["total"], *report["series"]]:
                    row["row_count"]*=2
            return report
        self.case.overview.side_effect=report_rows
        def page(*args,**options):
            row,=self.page(*args,**options)["items"]
            return {"items":[row,dict(row,group_key="child:"+SECOND,parent_asin=OTHER,child_asin=SECOND)],"total":2}
        self.case.products.side_effect=page
        args=dict(start_date=str(day),end_date=str(day))
        report=self.case.get("daily/period-logs",**args)
        self.assertEqual(report["source_days"],{"mixed":1})
        self.assertEqual(report["items"][0]["source_kind"],"mixed")
        self.assertEqual(set(report["receipts"][0]["source_endpoint"].split(" + ")),{api,mcp})
        row,=self.case.get("daily/period-logs",**args,child_asin=SECOND)["items"]
        self.assertEqual(row["source_endpoint"],mcp)
        self.assertEqual(row["source_received_at"],routes.v6_read._time(now-DAY))
        card=self.case.get("overview/summary-cards",**args,parent_asin=OTHER)
        self.assertEqual(card["last_sync_pst"],row["source_received_at"])
        self.assertEqual(card["receipts"][0]["captured_at"],row["source_received_at"])
        def export(path,**params):
            reply=self.client.get("/api/v1/daily/"+path,params=params)
            self.assertEqual(reply.status_code,200,reply.text)
            return list(csv.DictReader(io.StringIO(reply.content.decode("utf-8-sig"))))
        summary,=export("period-logs",**args,export="csv")
        self.assertEqual(summary["原件类型"],"mixed")
        self.assertEqual(summary["最早接收时刻（美西）"],row["source_received_at"])
        self.assertEqual(summary["最后接收时刻（美西）"],routes.v6_read._time(now))
        detail=export("export",report_date=str(day))
        self.assertEqual({r["子 ASIN"]:(r["来源接口"],r["原件类型"],r["最后接收时刻（美西）"]) for r in detail},
                         {c:(r.endpoint,r.kind,routes.v6_read._time(r.received)) for c,r in observations.items()})

    def test_missing_or_incompatible_independent_sources_cannot_fall_back(self):
        old,new=self.use_independent_release()
        for wrong in [("lingxing_mcp",old),("response",new),("unknown",old),None]:
            if wrong:
                self.source_days[base.YESTERDAY]=wrong
            else:
                self.source_days.pop(base.YESTERDAY)
            for path in ("overview/summary-cards","daily/period-logs","daily/export"):
                reply=self.client.get("/api/v1/"+path)
                self.assertEqual(reply.status_code,503)
                self.assertNotIn(CHILD,reply.text)
        self.case.overview.assert_not_called()
        self.case.products.assert_not_called()
