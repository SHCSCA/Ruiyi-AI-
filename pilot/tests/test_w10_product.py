"""Synthetic same-day receipts only. No credentials, network or database connections."""
from contextlib import nullcontext
from datetime import date,datetime,timedelta,timezone
import os
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock,patch

import v6_focus as focus
from v6_metrics import ADDITIVE,EXTRAS,InvalidEvidence,PT
from v6_store import canonical,digest
import v6_product_rolling_trail as trail
import w10_product as worker
import w10_product_marker as marker
import w10_product_source as source

SCOPE=("GOTONOVO-US",123,"23456")
DAY=date(2026,12,28)
STEP=timedelta(days=1)
AT=datetime(2026,12,29,4,16,tzinfo=timezone.utc)
BEFORE=AT-timedelta(minutes=15)
AFTER=AT+timedelta(seconds=1)


def prior():
    return dict(first=DAY-3*STEP,last=DAY,closed_through=DAY-STEP,
                published=BEFORE,product_received_at=BEFORE-timedelta(seconds=1),
                scope_id=focus.data_scope(SCOPE[1]),batches={DAY-i*STEP:digest(str(i)) for i in range(4)})


def document():
    rows=[]
    for parent in sorted(focus.PARENTS):
        for child in sorted(focus.members(parent)):
            item=dict.fromkeys(ADDITIVE+EXTRAS,0)
            item.update(sids=[123],asins=[dict(sid=123,asin=child)],
                        parent_asins=[dict(sid=123,parent_asin=parent)],currency_code="USD",
                        price_list=[dict(sid=123,seller_sku="fixture")],report_date=str(DAY),
                        amount="100",ad_sales_amount="40",spend="8",ads_sp_cost="8",
                        acos="0.2",tacos="0.08",roas="5")
            rows.append(item)
    return dict(code=0,data=dict(total=len(rows),list=rows))


class Product(TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ,RUIYI_FOCUS_OPENAPI="relay"))

    def relay(self,*,error=None):
        api=Mock()
        api.authenticate.return_value="fixture"
        api._request_once.side_effect=lambda send,*args:send()
        def connect(sid,permit):
            self.assertEqual(sid,SCOPE[1])
            def send(*args,**kwargs):
                permit()
                if error:
                    raise error
                return SimpleNamespace(status_code=200,content=canonical(document()).encode())
            api.transport.post.side_effect=send
            return nullcontext(api)
        self.enterContext(patch.object(source.v6_primary,"connect",side_effect=connect))
        return api

    def test_pacific_today_one_post_and_all_28_products(self):
        api=self.relay()
        raw,stamp=source.read(SCOPE,DAY,lambda:AT)
        self.assertEqual(stamp.astimezone(PT).date(),DAY)
        self.assertNotEqual(stamp.date(),DAY)
        api.transport.post.assert_called_once()
        args=api.transport.post.call_args.kwargs["json"]
        self.assertEqual((args["start_date"],args["end_date"],args["offset"],args["length"]),
                         (str(DAY),str(DAY),0,28))
        self.assertEqual(args["search_value"],sorted(focus.CHILDREN))
        facts,rows=worker.product.decode(SCOPE,DAY,args,raw)
        self.assertEqual(set(facts),focus.CHILDREN)
        self.assertEqual({r["parent_asin"] for r in rows},focus.PARENTS)

    def test_throttle_and_timeout_cannot_retry(self):
        for error,reason in ((source.RateLimitError("limited"),"openapi_rate_limited"),
                             (TimeoutError(),"primary_temporarily_unavailable")):
            api=self.relay(error=error)
            with self.assertRaisesRegex(InvalidEvidence,reason):
                source.read(SCOPE,DAY,lambda:AT)
            api.transport.post.assert_called_once()
            api.authenticate.assert_called_once()

    def test_pt_rollover_before_request_consumes_no_business_read(self):
        api=self.relay()
        guard=Mock(side_effect=[AT,InvalidEvidence("intraday_day_changed")])
        with self.assertRaisesRegex(InvalidEvidence,"intraday_day_changed"):
            source.read(SCOPE,DAY,guard)
        self.assertEqual(guard.call_count,2)
        # The transport permission callback fires before any provider I/O.
        api._request_once.assert_called_once()
        with self.assertRaisesRegex(InvalidEvidence,"intraday_day_changed"):
            with patch.object(worker.capture,"_clock",return_value=AT+STEP):
                worker._ready(Mock(),SCOPE,DAY,AT)

    def test_closed_days_and_legacy_anchors_are_immutable(self):
        previous=prior()
        new=digest("new")
        result=worker._calendar(previous,DAY,new,AT)
        self.assertEqual(result[DAY],new)
        self.assertNotEqual(previous["batches"][DAY],new)
        self.assertEqual([d for d,v in result.items() if previous["batches"][d]!=v],[DAY])
        for day,clock,key in ((DAY-STEP,AT-STEP,new),(DAY+STEP,AT+STEP,new),
                              (DAY,AT+STEP,new),(DAY,BEFORE-STEP,new),(DAY,AT,result[DAY-STEP])):
            with self.assertRaises(InvalidEvidence):
                worker._calendar(previous,day,key,clock)

    def test_partial_or_inconsistent_reports_do_not_enter_publication(self):
        publish=self.enterContext(patch.object(worker.w5_publish,"publish"))
        for field,value in (("report_date",str(DAY-STEP)),("currency_code","CAD"),("roas","4")):
            data=document()
            data["data"]["list"][0][field]=value
            with self.assertRaises(InvalidEvidence):
                worker._promote(Mock(),SCOPE,prior(),DAY,AT,canonical(data).encode())
        data=document()
        data["data"]["list"].pop()
        with self.assertRaises(InvalidEvidence):
            worker._promote(Mock(),SCOPE,prior(),DAY,AT,canonical(data).encode())
        publish.assert_not_called()

    def test_one_connection_one_publication_and_exact_readback(self):
        db=Mock()
        current=dict(release_id=focus.MIN_RELEASE+1,manifest_sha256=digest("current"),published=AFTER)
        db.execute.return_value.fetchone.return_value=(1500000002,AFTER)
        record=self.enterContext(patch.object(worker,"_record",return_value=current))
        def publish(connection,*,before_publish):
            self.assertIs(connection,db)
            before_publish(connection)
            return dict(release_id=1500000002,source_release_id=current["release_id"])
        self.enterContext(patch.object(worker.w5_publish,"publish",side_effect=publish))
        raw=canonical(document()).encode()
        result=worker._promote(db,SCOPE,prior(),DAY,AT,raw)
        self.assertEqual(result,dict(release_id=1500000002,published_at=AFTER))
        record.assert_called_once()
        self.assertEqual(record.call_args.args[3:6],(DAY,AT,raw))
        self.assertEqual(len(record.call_args.args[-1]),28)


class Marker(TestCase):
    def test_reject_unregistered_duplicates_wrong_order_and_other_origins(self):
        old=("a",BEFORE,"lingxing-openapi")
        new=("b",AT,"lingxing-openapi")
        registered={2:("b",DAY,AT)}
        self.assertTrue(marker.ordered([new,old],registered,DAY))
        self.assertFalse(marker.ordered([new,old],{},DAY))
        self.assertFalse(marker.ordered([new,old],registered,DAY-STEP))
        self.assertFalse(marker.ordered([new,old,("c",BEFORE-timedelta(seconds=5),old[2])],registered,DAY))
        self.assertFalse(marker.ordered([new,("c",AT,old[2])],registered,DAY))
        self.assertFalse(marker.ordered([new,("c",BEFORE,"lingxing-mcp")],registered,DAY))
        db=Mock()
        db.execute.return_value.fetchall.return_value=[new[:2],old[:2]]
        with self.assertRaisesRegex(InvalidEvidence,"ambiguous_focus_receipt"):
            worker.capture._latest(db,SCOPE,DAY)
        with patch.object(marker,"installed",return_value=True):
            db.execute.return_value.fetchall.return_value=[]
            worker.capture._latest(db,SCOPE,DAY,"a"*64,origin=worker.capture.OPENAPI_ORIGIN)
            self.assertIn("NOT EXISTS",db.execute.call_args.args[0])
            self.assertIn("focus_intraday_update",db.execute.call_args.args[0])

    def test_trail_accepts_only_registered_forward_changes_and_inherited_closed_days(self):
        earlier=BEFORE-timedelta(hours=1)
        for day,first,second in ((DAY,BEFORE,"b"),(DAY-STEP,earlier,"a")):
            versions=[trail._Version(1,first,DAY,first,"a"),
                      trail._Version(2,AFTER,DAY,AT,second)]
            seen={"a":(first,first,"same"),"b":(AT,AT,"same")}
            with patch.object(trail,"_window",return_value=versions), \
                 patch.object(trail,"_observations",return_value=(seen,{})), \
                 patch.object(marker,"markers",return_value={2:("b",DAY,AT)}) as proofs:
                args=(Mock(),dict(effective_day=day),SCOPE,day,min(focus.CHILDREN))
                self.assertEqual(trail._trail(*args),[])
                proofs.return_value={}
                with self.assertRaises(InvalidEvidence):
                    trail._trail(*args)
