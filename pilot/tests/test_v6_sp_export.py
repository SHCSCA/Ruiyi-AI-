"""SP CSV selection and fidelity using the real route with in-memory cursor fixtures."""
import csv
from copy import deepcopy
from decimal import Decimal as D
import io
import json
import unittest
from unittest.mock import patch

import test_v6_mcp_product_routes as fixture
import v6_focus as focus
import v6_mcp_product_routes as routes
from v6_metrics import InvalidEvidence,PT
from v6_sp_export import csv_response


FIRST,LAST=fixture.FIRST,fixture.LAST
CID="18446744073709551615"
GID="990099009900990099009900"
MONEY=D("9007199254740993.00500")


def unpack(response):
    payload=response.body if hasattr(response,"body") else response.content
    return list(csv.DictReader(io.StringIO(payload.decode("utf-8-sig"),newline="")))


class SPExport(unittest.TestCase):
    def setUp(self):
        self.case=fixture.ProductEvidence()
        self.addCleanup(self.case.doCleanups)
        self.case.setUp()
        self.addCleanup(self.case.client.close)
        self.enterContext(patch.object(focus,"active",return_value=False))
        self.case.members=[(d,fixture.CHILD,fixture.PARENT) for d in (FIRST,LAST)]
        self.case.selected.clear()
        self.case.selected[FIRST]=fixture.seal(FIRST,2)
        self.case.facts=[
            fixture.fact(FIRST,cid=CID,gid=GID,cname="活动甲",gname="组名一",
                         metrics=(60,5,MONEY,0,D("0"),0,D("0.7200"),D("99999999"),D("0.00"))),
            fixture.fact(FIRST,3,cid="22",gid="23",cname="活动乙",gname="组名二",
                         metrics=(0,0,D("0.00"),1,D("3.0001"),1,D(0),D(0),D("99999999")))]
        self.options=routes.campaigns.Options(child_asin=fixture.CHILD,parent_asin=fixture.PARENT,ad_type="SP")

    def ledger(self,level="campaigns",filters=None,**args):
        return routes._read(self.case.db,self.case.ctx,[FIRST,LAST],level,self.options,1,1,None,None,
                            filters=filters,export=True,**args)

    def test_all_filtered_rows_with_native_headers_order_and_precision(self):
        filters=dict(amount_basis="observed",min_cost="0",order_by="cost_asc")
        data=self.ledger(filters=filters)
        before=deepcopy(data)
        result=csv_response(data)
        self.assertEqual(data,before)
        self.assertEqual(result.status_code,200)
        self.assertTrue(result.body.startswith(b"\xef\xbb\xbf"))
        self.assertIn("text/csv",result.headers["content-type"])
        self.assertIn("charset=utf-8",result.headers["content-type"].lower())
        self.assertEqual(result.headers["cache-control"],"no-store")
        self.assertIn("attachment;",result.headers["content-disposition"])
        self.assertIn(".csv",result.headers["content-disposition"])
        self.assertEqual(result.headers["x-evidence-id"],data["evidence_id"])
        self.assertEqual(result.headers["x-selection-id"],data["selection_id"])
        self.assertEqual(result.headers["x-result-count"],"2")
        rows=unpack(result)
        self.assertEqual(len(rows),2)   # page_size=1 is not an export limit.
        self.assertEqual([r["活动名"] for r in rows],["活动乙","活动甲"])
        cheap,large=rows
        self.assertEqual(large["活动 ID"],"'"+CID)
        self.assertEqual((large["广告组 ID"],large["广告组名"]),("",""))
        self.assertEqual((large["父 ASIN"],large["子 ASIN"]),(fixture.PARENT,fixture.CHILD))
        self.assertEqual((large["广告类型"],large["层级"],large["归因口径"]),("SP","广告活动","领星默认归因"))
        self.assertEqual((large["开始美西日"],large["截止美西日"]),(str(FIRST),str(LAST)))
        self.assertEqual(large["发布时间（美西）"],self.case.ctx["published"].astimezone(PT).isoformat(timespec="seconds"))
        self.assertEqual(large["日报接收至（美西）"],data["observed_at"].astimezone(PT).isoformat(timespec="seconds"))
        self.assertEqual((large["完整闭日天数"],large["缺报天数"],large["已观测天数"]),("1","1","1"))
        self.assertEqual(large["表现口径"],"已观察小计")
        self.assertEqual(json.loads(large["筛选条件"]),filters)
        self.assertEqual(large["花费 USD"],"9007199254740993.00500")
        self.assertEqual((large["订单"],large["件数"],large["广告销售额 USD"]),("0","0","0"))
        self.assertEqual((large["ACOS %"],large["ROAS"],large["CPC USD"]),("","0.00","0.72"))
        self.assertEqual((cheap["ACOS %"],cheap["ROAS"],cheap["CPC USD"]),("0.00","",""))
        self.assertEqual((cheap["花费 USD"],cheap["广告销售额 USD"]),("0.00","3.0001"))
        self.assertNotIn("99999999",result.body.decode("utf-8-sig"))

    def test_csv_decimal_rounding_matches_display_without_mutating_ledger_or_money(self):
        from v6_metrics import report_rate
        self.assertIsNone(report_rate(None))
        self.assertEqual(report_rate("1.005"),"1.01")
        self.assertEqual(report_rate("9007199254740993.0050001"),"9007199254740993.01")
        self.assertEqual(report_rate("-0.00004"),"0.00")
        data=self.ledger()
        values=data["items"][0]["metrics"]
        values.update(cpc=D("1.4666666666666666666666"),acos=D("15.48460476074417"),
                      sales=D("123.09000"),roas=D("6.4580272822665267"))
        before=deepcopy(data)
        first=unpack(csv_response(data))[0]
        self.assertEqual((first["ACOS %"],first["ROAS"],first["CPC USD"]),("15.48","6.46","1.47"))
        self.assertEqual(first["广告销售额 USD"],"123.09000")
        self.assertEqual(data,before)

    def test_group_scope_and_exact_pinned_http_export(self):
        opts=dict(level="groups",campaign_id=CID,page_size=1,keyword="组名一")
        initial=self.case.read(**opts)
        params=dict(opts,evidence_id=initial["evidence_id"],selection_id=initial["selection_id"],export="csv")
        response=self.case.request(**params)
        self.assertEqual(response.status_code,200,response.text[:100])
        row,=unpack(response)
        self.assertEqual((row["活动 ID"],row["广告组 ID"],row["广告组名"]),("'"+CID,"'"+GID,"组名一"))
        self.assertEqual(row["层级"],"广告组")
        self.assertEqual(row["证据标识"],initial["evidence_id"])
        self.assertEqual(row["筛选标识"],initial["selection_id"])
        self.assertEqual(self.case.request(**dict(params,keyword="changed")).status_code,409)
        self.assertEqual(self.case.request(**dict(params,selection_id="a"*64)).status_code,409)
        self.assertEqual(self.case.request(**dict(params,evidence_id=None)).status_code,422)

    def test_pending_conversion_and_identity_are_not_zero_and_config_has_no_numbers(self):
        self.case.selected[FIRST]=fixture.partial(FIRST,fixture.priced(child=fixture.CHILD,cid=CID,gid=GID),
                                                  fixture.conversion(child=fixture.CHILD,cid="12",gid="13"))
        self.case.selected[LAST]=fixture.pending(LAST,fixture.identity(child=fixture.CHILD,cid="14",gid="15"))
        self.case.configs()
        payload=self.ledger()
        response=csv_response(payload)
        rows={r["活动 ID"].lstrip("'"):r for r in unpack(response)}
        self.assertEqual(rows["71"]["表现口径"],"仅配置")
        self.assertEqual((rows["71"]["配置快照美西日"],rows["71"]["配置状态原文"]),(str(FIRST),"enabled"))
        self.assertEqual(rows["12"]["转化未返回行数"],"1")
        self.assertEqual(rows["12"]["转化未返回天数"],"1")
        self.assertEqual((rows["12"]["花费 USD"],rows["12"]["点击"]),("0","0"))
        self.assertEqual((rows["14"]["待指标行数"],rows["14"]["待指标天数"]),("1","1"))
        for cid in ("12","14","71"):
            for key in ("订单","件数","广告销售额 USD","CPC USD","ACOS %","ROAS"):
                self.assertEqual(rows[cid][key],"")
        self.assertEqual((rows["14"]["花费 USD"],rows["71"]["花费 USD"]),("",""))
        self.assertEqual((rows[CID]["盘中天数"],rows[CID]["完整闭日天数"]),("1","0"))
        self.assertEqual(rows[CID]["ACOS %"],"29.99")

    def test_spreadsheet_formula_controls_and_unapproved_fields_never_leave_the_selection(self):
        data=self.ledger("groups")
        data["profile_id"]="private_account"
        data["raw_payload"]=dict(external="private_payload")
        data["filters"]=dict(keyword="faucet\nsample",profile_id="private_filter")
        data["days"][0]["spend_check"]["external"]="private_day"
        first=data["items"][0]
        first.update(profile_id="private_item",raw_payload="private_row",group_name="a,b \"quote\"")
        for prefix in ("=","+","-","@","＝","＋","－","＠"):
            first["campaign_name"]=" \t\ufeff"+prefix+"123\r\nx\x00\u2028"
            response=csv_response(data)
            text=response.body.decode("utf-8-sig")
            self.assertEqual(len(text.splitlines()),3)
            self.assertNotIn("private_",text)
            self.assertNotIn(fixture.PROFILE,text)
            self.assertNotIn("profile_id",text)
            self.assertNotIn("raw_payload",text)
            row=unpack(response)[0]
            self.assertTrue(row["活动名"].startswith("'"))
            self.assertNotRegex(row["活动名"],r"[\r\n\t\x00\ufeff\u2028]")
            self.assertEqual(row["广告组名"],'a,b "quote"')
            self.assertEqual(json.loads(row["筛选条件"]),dict(keyword="faucet sample"))
        with patch.object(focus,"active",return_value=True):
            first["campaign_name"]="活动 B0ZZZZZZZZ / B0QA000014"
            first["group_name"]="authorization=private_credential"
            clean=unpack(csv_response(data))[0]
            self.assertNotIn("B0ZZZZZZZZ",clean["活动名"])
            self.assertIn("B0QA000014",clean["活动名"])
            self.assertNotIn("private_credential",clean["广告组名"])

    def test_missing_scope_or_stale_data_fails_without_partial_download(self):
        data=self.ledger()
        for change in (dict(page=2),dict(release_id="=1"),dict(level="other"),dict(detail_id="a"*64),dict(total=1),
                       dict(items=data["items"][:1]),dict(items=data["items"][:1]*2),
                       dict(closed_days=2),dict(days=data["days"][:1]*2),dict(unfiltered_total=0),
                       dict(selection_id="s"*64),dict(evidence_id="f"*64+"\r\nInjected"),
                       dict(selection_totals=dict(data["selection_totals"],cost=D("0")))):
            with self.subTest(change=list(change)),self.assertRaises(InvalidEvidence):
                csv_response(dict(data,**change))
        for key,value in (("cost",1.2),("sales",D("NaN")),("orders",True),("acos",D("Infinity"))):
            changed=deepcopy(data)
            changed["items"][0]["metrics"][key]=value
            with self.subTest(key=key), self.assertRaises(InvalidEvidence):
                csv_response(changed)

    def test_parent_targeted_subtotal_and_cutoff_are_not_labeled_complete(self):
        data=self.ledger()
        data.update(child_asin=None,closed_days=0,targeted_as_of="2026-12-14T07:59:59.999999+00:00")
        data["days"][0].update(targeted_children=1,spend_check={"children":8})
        first=unpack(csv_response(data))[0]
        self.assertEqual((first["定向回执天数"],first["定向仅部分子体天数"],first["完整闭日天数"]),("1","1","0"))
        self.assertEqual((first["父 ASIN"],first["子 ASIN"],first["表现口径"]),(fixture.PARENT,"","已观察小计"))
        self.assertEqual(first["定向回执截止（UTC）"],data["targeted_as_of"])
        self.assertEqual(first["缺报天数"],"1")
        self.assertNotIn("spend_check",str(first))

    def test_empty_is_a_header_only_file(self):
        data=self.ledger(filters={"keyword":"not present"})
        response=csv_response(data)
        self.assertEqual(response.headers["x-result-count"],"0")
        self.assertEqual(unpack(response),[])
        self.assertIn("发布版本",response.body.decode("utf-8-sig"))
