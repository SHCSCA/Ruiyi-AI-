"""Synthetic source replay. No session, server, write or credential is used."""
from datetime import date, timedelta
from decimal import Decimal
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from test_v6_focus_capture import SCOPE, rows, envelope
import v6_product_traffic_source as traffic
import v6_focus as focus
import v6_focus_capture as capture
from v6_metrics import InvalidEvidence, PERFORMANCE, bounds
from v6_release import manifest_hash
from v6_store import canonical,digest


DAY=date(2026,12,16)
PRIOR=DAY-timedelta(days=1)
NOW=bounds(DAY)[0]+timedelta(hours=7)
CHILD=rows()[0]["asin"]
SHOP,SID,_=SCOPE
VALUES=dict(sessions=0,sessions_mobile=12,sessions_total=12,page_views=7,page_views_mobile=10,
            page_views_total=17,cvr=Decimal(".025"),volume_cvr=Decimal(".25"),ad_cvr=Decimal(".7"),
            order_items=1,volume=3,ad_order_quantity=2,clicks=4)


def raw_rows():
    records=rows()
    records[0].update(VALUES,unit_sessions_percentage="99.7",unmapped_label="sensitive sample")
    return records


def packet(origin,at,change=None,original=None):
    records=raw_rows()
    data=records[0]
    if change:
        change(records)
    wire=envelope(records) if origin==capture.MCP_ORIGIN else dict(code=0,data=dict(list=records,total=28))
    body=canonical(dict(original=original) if original else wire).encode()
    attrs=capture._attrs(SCOPE,DAY,dict(release_id=53,batches={}),at,original,origin=origin)
    name=capture._POINTER if original else capture._OBJECTS[origin]
    sha=digest(body)
    key=digest(canonical([SHOP,origin,name,sha,attrs]))
    return (DAY,key,origin,name,at,body,sha,attrs,None),data


def fact(day,key,at,source,raw):
    old=source=="response"
    meta=(day,key,at,source,None if old else capture.KIND,2 if old else 1,1,["private"],None,None,
          None if old else digest(canonical(raw)),canonical(raw) if old else None)
    return (*meta,*(None if raw.get(k) in ("",None) else Decimal(raw[k]) for k in traffic._COLUMNS))


class TrafficSource(TestCase):
    def setUp(self):
        self.enterContext(patch.object(focus,"independent",return_value=True))
        self.enterContext(patch.object(traffic,"bound",return_value=SCOPE))
        self.pre=self.enterContext(patch.object(traffic,"_verify_dates"))
        self.info=SimpleNamespace(dbname=traffic.DATABASE)
        self.sql=[]
        self.setup_obs()

    def setup_obs(self,origin=capture.OPENAPI_ORIGIN,change=None,original=None):
        receipt,raw=packet(origin,NOW,change,original)
        old=digest("legacy")
        bid=receipt[1]
        self.batches={PRIOR:old,DAY:bid}
        self.ctx=dict(store_id=SHOP,sid=SID,stage="preview",release_kind="focus",
                      scope_id=focus.data_scope(SID),release_id=focus.MIN_RELEASE+32,
                      first=PRIOR,last=DAY,product_received_at=NOW,published=NOW+timedelta(seconds=5),
                      effective_day=DAY,legacy_release_id=53,batches=self.batches)
        self.ctx["manifest_sha256"]=manifest_hash("preview",SHOP,self.ctx["scope_id"],self.batches)
        self.receipts=[receipt]
        self.facts=[fact(PRIOR,old,bounds(DAY)[0],"response",raw_rows()[0]),
                    fact(DAY,bid,NOW,origin.replace("-","_"),raw)]
        self.pre.return_value=[(r[0],r[1],r[2],None,r[3]) for r in self.facts]

    def execute(self,stmt,params):
        self.sql.append(stmt)
        self.assertEqual(params["child"],CHILD)
        self.assertEqual(params["release"],self.ctx["release_id"])
        self.assertEqual(params["published"],self.ctx["published"])
        if stmt==traffic._ROWS:
            self.assertIn("v6.focus_manifest",stmt)
            self.assertIn("v6.ods_record",stmt)
            self.assertNotIn("body_gzip",stmt)
            return self.facts[::-1]
        self.assertEqual(stmt,traffic._RECEIPTS)
        self.assertEqual(params["keys"],[self.batches[DAY]])
        return self.receipts

    def read(self):
        return traffic.read(self,self.ctx,PRIOR,DAY,CHILD)

    def test_mixed_old_and_new_wire_values_are_exact_and_private(self):
        for origin,kind in ((capture.OPENAPI_ORIGIN,"openapi"),(capture.MCP_ORIGIN,"mcp")):
            self.setup_obs(origin)
            self.sql.clear()
            result=self.read()
            self.assertEqual(result,[dict(day=PRIOR,source="openapi",received_at=bounds(DAY)[0],values=VALUES),
                                     dict(day=DAY,source=kind,received_at=NOW,values=VALUES)])
            self.assertEqual(self.sql,[traffic._ROWS,traffic._RECEIPTS])
            self.assertNotRegex(str(result),r"private|ASIN|sensitive|batch|token|receipt_id|99.7")
            self.assertEqual(type(result[1]["values"]["clicks"]),int)
            self.assertEqual(type(result[1]["values"]["ad_cvr"]),Decimal)

    def test_null_zero_and_raw_names_are_distinct(self):
        for key in ("sessions","page_views","cvr","volume_cvr","clicks"):
            reduced=VALUES.copy()
            del reduced[key]
            self.assertEqual(traffic._values(reduced),dict(VALUES,**{key:None}))
        self.assertEqual(traffic._values(dict(VALUES,sessions_browser="0")),VALUES)
        self.assertEqual(traffic._values(dict(VALUES,page_views_browser="7")),VALUES)
        for changes in ({"sessions_browser":"1"},{"sessions":None,"sessions_browser":0},
                        {"page_views_browser":2},{"sessions_total":11},{"page_views_mobile":"1.2"},
                        {"sessions":"2_0"},{"clicks":False},{"cvr":True},{"cvr":"Infinity"},
                        {"sessions":"-1"},{"volume":2**63},{"ad_cvr":"0.5%"}):
            with self.subTest(changes=changes), self.assertRaises(InvalidEvidence):
                traffic._values(dict(VALUES,**changes))

    def test_unapproved_scope_rejected_before_observations(self):
        for ctx,start,end,child in ((self.ctx,PRIOR,DAY,"B0ZZZZZZZZ"),
                (self.ctx,DAY,PRIOR,CHILD),(self.ctx,PRIOR-timedelta(days=1),DAY,CHILD),
                (dict(self.ctx,manifest_sha256=digest("wrong")),PRIOR,DAY,CHILD),
                (dict(self.ctx,sid=999),PRIOR,DAY,CHILD),
                (dict(self.ctx,stage="verified"),PRIOR,DAY,CHILD)):
            with self.assertRaises(InvalidEvidence):
                traffic.read(self,ctx,start,end,child)
        self.pre.assert_not_called()
        self.assertEqual(self.sql,[])

    def test_missing_position_or_corrupt_fingerprint_refuses_whole_period(self):
        for index,value in ((0,PRIOR),(1,digest("other")),(2,NOW+timedelta(minutes=1)),
                            (3,"extracted"),(5,2),(6,2),(7,["other"]),(10,digest("bad")),(12,2)):
            self.setup_obs()
            row=list(self.facts[1]);row[index]=value
            self.facts[1]=tuple(row)
            with self.subTest(i=index), self.assertRaises(InvalidEvidence):
                self.read()
        for mutations in ("missing","duplicate","legacy"):
            self.setup_obs()
            if mutations=="missing":
                self.facts.pop()
            elif mutations=="duplicate":
                self.facts.append(self.facts[1])
            else:
                self.facts[0]=(*self.facts[0][:11],None,*self.facts[0][12:])
            with self.assertRaises(InvalidEvidence):
                self.read()

    def test_cross_scope_original_or_incomplete_envelope_refuses_whole_period(self):
        for change in (lambda a:a[0].update(currency_code="CAD"),lambda a:a[0].update(sids=[4]),
                       lambda a:a[0].update(report_date=str(PRIOR)),lambda a:a[0].update(asin="OTHER"),
                       lambda a:a.pop(),lambda a:a.reverse(),lambda a:a[0].update(sessions_browser="9")):
            self.setup_obs(change=change)
            with self.assertRaises(InvalidEvidence):
                self.read()
        self.setup_obs()
        doc=list(self.receipts[0]);doc[5]=b"damaged"
        self.receipts=[tuple(doc)]
        with self.assertRaises(InvalidEvidence):
            self.read()

    def test_reference_requires_an_earlier_same_provider_direct_original(self):
        for origin in (capture.OPENAPI_ORIGIN,capture.MCP_ORIGIN):
            prev,_=packet(origin,NOW-timedelta(hours=1))
            self.setup_obs(origin,original=prev[1])
            self.receipts.append(prev)
            current=self.read()[1]
            self.assertEqual((current["received_at"],current["values"]),(NOW,VALUES))
        for origin,stamp,original in ((capture.MCP_ORIGIN,NOW-timedelta(hours=1),None),
                                     (capture.OPENAPI_ORIGIN,NOW,None),
                                     (capture.OPENAPI_ORIGIN,NOW-timedelta(hours=1),digest("hop"))):
            prev,_=packet(origin,stamp,original=original)
            self.setup_obs(original=prev[1])
            self.receipts.append(prev)
            with self.assertRaises(InvalidEvidence):
                self.read()
