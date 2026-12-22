"""Release-bound Lingxing OpenAPI #6 product-ad facts for approved child-days.

The full report selector checks page continuity, projection counts and account
ownership. Never propagate campaign or group access from these filtered rows.
"""
from collections import Counter, defaultdict
from datetime import date, datetime
from decimal import Decimal
import re

import v6_ad_routes as ads
import v6_focus as focus
from v6_deployment import STORE
from v6_lingxing_pg import bound
from v6_mcp_terms import _label, _metrics
from v6_metrics import PT, decimal
from v6_release import days, require
from v6_store import canonical, digest


_HASH = re.compile("[a-f0-9]{64}")
_FIELDS = ("impressions", "clicks", "cost", "orders", "sales", "units")


def _check(ok):
    require(ok, "invalid_native_product_coverage")


def _native(db, ctx, profile, dates):
    """Prefer a verified response. Never substitute another source on conflict."""
    inventory = ads.select_batches(db, ctx, dates[0], dates[-1], profile, [ads.PRODUCT])
    accepted, seen = {}, set()
    for day in dates:
        ref = inventory.get((day, ads.PRODUCT, ""))
        _check(ref and (ref.day, ref.endpoint, ref.variant) == (day, ads.PRODUCT, ""))
        if ref.state in ("missing", "intraday_only"):
            continue
        _check(ref.state in ads.OK and ref.source in ("response", "extracted"))
        if ref.source == "extracted":
            continue
        lo, hi = ref.first_received_at, ref.received_at
        _check(all(isinstance(t, datetime) and t.utcoffset() is not None for t in (lo, hi))
               and lo <= hi <= ctx["published"] and lo.astimezone(PT).date() >= day
               and lo.astimezone(PT).date() == hi.astimezone(PT).date()
               and type(ref.rows) is int and ref.rows >= 0 and (ref.state == "empty") == (ref.rows == 0)
               and _HASH.fullmatch(ref.batch_id or "") and _HASH.fullmatch(ref.scope_id or "")
               and ref.batch_id not in seen)
        if lo.astimezone(PT).date() == day:
            _check(day == ctx["last"] == ctx["published"].astimezone(PT).date()
                   and ref.reason == "intraday_as_of_release")
        else:
            _check(ref.reason is None)
        seen.add(ref.batch_id)
        accepted[day] = ref
    return accepted


# Fetch only exact (day, batch, report scope, advertised child) combinations.
# The default window is the unsuffixed value, never a 1/7/14/30-day fallback.
_ROWS = """
    SELECT d.report_date,d.batch_id,d.scope_id,d.child_asin,d.campaign_id,d.ad_group_id,
           d.ad_id,d.seller_sku,d.captured_at,
           d.impressions,d.clicks,d.cost,d.orders,d.sales,d.units,
           d.raw_payload->>'impressions',d.raw_payload->>'clicks',d.raw_payload->>'cost',
           d.raw_payload->>'orders',d.raw_payload->>'sales',d.raw_payload->>'units',
           d.raw_payload->>'campaign_name',d.raw_payload->>'ad_group_name',
           (d.raw_payload->>'report_date'=to_char(d.report_date,'YYYY-MM-DD')
            AND d.raw_payload->>'profile_id'=d.profile_id
            AND d.raw_payload->>'campaign_id'=d.campaign_id
            AND d.raw_payload->>'ad_group_id'=d.ad_group_id
            AND d.raw_payload->>'ad_id'=d.ad_id AND d.raw_payload->>'asin'=d.child_asin
            AND d.raw_payload->>'sku'=d.seller_sku
            AND COALESCE(d.raw_payload->>'sid',d.sid::text)=d.sid::text
            AND COALESCE(d.raw_payload->>'currency_code','USD')='USD'
            AND lower(COALESCE(d.raw_payload->>'sponsored_type','sp'))='sp') IS TRUE
    FROM unnest(%s::date[],%s::text[],%s::text[],%s::text[]) AS p(day,bid,scope,child)
    JOIN v6.dwd_ad_product_daily d ON (d.report_date,d.batch_id,d.scope_id,d.child_asin)
                                        =(p.day,p.bid,p.scope,p.child)
    WHERE d.store_id=%s AND d.sid=%s AND d.profile_id=%s
      AND d.source_report='SP_PRODUCT_AD' AND d.ad_type='SP'
      AND d.report_date BETWEEN %s AND %s
    ORDER BY d.report_date,d.campaign_id,d.ad_group_id,d.ad_id,d.child_asin,d.seller_sku
"""


def _measures(stored, original):
    values = []
    for k, typed, raw in zip(_FIELDS, stored, original, strict=True):
        _check(isinstance(raw, str) and re.fullmatch(r"[-+]?[0-9]+(?:\.[0-9]+)?(?:[Ee][+-]?[0-9]+)?", raw))
        value = decimal(raw, k)
        if k not in ("cost", "sales"):
            _check(value == value.to_integral_value() and 0 <= value <= 2**53-1)
        # Older projections may omit an unsuffixed value. If both exist
        # they must agree; an absent original is never inferred from a ratio.
        _check(typed is None or type(typed) in (int,Decimal) and decimal(typed, k) == value)
        values.append(value)
    return _metrics(1, [*values, None, None, None])


def build(db, ctx, scope, dates, members, *, as_of=None):
    """Return selected day metadata, approved SP facts and child cost inputs."""
    dates = list(dates)
    _check(focus.independent() and ctx.get("release_kind") == "focus" and ctx["stage"] == "preview"
           and ctx["store_id"].lower() == STORE and ctx["scope_id"] == focus.data_scope(ctx["sid"])
           and focus.MIN_RELEASE <= ctx["release_id"] <= focus.MAX_RELEASE
           and 1 <= len(dates) <= 365 and all(type(d) is date for d in dates)
           and ctx["first"] <= dates[0] <= dates[-1] <= ctx["last"] and dates == days(dates[0], dates[-1])
           and scope[:2] == (ctx["store_id"],ctx["sid"]) and scope == bound(db))
    allowed = set(dates)
    _check(all(day in allowed and child in focus.members(parent) for (day,child),parent in members.items()))
    profile = scope[2]
    if as_of is not None:
        _check(len(dates)==1 and dates[0]==ctx["last"] and isinstance(as_of,datetime)
               and as_of.utcoffset() is not None and as_of<ctx["published"]
               and as_of.astimezone(PT).date()==dates[0])
    refs = _native(db, ctx if as_of is None else dict(ctx,published=as_of), profile, dates)
    native, facts, costs = {}, [], defaultdict(list)
    for day, ref in refs.items():
        trace = ["openapi/sp-product/6/v1", *scope, str(day), ref.endpoint, ref.batch_id,
                 ref.scope_id, ref.contract_version, ref.first_received_at.isoformat(),
                 ref.received_at.isoformat(), ref.rows]
        native[day] = dict(openapi=True, row_count=ref.rows, first_seen=ref.first_received_at,
                           last_seen=ref.received_at, capture_id=ref.batch_id,
                           manifest_sha256=digest(canonical(trace)),report_scope=ref.scope_id,
                           report_contract=ref.contract_version,activity={})
    pairs = sorted((d,child) for d,child in members if d in refs and refs[d].rows)
    if not pairs:
        return native, facts, costs
    args = ([d for d,_ in pairs], [refs[d].batch_id for d,_ in pairs],
            [refs[d].scope_id for d,_ in pairs], [c for _,c in pairs],
            *scope, pairs[0][0], pairs[-1][0])
    seen, counts = set(), Counter()
    for day, bid, report_scope, child, cid, gid, ad, sku, stamp, *rest in db.execute(_ROWS, args):
        key = day, child
        ref = refs.get(day)
        identity = day, cid, gid, ad, child, sku
        _check(ref and ref.state == "captured" and (bid, report_scope) == (ref.batch_id, ref.scope_id)
               and len(rest) == 15 and rest[-1] is True
               and isinstance(stamp,datetime) and stamp.utcoffset() is not None
               and ref.first_received_at <= stamp <= ref.received_at
               and key in members and identity not in seen and counts[day] < ref.rows
               and all(isinstance(x,str) and re.fullmatch(ads.ID,x) for x in (cid,gid,ad))
               and isinstance(sku,str) and sku.strip())
        seen.add(identity)
        counts[day] += 1
        metrics = _measures(rest[:6],rest[6:12])
        native[day]["activity"].setdefault(child,{})[(cid,gid,ad,sku)]=(metrics["clicks"],metrics["cost"])
        costs[key].append(("openapi",ad,cid,gid,metrics["cost"]))
        facts.append((day,cid,gid,_label(rest[12],profile),_label(rest[13],profile),metrics))
    return native, facts, costs
