"""First observed Amazon SD product-ad variant. Validate the entire original, not just the pilot."""
from decimal import Decimal
import re

import lx_contract
from lx_collect_routes import PATHS
from v6_metrics import PT

PATH=PATHS[21]
MARK="sd-product/1"
_IDS={"profile_id","campaign_id","ad_group_id","ad_id"}
_COUNTS={"clicks","impressions","view_impressions","attributed_orders_new_to_brand_14d",
         "attributed_units_ordered_new_to_brand_14d"}
_MONEY={"cost","attributed_sales_new_to_brand_14d"}
_OPTIONAL=set()
for _k in ("orders","sales","units","same_orders","same_sales"):
    for _suffix in ("","_1d","_7d","_14d","_30d"):
        (_MONEY if "sales" in _k else _COUNTS).add(_k+_suffix)
        if _suffix:
            _OPTIONAL.add(_k+_suffix)
_KEYS=_IDS|_COUNTS|_MONEY|{"asin","sku","tactic","report_date"}


def _amount(value,integer):
    if type(value) not in (int,Decimal):
        return False
    n=Decimal(value)
    return n.is_finite() and 0<=n and n.adjusted()<30 and n.as_tuple().exponent>=-18 and (
        not integer or n==n.to_integral_value() and n<=2**53-1)


def valid_row(row,profile,day):
    if (not isinstance(row,dict) or set(row)!=_KEYS or row["report_date"]!=str(day)
            or any(type(row[k]) is not int or not 0<row[k]<10**31 for k in _IDS)
            or str(row["profile_id"])!=profile or not isinstance(row["asin"],str)
            or not re.fullmatch("[A-Z0-9]{10}",row["asin"])
            or not isinstance(row["sku"],str) or not row["sku"].strip()
            or row["tactic"] not in ("T00020","T00030")):
        return False
    return all((k in _OPTIONAL and row[k] is None) or _amount(row[k],k in _COUNTS)
               for k in _COUNTS|_MONEY)


def valid(pages,scope,sid,first,last):
    """Never accept an alternate window as a substitute for a missing default."""
    if not pages or first!=last or scope.get("endpoint")!=PATH or scope.get("zone")!=PT.key:
        return False
    profile=scope.get("profile_id")
    if not isinstance(profile,str) or not re.fullmatch("[1-9][0-9]{0,30}",profile):
        return False
    if scope.get("filters")!={"sid":str(sid),"show_detail":1}:
        return False
    fields=lx_contract.endpoint_contract(21,lx_contract.V3_VERSION)["fields"]
    if {f["path"] for f in fields}!=_KEYS:
        return False
    keys=set()
    expected=None
    for i,p in enumerate(pages,1):
        query=p.meta["request"]
        if (p.extracted or not p.data or p.meta.get("endpoint")!=PATH or p.path!=("data",)
                or p.meta.get("endpoint_id")!=21 or p.meta.get("profile_id")!=profile
                or query.get("report_date")!=str(first) or str(query.get("sid"))!=str(sid)
                or type(query.get("show_detail")) is not int or query["show_detail"]!=1
                or type(query.get("length")) is not int or not 1<=query["length"]<=1000
                or p.observed.astimezone(PT).date()<first or p.meta.get("page")!=i
                or type(p.meta.get("total")) is not int or p.envelope.get("total")!=p.meta["total"]
                or expected is not None and expected!=p.meta["total"]):
            return False
        expected=p.meta["total"]
        for row in p.data:
            if not valid_row(row,profile,first):
                return False
            identity=(row["campaign_id"],row["ad_group_id"],row["ad_id"])
            if identity in keys:
                return False
            keys.add(identity)
    return len(keys)==expected
