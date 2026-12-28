"""No remote requests in the local W4 policy suite."""
from datetime import date,datetime,timezone
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import MagicMock,patch
from decimal import Decimal
import socket

from fastapi import HTTPException
from PIL import Image
import v6_focus as focus
from pilot_auth import Principal
from w3_identity import Access,PERMISSIONS
import w4_access as guard
from w4_cache_job import chunks,slot,parse_bids,write
from w4_thumb_fetch import checked_url,PublicHTTPS,render
import w4_thumbs
from w4_keywords import bids,movement,history
from w4_filters import check,COMMON
from w4_xiyou_client import Source
from starlette.datastructures import QueryParams

P=sorted(focus.PARENTS)[0]
A=sorted(focus.members(P))[0]
OTHER=sorted(focus.PARENTS)[1]
USER=Principal("fixture","operator","a"*48)
ACCESS=Access(USER,PERMISSIONS,3,"CUSTOM_ASIN",frozenset([P]),False,
              roster=tuple((P,c) for c in sorted(focus.members(P))),scope_version=1)
SHOP="GOTONOVO-US"
RELEASE=1500000001


def request(access=ACCESS,**q):
    return SimpleNamespace(state=SimpleNamespace(access=access),query_params=QueryParams(q))


class Protections(TestCase):
    def test_explicit_methods(self):
        urls={"ads/campaigns":"ads:read","ads/groups/82/terms":"terms:read",
              "ads/campaigns/310/placements":"ads:read","daily/summary":"overview:read",
              "matrix":"matrix:read","assets/asin-thumb/"+A:"matrix:read",
              "products/"+A+"/core-keywords":"matrix:read"}
        for path,key in urls.items():
            self.assertEqual(guard.required("GET",guard.ROOT+path),key)
            self.assertIsNone(guard.required("DELETE",guard.ROOT+path))
        self.assertEqual(guard.required("PUT",guard.ROOT+"products/"+A+"/target-acos"),"profile:write")
        self.assertIsNone(guard.required("POST",guard.ROOT+"ads/campaigns"))
        self.assertIsNone(guard.required("GET",guard.ROOT+"assets/asin-thumb/../secret"))

    def test_role_and_export(self):
        access=Access(USER,frozenset(["matrix:read"]),2,"CATEGORY",frozenset(),False)
        for q,code in (({},"profile:write"),({"export":"csv"},"matrix:read"),({},"keywords:write")):
            with self.assertRaises(HTTPException) as denied:
                guard.scope(request(access,**q),code)
            self.assertEqual(denied.exception.status_code,403)

    def test_mid_request_scope_change(self):
        db=MagicMock()
        db.execute.return_value.fetchone.return_value=("operator",3)
        with patch.object(guard.identity,"role_scope",return_value=Access(USER,PERMISSIONS,3,
                         "CUSTOM_ASIN",frozenset([OTHER]),False)):
            with self.assertRaises(HTTPException) as err:
                guard.authorize(db,request(),"matrix:read")
            self.assertEqual(err.exception.status_code,403)
        db.execute.return_value.fetchone.return_value=("operator",4)
        with self.assertRaises(HTTPException):
            guard.authorize(db,request(),"matrix:read",lock=True)

    def test_cross_scope_and_unpinned_page(self):
        # The W5 gateway binds the published snapshot on request.state before routing.
        db,ctx=MagicMock(),dict(store_id=SHOP,release_id=RELEASE,scope_version=ACCESS.scope_version)
        def bound(**query):
            req=request(**query)
            req.state.w5_bound=(db,ctx)
            return req
        with guard.snapshot(bound(parent_asin=P,child_asin=A),"matrix:read") as actual:
            self.assertEqual(actual,(db,ctx,ACCESS))
        for q,status in ((dict(parent_asin=OTHER),403),(dict(child_asin=A,parent_asin=OTHER),403),
                         (dict(page="2"),409),(dict(store_id="another"),403)):
            with self.assertRaises(HTTPException) as err:
                with guard.snapshot(bound(**q),"matrix:read"):
                    self.fail("unapproved rows exposed")
            self.assertEqual(err.exception.status_code,status)

    def test_filter_injection(self):
        for params in ("q=x&q=y","page_size=999","sort=arbitrary","min_spend=10&max_spend=1","min_acos=NaN"):
            req=request()
            req.query_params=QueryParams(params)
            with self.assertRaises(HTTPException):
                check(req,COMMON)

    def test_image_origin_and_traversal(self):
        self.assertEqual(checked_url("https://image.distributetop.com/lingxing-erp/x.jpg")[0],
                         "image.distributetop.com")
        for url in ("http://m.media-amazon.com/images/a.jpg","https://m.media-amazon.com@localhost/images/x",
                    "https://image.distributetop.com/private/a","https://image.distributetop.com/lingxing-erp/%2e%2e/x",
                    "https://image.distributetop.com/lingxing-erp/%252e%252e/x",
                    "https://m.media-amazon.com.example/images/x","https://127.0.0.1/a",
                    "https://m.media-amazon.com:8443/images/x"):
            with self.assertRaises(ValueError):
                checked_url(url)

    def test_public_addresses_only(self):
        for addr in ("127.0.0.1","169.254.169.254","10.0.0.3","::1","fc00::1","::ffff:127.0.0.1"):
            with patch.object(socket,"getaddrinfo",return_value=[(2,1,0,"",(addr,443))]),patch.object(socket,"socket") as raw:
                with self.assertRaises(OSError):
                    PublicHTTPS("m.media-amazon.com").connect()
                raw.assert_not_called()

    def test_reencode_and_cache_scope(self):
        buf=BytesIO()
        Image.new("RGB",(50,70),"blue").save(buf,format="PNG")
        result=render(buf.getvalue())
        self.assertEqual(set(result),{44,160})
        for size,b in result.items():
            self.assertEqual(Image.open(BytesIO(b)).size,(size,size))
        with TemporaryDirectory() as tmp,patch.object(w4_thumbs,"root",return_value=Path(tmp).resolve()):
            key="e"*64
            (Path(tmp)/(A+".ref")).write_text(key,encoding="ascii")
            (Path(tmp)/(key+"-44.jpg")).write_bytes(result[44])
            self.assertIn("2592000",w4_thumbs.thumbnail(request(),A).headers["cache-control"])
            with self.assertRaises(HTTPException):
                w4_thumbs.thumbnail(request(),OTHER)
            with self.assertRaises(HTTPException):
                w4_thumbs.thumbnail(request(url="https://example.com"),A)


class CacheEvidence(TestCase):
    def test_batch_limit_and_interval(self):
        self.assertEqual([len(x) for x in chunks([str(i) for i in range(205)]+["1"])],[100,100,5])
        with self.assertRaises(ValueError):
            list(chunks(["x"],101))
        self.assertEqual(slot(datetime(2026,12,27,23,59,tzinfo=timezone.utc)).hour,20)
        with self.assertRaises(ValueError):
            Source.__new__(Source).bids(["term"]*101)

    def test_no_guessing_aba_and_cost(self):
        data=dict(searchTerm="drain",abaReport=dict(reportFromDate="2026-12-13",reportToDate="2026-12-19",
                  searchFrequencyRank=200,weeklySearchVolume=120),costPerClick={"value":"1.24",
                  "minSuggestedBid":"0.81","maxSuggestedBid":"1.88"},competitiveDifficulty=43)
        reply={"data":{"list":[data],"total":1}}
        picked=parse_bids(reply,["drain"])
        self.assertEqual(picked["drain"][:6],(Decimal("1.24"),Decimal("0.81"),Decimal("1.88"),200,120,43))
        with self.assertRaises(ValueError):
            parse_bids(reply,["sink"])
        self.assertEqual(bids(MagicMock(),"other",["drain"]),{})

    def test_missing_is_not_zero(self):
        db=MagicMock()
        db.execute.return_value.fetchone.return_value=None
        db.execute.return_value.__iter__.return_value=[]
        data=history(db,dict(store_id=SHOP,release_id=RELEASE,closed_through=date(2026,12,26),sid=1),A,["bath"])
        self.assertEqual(len(data["bath"]),30)
        self.assertTrue(all(r["status"]=="unobserved" and r["organic"] is None for r in data["bath"].values()))
        self.assertIsNone(movement({"x":1},{"x":None},"x"))
        self.assertEqual(movement({"x":1},{"x":4},"x"),3)

    def test_daily_failure_record_no_network(self):
        db=MagicMock()
        with patch.object(Source,"__init__",side_effect=AssertionError):
            write(db,datetime.now(timezone.utc),1,["shower"],asin=A,day=date(2026,12,26))
        values=[call.args[1] for call in db.execute.call_args_list if "xiyou_keyword_rank_cache" in call.args[0]]
        self.assertEqual(values[0][5:8],("failed",None,None))
