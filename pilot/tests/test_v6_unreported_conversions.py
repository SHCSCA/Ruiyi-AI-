"""Synthetic D0-only SP and sponsored brand conversion evidence."""
from datetime import timedelta
from decimal import Decimal
import json
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import Mock,patch

from test_v6_mcp_brand import sample
from test_v6_mcp_product import DAY,NOW,SCOPE,reader,row
import test_v6_pending_capture as pending_fixture
import v6_mcp_brand as brand
import v6_mcp_product as sp
import v6_recent_terms as recent
from v6_group_rollup import ADDITIVE,FIELDS
from v6_metrics import InvalidEvidence

REPORTS=(sp,brand)
NORMALIZED=(0,0,Decimal(0),None,None,None,None,None,None)


def head(module,count=1):
    return dict(impressions=count*10,clicks=count,spends=str(Decimal("0.37")*count),
                sales=str(Decimal("7.81")*count),orders=count,ad_units=2*count if module is sp else None,
                cpc="0.37",acos="4.74",roas="21.11")


def ad(module,i,*,reported=False):
    source=(row if module is sp else sample)(i)
    if reported:
        return {**source,**head(module)}
    return {**source,**dict.fromkeys(FIELDS), "impressions":0,"clicks":"0","spends":"0.00",
            **dict.fromkeys(FIELDS[6:],0 if module is sp else None)}


def packet(items,summary,expected=None):
    data=dict(recordsFiltered=len(items) if expected is None else expected,code=1,success=True,
              data=[summary,*items])
    return json.dumps(dict(code=1,success=True,data=data)).encode(),data


def arguments(module,raw):
    return (raw,1) if module is sp else (1,raw)


def collect(module,*packets,day=DAY,now=lambda:NOW,partial=True):
    return module.collect(SCOPE,day,reader(*packets),now,pause=lambda _:None,
                          allow_partial=partial,allow_pending=True)


def mixed(module):
    return packet([ad(module,1),ad(module,2,reported=True)],head(module))


class ConversionCapture(unittest.TestCase):
    def test_observed_shapes_preserve_original_and_exact_known_sums(self):
        for module,n,complete in ((sp,1000,173),(brand,154,18)):
            with self.subTest(module=module.__name__):
                reply=packet([ad(module,i+1,reported=i<complete) for i in range(n)],head(module,complete))
                with self.assertRaises(InvalidEvidence):
                    module._parse(SCOPE,DAY,*arguments(module,reply[0]))
                with self.assertRaises(InvalidEvidence):
                    collect(module,reply,partial=False)
                total,summary,items=module._parse(SCOPE,DAY,*arguments(module,reply[0]),allow_partial=True)
                pages,totals=collect(module,reply)
                self.assertEqual(total,n)
                self.assertEqual(totals,summary)
                self.assertEqual(pages[0][3],items)
                self.assertEqual(pages[0][2],reply[0])
                self.assertEqual(sum(map(module.is_conversion_pending,items)),n-complete)
                self.assertTrue(all(r[-9:]==NORMALIZED for r in items[complete:]))
                self.assertTrue(all(type(r[-9]) is int and type(r[-8]) is int and type(r[-7]) is Decimal
                                    for r in items[complete:]))
                self.assertEqual(totals["spends"],Decimal("0.37")*complete)
                self.assertEqual(totals["orders"],complete)
                self.assertEqual(totals["ad_units"],complete*2 if module is sp else None)
                self.assertEqual(items[0][-3:],(Decimal("0.37"),Decimal("4.74"),Decimal("21.11")))
                with self.assertRaisesRegex(InvalidEvidence,"partial_not_a_report"):
                    sp._write(None,SCOPE,DAY,pages,totals,brand=module is brand)

    def test_predicate_operates_on_exact_projection_not_wire_values(self):
        self.assertTrue(sp.is_conversion_pending(("ad",*NORMALIZED)))
        self.assertFalse(sp.is_conversion_pending(NORMALIZED[1:]))
        self.assertFalse(sp.is_conversion_pending((None,)*9))
        self.assertFalse(sp.is_conversion_pending((0,)*9))
        self.assertFalse(sp.is_conversion_pending((0,)+(None,)*8))
        for k in range(9):
            for v in ((None,False,"0",1) if k<3 else (0,"-",False,1)):
                changed=list(NORMALIZED)
                changed[k]=v
                self.assertFalse(sp.is_conversion_pending(changed))

    def test_zero_wire_forms_are_valid_but_missing_keys_and_placeholders_are_not(self):
        for module in REPORTS:
            observed=ad(module,1,reported=True)
            def verify(copy):
                return collect(module,packet([observed,copy],head(module)))[0][0][3][-1]
            for v in (0,"0","0.0000",0.0):
                x={**ad(module,2),**dict.fromkeys(FIELDS[:3],v)}
                if module is sp:
                    x.update(dict.fromkeys(FIELDS[6:],v))
                self.assertTrue(sp.is_conversion_pending(verify(x)))
            for k in FIELDS:
                with self.subTest(module=module.__name__,field=k):
                    bad=ad(module,2)
                    del bad[k]
                    with self.assertRaises(InvalidEvidence):
                        verify(bad)
                    for val in ("", "—", "-", "--", False, True, "0.0001", -1, 1):
                        with self.assertRaises(InvalidEvidence):
                            verify({**ad(module,2),k:val})
                    if k in ADDITIVE[3:] or k in FIELDS[6:] and module is brand:
                        with self.assertRaises(InvalidEvidence):
                            verify({**ad(module,2),k:0})
                    if k in ADDITIVE[:3] or k in FIELDS[6:] and module is sp:
                        with self.assertRaises(InvalidEvidence):
                            verify({**ad(module,2),k:None})
            for attrs in (dict(profile_id="9"), dict(store_country="CA"), dict(store_name="other"),
                          dict(key="1"),dict(currency_code="EUR"),dict(report_date="2000-01-01")):
                with self.assertRaises(InvalidEvidence):
                    verify({**ad(module,2),**attrs})

    def test_no_synthetic_conversion_or_active_numerators(self):
        for module in REPORTS:
            zero=dict.fromkeys(FIELDS,0)
            with self.assertRaises(InvalidEvidence):
                collect(module,packet([ad(module,1),ad(module,2)],zero))
            # Even when the header would balance, paid traffic cannot borrow
            # the zero-impression exception to suppress unavailable conversions.
            for k in ADDITIVE[:3]:
                with self.assertRaises(InvalidEvidence):
                    collect(module,packet([ad(module,1,reported=True),{**ad(module,2),k:1}],
                                          {**head(module),k:str(Decimal(head(module)[k])+1)}))
            for k in (ADDITIVE if module is sp else ADDITIVE[:5]):
                for val in (None,"—","999"):
                    with self.assertRaises(InvalidEvidence):
                        collect(module,packet([ad(module,1),ad(module,2,reported=True)],
                                              {**head(module),k:val}))
            valid={**ad(module,1),**zero}
            if module is brand:
                valid["ad_units"]=None
            pages,_=collect(module,packet([valid],zero))
            self.assertFalse(module.is_conversion_pending(pages[0][3][0]))
            self.assertEqual(pages[0][3][0][-6:-4],(0,0))

    def test_brand_exposure_only_and_conversion_pending_are_distinct(self):
        exposure={**ad(brand,1),**dict.fromkeys(FIELDS),"impressions":0}
        pages,_=collect(brand,packet([exposure,ad(brand,2),ad(brand,3,reported=True)],head(brand)))
        rows=pages[0][3]
        self.assertEqual(list(map(brand.is_sparse,rows)),[True,False,False])
        self.assertEqual(list(map(brand.is_conversion_pending,rows)),[False,True,False])
        with self.assertRaises(InvalidEvidence):
            collect(brand,packet([exposure,ad(brand,2)],dict.fromkeys(FIELDS,0)))
        for module in REPORTS:
            with self.assertRaises(InvalidEvidence):
                collect(module,packet([ad(module,1),{**ad(module,2),**dict.fromkeys(FIELDS)}],head(module)))

    def test_whole_day_guard_and_cross_page_integrity(self):
        for module in REPORTS:
            n=module.LENGTH+1
            first=packet([ad(module,i) for i in range(1,n)],head(module),n)
            last=packet([ad(module,n,reported=True)],head(module),n)
            pages,_=collect(module,first,last)
            self.assertEqual([len(p[3]) for p in pages],[n-1,1])
            self.assertFalse(module.is_conversion_pending(pages[-1][3][0]))
            for received in (packet([ad(module,1,reported=True)],head(module),n),
                             packet([ad(module,n,reported=True)],{**head(module),"cpc":1},n),
                             packet([ad(module,n,reported=True)],head(module),n+1),
                             packet([ad(module,n,reported=True)],{**head(module),"orders":2},n)):
                with self.assertRaises(InvalidEvidence):
                    collect(module,first,received)
            for age in (1,2):
                with self.assertRaises(InvalidEvidence):
                    collect(module,mixed(module),day=DAY-timedelta(days=age))
            times=iter((NOW,NOW,NOW,NOW,NOW+timedelta(days=1)))
            with self.assertRaisesRegex(InvalidEvidence,"business_day_changed"):
                collect(module,first,last,now=lambda:next(times))


class ConversionTick(unittest.TestCase):
    def setUp(self):
        self.case=pending_fixture.PendingTick()
        self.addCleanup(self.case.doCleanups)
        self.case.setUp()
        self.handlers={}
        imports={}
        for module,service in ((sp,"v6_partial_product"),(brand,"v6_partial_brand")):
            self.handlers[module]=Mock(return_value={"status":"partial","rows":2,"reused":False})
            imports[service]=SimpleNamespace(save=self.handlers[module])
        self.enterContext(patch.dict(sys.modules,imports))

    def test_five_minute_path_does_not_move_the_sealed_cursor_or_block_later_data(self):
        f=self.case
        for module in REPORTS:
            f.writer.reset_mock()
            f.sealed.clear()
            result=module.tick(f.db,reader(mixed(module)),age=0)
            self.assertEqual(result,dict(status="pending",partial=True,rows=2,reused=False))
            save=self.handlers[module]
            save.assert_called_once()
            self.assertEqual(save.call_args.args[:3],(f.db,SCOPE,DAY))
            self.assertEqual(save.call_args.args[3][0][3][0][-9:],NORMALIZED)
            self.assertEqual(save.return_value["status"],"partial")
            f.writer.assert_not_called()
            f.pending.save.assert_not_called()
            f.pending.already_seen.assert_not_called()
            complete=packet([ad(module,1,reported=True)],head(module))
            self.assertEqual(module.tick(f.db,reader(complete),age=0)["status"],"committed")
            f.writer.assert_called_once()
            f.sealed[DAY]=NOW
            self.assertEqual(module.tick(f.db,reader(),age=0)["status"],"idle")
        with patch.object(recent,"tick",return_value={"status":"idle"}), \
             patch.object(sp,"tick",return_value=result),patch.object(brand,"tick",return_value=result):
            self.assertEqual(recent.cycle(f.db,pause=lambda _:None),300)

    def test_bad_status_storage_failure_and_business_day_rollover_roll_back(self):
        f=self.case
        for module in REPORTS:
            f.today=DAY
            save=self.handlers[module]
            save.return_value={"status":"committed"}
            with self.assertRaises(InvalidEvidence):
                module.tick(f.db,reader(mixed(module)),age=0)
            save.side_effect=RuntimeError("unavailable")
            with self.assertRaises(RuntimeError):
                module.tick(f.db,reader(mixed(module)),age=0)
            save.side_effect=None
            save.return_value={"status":"partial"}
            f.today=DAY+timedelta(days=1)
            with self.assertRaises(InvalidEvidence):
                module.tick(f.db,reader(mixed(module)),age=0)
            self.assertIs(f.db.transaction.return_value.__exit__.call_args.args[0],InvalidEvidence)
            f.writer.assert_not_called()
