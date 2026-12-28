"""Read-only advertising directories. Snapshots and dated product reports never share a grain."""
from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta
from decimal import Decimal, localcontext
import json
import re
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request

from lx_collect_routes import PATHS
from lx_contract import strict_loads
import v6_focus as focus
from v6_context import current
from v6_data_routes import response
from v6_ad_routes import LOG, PRODUCT, OK, select_batches
from v6_ad_archive import _as_ref, _prefer_negative
from v6_negative_search import KEY as NEGATIVE_PART_KEY, read_engine
from v6_metrics import InvalidEvidence, PT, bounds, decimal, display
from v6_store import canonical, connect, digest, scope_of

router = APIRouter(prefix="/api/v2/ads")
CAMPAIGNS = {48: "SP", 54: "SB", 60: "SD"}
GROUPS = {49: "SP", 55: "SB", 61: "SD"}
ADS = {50: "SP", 57: "SB", 62: "SD"}
TARGETS = {51: "SP", 52: "SP", 53: "SP", 56: "SB", 58: "SB", 59: "SB", 63: "SD", 64: "SD"}
CHANNEL = {47: "portfolio", **CAMPAIGNS, **GROUPS, **ADS, **TARGETS}
ENDPOINT = {PATHS[i]: i for i in CHANNEL}
AMOUNTS = ("impressions", "clicks", "spend", "orders", "units", "ad_sales")
DAY = timedelta(days=1)
ID = re.compile("[1-9][0-9]{0,30}")
ASIN = re.compile("[A-Z0-9]{10}")
# No floating-point parsing of thresholds, including ACOS percentage points.
_DECIMAL = re.compile(r"(?:[0-9]{1,24}(?:\.[0-9]{1,18})?|\.[0-9]{1,18})")
_INTEGER = re.compile(r"[0-9]{1,19}")
_RANGES = ("spend", "acos", "orders", "budget")
_STATE = {"ENABLED", "PAUSED", "ARCHIVED"}
_TARGETING = {"AUTO", "MANUAL"}
_BUDGET_TYPE = {"DAILY", "LIFETIME"}


@dataclass(frozen=True)
class Options:
    store_id: str | None = None
    release_id: int | None = None
    start_date: date | None = None
    end_date: date | None = None
    profile_id: str | None = None
    ad_type: str = "ALL"
    campaign_id: str | None = None
    ad_group_id: str | None = None
    parent_asin: str | None = None
    child_asin: str | None = None
    search: str = ""
    page: int = 1
    page_size: int = 50
    window: int = 7
    unassigned: bool = False
    category: str = "ALL"
    state: str = "ALL"
    targeting: str = "ALL"
    campaign_name: str = ""
    group_name: str = ""
    portfolio_name: str = ""
    spend_state: str = "ALL"
    budget_type: str = "ALL"
    metric_scope: str = "complete"
    spend_min: Decimal | None = None
    spend_max: Decimal | None = None
    acos_min: Decimal | None = None
    acos_max: Decimal | None = None
    orders_min: int | None = None
    orders_max: int | None = None
    budget_min: Decimal | None = None
    budget_max: Decimal | None = None
    coverage_status: str = "ALL"
    summary_only: bool = False


def _parse_bounds(**values):
    for name, value in values.items():
        if value is None:
            continue
        integer = name.startswith(("orders_", "clicks_"))
        if not (_INTEGER if integer else _DECIMAL).fullmatch(value):
            raise HTTPException(422, "请输入非负数值，订单量需为整数")
        values[name] = int(value) if integer else Decimal(value)
    for key in (*_RANGES, "clicks"):
        low, high = values.get(key + "_min"), values.get(key + "_max")
        if low is not None and high is not None and low > high:
            raise HTTPException(422, "筛选下限不能大于上限")
    return values


def selection(request: Request, store_id: str | None = None, release_id: int | None = Query(None, gt=0),
              start_date: date | None = None, end_date: date | None = None, profile_id: str | None = None,
              ad_type: Literal["SP", "SB", "SD", "ALL"] = "ALL", campaign_id: str | None = None,
              ad_group_id: str | None = None, parent_asin: str | None = None, child_asin: str | None = None,
              search: str = Query("", max_length=160), page: int = Query(1, ge=1),
              page_size: int = Query(50, ge=1, le=200), window: int = 7, unassigned: bool = False,
              category: Literal["ALL", "shower", "faucet", "tub", "unclassified"] = "ALL",
              state: Literal["ALL", "ENABLED", "PAUSED", "ARCHIVED", "UNKNOWN"] = "ALL",
              targeting: Literal["ALL", "AUTO", "MANUAL", "UNKNOWN"] = "ALL",
              campaign_name: str = "", group_name: str = "", portfolio_name: str = "",
              spend_state: Literal["ALL", "POSITIVE", "ZERO", "UNKNOWN"] = "ALL",
              budget_type: Literal["ALL", "DAILY", "LIFETIME", "UNKNOWN"] = "ALL",
              coverage_status: Literal["ALL", "COMPLETE", "PARTIAL", "NO_MATCH", "UNAVAILABLE"] = "ALL",
              metric_scope: Literal["complete", "observed"] = "complete",
              spend_min: str | None = None, spend_max: str | None = None,
              acos_min: str | None = None, acos_max: str | None = None,
              orders_min: str | None = None, orders_max: str | None = None,
              budget_min: str | None = None, budget_max: str | None = None,
              summary_only: bool = False):
    params = request.query_params
    if (set(params) - Options.__dataclass_fields__.keys() or any(len(params.getlist(k)) != 1 for k in params)
            or any(x is not None and not ID.fullmatch(x) for x in (profile_id, campaign_id, ad_group_id))
            or any(x is not None and not ASIN.fullmatch(x.upper()) for x in (parent_asin, child_asin))
            or unassigned and parent_asin is not None
            or any("\x00" in q or len(q)>160 for q in (campaign_name, group_name, portfolio_name))
            or "\x00" in search or window not in (1, 7, 14, 30)
            or (start_date is None) != (end_date is None)):
        raise HTTPException(422, "请核对店铺、日期、广告账号与筛选条件")
    return Options(store_id, release_id, start_date, end_date, profile_id, ad_type, campaign_id,
                   ad_group_id, parent_asin and parent_asin.upper(), child_asin and child_asin.upper(),
                   search.strip().casefold(), page, page_size, window, unassigned, category,
                   state=state, targeting=targeting, campaign_name=campaign_name.strip().casefold(),
                   group_name=group_name.strip().casefold(), portfolio_name=portfolio_name.strip().casefold(),
                   spend_state=spend_state, budget_type=budget_type, metric_scope=metric_scope,
                   coverage_status=coverage_status, summary_only=summary_only,
                   **_parse_bounds(spend_min=spend_min, spend_max=spend_max, acos_min=acos_min,
                                  acos_max=acos_max, orders_min=orders_min, orders_max=orders_max,
                                  budget_min=budget_min, budget_max=budget_max))


def period(ctx, options):
    end = options.end_date or ctx["last"]
    start = options.start_date or max(ctx["first"], end - DAY * 6)
    if not ctx["first"] <= start <= end <= ctx["last"]:
        raise InvalidEvidence("outside_release")
    return start, end


def require_focus_product(parent,child,unassigned=False):
    if focus.active():
        focus.require_scope(parent,child,required=True)
        if unassigned:
            raise HTTPException(403,"仅开放已核实父子关系的试点商品。")


_EMBEDDED_ASIN=re.compile(r"(?<![A-Za-z0-9])[Bb][0-9][A-Za-z0-9]{8}(?![A-Za-z0-9])")


def focus_public(value):
    """A valid group or SKU can still mention unrelated ASINs in a text label."""
    if not focus.active():
        return value
    if isinstance(value,str):
        return _EMBEDDED_ASIN.sub(lambda m:m[0] if m[0].upper() in focus.PARENTS|focus.CHILDREN
                                  else "[受限商品]",value)
    if isinstance(value,dict):
        return {k:focus_public(v) for k,v in value.items()}
    if isinstance(value,(list,tuple)):
        return [focus_public(v) for v in value]
    return value


def _focus_profile(db,ctx,profile):
    from v6_lingxing_pg import bound
    from v6_deployment import STORE
    from v6_release import product_scope
    shop,sid,actual=bound(db)
    kind=ctx.get("release_kind")
    expected=focus.data_scope(sid) if kind=="focus" else product_scope(sid)
    if (shop.lower()!=STORE or (ctx["store_id"],ctx["sid"])!=(shop,sid) or
            ctx["stage"]!="preview" or kind not in (None,"focus") or ctx["scope_id"]!=expected or
            profile is not None and profile!=actual):
        raise HTTPException(403,"仅开放试点广告账号。")
    return actual


def require_focus_group(db,ctx,profile,campaign_id,group_id,first,last,*,ad_type="SP",campaign_wide=False,
                        product=None,return_links=False):
    """Whole-group numbers require exclusive, dated proof, even for direct URL requests."""
    if not focus.active():
        if return_links:
            raise HTTPException(403,"仅可核对试点范围内的广告组。")
        return profile
    from v6_product_terms import focus_links
    from v6_release import days
    error="缺少该广告组在所选各日仅关联试点商品的证据。"
    if (ad_type!="SP" or not all(isinstance(k,str) and ID.fullmatch(k) for k in (campaign_id,group_id))
            or type(first) is not date or type(last) is not date or not 0<=(last-first).days<365
            or not ctx["first"]<=first<=last<=ctx["last"]):
        raise HTTPException(403,error)
    try:
        profile=_focus_profile(db,ctx,profile)
        dates=days(first,last)
        if product is not None:
            require_focus_product(product.get("parent_asin"),product.get("child_asin"),False)
        opts=Options(profile_id=profile,ad_type="SP",campaign_id=campaign_id,ad_group_id=group_id,
                     **(product or {}))
        links,refs,extra=focus_links(db,ctx,profile,dates,opts,campaign_wide=campaign_wide)
        if product is not None and not campaign_wide:
            from v6_group_sources import extend
            extend(db,ctx,profile,dates,opts,links,refs,extra)
        if any((day,campaign_id,group_id) not in links for day in dates):
            raise HTTPException(403,error)
        if return_links:
            return profile,links,refs
        return profile
    except (InvalidEvidence,ValueError,KeyError,TypeError,AttributeError,IndexError):
        raise HTTPException(403,error) from None


def _pt(stamp):
    return stamp.astimezone(PT).isoformat(timespec="seconds") if stamp else None


def _version(version):
    return tuple(tuple(int(n) for n in re.findall("[0-9]{1,12}", part)) for part in reversed(version.split("+")))


@dataclass
class Snapshot:
    endpoint: int
    variant: str
    profile: str
    batch: str
    scope: dict
    received_at: datetime
    version: str
    source: str
    state: str
    pages: int
    rows: int
    first_received_at: datetime | None = None
    previous_received_at: datetime | None = None
    page_times: tuple[datetime, ...] = ()

    def evidence(self):
        # The final page's timestamp alone cannot locate every observed row.
        # The snapshot reader sets page_times only after a full page check.
        observed = []
        if (self.state=="captured" and self.rows>=self.pages>0 and len(self.page_times)==self.pages
                and all(isinstance(t,datetime) and t.utcoffset() is not None for t in self.page_times)
                and max(self.page_times)==self.received_at):
            observed = sorted({t.astimezone(PT).date().isoformat() for t in self.page_times})
        return {"endpoint_id": self.endpoint, "variant": self.variant or None, "profile_id": self.profile,
                "batch_id": self.batch, "contract_version": self.version, "observed_at": _pt(self.received_at),
                "observed_days": observed, "source_kind": self.source, "state": self.state,
                "pages": self.pages, "records": self.rows}


def _latest(rows, sid, profile):
    selected = {}
    negative_ends = defaultdict(set)
    for (endpoint, bid, scope, scope_id, detected, received, version, source, state,
         pages, expected, count, verified) in rows:
        i = ENDPOINT[endpoint]
        account = str(scope.get("profile_id") or detected or "")
        if not ID.fullmatch(account) or profile and profile != account:
            continue
        q = scope.get("filters") or {}
        desired = {"sid": str(sid)}
        variant = ""
        if i == 53:
            variant = q.get("target_type")
            if variant not in ("keyword", "target"):
                continue
            desired["target_type"] = variant
        if i == 56:
            desired.update(ads_type="ALL", targeting_type="ALL")
        if q != desired:
            continue
        # A partial or foreign request has no claim on this slot. A damaged
        # receipt for this same account and full filter still competes for
        # recency, so it cannot silently restore older settings.
        if (scope.get("zone") != PT.key or scope.get("endpoint") != endpoint
                or digest(canonical(scope)) != scope_id):
            state = "unverified"
        key = account, i, variant
        if state in ("captured", "empty") and (
                not verified or source not in ("response", "extracted") or count != expected or pages < 1
                or (state == "empty") != (count == 0)):
            state = "unverified"
        if i == 53 and state in OK:
            negative_ends[key].add(received)
        rank = received, _version(version)
        previous = selected.get(key)
        if previous:
            previous_rank = previous.received_at, _version(previous.version)
            if rank < previous_rank:
                continue
            if rank == previous_rank:
                previous.state = "conflict"
                continue
        selected[key] = Snapshot(i, variant, account, bid, scope, received, version, source, state, pages, count)
    # Page validation below determines the start of the latest ODS snapshot.
    # Only the nearest earlier end can affect its eligibility. Dictionary
    # replays at the same instant retain the existing version/tie policy.
    for key, ends in negative_ends.items():
        source = selected[key]
        source.previous_received_at = max((t for t in ends if t < source.received_at), default=None)
    return selected


def _validate_pages(source, rows):
    if not rows or len(rows) != source.pages:
        return False
    seen, cursors = 0, set()
    for page, (n, query, count, total, actual, last, same_profile, stamp) in enumerate(rows, 1):
        if (n != page or count != actual or count != last or total != source.rows or not same_profile
                or scope_of(PATHS[source.endpoint], query)["filters"] != source.scope["filters"]
                or stamp > source.received_at or count == 0 and source.rows):
            return False
        cursor = query.get("cursor_sha256")
        if "offset" in query:
            if query["offset"] != seen or cursor:
                return False
        elif page > 1:
            if not cursor or cursor in cursors:
                return False
            cursors.add(cursor)
        elif cursor:
            return False
        seen += count
    return seen == source.rows and max(r[-1] for r in rows) == source.received_at


def snapshots(db, ctx, options, *, endpoint_ids=None, observed_day=None, prefer_period=False):
    from v6_settings_reuse import sql as settings_read
    # Select the Pacific receipt day before ranking. Never fall back to an
    # older candidate when the newest complete-scope header fails a check.
    if observed_day is not None and type(observed_day) is not date:
        raise InvalidEvidence("invalid_snapshot_day")
    interval = bounds(observed_day) if observed_day is not None else ()
    on_day = "AND b.received_at>=%s AND b.received_at<%s" if interval else ""
    # A caller may narrow the list of registered configuration sources, never
    # supply a path or override the current ad channel/profile.
    if endpoint_ids is not None and (not isinstance(endpoint_ids, (set, frozenset)) or
            any(type(i) is not int or i not in CHANNEL for i in endpoint_ids)):
        raise InvalidEvidence("invalid_snapshot_selection")
    paths = [PATHS[i] for i, channel in CHANNEL.items()
             if (i == 47 or options.ad_type in (channel, "ALL"))
             and (endpoint_ids is None or i in endpoint_ids)]
    if not paths:
        return {}
    rows = db.execute(settings_read(db,f"""
        SELECT b.endpoint,b.batch_id,b.scope,b.scope_id,
          CASE WHEN b.scope->>'profile_id' IS NULL THEN
            (SELECT CASE WHEN count(*)=count(raw_payload->>'profile_id')
                           AND min(raw_payload->>'profile_id')=max(raw_payload->>'profile_id')
                         THEN min(raw_payload->>'profile_id') END FROM v6.ods_record WHERE batch_id=b.batch_id)
          END,b.received_at,b.contract_version,b.source_kind,b.state,b.page_count,b.expected_rows,
          b.received_rows,b.verified_at>=b.received_at AND b.issues->'blocking'='[]'::jsonb AND b.first_day=b.last_day
          AND b.first_day=(b.received_at AT TIME ZONE 'America/Los_Angeles')::date
        FROM v6.sys_batch b
        WHERE b.store_id=%s AND b.sid=%s AND b.currency='USD' AND b.endpoint=ANY(%s::text[])
          AND b.received_at<=%s AND b.verified_at<=%s
          AND (%s::text IS NULL OR b.scope->>'profile_id' IS NULL OR b.scope->>'profile_id'=%s)
          {on_day}
        ORDER BY b.batch_id"""),
        (ctx["store_id"], ctx["sid"], paths, ctx["published"], ctx["published"],
         options.profile_id, options.profile_id, *interval)).fetchall()
    if prefer_period:
        if (observed_day is not None or options.ad_type!="SP" or not options.profile_id
                or type(options.start_date) is not date or type(options.end_date) is not date
                or options.start_date>options.end_date or not endpoint_ids or 50 not in endpoint_ids):
            raise InvalidEvidence("invalid_snapshot_day")
        # Prefer a configuration observed in the report period. Never replace
        # a damaged or partial in-period set with a newer, out-of-period one.
        # Without an in-period product roster, no historical setting is
        # eligible. The caller can only show a separately authorized snapshot
        # explicitly labelled as outside the period.
        period=[r for r in rows if options.start_date<=r[5].astimezone(PT).date()<=options.end_date]
        if any(r[0]==PATHS[50] for r in period):
            rows=period
    sources = _latest(rows, ctx["sid"], options.profile_id)
    eligible = {s.batch: s for s in sources.values() if s.state in ("captured", "empty")}
    if eligible:
        observed = defaultdict(list)
        # Anchor validation to the chosen page's (batch_id,page_no) PK prefix.
        # Never limit this check to the requested campaign, group, ASIN or search text.
        pages = db.execute(settings_read(db,"""
            WITH chosen AS (SELECT * FROM jsonb_to_recordset(%s::jsonb) x(batch_id text,profile text))
            SELECT p.batch_id,p.page_no,p.request,p.row_count,p.total,
                   v.actual,v.last_row,v.same_profile,p.observed_at
            FROM chosen c JOIN v6.ods_response p USING(batch_id)
            CROSS JOIN LATERAL (
                SELECT count(*) AS actual,coalesce(max(o.row_no),0) AS last_row,
                       coalesce(bool_and(coalesce(o.raw_payload->>'profile_id','')=c.profile),true)
                            AS same_profile
                FROM v6.ods_record o WHERE o.batch_id=p.batch_id AND o.page_no=p.page_no
            ) v
            WHERE p.batch_id=ANY(%s::text[]) ORDER BY p.batch_id,p.page_no"""),
            (canonical([{"batch_id": s.batch, "profile": s.profile} for s in eligible.values()]),
             list(eligible))).fetchall()
        for bid, *row in pages:
            observed[bid].append(row)
        for bid, source in eligible.items():
            if not _validate_pages(source, observed[bid]):
                source.state = "incomplete"
            else:
                source.page_times = tuple(row[-1] for row in observed[bid])
                source.first_received_at = min(source.page_times)
                if (source.endpoint == 53 and source.previous_received_at is not None
                        and source.first_received_at <= source.previous_received_at):
                    source.state = "conflict"
    return sources


def _selectors(sources, kinds):
    return [{"batch_id": s.batch, "profile": s.profile, "channel": CHANNEL[s.endpoint],
             "endpoint": s.endpoint, "variant": s.variant}
            for s in sources.values() if s.endpoint in kinds and s.state == "captured"]


def _config_sql(selected, options, campaign_ids=None):
    # The set-returning JSON function has no reliable cardinality estimate.
    # Materialize only chosen batch IDs before any payload extraction. Otherwise
    # a hash join on payload->>'profile_id' can detoast every endpoint in ODS.
    args = [canonical(selected), [item["batch_id"] for item in selected]]
    restrict = ""
    if campaign_ids is not None:
        # Only target-count queries provide this restriction. Parent settings
        # and portfolio snapshots still use the complete chosen batches.
        restrict = " AND raw_payload->>'campaign_id'=ANY(%s::text[])"
        args.append(campaign_ids)
    sql = f"""
        WITH chosen AS (SELECT * FROM jsonb_to_recordset(%s::jsonb)
            x(batch_id text, profile text, channel text, endpoint int, variant text)),
        selected_rows AS MATERIALIZED (
              SELECT batch_id,page_no,row_no,raw_payload FROM v6.ods_record WHERE batch_id=ANY(%s::text[]){restrict}
        ),
        items AS (
              SELECT c.*,o.page_no,o.row_no,o.raw_payload AS r,o.raw_payload->>'campaign_id' AS cid,
                   coalesce(o.raw_payload->>'ad_group_id','') AS gid
            FROM chosen c JOIN selected_rows o USING(batch_id)
            WHERE o.raw_payload->>'profile_id'=c.profile
    """
    # Campaign and portfolio references must survive a group filter. The
    # association with the chosen campaign happens only after identity checks.
    if options.campaign_id:
        sql += " AND (c.endpoint=47 OR o.raw_payload->>'campaign_id'=%s)"
        args.append(options.campaign_id)
    if options.ad_group_id:
        sql += " AND (c.endpoint IN (47,48,54,60) OR o.raw_payload->>'ad_group_id'=%s)"
        args.append(options.ad_group_id)
    return sql + ") ", args


def _entities(db, sources, options):
    selected = _selectors(sources, {47, *CAMPAIGNS, *GROUPS, *ADS})
    if not selected:
        return []
    from v6_settings_reuse import sql as settings_read
    sql, args = _config_sql(selected, options)
    sql = settings_read(db,sql)
    # Whitelist only the fields used for a given grain. Keep JSON values in
    # their source type (notably exact decimals and lists of SB ASINs).
    common = ("name", "state", "serving_status", "portfolio_id", "sku")

    def project(*extra):
        fields = ",".join(f"'{k}',r->'{k}'" for k in (*common, *extra))
        return f"jsonb_strip_nulls(jsonb_build_object({fields}))"

    campaign = project("budget", "budget_type", "daily_budget", "start_date", "end_date",
                       "last_updated_date", "lastOverBudgetAt", "bidding", "targeting_type", "creative_type")
    return db.execute(sql + f"""
        SELECT profile,channel,endpoint,cid,gid,
               CASE WHEN endpoint=47 THEN {project("budget", "in_budget", "last_updated_date")}
                    WHEN endpoint IN (49,55,61) THEN {project("default_bid", "last_updated_date")}
                    WHEN endpoint IN (50,57,62) THEN {project("asin")}
                 ELSE {campaign} END,page_no,row_no
        FROM items""", args).fetchall()


def _target_counts(db, sources, options, candidates=None):
    selected = _selectors(sources, TARGETS)
    campaign_ids = None
    if candidates is not None:
        accounts = {key[:2] for key in candidates}
        selected = [s for s in selected if (s["profile"], s["channel"]) in accounts]
        campaign_ids = sorted({key[2] for key in candidates})
    if not selected:
        return []
    from v6_settings_reuse import sql as settings_read
    sql, args = _config_sql(selected, options, campaign_ids)
    sql = settings_read(db,sql)
    matched = "false"
    if options.search:
        matched = "bool_or(strpos(lower(coalesce(r->>'keyword_text',r->>'negative_text','')), %s)>0)"
        args.append(options.search)
    return db.execute(sql + f"""
        SELECT profile,channel,endpoint,variant,cid,gid,count(*),{matched}
        FROM items WHERE endpoint<>53 OR gid<>'' OR r->'ad_group_id'='null'::jsonb
        GROUP BY profile,channel,endpoint,variant,cid,gid""", args).fetchall()


def _negative_ref(refs, profile, campaign, variant):
    return refs.get((profile, campaign, variant), refs.get((profile, None, variant)))


def _negative_evidence(refs, profile, campaign, variant):
    selected = _negative_ref(refs, profile, campaign, variant)
    info = {"endpoint_id": 53, "variant": variant, "profile_id": profile,
            "campaign_id": campaign if (profile, campaign, variant) in refs else None,
            "state": "missing", "batch_id": None, "observed_days": []}
    if selected:
        info.update(state=selected.state, batch_id=selected.batch_id, records=selected.rows,
                    contract_version=selected.contract_version, source_kind=selected.source,
                    observed_at=_pt(selected.received_at), first_received_at=_pt(selected.first_received_at),
                    reason=selected.reason)
    return info


def _negative_refs(db, ctx, sources, options):
    """Resolve the same per-campaign #53 snapshot as /negatives, without querying per group."""
    if options.ad_type not in ("SP", "ALL"):
        return {}
    refs = {(profile, None, variant): _as_ref(None, i, variant, source)
            for (profile, i, variant), source in sources.items() if i == 53}
    installed = db.execute("""
        SELECT to_regclass('v6.negative_coverage') IS NOT NULL
           AND to_regclass('v6.negative_snapshot') IS NOT NULL""").fetchone()[0]
    if not installed:
        return refs
    # Resolve every store-wide candidate before considering narrower scopes.
    # Empty and tied results must suppress older matches too.
    rows = db.execute("""
        SELECT profile_id,target_type,batch_id,scope_id,state,received_rows,received_at,first_received_at,campaign_id
        FROM v6.negative_coverage
        WHERE store_id=%s AND sid=%s AND state IN ('checked','empty')
          AND received_at<=%s AND verified_at<=%s
          AND (%s::text IS NULL OR profile_id=%s)
          AND (%s::text IS NULL OR campaign_id IS NULL OR campaign_id=%s)
        ORDER BY campaign_id NULLS FIRST,received_at DESC,batch_id""",
        (ctx["store_id"], ctx["sid"], ctx["published"], ctx["published"],
         options.profile_id, options.profile_id, options.campaign_id, options.campaign_id))
    for profile, *candidate in rows:
        variant, campaign = candidate[0], candidate[-1]
        if (not ID.fullmatch(profile or "") or variant not in ("keyword", "target")
                or campaign is not None and not ID.fullmatch(campaign)):
            continue
        previous = _negative_ref(refs, profile, campaign, variant)
        winner = _prefer_negative(previous, candidate)
        if winner is not previous:
            refs[profile, campaign, variant] = winner
    return refs


def _negative_match_sql(search, version):
    """Use exact literal search, including across partially backfilled projections."""
    if not search:
        return "false", []
    if not version:
        return "strpos(lower(n.negative_text),%s)>0", [search]
    # A query containing the separator could cross terms. It may also occur
    # inside one real term, so use the original predicate instead of rejecting it.
    exact = """EXISTS (SELECT FROM jsonb_array_elements(n.entries) AS x(item)
                       WHERE strpos(lower(x.item#>>'{1,negative_text}'),%s)>0)"""
    if "\x1f" in search:
        return exact, [search]
    # Both guards are necessary conditions, not approximations of a match.
    # Numeric campaign IDs can also occur inside actual negative text.
    digits = "OR NOT s.has_long_number" if re.search("[0-9]{10}", search) else ""
    return f"""CASE WHEN s.batch_id IS NULL THEN {exact}
                    WHEN s.max_chars < %s {digits} THEN false
                    ELSE strpos(s.folded_terms,%s)>0 END""", [search, len(search), search]


def _combined_counts(db, ctx, sources, options, refs, candidates=None):
    # Filter ODS even for an empty or conflicting newer campaign snapshot.
    if candidates is not None and not candidates:
        return []
    counts = []
    for row in _target_counts(db, sources, options, candidates):
        profile, channel, endpoint, variant, cid, *_ = row
        if candidates is not None and (profile, channel, cid) not in candidates:
            continue
        if endpoint == 53:
            ref = _negative_ref(refs, profile, cid, variant)
            if not ref or ref.state != "captured" or ref.batch_id != sources[profile, 53, variant].batch:
                continue
        counts.append(row)
    effective = refs.values()
    if candidates is not None:
        # A campaign-scoped capture or override wins only for that campaign.
        effective = (_negative_ref(refs, profile, cid, variant)
                     for profile, channel, cid in candidates if channel == "SP"
                     for variant in ("keyword", "target"))
    elif options.campaign_id:
        effective = (_negative_ref(refs, profile, options.campaign_id, variant)
                     for profile, _, variant in refs)
    selected = {ref.batch_id for ref in effective if ref is not None
                if ref.state == "captured" and ref.source in ("bulk_campaign", "bulk_store")}
    if not selected:
        return counts
    # Never enumerate the acceleration table as a source. Each row is
    # anchored in the chosen sealed index and its release-bound coverage.
    version = read_engine(db)
    match, args = _negative_match_sql(options.search, version)
    relation = "negative_index"
    amount = "jsonb_array_length(n.entries)"
    join = ""
    if version:
        join = f"LEFT JOIN v6.negative_terms_v1 s ON {NEGATIVE_PART_KEY} AND s.engine=%s"
        amount = f"coalesce(s.entry_count,{amount})"
        args.append(version)
    elif options.search:
        relation, amount = "negative_snapshot", "1"
    args.extend([sorted(selected), ctx["store_id"], ctx["sid"], ctx["published"], ctx["published"]])
    filters = ""
    if candidates is not None:
        # Use both leading negative_lookup keys. Campaign IDs are not unique
        # across profiles. Exact (profile, channel, campaign) is checked below.
        filters += " AND n.profile_id=ANY(%s::text[]) AND n.campaign_id=ANY(%s::text[])"
        args.append(sorted({profile for profile, channel, _ in candidates if channel == "SP"}))
        args.append(sorted({cid for _, channel, cid in candidates if channel == "SP"}))
    if options.campaign_id:
        filters += " AND n.campaign_id=%s"
        args.append(options.campaign_id)
    else:
        overrides = [dict(profile=profile, campaign=cid, variant=variant,
                          bid=ref.batch_id if ref.state == "captured" else None)
                     for (profile, cid, variant), ref in refs.items() if cid is not None
                     and (candidates is None or (profile, "SP", cid) in candidates)]
        if overrides:
            filters += """ AND NOT EXISTS (SELECT FROM jsonb_to_recordset(%s::jsonb)
                AS x(profile text,campaign text,variant text,bid text)
                WHERE x.profile=n.profile_id AND x.campaign=n.campaign_id AND x.variant=c.target_type
                  AND x.bid IS DISTINCT FROM n.batch_id)"""
            args.append(canonical(overrides))
    if options.ad_group_id:
        filters += " AND n.ad_group_id=%s"
        args.append(options.ad_group_id)
    rows = db.execute(f"""
        WITH parts AS (
            SELECT n.profile_id,c.target_type,n.campaign_id,n.ad_group_id,n.batch_id,c.scope_id,
                   {amount} AS amount,{match} AS hit
            FROM v6.{relation} n JOIN v6.negative_coverage c USING(batch_id,profile_id)
            {join}
            WHERE n.batch_id=ANY(%s::text[]) AND c.store_id=%s AND c.sid=%s
              AND c.received_at<=%s AND c.verified_at<=%s AND c.state='checked'
              AND (c.campaign_id IS NULL OR c.campaign_id=n.campaign_id) {filters}
        )
        SELECT profile_id,target_type,campaign_id,ad_group_id,batch_id,scope_id,sum(amount),bool_or(hit)
        FROM parts GROUP BY profile_id,target_type,campaign_id,ad_group_id,batch_id,scope_id""", args)
    for profile, variant, cid, gid, batch, scope, count, matched in rows:
        if candidates is not None and (profile, "SP", cid) not in candidates:
            continue
        ref = _negative_ref(refs, profile, cid, variant)
        if ref and ref.state == "captured" and (batch, scope) == (ref.batch_id, ref.scope_id):
            counts.append((profile, "SP", 53, variant, cid, gid or "", int(count), bool(matched)))
    return counts


def _profiles(db, ctx, sources, options, start, end):
    if options.profile_id:
        return [options.profile_id]
    accounts = {s.profile for s in sources.values()}
    if options.ad_type in ("SP", "ALL"):
        rows = db.execute("""
            SELECT DISTINCT d.profile_id FROM v6.dwd_ad_product_daily d
            JOIN v6.sys_batch b USING(store_id,scope_id,batch_id,sid)
            WHERE d.store_id=%s AND d.sid=%s AND d.report_date BETWEEN %s AND %s AND d.ad_type='SP'
              AND b.endpoint=%s AND b.received_at<=%s AND b.verified_at<=%s AND b.state='captured'""",
            (ctx["store_id"], ctx["sid"], start, end, PRODUCT, ctx["published"], ctx["published"])).fetchall()
        accounts.update(r[0] for r in rows if ID.fullmatch(r[0]))
    return sorted(accounts)


def _membership(options, alias):
    """Match v6_read's day-level parent/category semantics, including true null assignments."""
    restricted=" AND "+focus.SQL_FOCUS(alias) if focus.active() else ""
    if not options.unassigned and options.category == "ALL":
        return restricted, []
    # An unmatched LEFT JOIN is unknown, not an observed unassigned product.
    sql = f" AND {alias}.batch_id IS NOT NULL"
    args = []
    if options.unassigned:
        sql += f" AND {alias}.parent_asin IS NULL"
    if options.category != "ALL":
        sql += f""" AND coalesce((SELECT category FROM v6.dim_parent_categories c
                    WHERE c.store_id={alias}.store_id AND c.parent_asin={alias}.parent_asin),'unclassified')=%s"""
        args.append(options.category)
    return sql+restricted, args


def _product_proof(ctx, options, alias):
    """An assignment requires a checked ASIN row of this release on the exact day."""
    if not _scoped_products(options):
        return "", ()
    # One batch header per primary key. This join adds no advertising rows.
    return f"""JOIN {focus.tables(ctx).batches} pb ON pb.store_id=r.store_id AND pb.scope_id=r.scope_id
            AND pb.batch_id=r.batch_id AND pb.sid={alias}.sid AND {focus.product_test(ctx,"pb")}
            AND pb.first_day=r.report_date AND pb.last_day=r.report_date
            AND pb.state='checked' AND pb.currency='USD' AND pb.issues->'blocking'='[]'::jsonb
            AND pb.expected_rows=pb.received_rows AND pb.received_rows>0
            AND pb.received_at={alias}.captured_at AND pb.received_at<=pb.verified_at
            AND pb.verified_at<=%s""", (ctx["published"],)


def _report_rows(db, ctx, profiles, options, start, end, *, daily=False):
    selected, evidence = defaultdict(list), []
    if options.ad_type not in ("SP", "ALL"):
        return [], [], []
    for profile in profiles:
        readings = select_batches(db, ctx, start, end, profile, [PRODUCT] if focus.active() else [PRODUCT, LOG])
        for (day, endpoint, variant), b in readings.items():
            evidence.append({"profile_id": profile, **b.evidence()})
            if b.state == "captured":
                selected[endpoint].append({"day": str(day), "profile": profile, "scope": b.scope_id,
                                           "batch": b.batch_id})
    basis = """WITH selected AS (SELECT * FROM jsonb_to_recordset(%s::jsonb)
                x(day date, profile text, scope text, batch text)) """
    sales, events = [], []
    entity_predicate, entity_args = "", []
    if options.campaign_id:
        entity_predicate += " AND d.campaign_id=%s"
        entity_args.append(options.campaign_id)
    if options.ad_group_id:
        entity_predicate += " AND d.ad_group_id=%s"
        entity_args.append(options.ad_group_id)
    if selected[PRODUCT]:
        tables = focus.tables(ctx)
        product_predicate, product_args = entity_predicate, entity_args.copy()
        if options.child_asin:
            product_predicate += " AND d.child_asin=%s"
            product_args.append(options.child_asin)
        if options.parent_asin:
            product_predicate += " AND p.parent_asin=%s"
            product_args.append(options.parent_asin)
        membership, args = _membership(options, "p")
        product_predicate += membership
        product_args.extend(args)
        if options.window not in (1, 7, 14, 30):
            raise InvalidEvidence("unsupported_window")
        columns = ["impressions", "clicks", "cost", *(f"{k}_{options.window}d" for k in ("orders", "units", "sales"))]
        amounts = ",".join(f"CASE WHEN count(d.{c})=count(*) THEN sum(d.{c}) END" for c in columns)
        proof, proof_args = _product_proof(ctx, options, "p")
        product_join = "JOIN" if proof else "LEFT JOIN"
        # This relation has at most one parent per release / business day / child.
        # Configuration and keyword rows never participate in the financial sum.
        report_basis=basis
        enrollment=f"""JOIN {tables.days} r ON r.release_id=%s AND r.store_id=d.store_id
                AND r.scope_id=%s AND r.report_date=d.report_date
            {product_join} {tables.day_facts} p
              ON p.batch_id=r.batch_id AND p.scope_id=r.scope_id AND p.store_id=r.store_id
                AND p.report_date=r.report_date AND p.child_asin=d.child_asin AND p.sid=d.sid
                AND p.currency_code='USD' AND p.source_scope='asin'
            {proof}"""
        if ctx.get("release_kind")=="focus" and proof:
            # Scope once per published product day before joining the
            # advertising facts. Re-evaluating the manual review ancestry
            # for every ad row can exhaust the PC request timeout.
            report_basis+=f""", pinned_days AS MATERIALIZED (
              SELECT r.* FROM {tables.days} r WHERE r.release_id=%s AND r.scope_id=%s
                AND r.report_date IN (SELECT day FROM selected)
            ), pinned_members AS MATERIALIZED (
              SELECT p.store_id,p.sid,p.batch_id,p.report_date,p.child_asin,p.parent_asin
              FROM pinned_days r JOIN {tables.day_facts} p
                ON p.batch_id=r.batch_id AND p.scope_id=r.scope_id AND p.store_id=r.store_id
                AND p.report_date=r.report_date AND p.currency_code='USD' AND p.source_scope='asin'
              {proof}
            ) """
            enrollment="""JOIN pinned_members p ON p.store_id=d.store_id AND p.sid=d.sid
                     AND p.report_date=d.report_date AND p.child_asin=d.child_asin"""
        grain=",d.report_date" if daily else ""
        sales = db.execute(report_basis + f"""
            SELECT d.profile_id,d.campaign_id,d.ad_group_id,d.child_asin,d.seller_sku,p.parent_asin,
                   array_agg(DISTINCT d.report_date ORDER BY d.report_date),count(*),{amounts}
            FROM selected x JOIN v6.dwd_ad_product_daily d
              ON d.profile_id=x.profile AND d.scope_id=x.scope AND d.batch_id=x.batch AND d.report_date=x.day
            {enrollment}
            WHERE d.store_id=%s AND d.sid=%s AND d.report_date BETWEEN %s AND %s
                AND d.ad_type='SP' AND d.source_report='SP_PRODUCT_AD' {product_predicate}
            GROUP BY d.profile_id,d.campaign_id,d.ad_group_id,d.child_asin,d.seller_sku,p.parent_asin{grain}""",
            (canonical(selected[PRODUCT]), ctx["release_id"], ctx["scope_id"], *proof_args, ctx["store_id"],
             ctx["sid"], start, end, *product_args)).fetchall()
    if selected[LOG]:
        # The same multi-day log can be selected on several days. Keep the date in the join.
        # Group-level logs may identify the group only as the affected object.
        # Use the same identity and unchanged-field rule as the detail timeline.
        group_id = """CASE WHEN d.ad_group_id='' AND d.object_type='AD_GROUP'
                       THEN d.object_id ELSE d.ad_group_id END"""
        event_predicate = entity_predicate.replace("d.ad_group_id",group_id)
        events = db.execute(basis + f"""
            SELECT d.profile_id,d.campaign_id,{group_id},d.action_type,
                   count(DISTINCT (d.batch_id,split_part(d.event_id,':',2),split_part(d.event_id,':',3))),
                   max(d.occurred_at)
            FROM selected x JOIN v6.dwd_ad_operation_timeline d
              ON d.profile_id=x.profile AND d.scope_id=x.scope AND d.batch_id=x.batch AND d.event_date_pst=x.day
            WHERE d.store_id=%s AND d.sid=%s AND d.ad_type='SP' AND d.event_date_pst BETWEEN %s AND %s
              AND d.context_note IS DISTINCT FROM 'unchanged'
              AND d.context_note='changed' AND nullif(btrim(d.field_changed),'') IS NOT NULL
              AND nullif(btrim(d.before_value),'') IS NOT NULL AND nullif(btrim(d.after_value),'') IS NOT NULL
              AND lower(btrim(d.before_value))<>'null' AND lower(btrim(d.after_value))<>'null'
              AND btrim(d.before_value)<>btrim(d.after_value)
              AND CASE WHEN d.action_type IN ('DAYPART_BUDGET','BUDGET_CHANGE','DAYPART_BID','BID_CHANGE','PLACEMENT_ADJUST')
                       THEN CASE WHEN length(btrim(d.before_value))<=512 AND length(btrim(d.after_value))<=512
                             AND btrim(d.before_value) ~ '^[+-]?([0-9]+([.][0-9]*)?|[.][0-9]+)%%?$'
                             AND btrim(d.after_value) ~ '^[+-]?([0-9]+([.][0-9]*)?|[.][0-9]+)%%?$'
                             AND (right(btrim(d.before_value),1)='%%')=(right(btrim(d.after_value),1)='%%')
                            THEN rtrim(btrim(d.before_value),'%%')::numeric<>rtrim(btrim(d.after_value),'%%')::numeric
                                 AND (d.action_type='PLACEMENT_ADJUST' OR
                                      (right(btrim(d.before_value),1)<>'%%'
                                       AND rtrim(btrim(d.before_value),'%%')::numeric>=0
                                       AND rtrim(btrim(d.after_value),'%%')::numeric>=0))
                            ELSE false END
                       WHEN d.field_changed='STATUS' THEN upper(btrim(d.before_value))<>upper(btrim(d.after_value))
                       ELSE true END
              AND d.execution_source='DAYPARTING' AND d.raw_payload->>'function_name'='TimingTactics'
              {event_predicate}
            GROUP BY 1,2,3,4""",
            (canonical(selected[LOG]), ctx["store_id"], ctx["sid"], start, end, *entity_args)).fetchall()
    return sales, events, evidence


def _parents(db, ctx, sources, start, end, options):
    # A configuration can be associated to a parent only on its actual Pacific observation day.
    days = {stamp.astimezone(PT).date() for s in sources.values()
            if s.endpoint in ADS and s.state == "captured" for stamp in _page_times(s)}
    dates = sorted(d for d in days if start <= d <= end)
    if not dates:
        return {}
    proof, proof_args = _product_proof(ctx, options, "d")
    tables = focus.tables(ctx)
    membership, args = _membership(options, "d")
    if options.child_asin:
        membership = " AND d.child_asin=%s" + membership
        args.insert(0,options.child_asin)
    if options.parent_asin:
        membership = " AND d.parent_asin=%s" + membership
        args.insert(0,options.parent_asin)
    rows = db.execute(f"""
        SELECT d.report_date,d.child_asin,d.parent_asin
        FROM {tables.days} r JOIN {tables.day_facts} d
          USING(store_id,scope_id,batch_id,report_date)
        {proof}
        WHERE r.release_id=%s AND r.store_id=%s AND r.scope_id=%s AND d.sid=%s
          AND d.currency_code='USD' AND d.source_scope='asin'
          AND d.report_date=ANY(%s::date[]) {membership}""",
        (*proof_args, ctx["release_id"], ctx["store_id"], ctx["scope_id"], ctx["sid"], dates, *args)).fetchall()
    parents = {}
    for day, child, parent in rows:
        if day not in dates or (day,child) in parents or not _matches(options,child,parent):
            raise InvalidEvidence("invalid_daily_product_membership")
        parents[day,child] = parent
    return parents


def _amount(value):
    try:
        number = decimal(value, "budget")
        return number if number >= 0 else None
    except InvalidEvidence:
        return None


def _object(value):
    if isinstance(value, str) and value.strip().startswith("{"):
        try:
            value = strict_loads(value)
        except (ValueError, RecursionError):
            return {}
    return value if isinstance(value, dict) else {}


def _budget(i, row):
    field = "daily_budget" if i == 48 and row.get("daily_budget") not in (None, "") else "budget"
    value = row.get(field)
    if i == 47:
        budget = _object(value)
        return {"amount": _amount(budget.get("amount")), "policy": budget.get("policy"),
                "start_date": budget.get("startDate"), "end_date": budget.get("endDate"),
                "currency": budget.get("currencyCode"), "source_field": field}
    kind = "daily" if i == 48 else row.get("budget_type")
    amount = _amount(value)
    return {"amount": amount, "type": kind, "source_field": field,
            "daily_amount": amount if str(kind).lower() == "daily" else None,
            "currency": "USD", "basis": "snapshot", "effective_day_budget": None}


def _page_times(source):
    if source.page_times and len(source.page_times) == source.pages:
        return source.page_times
    if source.pages == 1 and not source.page_times:
        return (source.received_at,)
    raise InvalidEvidence("unverified_configuration_pages")


def _object_time(source, position):
    stamps = _page_times(source)
    # Old single-page imports have no uncertainty about the receipt time.
    # A multi-page source must always carry its row's actual page and ordinal.
    if not position and len(stamps) == 1:
        return stamps[0], 1, None
    if (len(position) != 2 or any(type(n) is not int or n < 1 for n in position)
            or position[0] > len(stamps)):
        raise InvalidEvidence("unverified_configuration_position")
    page, ordinal = position
    return stamps[page-1], page, ordinal


def _configuration(source, row, *, is_group=False, position=()):
    if not row or not source:
        return None
    observed, page, ordinal = _object_time(source, position)
    result = {"name": row.get("name"), "state": row.get("state"), "serving_status": row.get("serving_status"),
              "endpoint_id": source.endpoint, "batch_id": source.batch, "observed_at": _pt(observed),
              "batch_received_at": _pt(source.received_at), "page_no": page, "row_no": ordinal,
              "last_updated_date": row.get("last_updated_date")}
    if is_group:
        result["default_bid"] = _amount(row.get("default_bid"))
    else:
        result["budget"] = _budget(source.endpoint, row)
        if source.endpoint == 47:
            result["in_budget"] = row.get("in_budget")
        if source.endpoint in CAMPAIGNS:
            bidding = _object(row.get("bidding"))
            portfolio_id = row.get("portfolio_id")
            adjustment_key = "adjustments" if source.endpoint == 48 else "bidAdjustmentsByPlacement"
            adjustments = bidding.get(adjustment_key)
            if isinstance(adjustments, list):
                result["placement_adjustments"] = [
                    {"placement": a.get("predicate") or a.get("placement"),
                     "percentage": _amount(a.get("percentage"))} for a in adjustments if isinstance(a, dict)]
            result.update(portfolio_id=str(portfolio_id) if portfolio_id is not None else None,
                          strategy=bidding.get("strategy") or bidding.get("bidOptimizationStrategy"),
                          targeting_type=row.get("targeting_type"), creative_type=row.get("creative_type"),
                          start_date=row.get("start_date"), end_date=row.get("end_date"),
                          last_over_budget_at=row.get("lastOverBudgetAt"))
    return result


def _terms(row):
    return [str(row[k]).casefold() for k in ("name", "sku", "portfolio_id") if row.get(k) is not None]


def _asins(value):
    items = value if isinstance(value, list) else [value]
    return {a for a in items if isinstance(a, str) and ASIN.fullmatch(a)}


def _new():
    return {"groups": set(), "links": defaultdict(set), "reports": [], "counts": Counter(), "search": False,
            "daypart": Counter(), "last_daypart": None, "matched_groups": set(),
            "search_groups": set()}


def _totals(reports, requested_days):
    if not reports:
        return None
    dates = {d for days, _, _ in reports for d in days}
    with localcontext() as context:
        context.prec = 60
        result = {}
        for i, key in enumerate(AMOUNTS):
            values = [decimal(amounts[i], key, optional=True) for _, _, amounts in reports]
            result[key] = None if None in values else sum(values, Decimal(0))
        spend, sales = result["spend"], result["ad_sales"]
        result["acos"] = spend / sales if sales is not None and sales > 0 and spend is not None else None
        result["roas"] = sales / spend if spend is not None and spend > 0 and sales is not None else None
        result["display"] = {k: display(k, result[k]) for k in ("acos", "roas")}
    result.update(observed_days=len(dates), requested_days=requested_days,
                  source_rows=sum(n for _, n, _ in reports), source="SP_PRODUCT_AD",
                  first_observed_day=str(min(dates)), last_observed_day=str(max(dates)))
    return result


def _matches(options, child, parent):
    return ((not focus.active() or child in focus.members(parent))
            and (not options.parent_asin or parent == options.parent_asin)
            and (not options.unassigned or parent is None)
            and (not options.child_asin or child == options.child_asin))


def _scoped_products(options):
    return bool(options.child_asin or options.parent_asin or options.unassigned or options.category != "ALL")


def _product_links(source, row, position, start, end, parents, options):
    observed = _object_time(source, position)[0].astimezone(PT).date()
    in_window = start <= observed <= end
    children=_asins(row.get("asin"))
    if focus.active():
        raw=row.get("asin")
        values=raw if isinstance(raw,list) else [raw]
        if not in_window or any(not isinstance(v,str) or v not in children
                                or v not in focus.members(parents.get((observed,v))) for v in values):
            return
    for child in children:
        # A product filter includes a child selected without an anchor parent.
        # Missing product evidence must not look like a real null assignment.
        if _scoped_products(options) and (not in_window or (observed, child) not in parents):
            continue
        parent = parents.get((observed, child)) if in_window else None
        if _matches(options, child, parent):
            yield child, parent, observed


def _linked_campaigns(options, start, end, sources, entities, sales, parents):
    """Only product relations can qualify a product-scoped result.

    Keep every qualifying campaign, including ones found only in historical
    reports. Keep *all* its target and negative groups for counts and search.
    Never apply this optimization to an unscoped search: even a target-only
    campaign then needs to be discoverable.
    """
    if not _scoped_products(options):
        return None
    # _report_rows already proved membership at report grain. Its historical
    # links stay usable even if no configuration was observed on those dates.
    linked = {(profile, "SP", cid) for profile, cid, _, child, _, parent, dates, *_ in sales
              if _matches(options, child, parent) and any(start<=d<=end for d in dates)}
    for profile, channel, i, cid, _, row, *position in entities:
        if i not in ADS or not ID.fullmatch(cid or ""):
            continue
        source = sources.get((profile, i, ""))
        if (source and source.state == "captured" and ADS[i] == channel
                and any(_product_links(source, row, position, start, end, parents, options))):
            linked.add((profile, channel, cid))
    return linked


def _remember(index, key, record):
    # A campaign or group ID must map to exactly one snapshot row.
    index[key] = record if key not in index else None


def _inside(record, start, end):
    if record:
        day = datetime.fromisoformat(record["observed_at"]).date()
        record["observed_day"] = str(day)
        record["within_report_period"] = start <= day <= end
        record["relative_to_period"] = "before" if day < start else "after" if day > end else "within"
    return record


def _product_coverage(reports, start, end):
    """Keep open PT days visible without grading their amounts as closed."""
    by_profile = defaultdict(dict)
    intraday, live_empty = Counter(), Counter()
    for entry in reports:
        if entry["endpoint"] != PRODUCT:
            continue
        day = date.fromisoformat(entry["day"])
        if not start <= day <= end:
            continue
        profile = entry["profile_id"]
        states = by_profile[profile]
        if day in states:
            raise InvalidEvidence("ambiguous_product_coverage")
        states[day] = entry["state"] if entry["batch_id"] and entry["scope_id"] else "missing"
        if states[day] in OK and entry.get("reason") == "intraday_as_of_release":
            intraday[profile] += 1
            live_empty[profile] += states[day] == "empty"
    needed = (end - start).days + 1
    result = {}
    for profile, states in by_profile.items():
        card = dict(requested_days=needed, available_days=sum(state in OK for state in states.values()),
                    empty_days=sum(state == "empty" for state in states.values()))
        if intraday[profile]:
            card.update(intraday_days=intraday[profile], intraday_empty_days=live_empty[profile])
        result[profile] = card
    return result


def _label_matches(name, selected, known):
    if selected == "ALL":
        return True
    value = name.strip().upper() if isinstance(name, str) else ""
    return (value if value in known else "UNKNOWN") == selected


def _name_matches(record, needle):
    name = (record or {}).get("name")
    return not needle or isinstance(name, str) and needle.casefold() in name.casefold()


def _within(value, minimum, maximum):
    if minimum is None and maximum is None:
        return True
    return (value is not None and (minimum is None or value >= minimum)
            and (maximum is None or value <= maximum))


def _configuration_matches(options, key, node, campaign, portfolio, ad_groups, filter_products):
    """Snapshot predicates use only the same account, channel and object."""
    record = (ad_groups.get(key) or {}) if key[3] else campaign
    budget = campaign.get("budget") or {}
    if not (_label_matches(record.get("state"), options.state, _STATE)
            and _label_matches(campaign.get("targeting_type"), options.targeting, _TARGETING)
            and _name_matches(campaign, options.campaign_name)
            and _name_matches(portfolio, options.portfolio_name)
            and _label_matches(budget.get("type"), options.budget_type, _BUDGET_TYPE)
            and _within(budget.get("amount"), options.budget_min, options.budget_max)):
        return False
    # Resolve group matches only after all product-day links have been folded.
    # A name and a targeting condition must have a common qualifying group.
    # This affects membership only, never the amounts for the selected ASINs.
    gids = node["matched_groups"] if filter_products else node["groups"]
    if options.search and not node["search"]:
        gids = gids & node["search_groups"]
        if not gids:
            return False
    if options.group_name:
        return any(_name_matches(ad_groups.get((*key[:3], gid)), options.group_name) for gid in gids if gid)
    return True


def _performance_matches(options, metrics):
    values = metrics or {}
    spend = values.get("spend")
    if options.spend_state == "POSITIVE" and (spend is None or spend <= 0):
        return False
    if options.spend_state == "ZERO" and spend != 0:
        return False
    if options.spend_state == "UNKNOWN" and spend is not None:
        return False
    if not (_within(spend, options.spend_min, options.spend_max)
            and _within(values.get("orders"), options.orders_min, options.orders_max)):
        return False
    if options.acos_min is None and options.acos_max is None:
        return True
    # Bounds are percentage points. Compare without rounding or dividing,
    # even for a repeating decimal or a value exactly on a threshold.
    sales = values.get("ad_sales")
    if spend is None or sales is None or sales <= 0:
        return False
    with localcontext() as context:
        context.prec = 110
        return ((options.acos_min is None or spend * 100 >= options.acos_min * sales)
                and (options.acos_max is None or spend * 100 <= options.acos_max * sales))


def build_directory(level, options, start, end, sources, entities, counts, sales, events, parents,
                    reports, negative_refs):
    """Fold each observation into its own identity before attaching sibling evidence."""
    if level not in ("campaigns", "groups"):
        raise InvalidEvidence("unknown_directory")
    groups = level == "groups"
    product_days = _product_coverage(reports, start, end)
    # Budget changes are campaign operations. They are independent of the product ledger.
    campaign_days = defaultdict(set)
    for ref in reports:
        if (ref["endpoint"] == LOG and ref.get("variant") == "campaigns" and ref.get("state") in OK
                and ref.get("scope_id") and ref.get("batch_id") and str(start) <= str(ref["day"]) <= str(end)):
            campaign_days[ref["profile_id"]].add(str(ref["day"]))
    requested = (end - start).days + 1
    nodes = defaultdict(_new)
    campaigns, ad_groups, portfolios = {}, {}, {}
    filter_products = _scoped_products(options)
    term = options.search

    def matching(*fields):
        return bool(term and any(term in str(f).casefold() for f in fields if f))

    def hit(node,gid,matched):
        if not term or not matched:
            return
        if not gid:
            node["search"] = True
        elif ID.fullmatch(gid):
            node["search_groups"].add(gid)

    def target(profile, channel, cid, gid):
        if (not ID.fullmatch(cid or "") or options.ad_type not in ("ALL", channel)
                or options.profile_id and options.profile_id != profile
                or options.campaign_id and options.campaign_id != cid
                or options.ad_group_id and options.ad_group_id != gid
                or groups and not ID.fullmatch(gid or "")):
            return None
        node = nodes[profile, channel, cid, gid if groups else ""]
        if ID.fullmatch(gid or ""):
            node["groups"].add(gid)
        node["search"] |= matching(cid)
        hit(node,gid,matching(gid))
        return node

    for profile, channel, i, cid, gid, row, *position in entities:
        source = sources.get((profile, i, ""))
        if not source or source.state != "captured" or CHANNEL.get(i) != channel:
            continue
        if i == 47:
            pid = str(row.get("portfolio_id"))
            if ID.fullmatch(pid):
                _remember(portfolios, (profile, pid), _inside(_configuration(source, row, position=position), start, end))
            continue
        if i in CAMPAIGNS:
            _remember(campaigns, (profile, channel, cid),
                      _inside(_configuration(source, row, position=position), start, end))
        if i in GROUPS:
            _remember(ad_groups, (profile, channel, cid, gid),
                      _inside(_configuration(source, row, is_group=True, position=position), start, end))
        node = target(profile, channel, cid, gid)
        if node is None:
            continue
        if i not in ADS or not filter_products:
            hit(node,gid,matching(*_terms(row)))
        if i in ADS:
            for child, parent, observed in _product_links(source, row, position, start, end, parents, options):
                sku = str(row.get("sku") or "")
                node["links"]["snapshot", child, parent or "", sku, source.batch,
                              str(row.get("state") or ""), str(row.get("serving_status") or "")].add(observed)
                node["matched_groups"].add(gid)
                hit(node,gid,matching(child, parent, sku, *_terms(row)))

    for profile, channel, i, variant, cid, gid, count, matched in counts:
        source = (_negative_ref(negative_refs, profile, cid, variant) if i == 53
                  else sources.get((profile, i, variant)))
        if not source or source.state != "captured" or TARGETS.get(i) != channel:
            continue
        node = target(profile, channel, cid, gid)
        if node is not None:
            node["counts"][str(i) + ("." + variant if variant else "")] += count
            hit(node,gid,matched)

    for profile, cid, gid, child, sku, parent, dates, n, *amounts in sales:
        if not _matches(options, child, parent):
            continue
        node = target(profile, "SP", cid, gid)
        if node is not None:
            hit(node,gid,matching(child, parent, sku))
            node["reports"].append((dates, n, amounts))
            node["links"]["report", child, parent or "", sku or "", "", "", ""].update(dates)
            node["matched_groups"].add(gid)

    for profile, cid, gid, action, count, latest in events:
        node = target(profile, "SP", cid, gid)
        if node is not None:
            node["daypart"][action] += count
            if node["last_daypart"] is None or node["last_daypart"] < latest:
                node["last_daypart"] = latest

    visible = []
    for key, node in nodes.items():
        if filter_products and not node["links"]:
            continue
        campaign = campaigns.get(key[:3]) or {}
        portfolio = portfolios.get((key[0], campaign.get("portfolio_id"))) or {}
        node["search"] |= matching(*_terms(campaign),portfolio.get("name"))
        if not _configuration_matches(options, key, node, campaign, portfolio, ad_groups, filter_products):
            continue
        # Aggregate once per selected entity. The UI's choice of evidence
        # for filtering never promotes partial metrics to complete totals.
        card = product_days.get(key[0], {}) if key[1] == "SP" else {}
        available = card.get("available_days", 0)
        complete = available == requested and not card.get("intraday_days")
        node["totals"] = _totals(node["reports"], requested) if key[1] == "SP" else None
        node["coverage_status"] = ("UNAVAILABLE" if not available else "NO_MATCH" if not node["totals"]
                                   else "COMPLETE" if complete else "PARTIAL")
        if options.coverage_status not in ("ALL", node["coverage_status"]):
            continue
        basis = node["totals"] if complete or options.metric_scope == "observed" else None
        if _performance_matches(options, basis):
            visible.append(key)

    def priority(key):
        # Rank observed spend before any snapshot-only entries. A missing
        # amount never becomes zero, even on a partially populated report.
        node = nodes[key]
        reports = node["reports"]
        if not reports:
            return (2 if node["links"] or node["daypart"] or node["counts"] else 3, 0, key)
        spend = node["totals"]["spend"]
        if spend is None:
            return (1, 0, key)
        return (0, spend.copy_negate(), key)

    visible.sort(key=priority)
    # A category can change between pages without changing the release ID or
    # row count. Pin the whole ordered selection before pagination, including
    # the days behind each link and observed (even incomplete) amounts.
    membership = digest(json.dumps([
        [key, sorted(nodes[key]["matched_groups"]), nodes[key]["coverage_status"],
         [(link, sorted(map(str, days))) for link, days in sorted(nodes[key]["links"].items())],
         nodes[key]["totals"]]
        for key in visible
    ], ensure_ascii=False, sort_keys=True, default=str, allow_nan=False, separators=(",",":")))
    offset = (options.page - 1) * options.page_size
    rows, campaign_refs, portfolio_refs = [], {}, {}
    for key in visible[offset:offset + options.page_size]:
        profile, channel, cid, gid = key
        node = nodes[key]
        campaign = campaigns.get(key[:3])
        record = ad_groups.get(key) if groups else campaign
        campaign_ref = ":".join(key[:3])
        gaps = ["rule_definition_unavailable", "effective_day_budget_unproven"]
        if not campaign:
            gaps.append("campaign_conflict" if key[:3] in campaigns else "campaign_snapshot_missing")
        elif campaign["budget"]["amount"] is None:
            gaps.append("budget_amount_unavailable")
        if groups and not record:
            gaps.append("group_conflict" if key in ad_groups else "group_snapshot_missing")
        if record and not record["within_report_period"]:
            gaps.append("snapshot_outside_report_period")
        if groups and campaign and not campaign["within_report_period"]:
            gaps.append("campaign_snapshot_outside_report_period")
        if groups:
            campaign_refs[campaign_ref] = campaign
        pid = (campaign or {}).get("portfolio_id")
        portfolio_ref = None
        if pid and ID.fullmatch(pid):
            portfolio_ref = f"{profile}:{pid}"
            portfolio_refs[portfolio_ref] = portfolios.get((profile, pid))
            if not portfolio_refs[portfolio_ref]:
                gaps.append("portfolio_unavailable")

        links = [{"source": src, "child_asin": child, "parent_asin": parent or None,
                  "seller_sku": sku or None, "snapshot_batch_id": bid or None,
                  "state": state or None, "serving_status": status or None,
                  "observed_days": sorted(map(str, dates))}
                 for (src, child, parent, sku, bid, state, status), dates in sorted(node["links"].items())]
        if not links:
            gaps.append("product_link_unavailable")
        elif any(not link["parent_asin"] for link in links):
            gaps.append("parent_unresolved")
        metrics = node["totals"]
        coverage = observed = None
        if channel != "SP":
            gaps.extend(("performance_not_projected", "daypart_not_projected"))
        else:
            coverage = product_days.get(profile, dict(requested_days=requested, available_days=0, empty_days=0))
            if not metrics:
                gaps.append("no_product_reports")
            elif metrics["observed_days"] != metrics["requested_days"]:
                gaps.append("unobserved_product_days")
            if coverage["available_days"] != requested:
                gaps.append("incomplete_product_receipts")
            if coverage.get("intraday_days"):
                gaps.append("intraday_product_receipts")
            if node["coverage_status"] != "COMPLETE":
                observed, metrics = metrics, None
            if not node["daypart"]:
                gaps.append("no_daypart_observation")
        rows.append({
            "profile_id": profile, "ad_type": channel, "campaign_id": cid, "ad_group_id": gid or None,
            "campaign_name": (campaign or {}).get("name"), "campaign_ref": campaign_ref if groups else None,
            "portfolio_ref": portfolio_ref, "name": (record or {}).get("name"),
            "state": (record or {}).get("state"), "snapshot": record,
            "ad_group_count": (len(node["groups"]) or None) if not groups else None,
            "linked_group_count": len({g for g in node["matched_groups"] if ID.fullmatch(g or "")}) or None,
            "settings_counts": dict(node["counts"]),
            "negative_evidence": ([_negative_evidence(negative_refs, profile, cid, v)
                                   for v in ("keyword", "target")] if channel == "SP" else []),
            "child_asins": sorted({x["child_asin"] for x in links if x["child_asin"]}),
            "parent_asins": sorted({x["parent_asin"] for x in links if x["parent_asin"]}),
            "links": links, "metrics": metrics, "observed_metrics": observed, "product_coverage": coverage,
            "coverage_status": node["coverage_status"],
            "daypart": {"executed_changes": dict(node["daypart"]) or None,
                        "last_at": _pt(node["last_daypart"]), "rule_definition": None,
                        "campaign_log_days": len(campaign_days[profile]) if channel == "SP" else None,
                        "requested_days": requested, "count_basis": "distinct_source_per_action"},
            "gaps": gaps,
        })
    return dict(items=rows, total=len(visible), page=options.page, page_size=options.page_size,
                membership_digest=membership,
                campaigns=campaign_refs, portfolios=portfolio_refs)


def coverage(profiles, options, sources, reports, negative_refs=None):
    settings = []
    for profile in profiles:
        for i, channel in sorted(CHANNEL.items()):
            if i != 47 and options.ad_type not in (channel, "ALL"):
                continue
            for variant in (("keyword", "target") if i == 53 else ("",)):
                if i == 53 and negative_refs is not None:
                    settings.append(_negative_evidence(negative_refs, profile, options.campaign_id, variant))
                    continue
                source = sources.get((profile, i, variant))
                settings.append(source.evidence() if source else {
                    "endpoint_id": i, "profile_id": profile, "variant": variant or None,
                    "state": "missing", "batch_id": None, "observed_days": []})
    return {"profiles": profiles, "settings": settings, "reports": reports,
            "settings_states": dict(Counter(s["state"] for s in settings)),
            "report_states": dict(Counter(s["state"] for s in reports)),
            "full_coverage": False, "account_inventory_verified": False,
            "rule_definition": "unavailable", "performance_channels": ["SP"]}


def _summary(level, options):
    # Only a product link can qualify a campaign on this path. Counts cannot
    # affect membership, group-name filters use those same linked groups, and
    # ordering uses report amounts. Text search needs to check targets and
    # negatives against the linked groups before pagination.
    return bool(level == "campaigns" and options.summary_only and not options.search
                and (options.parent_asin or options.child_asin))


def _focus_entities(options,start,end,sources,entities,sales,parents):
    """Restrict discovery before filtering, counting groups and paginating."""
    linked={(p,"SP",cid,gid) for p,cid,gid,child,_,parent,dates,*_ in sales
            if _matches(options,child,parent) and any(start<=d<=end for d in dates)}
    for profile,channel,ep,cid,gid,row,*position in entities:
        source=sources.get((profile,ep,""))
        if (ep in ADS and source and source.state=="captured" and ADS[ep]==channel
                and any(_product_links(source,row,position,start,end,parents,options))):
            linked.add((profile,channel,cid,gid))
    if (options.campaign_id or options.ad_group_id) and not any(
            (not options.campaign_id or options.campaign_id==cid)
            and (not options.ad_group_id or options.ad_group_id==gid) for _,_,cid,gid in linked):
        raise HTTPException(403,"此活动或广告组未核实与所选试点商品的关联。")
    campaigns={k[:3] for k in linked}
    result=[]
    for profile,channel,ep,cid,gid,row,*position in entities:
        key=profile,channel,cid,gid
        if (ep in CAMPAIGNS and key[:3] in campaigns) or (ep in GROUPS and key in linked):
            # A product link does not authorize sibling budgets, bids,
            # placement adjustments, portfolio attributes or other groups.
            row={k:v for k,v in row.items() if k in ("name","state","serving_status","targeting_type")}
        elif ep not in ADS or key not in linked:
            continue
        result.append((*key[:2],ep,cid,gid,row,*position))
    return result


def directory(db, level, options):
    require_focus_product(options.parent_asin,options.child_asin,options.unassigned)
    ctx = current(db, options.store_id, release_id=options.release_id)
    start, end = period(ctx, options)
    requested_profile=options.profile_id
    requested_channel=options.ad_type
    restricted=focus.active()
    if restricted:
        if requested_channel not in ("ALL","SP") or options.ad_group_id and not options.campaign_id:
            raise HTTPException(403,"试点商品仅开放 SP 活动和广告组。")
        options=replace(options,profile_id=_focus_profile(db,ctx,requested_profile),ad_type="SP")
        sources=snapshots(db,ctx,options,endpoint_ids={*CAMPAIGNS,*GROUPS,*ADS})
        negative_refs={}
    else:
        sources = snapshots(db, ctx, options)
        negative_refs = _negative_refs(db, ctx, sources, options)
    profiles = sorted(set(_profiles(db, ctx, sources, options, start, end)) |
                      {profile for profile, _, _ in negative_refs})
    sales, events, reports = _report_rows(db, ctx, profiles, options, start, end)
    entities = _entities(db, sources, options)
    parents = _parents(db, ctx, sources, start, end, options)
    if restricted:
        entities=_focus_entities(options,start,end,sources,entities,sales,parents)
        events=[]
    summary = _summary(level, options)
    counts = []
    if not summary and not restricted:
        candidates = _linked_campaigns(options, start, end, sources, entities, sales, parents)
        counts = _combined_counts(db, ctx, sources, options, negative_refs, candidates)
    result = build_directory(level, options, start, end, sources, entities, counts, sales, events,
                             parents, reports, negative_refs)
    if summary:
        for item in result["items"]:
            # Group IDs observed only in target snapshots are not loaded.
            # Keep linked_group_count; never expose a partial count as zero.
            item.update(ad_group_count=None, settings_counts=None)
    result["coverage"] = coverage(profiles, options, sources, reports, negative_refs)
    if restricted:
        for evidence in result["coverage"]["settings"]+result["coverage"]["reports"]:
            for field in ("batch_rows","records","pages"):
                if field in evidence:
                    evidence[field]=None
        for item in result["items"]:
            item.update(settings_counts=None,negative_evidence=[])
        if level=="campaigns":
            from v6_directory_budget import attach
            attach(db,ctx,options,start,end,sources,result["items"])
    result["meta"] = {
        "membership_digest":result.pop("membership_digest"),
        "store_id": ctx["store_id"], "release_id": ctx["release_id"], "stage": ctx["stage"],
        "published_at": _pt(ctx["published"]), "timezone": PT.key, "currency": "USD",
        "start_date": str(start), "end_date": str(end), "window": options.window, "level": level,
        "ad_type": requested_channel, "profile_id": requested_profile,
        "parent_asin": options.parent_asin, "child_asin": options.child_asin,
        "unassigned": options.unassigned, "category": options.category,
        "campaign_id": options.campaign_id, "ad_group_id": options.ad_group_id,
        "settings_basis": "latest_snapshot_as_of_release", "budget_aggregation": "not_additive",
        "metrics_basis": "complete_sp_product_receipts", "observed_metrics_basis": "observed_sp_product_report_rows",
        "rates_basis": "ratio_of_sums",
        "metric_scope": options.metric_scope, "coverage_status": options.coverage_status,
        "summary_only": summary,
        "filter_basis": {"state": "group_snapshot" if level == "groups" else "campaign_snapshot",
                         "budget": "campaign_snapshot_amount", "targeting": "campaign_snapshot",
                         "acos": "percentage_points_unrounded", "bounds": "inclusive"},
        "sort": "reported_spend_desc_then_identity",
        "product_filter_scope": "links_and_report_metrics", "status": "evidence_only",
    }
    return focus_public(result)


def _respond(level, options):
    require_focus_product(options.parent_asin,options.child_asin,options.unassigned)
    try:
        with connect() as db, db.transaction():
            db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
            result = directory(db, level, options)
        return response(result)
    except HTTPException:
        raise
    except InvalidEvidence as exc:
        if str(exc) == "store_not_authorized":
            raise HTTPException(403, "无权读取该店铺") from None
        raise HTTPException(409, "该版本或日期的广告证据不可用") from None
    except Exception:
        raise HTTPException(503, "广告目录暂时不可用") from None


@router.get("/campaigns")
def campaigns(options: Options = Depends(selection)):
    return _respond("campaigns", options)


@router.get("/groups")
def groups(options: Options = Depends(selection)):
    return _respond("groups", options)
