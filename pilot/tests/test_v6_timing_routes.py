"""PC timing observations. Only synthetic query results and an in-process HTTP client."""
import json
from contextlib import nullcontext
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

import v6_timing_routes as timing
from v6_data_routes import public
from v6_metrics import InvalidEvidence


STORE="gotonovo-US"
SID=319
PROFILE="100000000000000014"
A="a22c5101-d115-4779-b690-7a4877191acf"
B="51e90400-290d-4020-90e4-e95b6d9a3dae"
C="8537fc2b-f5f2-42cc-a3df-c170a4d95ec4"
CID="9007199254740993"
DAY=date(2026,11,30)
AT=datetime(2026,12,15,1,0,5,tzinfo=timezone.utc)
CTX=dict(store_id=STORE,sid=SID,release_id=21,stage="preview",published=AT-timedelta(days=2))
PARAMS=dict(store_id=STORE,release_id=21)
PATH="/api/v2/ads/timing-evidence"


def template(uid=A,name="工作时段",value="5.00",**kwargs):
    return {**dict(uuid=uid,name=name,effective_time={"from":"2026-11-01 00:00:00",
                 "to":"2026-12-31 23:59:59"},timezone="America/Los_Angeles",
                 base_product_page_percentage=21,base_strategy=0,base_bid="0.33",status=1,
                 base_budget=value,base_top_percentage=32,type=2,range_type=1,is_valid=1,
                 base_value_type=1,base_rest_search_percentage=None),**kwargs}


def row(cid=CID,family="sp",templates=None,base="5.00"):
    cid=str(cid)
    return (cid,timing.digest(timing.canonical([cid])),cid,PROFILE,"US",STORE.upper(),family,
            True,[template()] if templates is None else templates,base)


def head(rows=1,pages=1):
    return ("8"*64,DAY,DAY,AT-timedelta(seconds=8),AT,AT+timedelta(seconds=2),
            "checked" if rows else "empty",rows,pages,dict(profile_ids=[PROFILE],
            ads_strategy=["TimingTactics"],report_date=str(DAY)+" - "+str(DAY),
            length=200,sort_type="desc",sort_field="spends"))


def database(rows=None,*,captures=None,pages=None,binding=None,installed=True):
    db=MagicMock()
    db.info=SimpleNamespace(dbname="ruiyi")
    records=[row()] if rows is None else rows
    headers=[head(len(records))] if captures is None else captures
    count=len(records)
    by_page=[(1,count,count,1 if count else None,count if count else None,0)] if pages is None else pages

    def execute(sql,params=None):
        result=MagicMock()
        if sql==timing._SCHEMA:
            result.fetchone.return_value=(installed,)
        elif "FROM lx_source.binding" in sql:
            result.fetchall.return_value=[(STORE,SID,PROFILE)] if binding is None else binding
        elif sql==timing._LATEST:
            result.fetchall.return_value=headers
        elif sql==timing._PAGES:
            result.fetchall.return_value=by_page
        elif sql==timing._ROWS:
            result.fetchall.return_value=records
        else:
            assert sql=="SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY",sql
        return result
    db.execute.side_effect=execute
    return db


class Evidence(unittest.TestCase):
    def test_campaigns_are_unique_not_budgets_and_hsa_is_sb(self):
        rows=[row(1),row(2,"hsa",[template(value="8.000")],"8"),
              row(3,"sp",[template(value="5.0"),template(B,"另一个模板","9.90")],None)]
        info=timing.read(database(rows),CTX)
        self.assertEqual(info["status"],"ready")
        self.assertEqual(info["ad_type_counts"],dict(SP=2,SB=1,SD=0))
        self.assertEqual((info["campaign_count"],info["template_count"]),(3,2))
        one,two=info["items"]
        self.assertEqual(one["name"],"工作时段")
        self.assertEqual(one["campaign_count"],3)
        self.assertEqual(one["ad_types"],["SB","SP"])
        self.assertIsNone(one["base_value"])
        self.assertEqual(one["base_values"],[{"value":"5.00","campaign_count":2},
                                             {"value":"8.000","campaign_count":1}])
        self.assertEqual((two["campaign_count"],two["base_value"]),(1,"9.90"))
        self.assertEqual((one["template_type"],one["status"],one["is_valid"]),(2,1,1))
        self.assertEqual(one["start_date"],"2026-11-01 00:00:00")
        self.assertEqual(one["end_date"],"2026-12-31 23:59:59")
        self.assertEqual(one["timezone"],"America/Los_Angeles")
        for k in ("periods","adjustment","minimum","maximum","callback"):
            self.assertIsNone(one[k])
        encoded=json.dumps(public(info),ensure_ascii=False)
        for private in (PROFILE,A,B,"0.33","base_bid","base_top_percentage","raw_payload","applied_templates"):
            self.assertNotIn(private,encoded)

    def test_representative_sized_cohort_with_27_bases_and_three_templates(self):
        entries=[]
        for i in range(198):
            money=str(i%27+1)+".00"
            entries.append(row(i+1,"hsa" if i>=172 else "sp",
                               [template((A,B,C)[i%3],"同名",money)],money))
        result=timing.read(database(entries),CTX)
        self.assertEqual(result["campaign_count"],198)
        self.assertEqual(result["ad_type_counts"],dict(SP=172,SB=26,SD=0))
        self.assertEqual(result["template_count"],3)
        self.assertEqual(sum(r["base_value_count"] for r in result["items"]),27)
        self.assertTrue(all(r["base_value"] is None for r in result["items"]))
        for r in result["items"]:
            self.assertEqual(r["campaign_count"],66)
            self.assertEqual(sum(x["campaign_count"] for x in r["base_values"]),66)

    def test_missing_conflicting_and_zero_bases_are_distinct(self):
        rows=[row(1,templates=[template(value="0")],base="0.00"),
              row(2,templates=[template(value=None)],base="99"),
              row(3,templates=[template(value="4.00")],base="2.50")]
        item=timing.read(database(rows),CTX)["items"][0]
        self.assertIsNone(item["base_value"])
        self.assertEqual(item["unknown_base_campaigns"],2)
        self.assertEqual(item["base_values"],[dict(value="0",campaign_count=1)])
        self.assertEqual(timing.read(database(rows),CTX,"SP","1")["items"][0]["base_value"],"0")

    def test_unavailable_fields_and_mixed_metadata_are_not_filled(self):
        rows=[row(1),row(2,templates=[template(name="新名",timezone=None,status=0,type=3,
                                            effective_time={"to":"not a date"})])]
        item=timing.read(database(rows),CTX)["items"][0]
        for k in ("name","timezone","start_date","end_date","status","template_type"):
            self.assertIsNone(item[k])
            self.assertIn(k,item["conflicting_fields"])
        self.assertEqual(item["base_value"],"5.00")

    def test_no_schema_no_capture_and_empty_are_distinct(self):
        for db,reason in [(database(installed=False),"missing_source_schema"),
                          (database(captures=[]),"timing_not_collected")]:
            got=timing.read(db,CTX)
            self.assertEqual((got["status"],got["reason"]),("unavailable",reason))
            self.assertIsNone(got["campaign_count"])
            self.assertIsNone(got["after_release"])
        data=timing.read(database([]),CTX)
        self.assertEqual(data["status"],"empty")
        self.assertEqual(data["campaign_count"],0)
        self.assertIsNotNone(data["observed_at"])
        data=timing.read(database([row(1,templates=[])]),CTX)
        self.assertEqual((data["status"],data["campaigns_without_template"]),("partial",1))

    def test_full_time_basis_is_independent_of_operating_release(self):
        result=timing.read(database(),CTX)
        self.assertTrue(result["after_release"])
        self.assertEqual(result["observed_at"],AT)
        self.assertEqual(result["basis"],"independent_snapshot")
        self.assertIs(result["historical_metrics"],False)
        later=timing.read(database(),dict(CTX,published=AT+timedelta(days=1)))
        self.assertFalse(later["after_release"])
        self.assertIs(later["historical_metrics"],False)
        self.assertEqual(result["items"],later["items"])

    def test_filter_after_validation_does_not_hide_invalid_sibling(self):
        for idx,value in [(1,"bad_key"),(2,"123"),(3,"432"),(4,"CA"),(5,"elsewhere"),
                          (6,"unknown"),(7,1),(8,{}),(8,[dict(name="no id")])]:
            bad=list(row(2,"hsa"))
            bad[idx]=value
            info=timing.read(database([row(1),bad]),CTX,"SP","1")
            self.assertEqual(info["reason"],"invalid_timing_receipt")
            self.assertEqual(info["items"],[])
        self.assertEqual(timing.read(database([row(),row()]),CTX)["status"],"unavailable")

    def test_full_page_and_receipt_validation(self):
        db=database([row(1),row(2)],captures=[head(2,2)],pages=[(1,1,1,2,2,0),(2,1,1,1,1,0)])
        self.assertEqual(timing.read(db,CTX)["campaign_count"],2)
        for page in ([],[(2,1,1,1,1,0)],[(1,1,1,1,1,1)],[(1,1,1,3,3,0)],[(1,2,1,1,1,0)]):
            with self.subTest(page=page):
                self.assertEqual(timing.read(database(pages=page),CTX)["reason"],"invalid_timing_receipt")
        older=list(head())
        older[4]-=timedelta(minutes=5)
        self.assertEqual(timing.read(database(captures=[head(2),older]),CTX)["status"],"unavailable")
        self.assertEqual(timing.read(database(captures=[head(),head()]),CTX)["status"],"unavailable")

    def test_wrong_deployment_and_binding_do_not_return_snapshot(self):
        db=database()
        db.info.dbname="test_other"
        self.assertFalse(timing.read(db,CTX)["items"])
        db.execute.assert_not_called()
        for binding in ([],[(STORE,SID+1,PROFILE)],[("other",SID,PROFILE)],[(STORE,SID,"bad")]):
            with self.subTest(binding=binding),self.assertRaises(InvalidEvidence):
                timing.read(database(binding=binding),CTX)

    def test_identifiers_and_credentials_in_labels_are_redacted(self):
        for name in (PROFILE,"包含"+A,"password=secret-private","access_token=test-private","X-MCP-Key: private-token"):
            info=timing.read(database([row(1,templates=[template(name=name,timezone=name)])]),CTX)
            self.assertIsNone(info["items"][0]["name"])
            self.assertIsNone(info["items"][0]["timezone"])


class Api(unittest.TestCase):
    def setUp(self):
        app=FastAPI()
        app.include_router(timing.router)
        self.client=TestClient(app)
        self.db=database([row(),row(4,"hsa")])
        self.connection=self.enterContext(patch.object(timing,"connect",return_value=nullcontext(self.db)))
        self.pin=self.enterContext(patch.object(timing,"current",return_value=CTX))

    def test_scoped_read_only_endpoint(self):
        r=self.client.get(PATH,params={**PARAMS,"ad_type":"SB","campaign_id":"4"})
        self.assertEqual(r.status_code,200)
        self.assertEqual(r.headers["cache-control"],"no-store")
        self.pin.assert_called_once_with(self.db,STORE,release_id=21)
        self.assertEqual(self.db.execute.call_args_list[0].args[0],
                         "SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        self.assertIn("'ad_campaign_report'",timing._LATEST)
        self.assertIn('["TimingTactics"]',timing._LATEST)
        self.assertIn("ORDER BY c.last_seen DESC",timing._LATEST)
        self.assertNotIn("receipt.content",timing._ROWS)
        self.assertEqual(self.db.execute.call_args_list[3].args[1],(STORE,SID,PROFILE,PROFILE))
        d=r.json()
        self.assertEqual((d["campaign_count"],d["reported_campaigns"],d["ad_type_counts"]["SB"]),(1,2,1))
        self.assertEqual(d["items"][0]["ad_types"],["SB"])
        self.assertTrue(d["after_release"])
        self.assertTrue(d["observed_at"].endswith("-08:00"))
        self.assertEqual(self.client.get(PATH,params={**PARAMS,"ad_type":"SD"}).json()["status"],"no_record")

    def test_ignored_filters_bad_scope_and_duplicates_refused_before_connect(self):
        for q in ({"release_id":21},{"store_id":STORE},dict(PARAMS,field="secret"),
                  dict(PARAMS,profile_id="78"),dict(PARAMS,campaign_id="1.1"),dict(PARAMS,campaign_id="01"),
                  dict(PARAMS,ad_type="sb"),dict(PARAMS,ad_type="SBV"),dict(PARAMS,release_id="021"),
                  dict(PARAMS,start_date="2026-11-30"),dict(PARAMS,release_id=[21,22])):
            self.assertEqual(self.client.get(PATH,params=q).status_code,422)
        self.assertEqual(self.client.get(PATH,params=dict(PARAMS,store_id="other")).status_code,403)
        self.connection.assert_not_called()
