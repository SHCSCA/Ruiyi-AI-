"""Product and matrix timestamps follow only their selected row's accepted source."""
from datetime import date, datetime, timedelta
from contextlib import nullcontext
from csv import DictReader
from io import StringIO
from unittest import TestCase
from unittest.mock import MagicMock, patch

import v6_focus as focus
import v6_product_clocks as clocks
import v6_read as read
from v6_metrics import InvalidEvidence, PT
from v6_store import canonical, digest


PARENT=sorted(focus.PARENTS)[0]
A,B,C=sorted(focus.members(PARENT))[:3]
DAY=date(2026,12,9)
D=timedelta(days=1)
AT=datetime(2026,12,10,18,1,2,tzinfo=PT)
OLD,ONE,TWO,THREE=map(digest,("old","first","second","third"))
V=focus.MIN_RELEASE+10
SCOPE=focus.data_scope(42)
PUB=AT+8*D


def release():
    return read.Release("GOTONOVO-US",SCOPE,V,DAY,DAY+D,42,{DAY:TWO,DAY+D:THREE},
        dict(release_kind="focus",stage="preview",manifest_sha256=digest("manifest")),
        {TWO:None,THREE:None},PUB)


def item(child,bid=TWO,prior=ONE,*,at=None,updated=None):
    kept=[[str(DAY),bid,child,prior]] if prior else None
    return ("child:"+child,"title",None,at,updated,["sku"],kept)


def edge(bid,prior,version,at,old,changed,origin="legacy"):
    return (DAY,bid,prior,version,at,old,[changed],{changed:["spend"]},origin,old-D if origin=="legacy" else None,
            "response" if origin=="legacy" else "lingxing_openapi")


class ProductClocks(TestCase):
    def setUp(self):
        self.enterContext(patch.object(focus,"independent",return_value=True))
        self.db=MagicMock()
        self.ctx=release()
        self.first=edge(ONE,OLD,V-2,AT+D,AT,A)
        self.second=edge(TWO,ONE,V-1,AT+2*D,AT+D,B,clocks._MANUAL)

    def resolve(self,rows,edges):
        selected={x[2] for *_,carried in rows for x in carried or ()}
        self.db.execute.return_value=[(*e[:6],list(set(e[6])&selected),
            {c:v for c,v in e[7].items() if c in selected},*e[8:]) for e in edges]
        return {k:(t,u) for k,_,_,t,u,_ in clocks.resolve(self.db,self.ctx,rows)}

    def test_multiple_manual_edits_use_one_query_and_keep_unrelated_siblings(self):
        rows=[item(A),item(B,prior=None,at=AT+2*D),item(C)]
        self.assertEqual(self.resolve(rows,[self.second,self.first]),{
            "child:"+A:(AT+D,None),"child:"+B:(AT+2*D,None),"child:"+C:(AT,AT-D)})
        self.db.execute.assert_called_once()
        sql,args=self.db.execute.call_args.args
        self.assertIn("v6.focus_review_history",sql)
        self.assertEqual(args["children"],sorted((A,C)))
        self.assertEqual(args["release"],V)
        self.assertEqual(args["days"],[DAY])

    def test_latest_true_source_across_direct_and_several_carried_days(self):
        at=AT+timedelta(hours=4)
        rows=[item(C,at=at,updated=at-D)]
        self.assertEqual(self.resolve(rows,[self.first,self.second])["child:"+C],(at,at-D))
        # Another receipt from the following date was received after the
        # original but before this manual approval, in a different timezone.
        extra=edge(THREE,OLD,V,AT+4*D,AT+3*D,B,"focus_product_capture_v1")
        extra=(DAY+D,*extra[1:])
        rows[0][-1].append([str(DAY+D),THREE,C,OLD])
        self.assertEqual(self.resolve(rows,[self.first,self.second,extra])["child:"+C],(AT+3*D,None))

    def test_changed_automatic_full_batch_ends_manual_chain(self):
        automatic=(*self.second[:8],"focus_product_capture_v1",None,"lingxing_openapi")
        self.assertEqual(self.resolve([item(C)],[self.first,automatic])["child:"+C],(AT+D,None))

    def test_parent_uses_only_actual_included_days_and_children(self):
        family=("parent:"+PARENT,"title",None,None,None,[],[[str(DAY),TWO,C,ONE],[str(DAY),TWO,A,ONE]])
        self.assertEqual(self.resolve([family],[self.first,self.second])["parent:"+PARENT],(AT+D,None))
        self.assertEqual(self.resolve([(*family[:3],AT+2*D,*family[4:])],
            [self.first,self.second])["parent:"+PARENT],(AT+2*D,None))

    def test_invalid_pointer_inconsistent_version_and_unavailable_origin_are_not_fresh(self):
        for row,edges in (
                (item(C),[self.second]),
                (item(B),[self.second,self.first]),
                (item(C,prior=OLD),[self.second,self.first]),
                (item(C),[self.second,self.first,self.first]),
                (item(C),[self.second,edge(ONE,OLD,V,AT+D,AT,A)]),
                (item(C),[self.second,edge(ONE,OLD,V-2,AT,AT,A)]),
                (item(C),[self.second,edge(ONE,OLD,V-2,AT+D,AT,A,"unexpected")]),
                (item("B0ZZZZZZZZ"),[self.second,self.first])):
            with self.subTest(row=row),self.assertRaisesRegex(InvalidEvidence,"invalid_focus_product_clock"):
                self.resolve([row],edges)

    def test_plain_focus_page_has_no_history_query(self):
        self.enterContext(patch.object(focus,"active",return_value=True))
        self.db.execute.return_value.fetchall.return_value=[item(A,prior=None,at=AT)]
        ctx=release()
        ctx.meta.update(currency="USD")
        key="child:"+A
        actual=read._focus_labels(self.db,ctx,read.Filters.parse(None,None,None,False),"child",[key])
        self.assertEqual(actual[key]["captured_at"],read._time(AT))
        self.db.execute.assert_called_once()

    def test_two_manual_edits_keep_the_original_mcp_child_on_the_same_release(self):
        from v6_release import manifest_hash
        import v6_overview_routes as overview
        ctx=dict(store_id=self.ctx.store,sid=42,scope_id=SCOPE,release_kind="focus",release_id=V,
                 published=PUB,batches=self.ctx.batches,stage="preview",
                 manifest_sha256=manifest_hash("preview",self.ctx.store,SCOPE,self.ctx.batches))
        membership={(PARENT,c) for c in (A,B,C)}
        first=(*self.first[:8],"focus_product_capture_v1",None,"lingxing_mcp")
        rows=[(DAY,TWO,AT+2*D,PARENT,c,None if c==B else ONE,c==B) for c in (A,B,C)]
        self.db.execute.side_effect=[rows,[self.second,first]]
        sources=clocks.by_child(self.db,ctx,{DAY:AT+2*D},membership)
        self.assertEqual(self.db.execute.call_count,2)
        self.assertEqual({c:(row.received,row.kind) for c,row in sources[DAY].items()},
            {A:(AT+D,"lingxing_openapi"),B:(AT+2*D,"lingxing_openapi"),C:(AT,"lingxing_mcp")})
        window=object.__new__(overview.Window)
        api,mcp=focus.product_endpoints(ctx)
        window.daily_sources={DAY:(DAY,TWO,AT+2*D,None,"lingxing_openapi",api),
                              DAY+D:(DAY+D,THREE,AT+D,None,"lingxing_mcp",mcp)}
        window.manual_sources=sources
        day=window.source_info(DAY,DAY)
        self.assertEqual((day["source_kind"],day["source_days"]),("mixed",{"mixed":1}))
        self.assertEqual(set(day["source_endpoint"].split(" + ")),{api,mcp})
        self.assertEqual((day["source_oldest_at"],day["source_received_at"]),(read._time(AT),read._time(AT+2*D)))
        period=window.source_info(DAY,DAY+D)
        self.assertEqual(period["source_days"],{"mixed":1,"lingxing_mcp":1})
        carried=window.source_info(DAY,DAY+D,child=C)
        self.assertEqual((carried["source_kind"],carried["source_endpoint"]),("lingxing_mcp",mcp))
        self.assertEqual((carried["source_oldest_at"],carried["source_received_at"]),(read._time(AT),read._time(AT+D)))
        self.assertEqual(self.db.execute.call_count,2)

    def test_unverified_manual_rows_and_sources_cannot_relabel_the_day(self):
        from v6_release import manifest_hash
        ctx=dict(store_id=self.ctx.store,sid=42,scope_id=SCOPE,release_kind="focus",release_id=V,
                 published=PUB,batches=self.ctx.batches,stage="preview",
                 manifest_sha256=manifest_hash("preview",self.ctx.store,SCOPE,self.ctx.batches))
        source=(*self.second[:6],[],{},"legacy",None,"response")
        original=(DAY,TWO,AT+2*D,PARENT,C,ONE,False)
        for rows,edge in (([],source),([original,original],source),([original],(*source[:-1],"unknown")),
                          ([original],(*source[:-1],"lingxing_openapi")),
                          ([(*original[:4],A,ONE,False)],source),([(*original[:5],None,True)],source),
                          ([(*original[:5],None,False)],source),([(*original[:5],OLD,False)],source)):
            self.db.execute.side_effect=[rows,[edge]]
            with self.subTest(rows=rows),self.assertRaises(InvalidEvidence):
                clocks.by_child(self.db,ctx,{DAY:AT+2*D},{(PARENT,C)})


class ProductClocksPG(TestCase):
    def test_csv_and_overview_follow_individual_origins_after_partial_manual_approval(self):
        import test_v6_manual_review_worker as suite
        import v6_overview_routes as overview
        case=suite.ManualRound()
        self.addCleanup(case.doCleanups)
        case.setUp()
        db=case.db
        db.execute("CREATE TABLE v6.dim_parent_categories(store_id text,parent_asin text,category text,revision int)")
        case.exercise(False)
        ctx=suite.publication.head(db,case.ctx)
        changed=suite.demo.PAIRS[0][1]
        sibling=next(c for c in focus.CHILDREN if c!=changed)
        original=read._time(suite.demo.OLD_AT)
        revised=read._time(db.execute("SELECT received_at FROM v6.focus_origin WHERE batch_id=%s",
                                      (ctx["batches"][case.day],)).fetchone()[0])
        def window(bound,child=None):
            selected=overview.Selection(bound["store_id"],bound["release_id"],"ALL",None,child,"orders",True)
            return overview.Window(db,bound,selected,case.day,case.day)
        with patch.object(focus,"active",return_value=True),patch.object(focus,"independent",return_value=True), \
             patch.object(read,"snapshot",return_value=nullcontext()),patch("v6_context.current",return_value=ctx):
            all_items=window(ctx)
            self.assertEqual(all_items.source_info(case.day,case.day)["source_kind"],"mixed")
            raw=overview._detail_csv(all_items,case.day).decode("utf-8-sig")
            records=list(DictReader(StringIO(raw)))
            self.assertEqual(len(records),28)
            for row in records:
                chosen=row["子 ASIN"]==changed
                self.assertEqual(row["原件类型"],"lingxing_openapi" if chosen else "response")
                self.assertEqual(row["最早接收时刻（美西）"],revised if chosen else original)
                self.assertEqual(row["最后接收时刻（美西）"],revised if chosen else original)
            for child,stamp,kind in ((changed,revised,"lingxing_openapi"),(sibling,original,"response")):
                w=window(ctx,child)
                report=w.overview()
                data=w.context(report)
                receipt,=w.receipts(report["series"])
                self.assertEqual((data["source_kind"],receipt["source_kind"]),(kind,kind))
                self.assertEqual((data["last_sync_pst"],data["meta"]["oldest_capture"],receipt["captured_at"]),
                                 (stamp,stamp,stamp))
            before=window(case.ctx)
            self.assertEqual(before.manual_sources,{})
            self.assertEqual(before.source_info(case.day,case.day)["source_kind"],"response")

    def test_two_approvals_then_read_a_two_day_window_and_the_pinned_previous_release(self):
        import test_v6_manual_review_worker as suite
        case=suite.ManualRound()
        self.addCleanup(case.doCleanups)
        case.setUp()
        db,day=case.db,case.day
        later=day+D
        origin=case.ctx["batches"][later]
        seen=suite.demo.OLD_AT+2*D
        db.execute("""INSERT INTO lx_source.receipt(store_id,receipt_id,origin,acquired_at,attrs)
            VALUES(%s,%s,'lingxing-mcp',%s,%s::jsonb)""",(suite.demo.STORE,origin,seen,
            canonical({"kind":"focus_product_capture_v1","day":str(later)})))
        db.execute("""INSERT INTO v6.focus_origin
            (store_id,sid,scope_id,batch_id,report_date,receipt_id,fact_key,received_at,verified_at)
            VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s)""",(suite.demo.STORE,suite.demo.SID,suite.demo.SCOPE,
            origin,later,origin,suite.demo.FACT,seen,seen+suite.demo.SECOND))
        case.exercise(False)
        first=suite.publication.head(db,case.ctx)
        case.ctx=first
        db.execute("SET CONSTRAINTS ALL DEFERRED")
        pairs=suite.demo.PAIRS
        with patch.object(suite.demo,"PAIRS",pairs[1:]+pairs[:1]):
            case.exercise(False)
        second=suite.publication.head(db,first)
        a,b,c=[child for _,child in pairs[:3]]
        def clocks_for(ctx):
            with patch("v6_context.current",return_value=ctx):
                source=read._release(db,ctx["store_id"],ctx["scope_id"],ctx["release_id"],day,later,"preview")
                items=read._labels(db,source,read.Filters.parse(None,None,None,False),"child",
                                   ["child:"+child for child in (a,b,c)])
            return [items["child:"+child]["captured_at"] for child in (a,b,c)]
        def observed(ctx):
            return read._time(db.execute("SELECT received_at FROM v6.focus_origin WHERE batch_id=%s",
                                         (ctx["batches"][day],)).fetchone()[0])
        with patch.object(focus,"active",return_value=True),patch.object(focus,"independent",return_value=True):
            self.assertEqual(clocks_for(second),[observed(first),observed(second),read._time(seen)])
            self.assertEqual(clocks_for(first),[observed(first),read._time(seen),read._time(seen)])

    def test_published_child_and_all_27_carried_rows_keep_their_clocks(self):
        import test_v6_manual_review_worker as suite
        case=suite.ManualRound()
        self.addCleanup(case.doCleanups)
        case.setUp()
        db=case.db
        case.exercise(False)
        ctx=suite.publication.head(db,case.ctx)
        changed=suite.demo.PAIRS[0][1]
        when=db.execute("""SELECT received_at FROM v6.focus_origin WHERE batch_id=%s""",
                        (ctx["batches"][case.day],)).fetchone()[0]
        filters=read.Filters.parse(None,None,None,False)
        keys=["child:"+child for child in sorted(focus.CHILDREN)]
        with patch.object(focus,"active",return_value=True),patch.object(focus,"independent",return_value=True), \
             patch("v6_context.current",return_value=ctx):
            selection=read._release(db,ctx["store_id"],ctx["scope_id"],ctx["release_id"],
                                    case.day,case.day,"preview")
            labels=read._labels(db,selection,filters,"child",keys)
            for child in focus.CHILDREN:
                self.assertEqual(labels["child:"+child]["captured_at"],
                                 read._time(when if child==changed else suite.demo.OLD_AT))
                self.assertEqual(labels["child:"+child]["source_updated_at"],
                                 None if child==changed else read._time(suite.demo.OLD_AT-suite.demo.SECOND))
            families=read._labels(db,selection,filters,"parent",["parent:"+p for p in focus.PARENTS])
            for p in focus.PARENTS:
                self.assertEqual(families["parent:"+p]["captured_at"],
                                 read._time(when if changed in focus.members(p) else suite.demo.OLD_AT))
