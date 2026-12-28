"""Store-scoped audit drill-downs. Keep operational intake separate from versioned history."""
from datetime import date
from typing import Literal

from fastapi import APIRouter, HTTPException, Query

from v6_interface_coverage import inventory as interface_inventory
from v6_context import current
from v6_data_routes import response
from v6_metrics import ADDITIVE, PERFORMANCE, display, InvalidEvidence, PT, instant, decimal
from v6_ad_compare import KIND as SP_KIND, FIELDS as SP_FIELDS, ROUTES as SP_ROUTES, WINDOWS
from v6_reconcile import DAILY_COMPARISON, DAILY_FIELDS, totals as product_totals
from v6_store import connect

router = APIRouter(prefix="/api/v2/audit")


def _page(rows, page, size, keys):
    return dict(total=rows[0][0], page=page, page_size=size,
                items=[dict(zip(keys, row[1:])) for row in rows if row[1] is not None])


@router.get("/zero-sales")
def sample(day: date, store_id: str | None = None, release_id: int | None = None,
           page: int = Query(1, ge=1), page_size: int = Query(50, ge=1, le=200)):
    with connect() as db:
        ctx = current(db, store_id, release_id=release_id)
        if day not in ctx["batches"]:
            raise InvalidEvidence("outside_release_scope")
        batch = ctx["batches"][day]
        rows = db.execute("""WITH z AS (
            SELECT child_asin,parent_asin,spend,amount,ad_sales_amount,acos,tacos,roas,page_no,row_no
            FROM v6.dwd_product_performance_daily WHERE store_id=%s AND scope_id=%s AND report_date=%s
                AND batch_id=%s AND spend>0 AND amount=0 AND ad_sales_amount=0)
            SELECT (SELECT count(*) FROM z),p.* FROM (SELECT 1) d
            LEFT JOIN LATERAL (SELECT * FROM z ORDER BY spend DESC,child_asin LIMIT %s OFFSET %s) p
            ON true ORDER BY p.spend DESC,p.child_asin""",
            (ctx["store_id"], ctx["scope_id"], day, batch, page_size, (page-1)*page_size)).fetchall()
        data = _page(rows, page, page_size, ("asin", "parent", "spend", "amount", "ad_sales_amount",
                                             "acos", "tacos", "roas", "source_page", "source_row"))
        for item in data["items"]:
            item["display"] = {k: display(k, item[k]) for k in ("acos", "tacos", "roas")}
        return response(dict(data, day=day, release_id=ctx["release_id"], batch=batch))


def _legacy_scope(raw, ctx):
    """Frozen membership for comparison only. Never import the historical amounts."""
    from lx_contract import strict_loads
    import re
    data = strict_loads(raw)
    if (not isinstance(data, dict) or data.get("store_id") != ctx["store_id"]
            or str(data.get("sid")) != str(ctx["sid"]) or data.get("currency") != "USD"
            or data.get("timezone") != "America/Los_Angeles"):
        raise InvalidEvidence("membership_scope_mismatch")
    members = {}
    for field in ("operating_parents", "current_parents"):
        links = data.get(field)
        if (not isinstance(links, dict) or not links or
                not all(isinstance(asin, str) and re.fullmatch("[A-Z0-9]{10}", asin)
                        for link in links.items() for asin in link)):
            raise InvalidEvidence("invalid_membership_map")
        members[field] = sorted(links)
    return members


@router.get("/scopes")
def compare_scopes(start_date: date, end_date: date, store_id: str | None = None,
                   release_id: int | None = None):
    from v6_data_routes import date_options
    from v6_read import overview
    with connect() as db:
        ctx = current(db, store_id, release_id=release_id)
        first, last = date_options(ctx, start_date, end_date)
        key = ctx["store_id"], ctx["scope_id"], ctx["release_id"]
        row = db.execute("""SELECT b.batch_id,r.raw_payload->>'value',b.verified_at
            FROM v6.legacy_batch b JOIN v6.legacy_manifest m USING (store_id,batch_id)
            JOIN v6.legacy_source s USING (store_id,source_id,origin)
            JOIN v6.legacy_row r USING (source_id)
            WHERE b.store_id=%s AND b.sid=%s AND b.verified_at<=%s AND s.disposition='loaded'
                AND s.origin='annual-evidence/operations.sqlite#meta' AND r.raw_payload->>'key'='scope'
            ORDER BY b.verified_at DESC,b.batch_id DESC LIMIT 1""",
            (ctx["store_id"],ctx["sid"],ctx["published"])).fetchone()
        cohorts = _legacy_scope(row[1], ctx) if row else {}
        known = dict(db.execute("""SELECT d.child_asin,count(DISTINCT d.report_date)
            FROM v6.dwd_product_performance_daily d JOIN v6.sys_release_day r
              USING (store_id,scope_id,batch_id,report_date)
            WHERE r.store_id=%s AND r.scope_id=%s AND r.release_id=%s
                AND d.report_date BETWEEN %s AND %s AND d.source_scope='asin'
                AND d.currency_code='USD' AND d.sid=%s GROUP BY d.child_asin""",
            (*key, first, last, ctx["sid"])).fetchall())
        expected = (last-first).days + 1
        results = []
        for name, members in [("all",None), *cohorts.items()]:
            requested = members or sorted(known)
            missing = [c for c in requested if known.get(c,0)!=expected]
            complete = bool(requested) and not missing
            total = None
            if complete:
                total = overview(db, *key, first, last, stage=ctx["stage"],
                                 grain="period", child_asin=members)["total"]
                if total["row_count"] != len(requested)*expected:
                    raise InvalidEvidence("cohort_grain_mismatch")
            results.append(dict(name=name, member_count=len(requested), members=members, missing=missing,
                                status="ready" if complete else "partial", total=total))
        return response(dict(store_id=key[0], release_id=key[2], start_date=first, end_date=last,
                             timezone="America/Los_Angeles", currency="USD", stage=ctx["stage"],
                             membership_batch=row[0] if row else None,
                             membership_verified_at=row[2] if row else None, items=results))


def _same_inputs(ctx,kind,first,last,inputs):
    """Whether this comparison used the selected product batches. Never export batch IDs."""
    if kind not in ("period_v1","daily_recheck_v1"):
        return None
    if not isinstance(inputs,dict) or not ctx["first"]<=first<=last<=ctx["last"]:
        return False
    batches=ctx["batches"]
    if kind=="daily_recheck_v1":
        a,b=inputs.get("left"),inputs.get("right")
        return bool(a and b and first==last and a!=b and batches.get(first) in (a,b))
    required={str(day):bid for day,bid in batches.items() if first<=day<=last}
    reference=inputs.get("reference")
    return bool(inputs.get("stage") in (None,ctx.get("stage"))
                and first<last and reference and reference not in required.values()
                and len(required)==(last-first).days+1 and inputs.get("daily")==required)


def _nonnegative(value):
    return value if type(value) is int and value >= 0 else None


def _product_summary(raw):
    """Public projection of the pinned check, independent of history pagination."""
    if not isinstance(raw,dict):
        return None
    result={k:_nonnegative(raw[k]) for k in
            ("rows","difference_count","days","effective_asins") if k in raw}
    if isinstance(raw.get("fields"),list):
        result["fields"]=[f for f in raw["fields"] if f in DAILY_FIELDS]
    for key in ("daily_totals","control_totals"):
        if isinstance(raw.get(key),dict):
            result[key]={f:decimal(v,f,optional=True) for f,v in raw[key].items() if f in DAILY_FIELDS}
    if isinstance(raw.get("placeholder_rows"),dict):
        result["placeholder_rows"]={k:_nonnegative(raw["placeholder_rows"].get(k)) for k in ("left","right")}
    if type(raw.get("independent_responses")) is bool:
        result["independent_responses"]=raw["independent_responses"]
    if raw.get("comparison_version")==DAILY_COMPARISON:
        result["comparison_version"]=DAILY_COMPARISON
    if isinstance(raw.get("reference_at"),str):
        result["reference_at"]=instant(raw["reference_at"])
    return result


def _ad_values(raw, *, complete=False):
    """Keep just five measures. A missing field must never turn into a real zero."""
    if not isinstance(raw,dict):
        return None
    result={}
    for key in SP_FIELDS:
        if key not in raw and not complete:
            continue
        value=raw.get(key)
        number=decimal(value,key,optional=True)
        if key in ("orders","clicks","units") and number is not None:
            if number!=number.to_integral_value():
                raise InvalidEvidence("invalid_ad_count")
            number=int(number)
        result[key]=number
    return result


def _ad_evidence(raw):
    """Expose the saved observation only. Never look up a newer batch or return account IDs."""
    selected=raw.get("selected") or {}
    issues=raw.get("issues")
    window=(raw.get("grain") or {}).get("window_days")
    if type(window) is not int or window not in WINDOWS:
        window=None
    sources={}
    for role in SP_ROUTES:
        s=selected.get(role) or {}
        source=s.get("source") if s.get("source") in ("response","extracted") else None
        received,expected,pages=(_nonnegative(s.get(k)) for k in ("received","expected","pages"))
        try:
            stamp=instant(s.get("received_pt")).astimezone(PT)
        except (ValueError,TypeError,OverflowError):
            stamp=None
        status="incomplete" if s else "missing"
        if source and stamp and pages and received is not None and expected==received:
            if received==0 and s.get("state")=="empty":
                status="empty"
            elif received>0 and s.get("state") in ("captured","checked") and role not in (issues or {}):
                status="complete"
        sources[role]=dict(status=status,source=source,received_pt=stamp,pages=pages,
                           received=received,expected=expected)
    total_values=raw.get("totals") or {}
    complete=(issues=={} and window is not None and all(s["status"]=="complete" for s in sources.values())
              and all(isinstance(total_values.get(k),dict) and set(SP_FIELDS)<=total_values[k].keys()
                      for k in (*SP_ROUTES,"search")))
    # Only a complete four-input observation can carry an aggregate comparison.
    totals={k:_ad_values(total_values[k],complete=True) if complete else None for k in (*SP_ROUTES,"search")}
    return dict(window_days=window, sources=sources, totals=totals,
                extracted=[k for k,s in sources.items() if s["source"]=="extracted"],
                coverage="complete" if complete else "insufficient",
                incomplete_metrics=not complete or raw.get("incomplete_metrics") is not False or
                    any(None in vals.values() for vals in totals.values()))


@router.get("/checks")
def checks(store_id: str | None = None, release_id: int | None = None,
           page: int = Query(1, ge=1), page_size: int = Query(25, ge=1, le=100)):
    with connect() as db:
        ctx = current(db, store_id, release_id=release_id)
        rows = db.execute("""WITH c AS (
             SELECT check_id,first_day,last_day,kind,outcome,checked_at,
                    CASE WHEN kind='sp_campaign_reports_v1' THEN results-'differences'-'comparisons'
                         ELSE results-'differences'-'selected'-'comparisons' END AS summary,
                    results#>'{comparisons,placement_minus_search,reported_delta}' AS placement_gap,
                    results#>'{comparisons,placement_minus_search,cost_difference_campaigns}' AS campaigns,
                    CASE WHEN kind IN ('period_v1','daily_recheck_v1') THEN inputs END AS inputs
             FROM v6.sys_reconciliation WHERE store_id=%s AND checked_at<=%s
             AND (kind<>'period_v1' OR inputs->>'stage' IS NULL OR inputs->>'stage'=%s)
             AND (scope_id=%s OR kind='sp_campaign_reports_v1'))
             SELECT (SELECT count(*) FROM c),p.* FROM (SELECT 1) d LEFT JOIN LATERAL (
                 SELECT * FROM c ORDER BY last_day DESC,checked_at DESC,check_id LIMIT %s OFFSET %s
             ) p ON true ORDER BY p.last_day DESC,p.checked_at DESC,p.check_id""",
             (ctx["store_id"], ctx["published"], ctx["stage"], ctx["scope_id"], page_size, (page-1)*page_size)).fetchall()
        data = _page(rows, page, page_size, ("id", "first", "last", "kind", "outcome", "checked_at",
                                             "summary", "gap", "cost_campaigns","inputs"))
        for item in data["items"]:
            item["same_inputs"]=_same_inputs(ctx,item["kind"],item["first"],item["last"],item.pop("inputs"))
            if item["kind"]==SP_KIND:
                evidence=item["summary"]=_ad_evidence(item["summary"])
                complete=evidence["coverage"]=="complete"
                item["gap"]=_ad_values(item["gap"],complete=True) if complete else None
                item["cost_campaigns"]=_nonnegative(item["cost_campaigns"]) if complete else None
        return response(dict(data, as_of=ctx["published"], release_id=ctx["release_id"]))


def _daily_both(db,ctx,day,inputs):
    """Only inspect the two batches that produced the saved check, never the newest day."""
    left,right=inputs.get("left"),inputs.get("right")
    if not left or not right or left==right:
        return None,None
    selected=ctx["batches"].get(day)
    side="left" if selected==left else "right" if selected==right else None
    sums=",".join(f"sum(d.{k})" for k in ADDITIVE)
    rows=db.execute(f"""SELECT d.batch_id,{sums}
        FROM v6.dwd_product_performance_daily d JOIN v6.sys_batch b USING(store_id,scope_id,batch_id)
        WHERE d.store_id=%s AND d.scope_id=%s AND b.sid=%s AND b.endpoint=%s AND b.currency='USD'
          AND b.state='checked' AND b.received_at<=%s AND b.verified_at<=%s
          AND b.first_day=%s AND b.last_day=%s AND d.report_date=%s AND d.batch_id IN (%s,%s)
        GROUP BY d.batch_id""",(ctx["store_id"],ctx["scope_id"],ctx["sid"],PERFORMANCE,ctx["published"],
                               ctx["published"],day,day,day,left,right)).fetchall()
    if {r[0] for r in rows}!={left,right}:
        return side,None
    result={bid:product_totals({"all":dict(zip(ADDITIVE,values))}) for bid,*values in rows}
    return side,dict(left=result[left],right=result[right])


def _ad_breakdown(pair,summary,subject):
    """Keep activity, attribution and missing measurements distinct. Never allocate a residual."""
    if not summary:
        return [],{}
    details=pair.get("changed",[])
    if not isinstance(details,list) or len(details)!=_nonnegative(summary.get("changed_campaigns")):
        raise InvalidEvidence("missing_campaign_differences")
    pieces={k:[] for k in ("traffic_only","attribution_only","both","cost","changed")}
    known=set()
    for item in details:
        cid=item.get("campaign_id")
        if not isinstance(cid,str) or not cid or cid in known:
            raise InvalidEvidence("duplicate_campaign_difference")
        known.add(cid)
        diff=_ad_values(item.get("delta"),complete=True)
        if not diff or not any(v not in (None,0) for v in diff.values()):
            raise InvalidEvidence("missing_campaign_difference")
        public=dict(campaign_id=cid,delta=diff)
        for key in ("left","right"):
            if key in item:
                public[key]=_ad_values(item[key],complete=True)
        pieces["changed"].append(public)
        if diff["cost"] not in (None,0):
            pieces["cost"].append(public)
        if None in diff.values():
            continue
        traffic=bool(diff["clicks"] or diff["cost"])
        attribution=bool(diff["orders"] or diff["sales"] or diff["units"])
        category="both" if traffic and attribution else "traffic_only" if traffic else "attribution_only"
        pieces[category].append(public)
    if len(pieces["cost"])!=_nonnegative(summary.get("cost_difference_campaigns")):
        raise InvalidEvidence("inconsistent_cost_count")
    unknown=pair.get("unknown",[])
    if not isinstance(unknown,list) or len(unknown)!=_nonnegative(summary.get("unknown_campaigns",0)):
        raise InvalidEvidence("missing_unknown_campaigns")
    missing=set()
    pieces["unknown"]=[]
    for entry in unknown:
        cid=entry.get("campaign_id")
        fields=entry.get("fields")
        if (not isinstance(cid,str) or not cid or cid in missing or not isinstance(fields,list)
                or not fields or any(k not in SP_FIELDS for k in fields)):
            raise InvalidEvidence("invalid_unknown_campaign")
        missing.add(cid)
        pieces["unknown"].append(dict(campaign_id=cid,fields=fields))
    # A campaign can have one changed measure and another absent one. Only the one-sided
    # cohorts must be disjoint from both common cohorts and from each other.
    seen=known|missing
    for key in ("not_returned_left","not_returned_right"):
        one=pair.get(key,{})
        if (not isinstance(one,dict) or len(one)!=_nonnegative(summary.get(key,0))
                or any(not isinstance(k,str) or not k or k in seen or not isinstance(v,dict)
                       for k,v in one.items())):
            raise InvalidEvidence("incomplete_one_sided_campaigns")
        seen.update(one)
        pieces[key]=[dict(campaign_id=k,reported=_ad_values(v)) for k,v in sorted(one.items())]
    counts=("common_campaigns","changed_campaigns","unknown_campaigns","cost_difference_campaigns",
            "not_returned_left","not_returned_right")
    safe={k:_nonnegative(summary.get(k)) for k in counts}
    if safe["common_campaigns"] is not None and len(known | missing)>safe["common_campaigns"]:
        raise InvalidEvidence("inconsistent_common_campaigns")
    for key in ("reported_delta","common_delta"):
        safe[key]=_ad_values(summary.get(key),complete=True)
    safe["cost_gap_explained_by_common_campaigns"]=summary.get("cost_gap_explained_by_common_campaigns") is True
    if safe["cost_gap_explained_by_common_campaigns"]:
        common=(safe["common_delta"] or {}).get("cost")
        if (common is None or common!=(safe["reported_delta"] or {}).get("cost") or
                any(item["reported"].get("cost")!=0 for key in ("not_returned_left","not_returned_right")
                    for item in pieces[key])):
            raise InvalidEvidence("inconsistent_single_side_cost")
    safe["movement_counts"]={k:len(pieces[k]) for k in ("traffic_only","attribution_only","both","cost")}
    return pieces[subject],safe


def _ad_status(summary,subject,before,after,page,page_size):
    if not summary:
        return "unavailable"
    if not summary.get("common_campaigns") and subject not in ("not_returned_left","not_returned_right"):
        return "no_common"
    if not before:
        return "empty"
    if not after:
        return "no_match"
    return "page_empty" if (page-1)*page_size>=after else "ready"


@router.get("/checks/{check_id}")
def differences(check_id: str, store_id: str | None = None, release_id: int | None = None,
                pair: Literal["placement_minus_search", "placement_minus_product", "product_minus_search"]
                      = "placement_minus_search",
                subject: Literal["changed", "unknown", "not_returned_left", "not_returned_right",
                                 "cost","traffic_only","attribution_only","both"] = "changed",
                search: str = Query("", max_length=50),
                page: int = Query(1, ge=1), page_size: int = Query(50, ge=1, le=200)):
    with connect() as db:
        ctx = current(db, store_id, release_id=release_id)
        row = db.execute("""SELECT kind,results->'differences',results->'comparisons'->%s::text,
             first_day,last_day,CASE WHEN kind IN ('period_v1','daily_recheck_v1') THEN inputs END,
             CASE WHEN kind='sp_campaign_reports_v1' THEN results-'differences'-'comparisons'
                  WHEN kind IN ('period_v1','daily_recheck_v1') THEN results-'differences'-'selected'-'comparisons' END
             FROM v6.sys_reconciliation WHERE store_id=%s AND checked_at<=%s
             AND (kind<>'period_v1' OR inputs->>'stage' IS NULL OR inputs->>'stage'=%s)
             AND (scope_id=%s OR kind='sp_campaign_reports_v1') AND check_id=%s""",
             (pair, ctx["store_id"], ctx["published"], ctx["stage"], ctx["scope_id"], check_id)).fetchone()
        if row is None:
            raise HTTPException(404, "本版本无此对账记录。")
        kind, raw, totals, first, last, inputs, evidence = row
        side,both=None,None
        if kind=="daily_recheck_v1" and first==last and isinstance(inputs,dict):
            side,both=_daily_both(db,ctx,first,inputs)
        same=_same_inputs(ctx,kind,first,last,inputs)
        extra={"product_summary":_product_summary(evidence) if same else None}
        if kind == SP_KIND:
            info=extra["ad_evidence"]=_ad_evidence(evidence or {})
            if info["coverage"]=="complete" and totals:
                items,totals=_ad_breakdown((raw or {}).get(pair,{}),totals,subject)
            else:
                items,totals=[],{}
            extra["subject_total"]=len(items) if totals else None
        else:
            items = raw or []
        if search.strip():
            items = [item for item in items if search.strip().upper() in
                     str(item.get("campaign_id", item.get("asin", ""))).upper()]
        if kind==SP_KIND:
            extra["detail_status"]=_ad_status(totals,subject,extra["subject_total"],len(items),page,page_size)
        return response(dict(id=check_id, release_id=ctx["release_id"], kind=kind, pair=pair,
             subject=subject, summary=totals, same_inputs=same, first=first, last=last,
             selected_side=side,daily_comparison=both,
             page=page, page_size=page_size, total=len(items),
             items=items[(page-1)*page_size:page*page_size],**extra))


@router.get("/campaign-coverage")
def campaign_coverage(store_id:str|None=None, release_id:int|None=None):
    """Compare publication to current sealed receipts. This endpoint initiates no intake."""
    from v6_campaign_coverage import inspect
    with connect() as db, db.transaction():
        db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        db.execute("SET LOCAL max_parallel_workers_per_gather=0")
        db.execute("SET LOCAL statement_timeout='15s'")
        ctx=current(db,store_id,release_id=release_id)
        enabled,registered,installed=db.execute("""SELECT
            status=1 AND advertising_authorized IS TRUE AND marketplace='US' AND country_code='US'
               AND currency_code='USD' AND timezone='America/Los_Angeles',
            (SELECT count(DISTINCT ident) FROM unnest(profile_ids) AS profile(ident)
             WHERE ident ~ '^[1-9][0-9]{0,30}$'),to_regclass('v6.negative_coverage') IS NOT NULL
            FROM v6.dim_stores WHERE store_id=%s AND sid=%s""",(ctx["store_id"],ctx["sid"])).fetchone()
        def inventory(staged):
            if not installed:
                return None
            try:
                return inspect(db,ctx,staged=staged)
            except InvalidEvidence as exc:
                if str(exc)=="no_native_sp_roster":
                    return None
                raise
        return response(dict(release_id=ctx["release_id"],registered_profiles=registered,
             configured=bool(enabled and registered),published=inventory(False),ledger=inventory(True)))


@router.get("/interfaces")
def interfaces(store_id: str | None = None, release_id: int | None = None,
               endpoint_id: int | None = Query(None, ge=1, le=66)):
    """The contract catalog and shard progress are current; only the batch list is as-of."""
    with connect() as db, db.transaction():
        db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        ctx = current(db, store_id, release_id=release_id)
        result = interface_inventory(db,ctx,endpoint_id)
        from v6_ad_field_census import attach
        attach(db,ctx,result,endpoint_id)
        bulk = db.execute("""SELECT scope#>>'{filters,target_type}',
                 (scope#>>'{filters,campaign_id}') IS NOT NULL,state,count(*),sum(received_rows),
                 sum(expected_rows),sum(page_count)
             FROM v6.bulk_batch WHERE store_id=%s AND sid=%s GROUP BY 1,2,3 ORDER BY 1,2,3""",
             (ctx["store_id"], ctx["sid"])).fetchall() if result["progress_available"] else []
        # Store registration is operational state, not a historical permission claim.
        observed = db.execute("SELECT transaction_timestamp()").fetchone()[0]
        registrations = db.execute("""SELECT status=1 AND advertising_authorized IS TRUE
               AND marketplace='US' AND country_code='US' AND currency_code='USD'
               AND timezone='America/Los_Angeles',
               (SELECT count(DISTINCT ident) FROM unnest(profile_ids) AS profile(ident)
                WHERE ident ~ '^[1-9][0-9]{0,30}$')
             FROM v6.dim_stores WHERE store_id=%s AND sid=%s""",
             (ctx["store_id"],ctx["sid"])).fetchall()
        enabled,registered = registrations[0] if len(registrations)==1 else (False,0)
        return response(dict(**result,progress_at=observed,
             authorization=dict(configured=bool(enabled and registered),registered_profiles=registered or 0,
                                as_of=observed),
             progress=[dict(kind=k, per_campaign=c, state=s, batches=n, rows=r, expected=e, pages=p)
                       for k,c,s,n,r,e,p in bulk]))
