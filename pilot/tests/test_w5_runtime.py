"""Pool, version boundary, and fail-closed operation tests. Never connect to a live deployment."""
from datetime import date,datetime,timezone,timedelta
from decimal import Decimal
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import MagicMock,patch
import os
import json

import redis
from fastapi import HTTPException
import w5_cache as cache
import w5_runtime as runtime
from w3_identity import Access
from pilot_auth import Principal
from w4_filters import check
from starlette.datastructures import QueryParams

D=date(2026,12,24)
CTX=dict(store_id="fixture",marketplace="US",sid=1,release_id=1500000001,data_version=100,
         manifest_sha256="b"*64,scope_version=2,preference_version=9,last=D)
ACCESS=Access(Principal("sample","operator","a"*48),frozenset({"ads:read","matrix:read"}),2,
              "CUSTOM_ASIN",frozenset({"parent"}),False,(("parent","child"),),2)


class Runtime(TestCase):
    def test_version_and_scope_keys(self):
        base=cache.cache_key(CTX,ACCESS,"product",{"page":1})
        for field in ("store_id","data_version","manifest_sha256","release_id","preference_version","scope_version"):
            self.assertNotEqual(base,cache.cache_key(dict(CTX,**{field:"new"}),ACCESS,"product",{"page":1}))
        from dataclasses import replace
        for access in (replace(ACCESS,auth_version=3),replace(ACCESS,parents=frozenset()),
                       replace(ACCESS,permissions=frozenset({"matrix:read"}))):
            self.assertNotEqual(base,cache.cache_key(CTX,access,"product",{"page":1}))
        self.assertNotEqual(base,cache.cache_key(CTX,ACCESS,"ads",{"page":1}))
        self.assertNotEqual(base,cache.cache_key(CTX,ACCESS,"product",{"page":2}))

    def test_json_decimal_and_tuple_roundtrip(self):
        value=[(D,datetime(2026,12,23,tzinfo=timezone.utc),None,Decimal("12345.67890234321"),"零",0),
               {("parent","child"):False}]
        self.assertEqual(cache._unpack(json.loads(json.dumps(cache._pack(value)))),value)

    def test_closed_segments_only(self):
        temp={}
        def redis_fake(op,key,v=None):
            if op=="get":
                return temp.get(key)
            temp[key]=v
        with patch.dict(os.environ,RUIYI_W5_REDIS_URL="unix:///not_connected"),patch.object(cache,"_redis",side_effect=redis_fake):
            load=MagicMock(return_value=[Decimal("2.10")])
            def ask(end):
                return cache.segment(CTX,ACCESS,"product",end,end,{},load)
            self.assertEqual(ask(D-timedelta(days=3)),ask(D-timedelta(days=3)))
            self.assertEqual(load.call_count,1)
            self.assertEqual(ask(D),[Decimal("2.10")])
            ask(D-timedelta(days=1))
            self.assertEqual(load.call_count,3)

    def test_redis_outage_returns_only_supplied_projection(self):
        with patch.dict(os.environ,RUIYI_W5_REDIS_URL="unix:///not_connected"),patch.object(cache,"_until",0),\
             patch.object(cache,"_client",side_effect=redis.ConnectionError()) as get:
            expected=MagicMock(return_value=[D,Decimal("1.23")])
            rows=cache.segment(CTX,ACCESS,"product",D-timedelta(4),D-timedelta(4),{},expected)
            self.assertEqual(rows,[D,Decimal("1.23")])
            self.assertEqual(get.call_count,1)
            expected.assert_called_once()

    def test_pool_budget_and_session_guard(self):
        self.assertEqual(runtime.LIMITS,{"web":(2,6),"auth":(1,2),"csv":(0,1)})
        db=MagicMock()
        db.execute.return_value.fetchone.return_value=(False,)
        with self.assertRaises(HTTPException) as denial:
            runtime.confirm_current(db,ACCESS)
        self.assertEqual(denial.exception.status_code,403)
        db.execute.return_value.fetchone.return_value=("wrong",)
        with self.assertRaises(HTTPException):
            runtime.set_scope(db,ACCESS)

    def test_scope_withdrawal_and_page_limits(self):
        self.assertTrue(ACCESS.permits_product(parent="parent",child="child"))
        self.assertFalse(ACCESS.permits_product(parent="other",child="child"))
        for n in (20,50,100,101,0,-1):
            req=SimpleNamespace(query_params=QueryParams(page_size=str(n)))
            if n in (20,50,100):
                self.assertEqual(check(req,{"page_size"})["page_size"],str(n))
            else:
                with self.assertRaises(HTTPException):
                    check(req,{"page_size"})

    def test_no_cross_role_borrow(self):
        db=MagicMock()
        db.info.user="ruiyi_web_reader"
        db.execute.return_value.fetchone.return_value=("ruiyi_web_reader",False,True,"on")
        with patch.object(runtime,"set_json_loads"),self.assertRaises(RuntimeError):
            runtime._configure(db,True)
