"""SP #7/#8 at the exact target grain of an authorized settings page.

The settings page proves the identity of the object, never historical access.
Recheck the product roster for each Pacific day. Never join target performance
to search terms or substitute a configured bid for the realized average CPC.
"""
from __future__ import annotations

from dataclasses import replace
from datetime import date, datetime
from decimal import Decimal, ROUND_HALF_UP, localcontext
import re
from typing import Literal

from fastapi import APIRouter, HTTPException, Query, Request
from psycopg import Error as DatabaseError

from lx_collect_routes import Job
from lx_contract import V3_VERSION, strict_loads
import v6_ad_archive as archive
import v6_ad_routes as ads
import v6_campaigns as campaigns
import v6_focus as focus
import v6_focus_settings as settings
from v6_context import current
from v6_data_routes import Category, public, response
from v6_deployment import STORE
from v6_metrics import InvalidEvidence, PT, VERSION
from v6_product_terms import focus_links
from v6_release import days, require
from v6_store import canonical, connect, digest, scope_of


router = APIRouter(prefix="/api/v2/ads")
_KIND = {"keyword": (7, "keyword_id", "keyword_text", "match_type"),
         "target": (8, "target_id", "targeting_expression", "targeting_type")}
_COUNTS = ("impressions", "clicks", "orders", "units")
_FIELDS = (*_COUNTS, "cost", "sales")
_HASH = re.compile(r"[a-f0-9]{64}")
_DENIED = "未核实此投放对象与当前商品和广告组的关联。"
_QUERY = {"store_id", "release_id", "start_date", "end_date", "profile_id", "ad_type", "campaign_id",
          "ad_group_id", "parent_asin", "child_asin", "category", "kind", "target_id",
          "settings_evidence_id", "settings_page", "settings_page_size"}
# Field names can come only from _KIND. The user-provided identifier is a
# bound value. Only a day with its own positive roster proof can enter this
# set of batch IDs, even when the selected period spans other dates.
_ROWS = """
    SELECT o.batch_id,o.page_no,o.row_no,p.row_count,p.observed_at,o.raw_payload::text
    FROM v6.ods_record o JOIN v6.ods_response p USING(batch_id,page_no)
    WHERE o.batch_id=ANY(%s::text[]) AND o.raw_payload->>'campaign_id'=%s
      AND o.raw_payload->>'ad_group_id'=%s AND o.raw_payload->>'{field}'=%s
"""


def _check(ok):
    require(ok, "invalid_focus_target_day")


def _aware(x):
    return isinstance(x, datetime) and x.utcoffset() is not None


def _hash(x):
    return isinstance(x, str) and _HASH.fullmatch(x)


def _times(day, first, last, cutoff):
    return (_aware(first) and _aware(last) and first <= last <= cutoff
            and day <= first.astimezone(PT).date() == last.astimezone(PT).date()
            and (day == first.astimezone(PT).date()) == (day == cutoff.astimezone(PT).date()))


def _identity(db, ctx, q, kind, target, pin):
    if (not q.ad_group_id or kind not in _KIND or not campaigns.ID.fullmatch(target) or not _hash(pin)):
        raise HTTPException(403, _DENIED)
    # settings.read checks the binding, immutable release, #50 current roster,
    # page size and pin of the complete authorized list in this transaction.
    data = settings.read(db, ctx, q, evidence_id=pin)
    if (data["evidence_id"] != pin or data["page"] != q.page or data["page_size"] != q.page_size
            or data["source"] != "lingxing-openapi" or data["basis"] != "snapshot"
            or data["published_at"] != ctx["published"] or data["group_access"] is not True
            or any(data[key] != getattr(q, key) for key in ("store_id", "release_id", "ad_type",
                   "campaign_id", "ad_group_id", "parent_asin", "child_asin", "category", "start_date", "end_date"))
            or sum(row["kind"] == kind and row["target_id"] == target for row in data["items"]) != 1):
        raise HTTPException(403, _DENIED)
    scope = settings.bound(db)
    if (scope[:2] != (q.store_id, ctx["sid"]) or q.profile_id not in (None, scope[2]) or target == scope[2]):
        raise HTTPException(403, _DENIED)
    return replace(q, profile_id=scope[2])


def _authorized_days(db, ctx, q, dates):
    # The group proof is narrower than the campaign proof. Do not extend
    # this roster using a targeted product, term or current settings capture.
    links, refs, supplements = focus_links(db, ctx, q.profile_id, dates, q, campaign_wide=False)
    proof = {}
    for (day, cid, gid), (advertised, selected) in links.items():
        _check(day in dates and day in ctx["batches"] and (cid, gid) == (q.campaign_id, q.ad_group_id)
               and selected and set(selected) <= set(advertised) <= focus.CHILDREN
               and (not q.parent_asin or set(selected) <= focus.members(q.parent_asin))
               and (not q.child_asin or set(selected) == {q.child_asin}))
        ref = refs[day]
        if day in supplements:
            s = supplements[day]
            if (ref.state in ads.OK or type(s.get("row_count")) is not int or s["row_count"] <= 0
                    or any(k in s for k in ("targeted_children", "partial", "pending"))
                    or not _hash(s.get("capture_id")) or not _hash(s.get("manifest_sha256"))
                    or not _times(day, s.get("first_seen"), s.get("last_seen"), ctx["published"])):
                continue
            keys = ("mcp", s["capture_id"], s["manifest_sha256"])
        else:
            if ((ref.day, ref.endpoint, ref.variant) != (day, ads.PRODUCT, "")
                    or ref.state != "captured" or ref.source != "response" or not _hash(ref.batch_id)
                    or not _hash(ref.scope_id) or type(ref.rows) is not int or ref.rows <= 0
                    or not _times(day, ref.first_received_at, ref.received_at, ctx["published"])):
                continue
            keys = ("openapi", ref.batch_id, ref.scope_id)
        proof[day] = [keys, sorted(advertised), sorted(selected)]
    if not proof:
        raise HTTPException(403, _DENIED)
    return proof


def _select(db, ctx, q, proof, ep):
    """Validate original page coverage before looking up the selected ID."""
    span = ads.Scope(min(proof), max(proof), q.profile_id, store_id=q.store_id,
                     release_id=q.release_id, ad_type="SP")
    refs = archive.daily(db, ctx, span, [ep])
    selected, rejected, seen, batches = {}, set(), set(), set()
    for r in refs:
        if r.day not in proof:
            continue
        job = Job(ep, ctx["sid"], str(r.day), q.profile_id)
        _check(r.day not in seen and r.endpoint == job.path and r.variant == "")
        seen.add(r.day)
        if r.state == "missing" and not r.reason:
            continue
        expected = dict(scope_of(job.path, job.filters), profile_id=q.profile_id)
        if (r.state not in ads.OK or r.source != "response" or not _hash(r.batch_id)
                or r.scope_id != digest(canonical(expected)) or r.contract_version != VERSION+"+"+V3_VERSION
                or type(r.rows) is not int or r.rows < 0 or (r.state == "empty") != (r.rows == 0)
                or not _times(r.day, r.first_received_at, r.received_at, ctx["published"])):
            rejected.add(r.day)
            continue
        _check(r.batch_id not in batches)
        batches.add(r.batch_id)
        selected[r.day] = r
    _check(seen == proof.keys())
    return selected, rejected


def _number(value, count):
    _check(type(value) in (int, Decimal))
    n = Decimal(value)
    _check(n.is_finite() and n >= 0 and n.adjusted() < 30 and n.as_tuple().exponent >= -18)
    if count:
        _check(n == n.to_integral_value() and n <= 2**53-1)
        return int(n)
    return n


def _record(payload, ctx, q, kind, target, day):
    _, field, text, subtype = _KIND[kind]
    r = strict_loads(payload)
    _check(isinstance(r, dict) and r["report_date"] == str(day)
           and r.get("sponsored_type", "sp") in ("SP", "sp")
           and all(r.get(key) in (None, "USD") for key in ("currency_code", "currency"))
           and isinstance(r[text], str) and isinstance(r[subtype], str))
    for name, expected in (("profile_id", q.profile_id), ("campaign_id", q.campaign_id),
                           ("ad_group_id", q.ad_group_id), (field, target)):
        _check(type(r[name]) is int and str(r[name]) == expected)
    for name, expected in (("sid", str(ctx["sid"])), ("profileId", q.profile_id),
                           ("campaignId", q.campaign_id), ("adGroupId", q.ad_group_id)):
        _check(name not in r or type(r[name]) in (str, int) and str(r[name]) == expected)
    # Keep only the default provider columns. Never fall back to a window,
    # calculate monetary values from settings, or return raw target labels.
    return {k: _number(r[k], k in _COUNTS) for k in _FIELDS}


def _read_rows(db, ctx, q, kind, target, selected, rejected):
    batches = {r.batch_id:r for r in selected.values() if r.state == "captured"}
    result = {}
    if not batches:
        return result
    sql = _ROWS.format(field=_KIND[kind][1])
    params = (list(batches), q.campaign_id, q.ad_group_id, target)
    for bid, page, ordinal, count, at, raw in db.execute(sql, params):
        _check(bid in batches)
        ref = batches[bid]
        day = ref.day
        try:
            _check(day not in result and type(page) is int and page > 0
                   and type(ordinal) is type(count) is int and 1 <= ordinal <= count <= ref.rows
                   and _aware(at) and ref.first_received_at <= at <= ref.received_at)
            result[day] = _record(raw, ctx, q, kind, target, day)
        except (ArithmeticError, KeyError, RecursionError, TypeError, ValueError):
            # A bad or duplicate record invalidates the entire object-day.
            rejected.add(day)
    return result


def _metrics(values):
    def ratio(a, b, multiplier=1):
        return ((a * multiplier / b).quantize(Decimal(".01"), rounding=ROUND_HALF_UP) if b else None)
    _check(all(values[key] <= 2**53-1 for key in _COUNTS))
    return dict(values, cpc=ratio(values["cost"], values["clicks"]),
                acos=ratio(values["cost"], values["sales"], 100), roas=ratio(values["sales"], values["cost"]))


def read(db, ctx, q, kind, target_id, settings_evidence_id):
    q = _identity(db, ctx, q, kind, target_id, settings_evidence_id)
    dates = days(q.start_date, q.end_date)
    proof = _authorized_days(db, ctx, q, dates)
    ep = _KIND[kind][0]
    selected, rejected = _select(db, ctx, q, proof, ep)
    records = _read_rows(db, ctx, q, kind, target_id, selected, rejected)
    rows, observed = [], []
    with localcontext() as math:
        math.prec = 120
        for d in dates:
            item = dict(day=d, status="unlinked", received_at=None, intraday=False, metrics=None)
            rows.append(item)
            if d not in proof:
                continue
            if d in rejected:
                item["status"] = "unverified"
                continue
            if d not in selected:
                item["status"] = "missing"
                continue
            ref = selected[d]
            live = ref.received_at.astimezone(PT).date() == d
            item.update(received_at=ref.received_at, intraday=live,
                        status="empty" if ref.state == "empty" else "no_match")
            if d in records:
                observed.append(records[d])
                item.update(status="intraday" if live else "ready", metrics=_metrics(records[d]))
        summary = _metrics({k:sum(r[k] for r in observed) for k in _FIELDS}) if observed else None
    live_days = sum(r["status"] == "intraday" for r in rows)
    result = dict(store_id=q.store_id, release_id=q.release_id, published_at=ctx["published"], stage="preview",
                  start_date=q.start_date, end_date=q.end_date, timezone=PT.key, currency="USD",
                  ad_type="SP", campaign_id=q.campaign_id, ad_group_id=q.ad_group_id,
                  parent_asin=q.parent_asin, child_asin=q.child_asin, category=q.category,
                  kind=kind, target_id=target_id, settings_evidence_id=settings_evidence_id,
                  settings_page=q.page, settings_page_size=q.page_size, endpoint_id=ep,
                  source="lingxing-openapi", basis="target_on_linked_days", attribution="provider_default",
                  expected_days=len(dates), linked_days=len(proof), observed_days=len(observed),
                  intraday_days=live_days, days=rows, summary=summary,
                  status="unavailable" if not observed else "partial" if live_days or len(observed)<len(dates) else "ready")
    stamps = [[str(d), proof[d], selected[d].batch_id if d in selected else None] for d in sorted(proof)]
    result["evidence_id"] = digest(canonical(["focus-target-days/1", ctx["manifest_sha256"], stamps, public(result)]))
    return result


@router.get("/focus-target-days")
def target_days(request: Request, store_id: str, release_id: int, start_date: date, end_date: date,
                ad_type: Literal["SP"], campaign_id: str, ad_group_id: str, kind: Literal["keyword", "target"],
                target_id: str, settings_evidence_id: str, profile_id: str | None = None,
                parent_asin: str | None = None, child_asin: str | None = None, category: Category = "ALL",
                settings_page: int = Query(1, ge=1, le=100000000),
                settings_page_size: int = Query(25, ge=1, le=100)):
    params = request.query_params
    if (not focus.independent() or store_id.lower() != STORE or not focus.MIN_RELEASE <= release_id <= focus.MAX_RELEASE
            or not (parent_asin or child_asin) or not focus.allowed(parent_asin, child_asin)):
        raise HTTPException(403, _DENIED)
    if (set(params) - _QUERY or len(params.multi_items()) != len(params) or params["release_id"] != str(release_id)
            or params["start_date"] != str(start_date) or params["end_date"] != str(end_date)
            or not 0 <= (end_date-start_date).days < 365 or "" in (parent_asin, child_asin)
            or any(v is not None and not campaigns.ID.fullmatch(v)
                   for v in (profile_id, campaign_id, ad_group_id, target_id)) or not _hash(settings_evidence_id)):
        raise HTTPException(422, "请核对商品、广告组、投放对象及日期。")
    q = campaigns.Options(store_id=store_id, release_id=release_id, start_date=start_date, end_date=end_date,
                          ad_type=ad_type, profile_id=profile_id, campaign_id=campaign_id, ad_group_id=ad_group_id,
                          parent_asin=parent_asin, child_asin=child_asin, category=category,
                          page=settings_page, page_size=settings_page_size)
    try:
        with connect() as db, db.transaction():
            db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
            ctx = current(db, store_id, release_id=release_id)
            return response(read(db, ctx, q, kind, target_id, settings_evidence_id))
    except InvalidEvidence as exc:
        if str(exc) == "store_not_authorized":
            raise HTTPException(403, _DENIED) from None
        if str(exc) in ("focus_release_unavailable", "release_unavailable"):
            raise HTTPException(409, "商品版本不可用，请刷新。") from None
        raise HTTPException(503, "投放日报依据核验失败。") from None
    except (DatabaseError, ArithmeticError, KeyError, TypeError, ValueError, AttributeError, IndexError, RecursionError):
        raise HTTPException(503, "投放日报暂不可用。") from None
