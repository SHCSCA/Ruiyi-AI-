"""Read-only source validation, then append only extracted comparison evidence."""
from datetime import date,datetime,timedelta,timezone
from decimal import Decimal
from pathlib import Path
from unittest import TestCase,skipUnless
from unittest.mock import patch,MagicMock
import json
from test_v6_mcp_product import DSN,SCOPE
import v6_sp_exceptions as evidence
from v6_metrics import InvalidEvidence,PT
from v6_store import connect

AT=datetime(2026,12,4,10,tzinfo=timezone.utc)
ITEM=dict(day="2026-12-01",asin="B012345678",at=AT.isoformat(),original="20.98",
          sp_report="19.52",product_current="19.52")


class Fields(TestCase):
    def test_targeted_product_confirmation_scope_and_response(self):
        from v6_lingxing_read import Reader
        reader=Reader.__new__(Reader)
        child=ITEM["asin"]
        day=date.fromisoformat(ITEM["day"])
        for keys in ([],[child,child],["bad"],[child]*101):
            with self.assertRaises(InvalidEvidence):
                reader.product_check(SCOPE[1],day,keys)
        row=dict(asins=[dict(sid=SCOPE[1],asin=child)],currency_code="USD",ads_sp_cost="12.60")
        def check(x):
            body=dict(success=True,code=1,data=dict(data=dict(total=1,list=[x])))
            return evidence._observed(json.dumps(body).encode(),SCOPE[1],day,{child})
        self.assertEqual(check(row),{child:Decimal("12.60")})
        for change in (dict(sids=[1,2]),dict(currency_code="CNY"),dict(report_date="2001-12-03"),
                       dict(ads_sp_cost=None),dict(asins=[dict(sid=9,asin=child)])):
            with self.assertRaises(InvalidEvidence):
                check({**row,**change})

    def test_scope_numbers_and_unique_product_day(self):
        self.assertEqual(len(evidence._parse([ITEM],AT)),1)
        for values in ([],[ITEM,ITEM],[dict(ITEM,extra="x")],[dict(ITEM,asin="bad")],
                       [dict(ITEM,sp_report=ITEM["original"])],[dict(ITEM,product_current=None)],
                       [dict(ITEM,day="2026-12-02")],[dict(ITEM,at=AT.replace(tzinfo=None).isoformat())],
                       [dict(ITEM,product_current="NaN")],[dict(ITEM,original=1)]):
            with self.subTest(test=values),self.assertRaises(InvalidEvidence):
                evidence._parse(values,AT)
        with self.assertRaises(InvalidEvidence):
            evidence._parse([ITEM],AT-timedelta(seconds=1))

    def test_no_writes_outside_transaction(self):
        with self.assertRaises(InvalidEvidence),patch.object(evidence,"receipt") as add:
            evidence.save(MagicMock(),10,[ITEM])
        add.assert_not_called()


@skipUnless(DSN,"isolated PG")
class Evidence(TestCase):
    def test_repeat_and_wrong_amount(self):
        with connect(DSN) as db,db.transaction(force_rollback=True):
            self.assertRegex(db.info.dbname,r"^test_[a-z0-9_]+$")
            db.execute(Path(evidence.__file__).with_name("v6_lingxing_pg.sql").read_text("utf8"))
            db.execute("""INSERT INTO lx_source.binding (store_id,sid,profile_id,marketplace,timezone,registration_basis)
                   VALUES (%s,%s,%s,'US','America/Los_Angeles','campaign_receipt_and_scoped_mcp_read')""",SCOPE)
            now=db.execute("select clock_timestamp()").fetchone()[0]-timedelta(minutes=5)
            day=now.astimezone(PT).date()-timedelta(days=10)
            item=dict(ITEM,day=str(day),at=now.isoformat())
            ctx=dict(store_id=SCOPE[0],sid=SCOPE[1],stage="preview",release_id=12,scope_id="scope",
                     batches={day:"abc"},closed_through=day,published=now-timedelta(hours=1))
            cap={day:dict(first_seen=now,last_seen=now,capture_id="def",manifest_sha256="manifest")}
            with patch.object(evidence,"bound",return_value=SCOPE),patch.object(evidence,"current",return_value=ctx), \
                 patch.object(evidence,"_products",return_value=(now,{})),patch.object(evidence,"selected",return_value=cap), \
                 patch.object(evidence,"_expected",return_value={ITEM["asin"]:(Decimal("20.98"),Decimal("19.52"))}):
                for created in (True,False):
                    result=evidence.save(db,12,[item])
                    self.assertIs(result[0]["created"],created)
                    self.assertEqual(result[0]["matching_report"],1)
                with self.assertRaises(InvalidEvidence):
                    evidence.save(db,12,[dict(item,original="1")])
                just,=db.execute("select attrs,content from lx_source.receipt").fetchall()
                self.assertEqual(just[0]["source_kind"],"extracted")
                self.assertEqual(json.loads(just[1])[0]["product_current"],"19.52")
