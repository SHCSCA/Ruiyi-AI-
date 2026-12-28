"""Direct asinList contract with synthetic single-page OpenAPI bytes only."""
from copy import deepcopy
from datetime import date, datetime, timedelta
from decimal import Decimal
import unittest

import v6_focus as focus
import v6_focus_openapi as api
from v6_metrics import ADDITIVE, EXTRAS, RATIOS, InvalidEvidence
from v6_store import PRODUCT_FIELDS, canonical, digest


DAY = date(2026, 12, 18)
SID = 123
SCOPE = ("GOTONOVO-US", SID, "98765")


def document():
    rows = []
    for parent in sorted(focus.PARENTS):
        for child in sorted(focus.members(parent)):
            entry = dict.fromkeys(ADDITIVE+EXTRAS, 0)
            entry.update(sids=[SID], asins=[dict(asin=child,sid=SID)],
                parent_asins=[dict(parent_asin=parent,sid=SID)], currency_code="USD",
                price_list=[dict(seller_sku="SKU B",sid=SID),dict(seller_sku="SKU A"),dict(seller_sku="SKU B")],
                amount="251.94", spend="51.00", ad_sales_amount="175.83", ads_sp_cost="51.00",
                ads_sp_sales="175.83", acos="0.2901", tacos="0.2024", roas="3.45")
            rows.append(entry)
    rows.reverse()
    return dict(code=0, data=dict(list=rows,total=28))


class DirectProducts(unittest.TestCase):
    def setUp(self):
        self.params = api.query(SID,DAY)
        self.doc = document()
        self.rows = self.doc["data"]["list"]

    def read(self, **changes):
        return api.decode(changes.get("scope",SCOPE),DAY,changes.get("params",self.params),
                          changes.get("raw",canonical(self.doc).encode()))

    def test_single_day_query_has_exactly_the_approved_children(self):
        expect = dict(sid="123",start_date="2026-12-18",end_date="2026-12-18",offset=0,length=28,
            search_field="asin",summary_field="asin",search_value=sorted(focus.CHILDREN),
            sort_field="volume",sort_type="desc",currency_code="USD",is_recently_enum=False,stat_scope="ALL")
        self.assertEqual(self.params,expect)
        for key in expect:
            with self.subTest(key=key), self.assertRaises(InvalidEvidence):
                self.read(params={k:v for k,v in expect.items() if k!=key})
        for change in (dict(sid=123),dict(sid="124"),dict(offset=28),dict(offset=False),dict(length=3000),
                       dict(end_date="2026-12-19"),dict(summary_field="parent_asin"),dict(search_field="sku"),
                       dict(search_value=sorted(focus.CHILDREN)[:-1]),dict(search_value=[]),
                       dict(is_recently_enum=0),dict(currency_code="EUR"),dict(arbitrary="x")):
            with self.subTest(args=list(change)), self.assertRaises(InvalidEvidence):
                self.read(params={**expect,**change})
        for sid,day in ((0,DAY),(True,DAY),("123",DAY),(SID,datetime.now()),(SID,str(DAY))):
            with self.assertRaises(InvalidEvidence):
                api.query(sid,day)

    def test_exact_amounts_raw_hash_and_same_mapping_as_focus_item(self):
        self.rows[0].update(item_name="Faucet",local_name="合成数据",
            small_image_url="https://example.test/stock.jpg",cpc="1.2034",
            nature_order_items="7",ctr="0.041",avg_custom_price=Decimal("3.14259265358979323846"),
            ad_direct_sales_amount="8.90",custom_code="not projected")
        pristine = deepcopy(self.doc)
        facts,projected = self.read()
        self.assertEqual(self.doc,pristine)
        self.assertEqual(set(facts),focus.CHILDREN)
        self.assertEqual(len(projected),28)
        for pos,(raw,item) in enumerate(zip(self.rows,projected,strict=True),1):
            child = raw["asins"][0]["asin"]
            self.assertEqual((item["row_no"],item["child_asin"],item["parent_asin"]),
                             (pos,child,raw["parent_asins"][0]["parent_asin"]))
            self.assertEqual(item["seller_skus"],["SKU A","SKU B"])
            self.assertEqual(item["raw_payload"]["_focus_row_sha256"],digest(canonical(raw)))
            self.assertEqual(set(item),set(PRODUCT_FIELDS.values())|
                             {"row_no","child_asin","parent_asin","raw_payload","seller_skus"})
            self.assertEqual(facts[child],{k:Decimal(raw[k]) for k in
                ("amount","spend","ads_sp_cost","ad_sales_amount","acos","tacos","roas")})
            self.assertTrue(all(type(v) is Decimal for v in facts[child].values()))
            self.assertTrue(all(item[PRODUCT_FIELDS[k]]==v for k,v in facts[child].items()))
        first=projected[0]
        self.assertEqual(first["avg_customer_price"],self.rows[0]["avg_custom_price"])
        self.assertEqual(first["natural_orders"],7)
        self.assertEqual(first["direct_ad_sales"],Decimal("8.90"))
        self.assertEqual(first["ad_cpc"],Decimal("1.2034"))
        self.assertEqual(first["ad_ctr"],Decimal("0.041"))
        self.assertNotIn("not projected",str(first))
        self.assertEqual(first["raw_payload"]["local_name"],"合成数据")
        self.assertEqual(first["raw_payload"]["small_image_url"],self.rows[0]["small_image_url"])

    def test_missing_or_contradictory_envelopes_and_other_scope(self):
        for change in (dict(code=True),dict(code=False),dict(code=103),dict(code=1),dict(success=False),
                       dict(total=29),dict(sid=99),dict(currency_code="CAD"),dict(offset=5),
                       dict(store_name="other"),dict(data={}),dict(data=[self.rows]),dict(data=None)):
            with self.subTest(keys=list(change)), self.assertRaises(InvalidEvidence):
                self.read(raw=canonical({**self.doc,**change}).encode())
        for change in (dict(total=False),dict(total="28"),dict(total=0),dict(total=29),dict(page=2),
                       dict(offset=1),dict(has_more=True),dict(next_token="another"),dict(store_country="CA"),
                       dict(list=self.rows[:-1]),dict(list=self.rows+[self.rows[1]]),dict(list=self.rows[:-1]+[self.rows[0]])):
            with self.subTest(keys=list(change)), self.assertRaises(InvalidEvidence):
                self.read(raw=canonical(dict(code=0,data={**self.doc["data"],**change})).encode())
        for raw in (b"",b"bad",b"{}",b'{"code":0,"code":0}',b'{"data":'+canonical(self.doc["data"]).encode()+b'}'):
            with self.assertRaises(InvalidEvidence):
                self.read(raw=raw)
        for scope in (("other",SID,SCOPE[2]),(SCOPE[0],91,SCOPE[2]),(SCOPE[0],SID,"bad")):
            with self.assertRaises(InvalidEvidence):
                self.read(scope=scope)

    def test_invalid_child_day_or_payload_cannot_be_published(self):
        original=self.rows[0]
        for change in (dict(asin="B000000000"),dict(sids=[SID,99]),dict(currency_code="EUR"),
                       dict(asins=[dict(asin="B000000000",sid=SID)]),dict(parent_asins=[]),
                       dict(parent_asins=self.rows[-1]["parent_asins"]),dict(profileId="1"),
                       dict(price_list=[dict(sid=99,seller_sku="wrong")]),dict(price_list=[dict(seller_sku=1)]),
                       dict(report_date=str(DAY-timedelta(days=1))),dict(start_date="2025-10-19"),
                       dict(sessions_total="1.1"),dict(ctr="NaN"),dict(ads_sp_cost=False),
                       dict(unsupported={"access_token":"never-store"})):
            self.rows[0]={**original,**change}
            with self.subTest(keys=list(change)), self.assertRaises(InvalidEvidence) as caught:
                self.read()
            self.assertNotIn("never-store",str(caught.exception))
        for k in (*ADDITIVE,*RATIOS):
            self.rows[0]={name:v for name,v in original.items() if name!=k}
            with self.subTest(key=k), self.assertRaises(InvalidEvidence):
                self.read()

    def test_preserves_provider_zero_conventions_and_rejects_unproven_ratios(self):
        self.rows[0].update(amount="0",ad_sales_amount="0",acos=1,tacos=1,roas=0)
        self.rows[1].update(amount="0",spend="0",ad_sales_amount="0",ads_sp_cost="0",acos=0,tacos=0,roas=0)
        facts,projected=self.read()
        self.assertEqual(projected[0]["acos"],Decimal(1))
        self.assertEqual(projected[1]["acos"],Decimal(0))
        self.assertEqual(len(facts),28)
        for k in RATIOS:
            old=self.rows[-1][k]
            for value in ("98.12",None):
                self.rows[-1][k]=value
                with self.subTest(field=k), self.assertRaises(InvalidEvidence):
                    self.read()
            self.rows[-1][k]=old
