"""Read-only PC product coverage. One pinned product + one ad snapshot per request."""
from datetime import datetime, timezone
from decimal import Decimal, localcontext

from fastapi import HTTPException
from psycopg import Error as DatabaseError

from v6_campaigns import Options
from v6_data_routes import public
from v6_lingxing_pg import bound
from v6_metrics import InvalidEvidence,PT,VERSION
from v6_release import days, require
from v6_store import canonical, digest, scope_of

# Do not return identifiers from either independent advertising report.
_PIN=("store_id","release_id","stage","release_kind","published_at","currency","timezone",
      "start_date","end_date","parent_asin","child_asin","category","child_count","expected_days","last_closed")
_PROMO=("source","received_at","status","rows","children","compared","different","positive_missing",
        "product_cost","comparable_cost","report_cost")
_TERMS=("source","received_at","linked","with_rows","empty","no_match","missing","rows","partial","intraday")

# Never request a group, target, query or term count on an unlinked day.
# Rank before testing for empty: a newer nonempty/incomplete observation
# vetoes an older empty one. Only proven empty page metadata leaves PG.
_EMPTY_RECEIPTS="""
    WITH ranked AS (
        SELECT b.*,row_number() OVER w AS seq,lead(b.received_at) OVER w AS prior
        FROM v6.sys_batch b
        WHERE b.store_id=%s AND b.sid=%s AND b.endpoint=ANY(%s::text[])
          AND b.first_day=ANY(%s::date[]) AND b.received_at<=%s
          AND (b.verified_at IS NULL OR b.verified_at<=%s)
          AND (b.scope->>'profile_id'=%s OR b.scope->>'profile_id' IS NULL)
        WINDOW w AS (PARTITION BY b.first_day,b.endpoint,coalesce(b.scope#>>'{filters,target_type}','')
                     ORDER BY b.received_at DESC,b.batch_id DESC)
    )
    SELECT b.first_day,b.endpoint,b.batch_id,b.scope_id,b.scope,b.received_at,p.request
    FROM ranked b JOIN v6.ods_response p USING(batch_id)
    WHERE b.seq=1 AND b.prior IS DISTINCT FROM b.received_at AND b.first_day=b.last_day
      AND b.contract_version=%s AND b.source_kind='response' AND b.state='empty'
      AND b.currency='USD' AND b.received_at<=b.verified_at AND b.issues->'blocking'='[]'::jsonb
      AND b.expected_rows=0 AND b.received_rows=0 AND b.page_count=1
      AND p.page_no=1 AND p.row_count=0 AND p.total=0 AND p.observed_at=b.received_at
      AND NOT EXISTS (SELECT 1 FROM v6.ods_response x WHERE x.batch_id=b.batch_id AND x.page_no<>1)
      AND NOT EXISTS (SELECT 1 FROM v6.ods_record o WHERE o.batch_id=b.batch_id)
"""


def _check(ok):
    require(ok,"invalid_product_coverage")


def _count(value):
    return type(value) is int and 0<=value<=2**53-1


def _money(value):
    return value is None or isinstance(value,Decimal) and value.is_finite()


def _time(stamp,day,through):
    return (isinstance(stamp,datetime) and stamp.utcoffset() is not None
            and stamp<=through and stamp.astimezone(PT).date()>=day)


def _empty_accounts(db,ctx,scope,products,result):
    """Attach receipt facts separately. Zero associated groups never authorizes a group read."""
    from lx_collect_routes import Job
    from lx_contract import V3_VERSION
    import v6_coverage_terms as coverage
    ads=coverage.ads
    version=VERSION+"+"+V3_VERSION
    product=products["product"]
    excluded={k[0] for k in products["links"]}|{k[0] for k in products.get("group_roster",{})}
    excluded.update(products.get("blocked_days",()))
    excluded.update(products.get("supplemental",{}))
    candidates={}
    for row in result["days"]:
        day,s,t=row["day"],row["promotion"],row["terms"]
        r=products["refs"][day]
        if (day not in excluded and not t["linked"] and not t["partial"] and t["source"] is None
                and s["source"]=="openapi" and not s["rows"] and not s["compared"]
                and s["status"]==("intraday" if row["intraday"] else "empty")
                and (r.day,r.endpoint,r.variant,r.source,r.state,r.contract_version)==
                    (day,ads.PRODUCT,"","response","empty",version)
                and type(r.rows) is int and not r.rows and coverage._hash(r.batch_id) and coverage._hash(r.scope_id)
                and r.first_received_at==r.received_at==s["received_at"]):
            candidates[day]=row
    if not candidates:
        return
    _check(result["release_kind"]=="focus" and result["stage"]=="preview"
           and (result["parent_asin"] or result["child_asin"])
           and coverage.focus.allowed(result["parent_asin"],result["child_asin"])
           and all(product.get(k)==result[k] for k in ("parent_asin","child_asin","category"))
           and not any(product.get(k) for k in ("campaign_id","ad_group_id","unassigned"))
           and result["published_at"]==ctx["published"] and result["release_id"]==ctx["release_id"]
           and scope[:2]==(result["store_id"],ctx["sid"]))
    observed={d:{} for d in candidates}
    cutoff=ctx["published"]
    args=(*scope[:2],[ads.PRODUCT,ads.QUERY],sorted(candidates),cutoff,cutoff,scope[2],version)
    for day,path,bid,sig,meta,at,query in db.execute(_EMPTY_RECEIPTS,args):
        _check(day in candidates and path in (ads.PRODUCT,ads.QUERY))
        if not (isinstance(meta,dict) and isinstance(meta.get("filters"),dict) and isinstance(query,dict)
                and coverage._hash(bid) and _time(at,day,cutoff)
                and (at.astimezone(PT).date()==day)==(day==ctx["last"]==cutoff.astimezone(PT).date())):
            continue
        kind=meta["filters"].get("target_type","")
        if (path==ads.PRODUCT and kind!="") or (path==ads.QUERY and kind not in ("keyword","target")):
            continue
        job=Job(6 if not kind else 10,scope[1],str(day),scope[2],target_type=kind)
        expected=dict(scope_of(job.path,job.filters),profile_id=scope[2])
        length=query.get("length")
        if (canonical(expected)!=canonical(meta) or sig!=digest(canonical(expected))
                or type(length) is not int or not 1<=length<=1000
                or canonical(query)!=canonical(job.request(length,1,0,None))):
            continue
        _check(kind not in observed[day])
        observed[day][kind]=(bid,sig,at)
    trace=[]
    for day,row in candidates.items():
        r=products["refs"][day]
        matched=observed[day]
        if matched.get("")!=(r.batch_id,r.scope_id,r.received_at):
            continue
        row["promotion"]["account_empty"]=True
        trace.append([str(day),"product",r.batch_id,r.scope_id,r.received_at.isoformat()])
        if len(matched)!=3 or len({v[0] for v in matched.values()})!=3:
            continue
        kw,target=(matched[k][2] for k in ("keyword","target"))
        row["terms"]["account_receipt"]=dict(source="openapi",state="empty",intraday=row["intraday"],
            keyword_received_at=kw,target_received_at=target,received_at=max(kw,target))
        for kind in ("keyword","target"):
            bid,sig,at=matched[kind]
            trace.append([str(day),kind,bid,sig,at.isoformat()])
    if trace:
        result["evidence_id"]=digest(canonical(["empty-account-coverage/1",trace,public(result)]))


def assemble(data,through,promo,terms):
    period=days(data["start_date"],data["end_date"])
    _check(data["release_kind"]=="focus" and data["stage"]=="preview" and
           0<len(period)<=365 and len(period)==data["expected_days"]==len(data["days"])
           and set(period)==promo.keys()==terms.keys() and data["published_at"]<=through)
    rows=[]
    for day,product in zip(period,data["days"],strict=True):
        _check(product["day"]==day and product["child_count"]==data["child_count"] and
               _time(product["received_at"],day,data["published_at"]))
        s={k:promo[day][k] for k in _PROMO}
        t={k:terms[day][k] for k in _TERMS}
        _check(all(_count(s[k]) for k in ("children","compared","different","positive_missing"))
               and s["children"]==data["child_count"] and s["different"]<=s["compared"]
               and s["compared"]+s["positive_missing"]<=s["children"]
               and s["source"] in (None,"openapi","account","targeted")
               and s["status"] in ("ready","missing","empty","pending","no_record","intraday")
               and all(_money(s[k]) for k in ("product_cost","comparable_cost","report_cost"))
               and s["product_cost"]==product["channels"]["SP"]["cost"])
        if s["source"] is None:
            _check(s["status"]=="missing" and s["rows"] is None and s["received_at"] is None)
        else:
            _check(s["status"]!="missing" and _count(s["rows"]) and _time(s["received_at"],day,through))
            if s["status"] in ("empty","no_record"):
                _check(s["rows"]==0)
            if s["status"]=="ready":
                _check(s["rows"]>0 and s["received_at"].astimezone(PT).date()>day)
        if s["compared"]:
            _check(s["rows"] and s["rows"]>=s["compared"] and s["status"] in ("ready","intraday")
                   and None not in (s["comparable_cost"],s["report_cost"]))
            with localcontext() as ctx:
                ctx.prec=90
                s["difference"]=s["comparable_cost"]-s["report_cost"]
            _check(s["different"]>0 if s["difference"] else s["different"]!=1)
            if s["different"]:
                from v6_product_channels import _family
                _,children=_family(data["parent_asin"],data["child_asin"])
                entries=promo[day]["changes"]
                _check(len(entries)==len({x["child_asin"] for x in entries})==s["different"])
                s["changes"]=[]
                with localcontext() as ctx:
                    ctx.prec=90
                    for row in entries:
                        x={k:row[k] for k in ("child_asin","product_cost","report_cost","difference")}
                        _check(x["child_asin"] in children and all(_money(x[k]) and x[k] is not None
                               for k in ("product_cost","report_cost","difference")) and
                               x["product_cost"]-x["report_cost"]==x["difference"]!=0)
                        if "previous" in row:
                            old={k:row["previous"][k] for k in ("received_at","cost","clicks","current_clicks","changed_groups")}
                            _check(s["source"]=="openapi" and s["status"]=="intraday" and
                                   _time(old["received_at"],day,s["received_at"]) and old["received_at"]<s["received_at"]
                                   and _money(old["cost"]) and old["cost"] is not None and
                                   all(_count(old[k]) for k in ("clicks","current_clicks","changed_groups")))
                            x["previous"]=old
                        s["changes"].append(x)
                    _check(sum(x["difference"] for x in s["changes"])==s["difference"])
            if s["compared"]==s["children"]:
                _check(s["comparable_cost"]==s["product_cost"])
        else:
            _check(s["report_cost"] is None and s["comparable_cost"] is None)
            s["difference"]=None
        _check(all(_count(t[k]) for k in ("linked","with_rows","empty","no_match","missing"))
               and t["linked"]==t["with_rows"]+t["empty"]+t["no_match"]+t["missing"]
               and t["source"] in (None,"openapi","account","group") and type(t["partial"]) is bool
               and type(t["intraday"]) is bool)
        if t["source"] is None:
            _check(t["rows"] is None and t["received_at"] is None and not t["intraday"]
                   and t["linked"]==t["missing"])
        else:
            _check(t["linked"]>t["missing"] and _count(t["rows"]) and t["rows"]>=t["with_rows"]
                   and bool(t["rows"])==bool(t["with_rows"]) and _time(t["received_at"],day,through)
                   and t["intraday"]==(t["received_at"].astimezone(PT).date()==day))
            if t["source"]=="group":
                _check(not t["no_match"] and not t["intraday"] and t["partial"])
            else:
                _check(not t["missing"] and t["empty"] in (0,t["linked"]))
        rows.append(dict(day=day,received_at=product["received_at"],intraday=product["intraday"],
                         promotion=s,terms=t))
    result={k:data[k] for k in _PIN}
    result.update(days=rows,basis="product_sp_coverage",
                  as_of=through.astimezone(timezone.utc).isoformat(timespec="microseconds"))
    result["evidence_id"]=digest(canonical(public(result)))
    return result


def read(db,ctx,data):
    from v6_coverage_promotion import daily as promotions
    from v6_coverage_terms import daily as term_profile
    from v6_product_terms import prepare
    try:
        scope=bound(db)
        _check(scope[:2]==(ctx["store_id"],ctx["sid"]) and ctx["release_id"]==data["release_id"]
               and ctx["store_id"]==data["store_id"] and ctx["published"]==data["published_at"])
        through=db.execute("SELECT transaction_timestamp()").fetchone()[0].astimezone(timezone.utc)
        dates=days(data["start_date"],data["end_date"])
        product=dict(parent_asin=data["parent_asin"],child_asin=data["child_asin"],unassigned=False,
                     campaign_id=None,ad_group_id=None,category=data["category"])
        options=Options(**product,ad_type="SP",profile_id=scope[2])
        promoted=promotions(db,ctx,scope,dates,options,through=through)
        links=prepare(db,ctx,scope[2],dates,product,"SP",through=through)
        terms=term_profile(db,ctx,scope,dates,links,None,through=through)
        result=assemble(data,through,promoted,terms)
        _empty_accounts(db,ctx,scope,links,result)
        from v6_focus_channels_ads import read as channel_reports
        try:
            with db.transaction():
                result["channel_reports"]=channel_reports(db,ctx,data)
        except (InvalidEvidence,DatabaseError,TypeError,ValueError,ArithmeticError,IndexError,KeyError,AttributeError):
            # An independent channel failure must not hide verified SP facts.
            result["channel_reports"]=None
        from v6_historical_evidence import archive_notes
        try:
            with db.transaction():
                result["archived_exceptions"]=archive_notes(db,ctx,scope,dates[0],dates[-1])
        except (InvalidEvidence, DatabaseError):
            result["archived_exceptions"]=None
        result["evidence_id"]=digest(canonical(["product-coverage/3",result["evidence_id"],
            public(result["channel_reports"]),public(result["archived_exceptions"])]))
        return result
    except (InvalidEvidence,DatabaseError,TypeError,ValueError,ArithmeticError,IndexError,KeyError,AttributeError):
        raise HTTPException(503,"本次商品回执未核齐，请重新读取或缩短日期范围。") from None
