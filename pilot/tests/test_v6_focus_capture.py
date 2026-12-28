"""No live reader, service, credentials or PG sessions."""
from contextlib import contextmanager, nullcontext
from copy import deepcopy
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import MagicMock, patch

import v6_focus_capture as cap
import v6_focus_openapi as direct
from v6_metrics import InvalidEvidence
from v6_store import canonical,digest


SCOPE=("GOTONOVO-US",123,"45678")
DAY=date(2026,12,15)
NOW=datetime(2026,12,16,8,34,4,tzinfo=timezone.utc)
HOUR=timedelta(hours=1)
CTX=dict(store_id=SCOPE[0],sid=SCOPE[1],scope_id=cap.product_scope(SCOPE[1]),release_id=42,
         stage="preview",published=NOW-HOUR,batches={DAY:digest("published")})


def rows():
    result=[]
    for parent in sorted(cap.focus.PARENTS):
        for child in sorted(cap.focus.members(parent)):
            row=dict.fromkeys(cap.ADDITIVE+cap.EXTRAS,"0")
            row.update(sids=[123],sid=None,asins=[dict(sid=123,asin=child)],asin=child,
                       parent_asins=[dict(sid=123,parent_asin=parent)],parent_asin=None,
                       report_date=None,currency_code="USD",price_list=[dict(sid=123,seller_sku="private")],
                       amount="100",spend="8.10",ads_sp_cost="8.10",ad_sales_amount="40.50",
                       acos="0.2",tacos="0.081",roas="5.0")
            result.append(row)
    return result


def envelope(items=None):
    return dict(code=1,success=True,data=dict(code=1,success=True,
                                              data=dict(list=rows() if items is None else items,total=28)))


def encoded(doc):
    return canonical(doc).encode()


class Wire(TestCase):
    def test_fixed_query_matches_reader_and_preserves_decimal_values(self):
        reader=cap.Reader.__new__(cap.Reader)
        expected=cap._query(123,DAY)
        reader.schema=MagicMock(return_value={"properties":dict.fromkeys(expected)})
        reader._tool=MagicMock(return_value=(encoded(envelope()),{}))
        args,raw=reader.product_check(123,DAY,sorted(cap.focus.CHILDREN))
        self.assertEqual(args,expected)
        self.assertEqual((args["search_field"],args["search_value"],args["length"]),
                         ("asin",sorted(cap.focus.CHILDREN),28))
        facts=cap._inspect(SCOPE,DAY,args,raw)
        self.assertEqual(set(facts),cap.focus.CHILDREN)
        self.assertEqual(sum(map(len,facts.values())),196)
        self.assertEqual(str(next(iter(facts.values()))["spend"]),"8.10")
        for change in (dict(sids="124"),dict(length=3000),dict(start_date="2026-12-14"),
                       dict(end_date="2026-12-16"),dict(offset=1),dict(search_value=[]),
                       dict(search_field="parent_asin"),dict(override=True),dict(is_recently_enum=0)):
            with self.assertRaises(InvalidEvidence):
                cap._inspect(SCOPE,DAY,dict(args,**change),raw)
        raw=encoded(dict(code=1,success=True,data={"data":envelope()["data"]["data"]}))
        self.assertEqual(len(cap._inspect(SCOPE,DAY,args,raw)),28)

    def test_unknown_malformed_or_extra_child_never_becomes_a_partial_batch(self):
        def check(doc):
            with self.assertRaises(InvalidEvidence) as error:
                cap._inspect(SCOPE,DAY,cap._query(123,DAY),encoded(doc))
            self.assertNotIn("private",str(error.exception)+str(error.exception.shape))
        for change in (dict(currency_code="EUR"),dict(sid="9"),dict(sids=[123,444]),
                       dict(asin="B000000001"),dict(parent_asin="B000000002"),
                       dict(asins=[dict(asin="B000000001",sid=123)],asin="B000000001"),
                       dict(parent_asins=[]),dict(parent_asins=[dict(parent_asin="B000000001",sid=123)]),
                       dict(report_date="2026-12-16"),dict(spend=None),dict(amount="bad-private-value"),
                       dict(price_list=[dict(sid=124)]),dict(access_token="private")):
            data=rows()
            data[0].update(change)
            check(envelope(data))
        data=rows()
        data[0]["parent_asins"]=data[-1]["parent_asins"]
        check(envelope(data))
        data=rows()
        check(envelope(data[:-1]))
        check(envelope(data+[data[1]]))
        check(envelope(data[1:]+[data[1]]))
        data[0].pop("acos")
        check(envelope(data))
        for update in (dict(code=True),dict(code=2),dict(success=False)):
            doc=envelope()
            doc["data"].update(update)
            check(doc)
        for raw in (b'{"code":1,"code":1}',b'not-json',b'{}'):
            with self.assertRaises(InvalidEvidence):
                cap._inspect(SCOPE,DAY,cap._query(123,DAY),raw)


class DB:
    """Small in-memory receipt ledger exercising the real receipt writer."""
    def __init__(self):
        self.autocommit=True
        self.closed=False
        self.info=SimpleNamespace(transaction_status=cap.TransactionStatus.IDLE,dbname=cap.DATABASE,user=cap.LOGIN)
        self.ledger={}
        self.active=False
        self.blocked=False
        self.allowed=True
        self.now=NOW
        self.published=rows()
        self.queries=[]
        self.writes=[]
        self.damage=False

    @contextmanager
    def transaction(self):
        original=deepcopy(self.ledger)
        try:
            yield
        except BaseException:
            self.ledger=original
            raise

    def cursor(self):
        return self

    def copy(self,sql):
        if "COPY lx_source.receipt" not in sql:
            raise AssertionError(sql)
        return nullcontext(self)

    def write_row(self,row):
        shop,key,origin,name,stamp,body,sha,attrs=row
        if shop!=SCOPE[0] or key in self.ledger:
            raise AssertionError("duplicate")
        self.writes.append(name)
        self.ledger[key]=(origin,name,stamp,body,sha,cap.strict_loads(attrs))

    def execute(self,sql,args=None):
        self.queries.append(sql)
        def one(*v):
            return SimpleNamespace(fetchone=lambda:v if v else None)
        if sql==cap._SESSION:
            return one(self.allowed)
        if sql==cap._COMPARISON:
            if args[-1]!=sorted(cap.focus.CHILDREN):
                raise AssertionError("unscoped")
            return [(r["asin"],r["parent_asins"][0]["parent_asin"],r,True) for r in self.published]
        if "clock_timestamp()" in sql:
            return one(self.now)
        if sql.startswith("SET TRANSACTION") or "pg_advisory_xact_lock" in sql:
            return one()
        if "pg_try_advisory_lock" in sql:
            self.active=not self.blocked
            return one(self.active)
        if "pg_advisory_unlock" in sql:
            self.active=False
            return one(True)
        if "SELECT receipt_id,acquired_at" in sql:
            selected=[(k,t) for k,(origin,name,t,b,s,a) in self.ledger.items()
                      if a["day"]==args[2] and a["kind"]==args[1]
                      and (len(args)==4 or args[-3:]==(origin,name,s))]
            return SimpleNamespace(fetchall=lambda:sorted(selected,key=lambda r:r[1],reverse=True)[:2])
        if "FROM lx_source.receipt" in sql:
            row=self.ledger.get(args[1])
            if not row:
                return one()
            origin,name,stamp,body,sha,attrs=row
            if "SELECT origin,object_name,byte_sha256" in sql:
                return one(origin,name,sha,attrs)
            if "SELECT content,byte_sha256" in sql:
                return one(body,sha,origin,name,attrs)
            if "SELECT origin,object_name,acquired_at" in sql:
                return one(origin,name,stamp,body+b"bad" if self.damage else body,sha,attrs)
        raise AssertionError(sql)

class Collection(TestCase):
    def setUp(self):
        self.db=DB()
        self.enterContext(patch.object(cap,"os",SimpleNamespace(name="posix")))
        self.enterContext(patch.object(cap,"_scope",return_value=SCOPE))
        self.capacity=self.enterContext(patch.object(cap,"_capacity"))
        self.context=self.enterContext(patch.object(cap,"current",return_value=deepcopy(CTX)))
        self.enterContext(patch.object(cap,"Reader",side_effect=AssertionError("network disabled")))
        self.reader=MagicMock(spec=["product_check"])
        self.doc=envelope()
        def fetch(sid,day,children):
            self.assertTrue(self.db.active)
            self.assertEqual((sid,children),(123,sorted(cap.focus.CHILDREN)))
            return cap._query(sid,day),encoded(self.doc)
        self.reader.product_check.side_effect=fetch

    def run_one(self,day=DAY):
        return cap.collect(self.db,day,reader=self.reader)

    def test_same_hour_replays_and_next_hour_keeps_one_exact_original(self):
        first=self.run_one()
        self.assertEqual((first["rows"],first["source"],first["intraday"]),(28,"new",False))
        self.assertEqual(first["comparison"]["matched"],196)
        self.assertEqual(first["comparison"]["status"],"matched")
        again=cap.collect(self.db,DAY)
        self.assertEqual(again,dict(first,source="archive"))
        self.assertEqual(cap.replay(self.db,DAY,first["receipt_id"]),again)
        self.reader.product_check.assert_called_once()
        self.db.now+=HOUR
        same=self.run_one()
        self.assertEqual(same["source"],"reference")
        self.assertEqual(cap.collect(self.db,DAY),dict(same,source="archive"))
        self.assertEqual(self.reader.product_check.call_count,2)
        self.assertEqual(self.db.writes,[cap.PRODUCT_ASIN,cap._POINTER])
        self.assertNotIn("private",str(same))
        self.assertNotIn("private",self.db.ledger[same["receipt_id"]][3].decode())
        self.assertFalse(self.db.active)
        self.db.now+=HOUR
        self.doc["data"]["data"]["list"][0]["amount"]="100.000001"
        different=self.run_one()
        self.assertEqual(different["source"],"new")
        self.assertEqual(different["comparison"]["differences"],{"amount":1})
        self.assertEqual(different["comparison"]["matched"],195)
        self.assertEqual(self.db.writes,[cap.PRODUCT_ASIN,cap._POINTER,cap.PRODUCT_ASIN])
        self.assertFalse(any(any(k in sql for k in ("UPDATE ","DELETE ","INSERT INTO "))
                             for sql in self.db.queries))

    def test_replay_and_comparison_never_count_missing_values_as_equal(self):
        self.db.published.pop()
        self.doc["data"]["data"]["list"][0]["roas"]=None
        with self.assertRaisesRegex(InvalidEvidence,"missing_focus_measure"):
            self.run_one()
        self.assertFalse(self.db.writes)
        # Such rows existed before strict pre-write projection. They remain
        # readable for audits, but cannot be materialized or marked equal.
        raw=encoded(self.doc)
        attrs=cap._attrs(SCOPE,DAY,CTX,NOW,None)
        sha=digest(raw)
        key=digest(canonical([SCOPE[0],"lingxing-mcp",cap.PRODUCT_ASIN,sha,attrs]))
        self.db.ledger[key]=("lingxing-mcp",cap.PRODUCT_ASIN,NOW,raw,sha,attrs)
        result=cap.replay(self.db,DAY,key)["comparison"]
        self.assertEqual((result["status"],result["matched"],result["unavailable"]),("incomplete",188,8))
        with self.assertRaisesRegex(InvalidEvidence,"missing_focus_measure"):
            cap.project_receipt(self.db,SCOPE,DAY,key,NOW)
        self.context.return_value["batches"]={}
        with self.assertRaises(InvalidEvidence):
            self.run_one()
        self.reader.product_check.assert_called_once()
        self.db.published=[]
        self.doc=envelope()
        other=self.run_one(DAY+24*HOUR)
        self.assertEqual((other["comparison"]["status"],other["intraday"]),("unavailable",True))

    def openapi(self, *, body=None, query=None):
        raw=encoded(dict(code=0,data=dict(total=28,list=rows()))) if body is None else body
        request=direct.query(SCOPE[1],DAY) if query is None else query
        self.reader.provider="openapi"
        self.reader.product_check.side_effect=lambda *args:(request,raw)
        return raw

    def test_direct_archive_through_pointer_keeps_its_true_origin_and_single_receipt(self):
        raw=self.openapi()
        first=self.run_one()
        self.assertEqual((first["source"],first["provider"],first["origin"]),("new","openapi","lingxing-openapi"))
        key=first["receipt_id"]
        self.assertEqual(self.db.ledger[key][:5],("lingxing-openapi",cap.PERFORMANCE,NOW,raw,digest(raw)))
        self.assertEqual(self.db.ledger[key][5]["query"],direct.query(SCOPE[1],DAY))
        self.assertEqual(len(cap._read(self.db,SCOPE,DAY,key,NOW)),4)
        self.assertEqual(self.run_one(),dict(first,source="archive"))
        self.reader.product_check.assert_called_once()
        self.db.now+=HOUR
        follow=self.run_one()
        other=follow["receipt_id"]
        self.assertEqual((follow["source"],follow["origin"]),("reference","lingxing-openapi"))
        self.assertEqual(self.db.ledger[other][0:2],("lingxing-openapi",cap._POINTER))
        self.assertEqual(self.db.ledger[other][3],encoded({"original":key}))
        self.assertEqual(self.db.writes,[cap.PERFORMANCE,cap._POINTER])
        expected=direct.decode(SCOPE,DAY,direct.query(SCOPE[1],DAY),raw)[1]
        for receipt,when in ((key,NOW),(other,NOW+HOUR)):
            self.assertEqual(cap.project_receipt(self.db,SCOPE,DAY,receipt,self.db.now),
                             (when,expected,"lingxing-openapi"))
        self.assertTrue(any("AND origin=%s AND object_name=%s" in sql for sql in self.db.queries))
        self.db.now+=HOUR
        self.db.damage=True
        with self.assertRaises(InvalidEvidence):
            self.run_one()
        self.assertEqual(self.reader.product_check.call_count,2)

    def test_mcp_then_direct_then_late_fallback_records_actual_provider_and_hour(self):
        mcp=self.reader.product_check.side_effect
        first=self.run_one()
        self.openapi()
        same=self.run_one()
        self.assertEqual((same["source"],same["origin"],same["provider"]),("archive","lingxing-mcp","mcp"))
        self.reader.product_check.assert_called_once()
        self.db.now+=HOUR
        second=self.run_one()
        self.assertEqual((second["source"],second["provider"]),("new","openapi"))
        self.db.now+=HOUR
        def fallback(*args):
            self.reader.provider="mcp"
            return mcp(*args)
        self.reader.product_check.side_effect=fallback
        third=self.run_one()
        self.assertEqual((third["source"],third["origin"]),("reference","lingxing-mcp"))
        self.assertEqual(self.db.ledger[third["receipt_id"]][5]["original"],first["receipt_id"])
        self.assertEqual(self.db.writes,[cap.PRODUCT_ASIN,cap.PERFORMANCE,cap._POINTER])
        for record in (first,second,third):
            self.assertEqual(cap.replay(self.db,DAY,record["receipt_id"]),dict(record,source="archive"))
            self.assertEqual(cap.project_receipt(self.db,SCOPE,DAY,record["receipt_id"],self.db.now)[2],
                             record["origin"])

    def test_false_provider_or_unprojectable_direct_receipt_cannot_pollute_this_hour(self):
        self.reader.provider="openapi"
        with self.assertRaises(InvalidEvidence):
            self.run_one()
        self.openapi()
        for provider in ("unexpected",None,"mcp"):
            self.reader.provider=provider
            with self.assertRaises(InvalidEvidence):
                self.run_one()
        for override in (dict(acos="99"),dict(tacos=None),dict(spend=False),dict(volume="1.4"),
                         dict(sessions_total="1.7"),dict(ads_sp_sales="NaN"),dict(sids=[444])):
            native=rows()
            native[0].update(override)
            self.openapi(body=encoded(dict(code=0,data=dict(total=28,list=native))))
            with self.assertRaises(InvalidEvidence):
                self.run_one()
        self.assertFalse(self.db.ledger)
        self.assertFalse(self.db.writes)
        self.openapi()
        self.assertEqual(self.run_one()["source"],"new")

    def test_rehashed_cross_provider_pointer_and_wrong_native_query_rejected(self):
        old=self.run_one()["receipt_id"]
        self.db.now+=HOUR
        raw=encoded(dict(original=old))
        attrs=cap._attrs(SCOPE,DAY,CTX,self.db.now,old,origin="lingxing-openapi")
        for forged in (attrs,dict(attrs,query=cap._query(SCOPE[1],DAY))):
            sha=digest(raw)
            key=digest(canonical([SCOPE[0],"lingxing-openapi",cap._POINTER,sha,forged]))
            self.db.ledger[key]=("lingxing-openapi",cap._POINTER,self.db.now,raw,sha,forged)
            with self.assertRaises(InvalidEvidence):
                cap.project_receipt(self.db,SCOPE,DAY,key,self.db.now)
            with self.assertRaises(InvalidEvidence):
                cap._read(self.db,SCOPE,DAY,key,self.db.now)
            del self.db.ledger[key]

    def test_two_providers_in_the_same_hour_are_ambiguous_not_a_selection_rule(self):
        old=self.run_one()["receipt_id"]
        raw=self.openapi()
        stamp=NOW+timedelta(seconds=7)
        attrs=cap._attrs(SCOPE,DAY,CTX,stamp,None,origin=cap.OPENAPI_ORIGIN)
        sha=digest(raw)
        key=digest(canonical([SCOPE[0],cap.OPENAPI_ORIGIN,cap.PERFORMANCE,sha,attrs]))
        self.db.ledger[key]=(cap.OPENAPI_ORIGIN,cap.PERFORMANCE,stamp,raw,sha,attrs)
        self.db.now=stamp
        with self.assertRaisesRegex(InvalidEvidence,"ambiguous_focus_receipt"):
            self.run_one()
        self.reader.product_check.assert_called_once()
        self.assertEqual(cap.project_receipt(self.db,SCOPE,DAY,old,stamp)[2],cap.MCP_ORIGIN)
        self.assertEqual(cap.project_receipt(self.db,SCOPE,DAY,key,stamp)[2],cap.OPENAPI_ORIGIN)
        with self.assertRaisesRegex(InvalidEvidence,"invalid_focus_receipt"):
            cap.project_receipt(self.db,SCOPE,DAY,key,NOW)

    def test_busy_role_untrusted_clock_and_capacity_never_call_the_reader(self):
        self.db.blocked=True
        self.assertEqual(self.run_one()["source"],"busy")
        self.db.blocked=False
        self.db.allowed=False
        with self.assertRaises(InvalidEvidence):
            self.run_one()
        self.db.allowed=True
        for day in (NOW,DAY+48*HOUR,DAY-365*24*HOUR):
            with self.assertRaises(InvalidEvidence):
                self.run_one(day)
        self.capacity.side_effect=InvalidEvidence("capacity")
        with self.assertRaises(InvalidEvidence):
            self.run_one()
        self.assertFalse(self.db.active)
        self.reader.product_check.assert_not_called()
        self.assertFalse(self.db.ledger)

    def test_hour_change_and_caller_context_change_never_commit(self):
        original=self.reader.product_check.side_effect
        def change(*args):
            self.db.now+=HOUR
            return original(*args)
        self.reader.product_check.side_effect=change
        with self.assertRaisesRegex(InvalidEvidence,"focus_hour_changed"):
            self.run_one()
        self.reader.product_check.side_effect=original
        self.context.side_effect=[CTX,dict(CTX,batches={DAY:digest("other")})]
        with self.assertRaisesRegex(InvalidEvidence,"focus_input_changed"):
            self.run_one()
        self.assertFalse(self.db.active)
        self.assertFalse(self.db.ledger)

    def test_invalid_raw_readback_or_capacity_after_insert_rolls_back(self):
        self.db.damage=True
        with self.assertRaises(InvalidEvidence):
            self.run_one()
        self.assertFalse(self.db.ledger)
        self.db.damage=False
        self.capacity.side_effect=[None,None,InvalidEvidence("no_room")]
        with self.assertRaisesRegex(InvalidEvidence,"no_room"):
            self.run_one()
        self.assertFalse(self.db.ledger)
        self.assertFalse(self.db.active)

    def test_no_unfiltered_retry_on_incomplete_receipt_or_wrong_returned_query(self):
        self.doc["data"]["data"]["list"].pop()
        with self.assertRaisesRegex(InvalidEvidence,"incomplete_focus_products"):
            self.run_one()
        self.reader.product_check.side_effect=lambda *_:({},encoded(envelope()))
        with self.assertRaisesRegex(InvalidEvidence,"invalid_focus_request"):
            self.run_one()
        self.assertEqual(self.reader.product_check.call_count,2)
        self.assertFalse(self.db.ledger)
        self.assertFalse(self.db.active)

    def test_d2_is_refreshable_but_d3_is_frozen_and_tampering_never_refetches(self):
        self.run_one()
        self.db.now+=24*HOUR
        second=self.run_one()
        self.assertEqual(second["source"],"reference")
        self.db.now+=24*HOUR
        self.assertEqual(self.run_one()["source"],"archive")
        self.db.damage=True
        with self.assertRaises(InvalidEvidence):
            self.run_one()
        self.assertEqual(self.reader.product_check.call_count,2)
        self.assertFalse(self.db.active)

    def test_fall_back_duplicate_wall_hours_are_distinct(self):
        self.db.now=datetime(2026,11,1,8,30,tzinfo=timezone.utc)
        self.context.return_value=dict(CTX,published=self.db.now-HOUR,batches={})
        day=date(2026,11,1)
        first=self.run_one(day)
        self.db.now+=HOUR
        other=self.run_one(day)
        self.assertTrue(first["at"].endswith("-07:00"))
        self.assertTrue(other["at"].endswith("-08:00"))
        self.assertEqual((first["source"],other["source"]),("new","reference"))
        self.assertEqual(self.reader.product_check.call_count,2)
