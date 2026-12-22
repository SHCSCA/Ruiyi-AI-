"""Pure synthetic MCP data. No transport or PostgreSQL connection."""
from copy import deepcopy
from decimal import Decimal
import unittest
from unittest.mock import patch

import test_v6_focus_capture as fixture
import v6_focus_project as projection
from v6_metrics import ADDITIVE, EXTRAS, RATIOS, InvalidEvidence
from v6_store import PRODUCT_FIELDS, canonical, digest


class Projection(unittest.TestCase):
    def setUp(self):
        self.args=fixture.cap._query(fixture.SCOPE[1],fixture.DAY)
        self.rows=fixture.rows()

    def project(self):
        return projection.project(fixture.SCOPE,fixture.DAY,self.args,
                                  fixture.encoded(fixture.envelope(self.rows)))

    def test_28_in_wire_order_all_mappings_and_only_approved_metadata(self):
        self.rows.reverse()
        row=self.rows[0]
        row.update(item_name="Faucet",local_name="水龙头",small_image_url="https://example.test/photo.jpg",
                   price_list=[dict(sid=123,seller_sku=x) for x in ("SKU Z","SKU A","SKU Z")],
                   seller_skus=["not a price-list SKU"],unrelated="do-not-project",
                   sessions_total="612.00",nature_order_items="5",ad_direct_sales_amount="98.10",
                   avg_custom_price="1.2300000000000000000000000001",ctr="0.003",cpc="0.14")
        before=deepcopy(self.rows)
        rows=self.project()
        self.assertEqual(self.rows,before)
        self.assertEqual(len(rows),28)
        columns=set(PRODUCT_FIELDS.values())
        self.assertEqual(len(columns),40)
        for i,(raw,item) in enumerate(zip(before,rows,strict=True),1):
            self.assertEqual(set(item),columns|{"row_no","parent_asin","child_asin","seller_skus","raw_payload"})
            self.assertEqual((item["row_no"],item["child_asin"],item["parent_asin"]),
                             (i,raw["asin"],raw["parent_asins"][0]["parent_asin"]))
            self.assertEqual(item["raw_payload"]["_focus_row_sha256"],digest(canonical(raw)))
            self.assertEqual(set(item["raw_payload"]),{"item_name","local_name","small_image_url","_focus_row_sha256"})
            self.assertTrue(all(item[col] is None or type(item[col]) in (int,Decimal) for col in columns))
        item=rows[0]
        self.assertEqual(item["seller_skus"],["SKU A","SKU Z"])
        self.assertNotIn("do-not-project",str(item))
        self.assertNotIn("not a price-list SKU",str(item))
        self.assertEqual(item["raw_payload"]["small_image_url"],row["small_image_url"])
        self.assertEqual(item["raw_payload"]["item_name"],row["item_name"])
        self.assertEqual(item["raw_payload"]["local_name"],row["local_name"])
        self.assertIs(type(item["sessions_total"]),int)
        self.assertIs(type(item["natural_orders"]),int)
        self.assertEqual((item["natural_orders"],item["direct_ad_sales"],item["ad_ctr"],item["ad_cpc"]),
                         (5,Decimal("98.10"),Decimal("0.003"),Decimal("0.14")))
        self.assertEqual(item["avg_customer_price"],Decimal(row["avg_custom_price"]))

    def test_optional_fields_remain_unreported_and_unsafe_image_removed(self):
        for field in EXTRAS:
            self.rows[0].pop(field)
        self.rows[0].update(b2b_amount="",promotion_volume="",ad_cvr=None,
                            small_image_url="https://example.test/image?token=hidden",price_list=[])
        item=self.project()[0]
        self.assertTrue(all(item[PRODUCT_FIELDS[field]] is None for field in EXTRAS))
        self.assertEqual([item[x] for x in ("ad_cvr","b2b_amount","promotion_volume")],[None]*3)
        self.assertIsNone(item["raw_payload"]["small_image_url"])
        self.assertEqual(item["seller_skus"],[])
        self.assertNotIn("hidden",str(item))

    def test_each_required_value_and_each_rate_is_independently_verified(self):
        for field in (*ADDITIVE,*RATIOS):
            with self.subTest(field=field),self.assertRaises(InvalidEvidence):
                self.rows=fixture.rows()
                self.rows[-1].pop(field)
                self.project()
        for rate in RATIOS:
            for value in ("10.00",None):
                with self.subTest(rate=rate,value=value),self.assertRaises(InvalidEvidence):
                    self.rows=fixture.rows()
                    self.rows[9][rate]=value
                    self.project()
        self.rows=fixture.rows()
        self.rows[0].update(amount=0,ad_sales_amount=0,acos="1.0",tacos="1.0",roas="0")
        self.assertEqual(self.project()[0]["acos"],Decimal(1))
        self.rows[0]["acos"]="0"
        with self.assertRaisesRegex(InvalidEvidence,"focus_ratio_mismatch"):
            self.project()

    def test_invalid_counts_metadata_and_profile_stop_the_entire_projection(self):
        for bad in (dict(b2b_order_items="1.1"),dict(sessions_mobile=2**63),
                    dict(promotion_volume=False),dict(ads_sp_sales="NaN"),
                    dict(ctr="1_0"),dict(price_list=[dict(seller_sku=11)])):
            self.rows=fixture.rows()
            self.rows[-1].update(bad)
            with self.subTest(fields=list(bad)),self.assertRaises(InvalidEvidence):
                self.project()
        self.rows=fixture.rows()
        self.rows[-1]["parent_asins"]=self.rows[0]["parent_asins"]
        with self.assertRaises(InvalidEvidence):
            self.project()
        self.rows=fixture.rows()
        self.args["search_value"].pop()
        with self.assertRaises(InvalidEvidence):
            self.project()
        with self.assertRaises(InvalidEvidence):
            projection.project(fixture.SCOPE,fixture.DAY,self.args,b'{"code":1,"code":1}')

    def test_comparison_and_projected_fields_cannot_disagree(self):
        facts=projection.cap._inspect(fixture.SCOPE,fixture.DAY,self.args,fixture.encoded(fixture.envelope(self.rows)))
        facts[self.rows[0]["asin"]]["spend"]=Decimal("15")
        with patch.object(projection.cap,"_inspect",return_value=facts), \
             self.assertRaisesRegex(InvalidEvidence,"focus_projection_difference"):
            self.project()
