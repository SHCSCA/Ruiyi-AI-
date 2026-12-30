"""Read only automatic review milestones visible at a selected Pacific release.

The schedule is a calendar, not evidence of execution. Retrieve accepted ledger
edges from this release's ancestry; never inspect another user's manual previews.
"""
from datetime import date,datetime,time,timedelta,timezone
from decimal import Decimal,localcontext
import re
from zoneinfo import ZoneInfo

from fastapi import APIRouter,HTTPException,Request
from psycopg import Error as DatabaseError
import v6_focus as focus
import v6_focus_release as publication
from v6_context import current
from v6_data_routes import response
from v6_deployment import DATABASE,STORE
from v6_focus_recheck_rules import CHECKPOINTS, LEGACY, RECORDED, ROLLING_FROM, compare
from v6_focus_schema import COLUMNS
from v6_group_sources import _verified
from v6_lingxing_pg import bound
from v6_metrics import PT,InvalidEvidence
from v6_release import require
from v6_store import connect

router=APIRouter()
DAY=timedelta(days=1)
BEIJING=ZoneInfo("Asia/Shanghai")
_TOTALS=("amount","spend","ad_sales_amount")
_PRODUCT_METRICS=(*_TOTALS,"order_items","volume","clicks","ad_order_quantity",
                  "ads_sales_volume_quantity","acos","tacos","roas")
_LABELS=dict(
    amount="销售额",spend="广告花费",ad_sales_amount="广告销售额",order_items="订单量",volume="销量",
    ads_sp_cost="SP 花费",ads_sd_cost="SD 花费",shared_ads_sb_cost="SB 分摊花费",shared_ads_sbv_cost="SBV 分摊花费",
    acos="ACOS",tacos="TACOS",roas="ROAS",clicks="点击",impressions="曝光",ad_order_quantity="广告订单",
    ads_sales_volume_quantity="广告销量",natural_orders="自然订单",direct_ad_sales="直接广告销售额",
    b2b_amount="B2B 销售额",b2b_volume="B2B 销量",b2b_order_items="B2B 订单量",
    promotion_amount="促销销售额",promotion_volume="促销销量",promotion_order_items="促销订单量",
    sessions_total="会话数",sessions_browser="浏览器会话数",sessions_mobile="移动端会话数",
    page_views_total="页面浏览量",page_views_browser="浏览器浏览量",page_views_mobile="移动端浏览量",
    unit_session_percentage="商品会话转化率（原值）",volume_cvr="销量转化率（原值）",
    ads_sp_sales="SP 销售额",ads_sd_sales="SD 销售额",shared_ads_sb_sales="SB 分摊销售额",
    shared_ads_sbv_sales="SBV 分摊销售额",ad_cvr="广告转化率（原值）",ad_cpc="广告 CPC",
    ad_ctr="广告点击率（原值）",avg_customer_price="客单价",seller_skus="MSKU")
_FIELDS=("child_asin","parent_asin","seller_skus",*COLUMNS)
assert set(_LABELS)==set(_FIELDS[2:])
# No-change checks can be committed against the same manifest after it was
# published. Both the check timestamp and the requested release are ceilings.
_LEDGER="""
    WITH RECURSIVE relevant AS MATERIALIZED (
        SELECT r.* FROM v6.focus_recheck r
        WHERE r.store_id=%(store)s AND r.sid=%(sid)s AND r.scope_id=%(scope)s
          AND r.checkpoint=ANY(%(points)s::int[]) AND r.run_day BETWEEN %(first)s AND %(last)s
          AND (%(report)s::date IS NULL OR r.report_date=%(report)s::date)
          AND r.checked_at<=%(cutoff)s AND r.release_id<=%(release)s
    ), chain(id,prev,stamp,last_day,earliest) AS (
        SELECT m.release_id,m.previous_id,m.published_at,m.last_day,x.lo
        FROM v6.focus_manifest m CROSS JOIN (SELECT min(prior_release_id) lo FROM relevant) x
        WHERE m.store_id=%(store)s AND m.sid=%(sid)s AND m.scope_id=%(scope)s
          AND m.release_id=%(release)s AND m.published_at=%(cutoff)s
          AND m.manifest_sha256=%(signature)s AND x.lo IS NOT NULL
        UNION ALL
        SELECT p.release_id,p.previous_id,p.published_at,p.last_day,c.earliest
        FROM chain c JOIN v6.focus_manifest p ON p.release_id=c.prev
        WHERE p.release_id<c.id AND p.release_id>=c.earliest AND p.published_at<=c.stamp
          AND p.last_day<=c.last_day AND p.store_id=%(store)s AND p.sid=%(sid)s AND p.scope_id=%(scope)s
    )
    SELECT r.run_day,r.checkpoint,r.report_date,r.checked_at,r.prior_release_id,r.release_id,
           r.prior_batch_id,r.batch_id,
           CASE WHEN r.run_day=%(day)s::date OR r.report_date=%(report)s::date THEN r.changes END,
           CASE WHEN r.run_day=%(day)s::date OR r.report_date=%(report)s::date THEN r.source_sha256 END
      FROM relevant r JOIN chain c ON c.id=r.release_id
      JOIN chain p ON p.id=r.prior_release_id
     WHERE (c.prev=p.id AND r.checked_at<=c.stamp OR
            c.id=p.id AND r.batch_id=r.prior_batch_id AND r.changes='{}'::jsonb)
       AND p.stamp<=r.checked_at AND c.last_day=r.run_day AND r.run_day-r.report_date=r.checkpoint
     ORDER BY r.run_day DESC,r.checkpoint
"""
_FIELDS_SQL=",".join("d."+key for key in _FIELDS)
_ROWS=f"""SELECT {_FIELDS_SQL} FROM v6.focus_product_daily d
    WHERE d.store_id=%s AND d.scope_id=%s AND d.sid=%s AND d.report_date=%s AND d.batch_id=%s
      AND d.currency_code='USD' AND d.source_scope='asin' ORDER BY d.child_asin"""
_ORIGINAL="""SELECT (r.byte_sha256=%s AND encode(sha256(r.content),'hex')=r.byte_sha256
       AND r.attrs->>'kind'='focus_product_capture_v1' AND r.attrs->>'day'=%s)
    FROM lx_source.receipt r WHERE r.store_id=%s AND r.receipt_id=%s
      AND r.origin='lingxing-openapi' AND r.acquired_at=%s"""


def _check(ok):
    require(ok,"invalid_calendar_evidence")


def planned_at(run_day):
    """The execution date stays Pacific. The timer starts on the following Beijing date."""
    _check(type(run_day) is date and run_day < date.max)
    if run_day < ROLLING_FROM:
        return datetime.combine(run_day,time(18,35),tzinfo=PT)
    return datetime.combine(run_day+DAY,time(7,0),tzinfo=BEIJING).astimezone(PT)


def _rows(db,ver,day,bid):
    _check(ver["batches"].get(day)==bid)
    publication._verify_dates(db,ver,day,day)
    values=db.execute(_ROWS,(ver["store_id"],ver["scope_id"],ver["sid"],day,bid)).fetchall()
    return [dict(zip(_FIELDS,row,strict=True)) for row in values]


def _blank(k,day,status):
    return dict(checkpoint=k,day=day,status=status,checked_at=None,from_id=None,to_id=None,net=None,changes=[])


def _field(k,old,new):
    unit=("msku" if k=="seller_skus" else "%" if k in ("acos","tacos") else
          "USD" if k=="spend" or k.endswith(("amount","_cost","_sales","_price","_cpc")) else "number")
    def text(v):
        if v is None:
            return None
        if unit=="msku":
            return str(len(v))
        return format(Decimal(v)*(100 if unit=="%" else 1),"f")
    return dict(key=k,label=_LABELS[k],unit=unit,before=text(old),after=text(new))


def _compare(old,new,diff):
    # compare() proves both complete rosters, required amounts/counts and
    # the exact changed fields before any individual product is exposed.
    _check(compare(old,new)==diff)
    left={r["child_asin"]:r for r in old}
    right={r["child_asin"]:r for r in new}
    changes=[]
    products=[]
    with localcontext() as precision:
        precision.prec=100
        totals={k:Decimal(0) for k in _TOTALS}
        for child in sorted(left):
            a,b=left[child],right[child]
            _check(a["parent_asin"]==b["parent_asin"])
            # Share the same conversion with changes (including percentages).
            # Never recalculate a reported ratio or copy private row metadata.
            changed=diff.get(child,())
            values={k:_field(k,a[k],b[k]) for k in _LABELS if k in _PRODUCT_METRICS or k in changed}
            products.append(dict(parent_asin=b["parent_asin"],child_asin=child,
                                 before={k:values[k]["before"] for k in _PRODUCT_METRICS},
                                 after={k:values[k]["after"] for k in _PRODUCT_METRICS}))
            if not changed:
                continue
            for key in _TOTALS:
                totals[key]+=b[key]-a[key]
            fields=[values[k] for k in _LABELS if k in changed]
            changes.append(dict(parent_asin=b["parent_asin"],child_asin=child,fields=fields))
        return {k:format(v,"f") for k,v in totals.items()},changes,products


def _proof(db,ctx,versions,record):
    run,k,day,at,prior,current_id,old,new,diff,sha=record
    _check(k in RECORDED and (run-day).days==k and day in ctx["batches"] and
           isinstance(at,datetime) and at.utcoffset() is not None and at.astimezone(PT).date()==run
           and at<=ctx["published"] and focus.MIN_RELEASE<=prior<=current_id<=ctx["release_id"]
           and isinstance(diff,dict) and bool(diff)==(old!=new) and re.fullmatch("[a-f0-9]{64}",sha))
    for version in (prior,current_id):
        if version not in versions:
            versions[version]=publication.head(db,ctx,version)
        _check(versions[version]["release_id"]==version)
    left,right=versions[prior],versions[current_id]
    _check(left["published"]<=at and right["published"]<=ctx["published"] and right["last"]==run
           and (at<=right["published"] if prior!=current_id else not diff))
    before=_rows(db,left,day,old)
    after=before
    if new!=old:
        _check(db.execute(_ORIGINAL,(sha,str(day),ctx["store_id"],new,at)).fetchone()==(True,))
        after=_rows(db,right,day,new)
    else:
        _check(right["batches"].get(day)==old)
    net,changes,products=_compare(before,after,diff)
    return dict(checkpoint=k,day=day,status="revised" if changes else "unchanged",
                checked_at=at,from_id=prior,to_id=current_id,net=net,changes=changes,
                before_published_at=left["published"],after_published_at=right["published"],products=products)


def _calendar_scope(db,ctx):
    _verified(ctx)
    _check(db.info.dbname==DATABASE and ctx["store_id"].lower()==STORE and
           bound(db)[:2]==(ctx["store_id"],ctx["sid"]) and ctx["scope_id"]==focus.data_scope(ctx["sid"])
           and focus.MIN_RELEASE<=ctx["release_id"]<=focus.MAX_RELEASE
           and ctx["last"]==ctx["published"].astimezone(PT).date())


def _ledger(db,ctx,first,last,*,run=None,report=None):
    # In execution view the other dates are used only for the run-day index.
    # A release before the cutover keeps its original planned calendar.
    points = LEGACY if ctx["last"] < ROLLING_FROM else RECORDED
    return db.execute(_LEDGER,dict(store=ctx["store_id"],sid=ctx["sid"],scope=ctx["scope_id"],
                      points=list(points),first=first,last=last,day=run,report=report,
                      cutoff=ctx["published"],release=ctx["release_id"],
                      signature=ctx["manifest_sha256"])).fetchall()


def _checked_item(db,ctx,versions,k,business,record):
    try:
        with db.transaction():
            _check(record[1:3]==(k,business))
            return _proof(db,ctx,versions,record)
    except (DatabaseError,InvalidEvidence,ValueError,TypeError,KeyError,IndexError,ArithmeticError):
        return _blank(k,business,"unverified")


def read(db,ctx,run_day=None):
    _calendar_scope(db,ctx)
    last=ctx["last"]
    first_due=min(ctx["first"]+3*DAY,max(ROLLING_FROM,ctx["first"]+DAY))
    first=max(first_due,last-364*DAY)
    run=run_day if run_day is not None else last
    if type(run) is not date or not first<=run<=last:
        raise HTTPException(422,"核对日超出本版可查范围。")
    rows=_ledger(db,ctx,first,last,run=run)
    by_point={}
    run_days=set()
    for record in rows:
        day,k=record[:2]
        _check(first<=day<=last and k in RECORDED)
        run_days.add(day)
        if day==run:
            _check(k not in by_point)
            by_point[k]=record
    versions={ctx["release_id"]:ctx}
    items=[]
    points = LEGACY if run < ROLLING_FROM else CHECKPOINTS
    planned=planned_at(run)
    for k in sorted(set(points) | by_point.keys()):
        business=run-k*DAY
        if business<ctx["first"]:
            item=_blank(k,business,"outside")
        elif k not in by_point:
            status=("scheduled" if ctx["published"]<planned
                    else "no_revision" if run>=ROLLING_FROM else "pending")
            item=_blank(k,business,status)
        else:
            item=_checked_item(db,ctx,versions,k,business,by_point[k])
        items.append(item)
    return dict(store_id=ctx["store_id"],release_id=ctx["release_id"],stage="preview",
                release_kind="focus",timezone=PT.key,published_at=ctx["published"],
                child_count=len(focus.CHILDREN),parent_count=len(focus.PARENTS),
                run_day=run,last_day=last,first_day=first,run_days=sorted(run_days,reverse=True),items=items)


def read_business(db,ctx,report_date):
    """Show one business day's scheduled checks relative to this release only."""
    _calendar_scope(db,ctx)
    first,last=ctx["first"],ctx["last"]
    if type(report_date) is not date or not first<=report_date<=last:
        raise HTTPException(422,"业务日超出本版可查范围。")
    _check(report_date in ctx["batches"])
    by_point={}
    for row in _ledger(db,ctx,report_date+CHECKPOINTS[0]*DAY,
                       min(last,report_date+CHECKPOINTS[-1]*DAY),report=report_date):
        k=row[1]
        _check(k in RECORDED)
        # No choice between conflicting receipts, even when the amounts agree.
        by_point[k]=row if k not in by_point else None
    versions={ctx["release_id"]:ctx}
    items=[]
    for k in RECORDED:
        run=report_date+k*DAY
        points = LEGACY if min(last,run) < ROLLING_FROM else CHECKPOINTS
        if k not in points and k not in by_point:
            continue
        planned=planned_at(run)
        if k not in by_point:
            # Absence at publication is not evidence of a failed request.
            status=("scheduled" if planned>ctx["published"] else "no_revision" if run>=ROLLING_FROM else
                    "pending" if run==last else "no_record")
            item=_blank(k,report_date,status)
        elif by_point[k] is None:
            item=_blank(k,report_date,"unverified")
        else:
            item=_checked_item(db,ctx,versions,k,report_date,by_point[k])
        items.append(dict(item,run_day=run,planned_at=planned))
    return dict(store_id=ctx["store_id"],release_id=ctx["release_id"],stage="preview",
                release_kind="focus",timezone=PT.key,published_at=ctx["published"],
                child_count=len(focus.CHILDREN),parent_count=len(focus.PARENTS),
                report_date=report_date,last_day=last,first_day=first,items=items)


@router.get("/api/v2/sync/reviews")
def reviews(request:Request,store_id:str,release_id:int,run_day:date|None=None,report_date:date|None=None):
    params=request.query_params
    if (set(params)-{"store_id","release_id","run_day","report_date"} or len(params.multi_items())!=len(params)
            or run_day is not None and report_date is not None
            or params["release_id"]!=str(release_id) or params.get("run_day")!=(str(run_day) if run_day else None)
            or params.get("report_date")!=(str(report_date) if report_date else None)):
        raise HTTPException(422,"请核对店铺、版本和复核日期。")
    if not focus.independent() or store_id.lower()!=STORE or not focus.MIN_RELEASE<=release_id<=focus.MAX_RELEASE:
        raise HTTPException(403,"仅允许查看本店试点复核记录。")
    try:
        with connect() as db,db.transaction():
            db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
            ctx=current(db,store_id,release_id=release_id)
            _check(ctx["release_id"]==release_id)
            if report_date is not None:
                return response(read_business(db,ctx,report_date))
            return response(read(db,ctx,run_day))
    except InvalidEvidence as exc:
        if str(exc)=="store_not_authorized":
            raise HTTPException(403,"无法核实店铺授权。") from None
        if str(exc)=="focus_release_unavailable":
            raise HTTPException(409,"此版本已不可用，请查看最新版本。") from None
    except DatabaseError:
        pass
    raise HTTPException(503,"本版复核记录暂时无法核实。")


def _review_dates(db,ctx,child,first,last):
    """Discover relevant dates, never amounts, along this publication's ancestry.

    This is only an index. The selected day still requires the full source,
    membership and before/after proof in the same read-only transaction.
    """
    from v6_review_history import _HISTORY
    selected={d:b for d,b in ctx["batches"].items() if first<=d<=last}
    _check(len(selected)==(last-first).days+1)
    args=dict(days=list(selected),keys=list(selected.values()),children=[child],store=ctx["store_id"],
              sid=ctx["sid"],scope=ctx["scope_id"],release=ctx["release_id"],
              published=ctx["published"],signature=ctx["manifest_sha256"])
    dates,changed=set(),set()
    for day,_,_,_,k,_,_,_,covered,changes in db.execute(_HISTORY,args):
        # A manual change to a sibling cannot be a shortcut for this product.
        if not covered:
            continue
        _check(day in selected and k in (-1,0,*RECORDED) and covered==[child]
               and isinstance(changes,dict) and set(changes)<={child})
        dates.add(day)
        if child in changes:
            changed.add(day)
    return sorted(dates,reverse=True),max(changed,default=None)


# An index of changed dates, not proof of any value. Compare only the
# selected child on successive published days of the rolling window.
# Older releases may have no observation at all for the same business day.
_CHANGE_COLUMNS=COLUMNS
_ROLLING_INDEX=f"""
    WITH RECURSIVE chain(id,prev,stamp,tail) AS (
        SELECT release_id,previous_id,published_at,last_day FROM v6.focus_manifest
        WHERE release_id=%(version)s AND published_at=%(cut)s AND manifest_sha256=%(sha)s
          AND store_id=%(store)s AND sid=%(sid)s AND scope_id=%(scope)s
        UNION ALL
        SELECT m.release_id,m.previous_id,m.published_at,m.last_day
        FROM chain c JOIN v6.focus_manifest m ON m.release_id=c.prev
        WHERE m.release_id<c.id AND m.published_at<=c.stamp AND m.last_day<=c.tail
          AND m.last_day>=%(first)s AND m.store_id=%(store)s AND m.sid=%(sid)s
          AND m.scope_id=%(scope)s AND m.effective_day=%(effective)s AND m.first_day=%(anchor)s
          AND m.legacy_release_id=%(legacy)s
    ), candidates AS MATERIALIZED (
        SELECT c.id,c.prev,c.stamp,c.tail-i AS day,m.batches->>(c.tail-i)::text AS bid
        FROM chain c JOIN v6.focus_manifest m ON m.release_id=c.id
        CROSS JOIN generate_series(0,2) AS i
        WHERE c.tail-i BETWEEN %(first)s AND %(last)s
    ), seen AS MATERIALIZED (
        SELECT z.*,i.parent_asin,{','.join('i.'+k for k in _CHANGE_COLUMNS)}
        FROM candidates z JOIN v6.focus_origin o ON o.batch_id=z.bid AND o.store_id=%(store)s
            AND o.sid=%(sid)s AND o.scope_id=%(scope)s AND o.report_date=z.day
            AND o.receipt_id=z.bid AND o.verified_at<=z.stamp
        JOIN v6.focus_item i ON i.fact_key=o.fact_key AND i.child_asin=%(child)s
    )
    SELECT DISTINCT a.day FROM seen a JOIN seen b ON b.id=a.prev AND b.day=a.day
    WHERE a.bid<>b.bid AND a.parent_asin=b.parent_asin
      AND NOT EXISTS(SELECT FROM v6.focus_recheck r
          WHERE r.store_id=%(store)s AND r.scope_id=%(scope)s AND r.sid=%(sid)s
            AND r.report_date=a.day AND r.release_id=a.id AND r.prior_release_id=b.id
            AND r.batch_id=a.bid AND r.prior_batch_id=b.bid)
      AND ROW({','.join('a.'+k for k in _CHANGE_COLUMNS)})
          IS DISTINCT FROM ROW({','.join('b.'+k for k in _CHANGE_COLUMNS)})
    ORDER BY a.day DESC
"""


def _rolling_dates(db,ctx,child,first,last):
    begin=max(first,ctx["effective_day"])
    if last<begin:
        return []
    args=dict(store=ctx["store_id"],sid=ctx["sid"],scope=ctx["scope_id"],child=child,
              version=ctx["release_id"],cut=ctx["published"],sha=ctx["manifest_sha256"],
              first=begin,last=last,effective=ctx["effective_day"],anchor=ctx["first"],legacy=ctx["legacy_release_id"])
    result=[d for d, in db.execute(_ROLLING_INDEX,args)]
    _check(result==sorted(set(result),reverse=True) and all(type(d) is date and begin<=d<=last for d in result))
    return result


def _rolling_day(db,ctx,child,day,hints):
    from v6_product_rolling_trail import read as rolling
    if day<ctx["effective_day"]:
        return dict(status="empty",items=[])
    data=rolling(db,ctx,day,child)
    _check(data["status"] in ("ready","empty","unverified") and isinstance(data["items"],list)
           and (data["status"]=="ready")==bool(data["items"]))
    if data["status"]!="unverified" and (day in hints)!=bool(data["items"]):
        return dict(status="unverified",items=[])
    return data


@router.get("/api/v2/sync/product-reviews")
def product_reviews(request:Request,store_id:str,release_id:int,child_asin:str,
                    start_date:date,end_date:date,report_date:date|None=None):
    """Single child history, independently available to read-only PC users."""
    p=request.query_params
    expected=dict(store_id=store_id,release_id=str(release_id),child_asin=child_asin,
                  start_date=str(start_date),end_date=str(end_date))
    if report_date is not None:
        expected["report_date"]=str(report_date)
    if (dict(p)!=expected or len(p.multi_items())!=len(expected) or not 0<=(end_date-start_date).days<366
            or report_date is not None and not start_date<=report_date<=end_date):
        raise HTTPException(422,"请核对商品和美西业务日。")
    if (not focus.independent() or store_id.lower()!=STORE or child_asin not in focus.CHILDREN
            or not focus.MIN_RELEASE<=release_id<=focus.MAX_RELEASE):
        raise HTTPException(403,"仅允许查看本店试点子体的复核记录。")
    from v6_product_review_trail import read as trail
    try:
        with connect() as db,db.transaction():
            db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
            ctx=current(db,store_id,release_id=release_id)
            _verified(ctx)
            _check(db.info.dbname==DATABASE and ctx["store_id"].lower()==STORE
                   and ctx["release_id"]==release_id and bound(db)[:2]==(ctx["store_id"],ctx["sid"])
                   and ctx["scope_id"]==focus.data_scope(ctx["sid"]))
            if not ctx["first"]<=start_date<=end_date<=ctx["last"]:
                raise HTTPException(409,"该范围不在当前商品版本内。")
            index,latest=_review_dates(db,ctx,child_asin,start_date,end_date)
            roll_index=[]
            available=ctx.get("effective_day") is not None
            if available:
                try:
                    with db.transaction():
                        roll_index=_rolling_dates(db,ctx,child_asin,start_date,end_date)
                except (DatabaseError,InvalidEvidence,TypeError,ValueError,KeyError):
                    available=False
            # Prefer a confirmed correction, then the most recent rolling
            # change. An explicit business date always wins.
            day=report_date or latest or next(iter(roll_index or index),end_date)
            record=trail(db,ctx,day,child_asin)
            status,items=record["status"],record["items"]
            _check(status in ("ready","empty","unverified") and isinstance(items,list)
                   and (status=="ready")==bool(items))
            if (status=="ready" and day not in index) or (status=="empty" and day in index):
                status,items="unverified",[]
            recent=dict(status="unverified",items=[])
            if available:
                try:
                    with db.transaction():
                        recent=_rolling_day(db,ctx,child_asin,day,roll_index)
                except (DatabaseError,InvalidEvidence,TypeError,ValueError,KeyError):
                    pass
            return response(dict(store_id=ctx["store_id"],release_id=release_id,stage="preview",
                release_kind="focus",timezone=PT.key,currency="USD",published_at=ctx["published"],
                child_asin=child_asin,start_date=start_date,end_date=end_date,report_date=day,
                review_dates=index,status=status,items=items,rolling_dates=roll_index,rolling=recent))
    except InvalidEvidence as exc:
        if str(exc)=="store_not_authorized":
            raise HTTPException(403,"无法核实店铺授权。") from None
        if str(exc)=="focus_release_unavailable":
            raise HTTPException(409,"此版本已不可用，请查看最新版本。") from None
    except DatabaseError:
        pass
    raise HTTPException(503,"暂时无法核实该款复核记录。")
