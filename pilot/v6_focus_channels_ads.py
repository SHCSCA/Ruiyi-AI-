"""Compare published product channels with independently verified ad receipts.

The account-wide check belongs to v6_ad_archive.daily. Only authorized product
rows may leave PostgreSQL. A brand allocation is already apportioned by the
provider. Unlike an account tie-out, #41 is a parallel allocation reference.
Its differences are descriptive only, never a claim of a reporting error.
For #21 use the report's own default amounts, including observed zeroes.
"""
from __future__ import annotations

from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, Inexact, localcontext
import re

from lx_collect_routes import Job, PATHS
from lx_contract import V2_VERSION, V3_VERSION, endpoint_contract, strict_loads
import v6_ad_archive as archive
import v6_ad_routes as ads
import v6_focus as focus
from v6_data_routes import public
from v6_deployment import STORE
from v6_lingxing_pg import bound
from v6_metrics import PT, VERSION
from v6_product_channels import _family
from v6_read import Filters, Release, _facts
from v6_release import days, manifest_hash, require
from v6_store import canonical, digest, scope_of


_ENDPOINTS = {41: "SB", 21: "SD"}
_HASH = re.compile(r"[0-9a-f]{64}")
_DIVIDE = re.compile(r"[0-9a-fA-F]{32}")
_ID = re.compile(ads.ID)
_ZERO = Decimal(0)
# The collecting service validates the original bytes. The PC service has
# access to the verified ODS rows and page coordinates, not compressed bodies.
_ROWS = """
    SELECT o.batch_id,o.page_no,o.row_no,p.row_count,p.observed_at,o.raw_payload::text
    FROM v6.ods_record o JOIN v6.ods_response p USING(batch_id,page_no)
    WHERE o.batch_id=ANY(%s::text[]) AND o.raw_payload->>'asin'=ANY(%s::text[])
    ORDER BY o.batch_id,o.page_no,o.row_no
"""


def _check(ok):
    require(ok, "invalid_product_channel_evidence")


def _aware(value):
    return isinstance(value, datetime) and value.utcoffset() is not None


def _hash(value):
    return isinstance(value, str) and _HASH.fullmatch(value)


def _authorize(ctx, scope, dates, through):
    _check(focus.independent() and ctx.get("release_kind") == "focus" and ctx["stage"] == "preview"
           and ctx["store_id"].lower() == STORE and scope[:2] == (ctx["store_id"], ctx["sid"])
           and len(scope) == 3 and isinstance(scope[2], str) and _ID.fullmatch(scope[2])
           and ctx["scope_id"] == focus.data_scope(ctx["sid"])
           and focus.MIN_RELEASE <= ctx["release_id"] <= focus.MAX_RELEASE
           and ctx["manifest_sha256"] == manifest_hash(ctx["stage"], scope[0], ctx["scope_id"], ctx["batches"])
           and _aware(through) and _aware(ctx["published"]) and ctx["published"] <= through
           and 1 <= len(dates) <= 365 and all(type(d) is date for d in dates)
           and ctx["first"] <= min(dates) <= max(dates) <= ctx["last"] and (max(dates)-min(dates)).days < 365
           and len(set(dates)) == len(dates) == len({ctx["batches"].get(d) for d in dates})
           and all(_hash(ctx["batches"].get(d)) for d in dates))


def _compatible(endpoint_id,version):
    if version==VERSION+"+"+V3_VERSION:
        return True
    if endpoint_id not in _ENDPOINTS or version!=VERSION+"+"+V2_VERSION:
        return False
    # Both registries are pinned by lx_contract. A new release label alone
    # is no reason to request a second copy of an identical source contract.
    new=dict(endpoint_contract(endpoint_id,V3_VERSION))
    new.pop("v2_status",None)
    return canonical(new)==canonical(endpoint_contract(endpoint_id,V2_VERSION))


def _selection(db, ctx, scope, endpoint_id, dates, through):
    _check(type(endpoint_id) is int and endpoint_id in _ENDPOINTS)
    q = ads.Scope(min(dates), max(dates), scope[2], store_id=scope[0], release_id=ctx["release_id"],
                  ad_type=_ENDPOINTS[endpoint_id])
    # Apply the same transaction cutoff to both reports. The product release
    # remains immutable and is checked separately against its own publication.
    requested = set(dates)
    refs = archive.daily(db, {**ctx, "published": through}, q, [endpoint_id])
    found, rejected, batches, seen = {}, set(), set(), set()
    for r in refs:
        if r.day not in requested:
            continue
        _check(r.day not in seen and r.endpoint == PATHS[endpoint_id] and r.variant == "")
        seen.add(r.day)
        if r.state == "missing" and not r.reason:
            continue
        job = Job(endpoint_id, scope[1], str(r.day), scope[2])
        expected = dict(scope_of(job.path, job.filters), profile_id=scope[2])
        if (r.state not in ads.OK or r.source != "response" or not _hash(r.batch_id)
                or r.scope_id != digest(canonical(expected)) or not _compatible(endpoint_id,r.contract_version)
                or type(r.rows) is not int or r.rows < 0 or (r.state == "empty") != (r.rows == 0)
                or not _aware(r.first_received_at) or not _aware(r.received_at)
                or not r.first_received_at <= r.received_at <= through
                or not r.day <= r.first_received_at.astimezone(PT).date() == r.received_at.astimezone(PT).date()
                or r.day == r.received_at.astimezone(PT).date() < through.astimezone(PT).date()
                # archive.daily separately enforces the sd-product/1 review
                # on the newest captured batch. Old empty envelopes remain
                # usable, but the v2 field contract had no verified SD rows.
                or endpoint_id == 21 and r.state == "captured" and r.contract_version != VERSION+"+"+V3_VERSION):
            rejected.add(r.day)
            continue
        _check(r.batch_id not in batches)
        batches.add(r.batch_id)
        found[r.day] = r
    _check(seen == requested)
    return found, rejected


def selected(db, ctx, scope, endpoint_id, dates, *, through=None):
    """Return date -> verified original Batch. No fallback to superseded days."""
    dates = tuple(dates)
    through = ctx["published"] if through is None else through
    _check(scope == bound(db))
    _authorize(ctx, scope, dates, through)
    return _selection(db, ctx, scope, endpoint_id, dates, through)[0]


def _sum(values):
    values = tuple(values)
    return None if None in values else sum(values, _ZERO)


def _products(db, ctx, data, dates):
    """Rebind each child before testing differences; siblings can cancel out."""
    parent, child = data["parent_asin"], data["child_asin"]
    family, members = _family(parent, child)
    _check(data["child_count"] == len(members) and data["expected_days"] == len(dates)
           and data["last_closed"] == ctx["closed_through"] == ctx["last"] - timedelta(days=1)
           and data["source"] == "lingxing_product_asin" and data["timezone"] == PT.key
           and data["currency"] == "USD" and data["published_at"] == ctx["published"]
           and all(data[k] == ctx[k] for k in ("store_id", "stage", "release_id", "release_kind"))
           and [r["day"] for r in data["days"]] == dates)
    release = Release(ctx["store_id"], ctx["scope_id"], ctx["release_id"], dates[0], dates[-1],
                      ctx["sid"], ctx["batches"], {"release_kind": "focus", "currency": "USD"})
    filters = Filters.parse(family, child, None, False, category=data["category"])
    source, args = _facts(release, filters, constrain_release=True)
    sql = """SELECT d.report_date,d.parent_asin,d.child_asin,d.batch_id,d.captured_at,
                    d.shared_ads_sb_cost,d.shared_ads_sbv_cost,d.shared_ads_sb_sales,d.shared_ads_sbv_sales,
                    d.ads_sd_cost,d.ads_sd_sales """ + source
    products = {d: {} for d in dates}
    cards = {r["day"]: r for r in data["days"]}
    for day, owner, asin, bid, at, *values in db.execute(sql, tuple(args)):
        _check(day in products and owner == family and asin in members and asin not in products[day]
               and bid == ctx["batches"][day] and _aware(at) and at == cards[day]["received_at"]
               and at <= ctx["published"] and len(values) == 6
               and (at.astimezone(PT).date() == day if day == ctx["last"] else at.astimezone(PT).date() > day)
               and all(v is None or type(v) is Decimal and v.is_finite() for v in values))
        products[day][asin] = values
    for day, children in products.items():
        card = cards[day]
        _check(children.keys() == members and card["child_count"] == len(members)
               and card["intraday"] is (day > ctx["closed_through"]))
        channels = card["channels"]
        for i, (channel, key) in enumerate((("SB", "cost"), ("SBV", "cost"), ("SB", "sales"),
                                           ("SBV", "sales"), ("SD", "cost"), ("SD", "sales"))):
            _check(_sum(row[i] for row in children.values()) == channels[channel][key])
        products[day] = {asin: {41: (_sum(v[:2]), _sum(v[2:4])), 21: tuple(v[4:])}
                         for asin, v in children.items()}
    return products


def _number(value):
    # OpenAPI allocates even the *orders* fractionally. Do not round or
    # convert fractional counts to ints, and never coerce missing fields.
    _check(type(value) in (int, Decimal))
    n = Decimal(value)
    _check(n.is_finite() and n >= 0 and n.adjusted() < 36 and n.as_tuple().exponent >= -24)
    return n


def _allocation(row, scope, ref, members):
    _check(isinstance(row, dict) and row["report_date"] == str(ref.day)
           and type(row["profile_id"]) is int and str(row["profile_id"]) == scope[2]
           and str(row.get("sid", scope[1])) == str(scope[1]) and row.get("currency_code", "USD") == "USD"
           and row.get("sponsored_type", "sb") in ("SB", "sb") and row["asin"] in members
           and all(type(row[key]) is int and _ID.fullmatch(str(row[key])) for key in ("campaign_id", "ad_group_id"))
           and isinstance(row["sku"], str) and row["sku"].strip() and _DIVIDE.fullmatch(row["divide_asin_md5"])
           and _number(row["percent"]) <= 1)
    # Default values are already the product share. Neither 'percent' nor a
    # same-ASIN / window-specific field is an operand of the comparison.
    key = (row["campaign_id"], row["ad_group_id"], row["asin"], row["sku"])
    return key, row["divide_asin_md5"].lower(), tuple(_number(row[k]) for k in ("spends", "sales", "orders"))


def _sd_product(row, scope, ref, members):
    from v6_sd_original import valid_row
    _check(valid_row(row, scope[2], ref.day) and row["asin"] in members)
    # The view and window metrics overlap the default attribution. Neither
    # can supplement or replace a missing default. Multiple ads may promote
    # the same ASIN; a duplicated ad identity invalidates the day instead.
    key = (row["campaign_id"], row["ad_group_id"], row["ad_id"])
    return key, None, tuple(_number(row[k]) for k in ("cost", "sales", "orders"))


def _amounts(db, scope, refs, products, endpoint):
    project = {41: _allocation, 21: _sd_product}[endpoint]
    batches = {r.batch_id: r for r in refs.values() if r.state == "captured"}
    if not batches:
        return {}, set()
    _check(all(r.endpoint == PATHS[endpoint] for r in batches.values()))
    allowed = sorted({asin for children in products.values() for asin in children})
    grouped = defaultdict(lambda: defaultdict(list))
    positions, identities, fingerprints = defaultdict(set), defaultdict(set), defaultdict(set)
    invalid = set()
    for bid, page, index, count, at, payload in db.execute(_ROWS, (list(batches), allowed)):
        _check(bid in batches)
        ref = batches[bid]
        day = ref.day
        try:
            _check(type(page) is int and page >= 1 and type(index) is type(count) is int and 1 <= index <= count <= ref.rows
                   and _aware(at) and ref.first_received_at <= at <= ref.received_at)
            row = strict_loads(payload)
            key, token, values = project(row, scope, ref, products[day])
            _check((page, index) not in positions[day] and key not in identities[day]
                   and (token is None or token not in fingerprints[day]) and len(positions[day]) < ref.rows)
            positions[day].add((page, index))
            identities[day].add(key)
            if token is not None:
                fingerprints[day].add(token)
            grouped[day][row["asin"]].append(values)
        except (TypeError, KeyError, ValueError, ArithmeticError, RecursionError):
            invalid.add(day)
    return grouped, invalid


def _cell(day, endpoint, products, report, invalid, rows, intraday):
    expected = {asin: v[endpoint] for asin, v in products.items()}
    result = dict(endpoint_id=endpoint, basis="allocation_reference" if endpoint == 41 else "product_ad",
                  status="unverified" if invalid else "missing", received_at=None,
                  intraday=False, rows=None, children=len(products), matched_children=0, compared=0, different=0,
                  product_cost=_sum(a for a, _ in expected.values()), product_sales=_sum(b for _, b in expected.values()),
                  cost=None, sales=None, orders=None, cost_difference=None, sales_difference=None)
    if invalid or report is None:
        return result
    live = intraday or report.received_at.astimezone(PT).date() == day
    result.update(received_at=report.received_at, intraday=live, rows=sum(map(len, rows.values())))
    if not rows:
        result["status"] = "empty" if report.state == "empty" else "no_match"
        return result
    _check(report.endpoint == PATHS[endpoint] and report.state == "captured" and rows.keys() <= expected.keys())
    amounts = {asin: tuple(_sum(column) for column in zip(*records, strict=True))
               for asin, records in rows.items()}
    cost, sales, orders = (_sum(column) for column in zip(*amounts.values(), strict=True))
    compared = {asin for asin in amounts if None not in expected[asin]}
    different = sum(amounts[a][:2] != expected[a] for a in compared)
    result.update(status="partial", matched_children=len(rows), compared=len(compared), different=different,
                  cost=cost, sales=sales, orders=orders)
    if len(compared) == len(products):
        result["status"] = "intraday" if live else "different" if different else "matched"
        if not live:
            result.update(cost_difference=result["product_cost"]-cost, sales_difference=result["product_sales"]-sales)
    return result


def read(db, ctx, data, *, through=None):
    """Return only daily, product-bound amounts. No advertiser, SKU, group or campaign IDs."""
    scope = bound(db)
    through = ctx["published"] if through is None else through
    dates = days(data["start_date"], data["end_date"])
    _authorize(ctx, scope, dates, through)
    with localcontext() as math:
        math.prec = 96
        math.traps[Inexact] = True
        products = _products(db, ctx, data, dates)
        brand, bad = _selection(db, ctx, scope, 41, dates, through)
        sd, bad_sd = _selection(db, ctx, scope, 21, dates, through)
        allocations, invalid = _amounts(db, scope, brand, products, 41)
        bad.update(invalid)
        display_ads, invalid_sd = _amounts(db, scope, sd, products, 21)
        bad_sd.update(invalid_sd)
        result = dict(source="lingxing-openapi", through=through, days=[])
        for day in dates:
            live = day > ctx["closed_through"]
            result["days"].append(dict(day=day,
                brand=_cell(day, 41, products[day], brand.get(day), day in bad, allocations.get(day, {}), live),
                sd=_cell(day, 21, products[day], sd.get(day), day in bad_sd, display_ads.get(day, {}), live)))
    receipts = [[ep, str(d), ref.batch_id] for ep, refs in ((41, brand), (21, sd))
                for d, ref in sorted(refs.items())]
    result["evidence_id"] = digest(canonical(["focus-channel-ads/1", ctx["manifest_sha256"],
        data["parent_asin"], data["child_asin"], data["category"], through.astimezone(timezone.utc).isoformat(),
        receipts, public(result)]))
    return result
