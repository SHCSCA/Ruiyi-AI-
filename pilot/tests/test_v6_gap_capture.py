"""Offline single-day MCP gap recovery. No credentials, upstream requests or PG."""
from contextlib import contextmanager
from datetime import date, timedelta
import json
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

from psycopg.pq import TransactionStatus

from lx_contract import strict_loads
from test_v6_mcp_product import SCOPE, DAY, NOW, row, make, reader
from test_v6_mcp_brand import sample, payload
import v6_mcp_brand as brand
import v6_mcp_product as sp
from v6_metrics import InvalidEvidence, PT, bounds
from v6_partial_brand import _Replay


REPORTS=((sp,row,make),(brand,sample,payload))
OLD=DAY-timedelta(days=3)


def collect(module,*replies,day=OLD,clock=lambda:NOW,**kwargs):
    return module.collect(SCOPE,day,reader(*replies),clock,pause=lambda _:None,_recovery=True,**kwargs)


class ReceiptDB:
    """Emulate the COPY/readback boundary, retaining the batch column list."""
    info=SimpleNamespace(transaction_status=TransactionStatus.INTRANS)

    def __init__(self, corrupt=False):
        self.corrupt=corrupt
        self.items=[]

    def cursor(self):
        return self

    @contextmanager
    def copy(self,sql):
        if "_day_item(" in sql:
            yield SimpleNamespace(write_row=self.items.append)
        elif "_day_page(" in sql:
            yield SimpleNamespace(write_row=lambda p:setattr(self,"page",p))
        else:
            self.batch_sql=sql
            yield SimpleNamespace(write_row=lambda b:setattr(self,"batch",b))

    def execute(self,sql,args):
        if "GROUP BY i.page_no" in sql:
            return [(1,"a"*64)]
        if "_day_item" in sql:
            return SimpleNamespace(fetchall=lambda:self.items)
        if "_day_page" in sql:
            p=self.page
            return SimpleNamespace(fetchone=lambda:(*p[6:9],strict_loads(p[5])))
        saved=list(self.batch)
        saved[13]=strict_loads(saved[13])
        if self.corrupt:
            saved[-1]=False
        return SimpleNamespace(fetchone=lambda:tuple(saved))


class GapCapture(unittest.TestCase):
    def test_disjoint_calendar_windows_and_strict_options_before_any_request(self):
        for module,item,body in REPORTS:
            api=reader()
            for age in (-1,0,1,2,366):
                with self.subTest(module=module.__name__,age=age),self.assertRaises(InvalidEvidence):
                    module.collect(SCOPE,DAY-timedelta(days=age),api,lambda:NOW,_recovery=True)
            for options in ({},{"_recovery":1},{"_recovery":True,"allow_partial":True},
                            {"_recovery":True,"allow_pending":True},{"_recovery":True,"_already_seen":Mock()}):
                with self.subTest(options=options),self.assertRaises(InvalidEvidence):
                    module.collect(SCOPE,OLD,api,lambda:NOW,**options)
            api.fetch.assert_not_called()
            for age in (3,365):
                day=DAY-timedelta(days=age)
                pages,_=collect(module,body([item(report_date=str(day))]),day=day)
                self.assertEqual(pages[0][0],NOW)
                self.assertEqual(pages[0][1],module.parameters(SCOPE[2],day,1))
                self.assertEqual(pages[0][1]["report_date"],f"{day} - {day}")

    def test_reject_contradictory_dates_even_if_only_on_header_or_envelope(self):
        for module,item,body in REPORTS:
            for part in ("outer","inner","summary","detail"):
                doc=json.loads(body([item(report_date=str(OLD))])[0])
                layer={"outer":doc,"inner":doc["data"],"summary":doc["data"]["data"][0],
                       "detail":doc["data"]["data"][1]}[part]
                layer["report_date"]=f"{OLD} - {DAY}"
                with self.subTest(module=module.__name__,part=part),self.assertRaises(InvalidEvidence):
                    collect(module,(json.dumps(doc).encode(),None))
            # Preserve the independent original even when no row echoes a date.
            raw=body([item()],report_date=f"{OLD} - {OLD}")
            pages,_=collect(module,raw)
            self.assertEqual(pages[0][2],raw[0])

    def test_empty_missing_summary_and_partial_rows_do_not_enter_recovery(self):
        for module,item,body in REPORTS:
            partial=item(impressions=0,clicks=0,spends=0,sales=None,orders=None,ad_units=None)
            for reply in (body([]),body([partial]),body([item(orders=None)])):
                with self.subTest(module=module.__name__),self.assertRaises(InvalidEvidence):
                    collect(module,reply)
            for key in sp.ADDITIVE if module is sp else brand._CORE:
                doc=json.loads(body([item()])[0])
                del doc["data"]["data"][0][key]
                with self.subTest(key=key),self.assertRaisesRegex(InvalidEvidence,"incomplete_recovery_summary"):
                    collect(module,(json.dumps(doc).encode(),None))
        pages,totals=collect(brand,payload([sample(ad_units=None)],ad_units=None))
        self.assertIsNone(totals["ad_units"])
        self.assertIsNone(pages[0][-1][0][-4])

    def test_cross_page_duplicates_and_summary_drift_both_block_writes(self):
        for module,item,body in REPORTS:
            n=module.LENGTH+1
            first=body([item(i+1) for i in range(n-1)],n)
            last=body([item(n)],n)
            pages,totals=collect(module,first,last)
            self.assertEqual([len(p[-1]) for p in pages],[n-1,1])
            tool=brand.CAMPAIGN if module is brand else sp.AD_PRODUCT
            replay=_Replay([(at,q,raw) for at,q,raw,_ in pages],tool)
            self.assertEqual(module.collect(SCOPE,OLD,replay,replay.clock,pause=lambda _:None,
                                            _recovery=True),(pages,totals))
            self.assertEqual(replay.index,2)
            for wrong in (body([item(1)],n),body([item(n)],n,cpc="1.25"),body([item(n,spends="17")],n)):
                with self.subTest(module=module.__name__),self.assertRaises(InvalidEvidence):
                    collect(module,first,wrong)

    def test_real_receipt_clock_required_and_ordered_even_during_dst_fold(self):
        day=date(2026,11,1)
        at=bounds(day)[0]
        early=(at+timedelta(minutes=110)).astimezone(PT)
        late=(at+timedelta(minutes=130)).astimezone(PT)
        self.assertEqual((early.hour,late.hour,early.fold,late.fold),(1,1,0,1))
        for module,item,body in REPORTS:
            old=day-timedelta(days=4)
            stamps=iter((early,early,late))
            pages,_=collect(module,body([item()]),day=old,clock=stamps.__next__)
            self.assertEqual(pages[0][0],at+timedelta(minutes=130))
            for values in ((early,late,early),(early,early,bounds(day)[1]),(early.replace(tzinfo=None),)):
                with self.subTest(module=module.__name__),self.assertRaises(InvalidEvidence):
                    collect(module,body([item()]),day=old,clock=iter(values).__next__)

    def test_copy_and_readback_mark_recovery_only_on_the_new_path(self):
        for module,item,body in REPORTS:
            for recovery in (False,True):
                db=ReceiptDB()
                day=OLD if recovery else DAY
                pages,totals=module.collect(SCOPE,day,reader(body([item()])),lambda:NOW,_recovery=recovery)
                result=sp._write(db,SCOPE,day,pages,totals,brand=module is brand,recovered=recovery)
                self.assertEqual(result["rows"],1)
                self.assertIn("brand_day_batch" if module is brand else "product_day_batch",db.batch_sql)
                self.assertIn(sp._BATCH+(",recovered)" if recovery else ")"),db.batch_sql)
                self.assertEqual(db.batch[7:9],(NOW,NOW))
                if recovery:
                    self.assertIs(db.batch[-1],True)
                    with self.assertRaisesRegex(InvalidEvidence,"product_batch_readback_mismatch"):
                        sp._write(ReceiptDB(corrupt=True),SCOPE,day,pages,totals,brand=module is brand,recovered=True)

    def test_writer_rejects_bypassed_window_empty_rows_or_other_query(self):
        for module,item,body in REPORTS:
            pages,totals=collect(module,body([item()]))
            at,q,raw,items=pages[0]
            for day,entry in ((DAY,pages[0]),(DAY-timedelta(days=366),pages[0]),
                              (OLD,(at,q,raw,[])),(OLD,(at,dict(q,page=2),raw,items))):
                db=Mock()
                with self.subTest(module=module.__name__),self.assertRaises(InvalidEvidence):
                    sp._write(db,SCOPE,day,[entry],totals,brand=module is brand,recovered=True)
                db.cursor.assert_not_called()
