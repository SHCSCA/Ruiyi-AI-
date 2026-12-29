"""One metric and membership path for the overview, day ledger, matrix and CSV."""
import csv
import io
from datetime import timedelta
from decimal import Decimal

from fastapi import APIRouter,HTTPException,Request
from fastapi.responses import Response
from v6_data_routes import response
from v6_metrics import PT
from v6_store import canonical,digest
from v6_traffic_fields import quotient
from w4_access import scope,snapshot
from w4_filters import COMMON,check,period,invalid,days
from w4_facts import CATEGORIES,KEYS,RATES,Facts,labels,metrics
import w8_keywords

router=APIRouter(prefix="/api/v2")
DAY=timedelta(days=1)
HEADERS=("销售额","广告花费","广告销售额","订单","销量","曝光","点击","广告订单","广告销量","自然订单",
         "Sessions","Page Views","ACOS%","TACOS%","ROAS","CTR%","CPC","广告转化率%","订单转化率%",
         "销量转化率%","自然占比%","FBA可售","可售天数")


def _cells(row):
    return [row.get(k) for k in KEYS]


def csv_file(name,header,rows):
    buffer=io.StringIO(newline="")
    writer=csv.writer(buffer)
    writer.writerow(header)
    for row in rows:
        writer.writerow([("'"+v if isinstance(v,str) and v.lstrip().startswith(("=","+","-","@")) else v)
                         for v in row])
    return Response(buffer.getvalue().encode("utf-8-sig"),media_type="text/csv",
                    headers={"Content-Disposition":f'attachment; filename="{name}.csv"'})


def _series(first,end,granularity):
    buckets={}
    for d in days(first,end):
        period=(d if granularity=="day" else d-timedelta(days=d.weekday()) if granularity=="week"
                else d.replace(day=1))
        buckets.setdefault(period,[d,d])[1]=d
    return list(buckets.values())


def previous(first,end,base):
    size=(end-first).days+1
    return first-(size if base=="t2" else 7)*DAY,first-DAY


def baseline(facts,first,end,base):
    a,b=previous(first,end,base)
    data=facts.aggregate(a,b)
    if base=="avg7":
        count=Decimal((end-first).days+1)
        for k in KEYS:
            if k not in RATES and data[k] is not None and k not in ("stock","dos"):
                data[k]=Decimal(data[k])*count/7
        data["stock"]=data["dos"]=None
    return data


def change(current,base):
    return {k:quotient(Decimal(current[k])-Decimal(base[k]),base[k],100)
            if current[k] is not None and base[k] is not None else None for k in KEYS}


def _result(request,access,facts,kind):
    q=request.query_params
    # Bind scope and editable classifications as well as the immutable daily manifest.
    signature=digest(canonical([kind,access.principal.username,access.auth_version,sorted(access.parents),
        facts.ctx["manifest_sha256"],facts.ctx["release_id"],facts.ctx.get("data_version"),
        facts.ctx.get("scope_version"),facts.parents,
        sorted((k,v[1]) for k,v in facts.saved.items()),facts.rule_version,
        sorted((str(day),p,list(proof[:3])) for (p,day),proof in facts.proofs.items()),
        sorted((k,v) for k,v in q.items() if k not in ("export","page","query_id","release_id","page_size"))]))
    page=int(q.get("page",1))
    if ("query_id" in q or page>1 or "export" in q) and q.get("query_id")!=signature:
        raise HTTPException(409,"筛选、授权或数据已变化，请先重新查询。")
    return dict(release_id=facts.ctx["release_id"],query_id=signature,
                start_date=facts.first,end_date=facts.end,page=page,page_size=int(q.get("page_size",20)),
                summary=facts.aggregate(facts.first,facts.end),total=0,items=[])


def _page(data,items):
    size=data["page_size"]
    start=(data["page"]-1)*size
    data.update(items=items[start:start+size],total=len(items))
    return response(data)


@router.get("/operations/context")
def context(request:Request):
    check(request,{"release_id"})
    with snapshot(request,"overview:read") as (db,ctx,access):
        now=db.execute("SELECT clock_timestamp()").fetchone()[0].astimezone(PT)
        types=[]
        if access.permissions & {"ads:read","terms:read"}:
            # Today's projection is SP-only. Avoid materializing JSON for every campaign-day.
            typed=db.execute("""SELECT EXISTS(SELECT 1 FROM pg_catalog.pg_attribute
                WHERE attrelid='w5.dm_campaign_daily'::regclass AND attname='ad_type' AND NOT attisdropped)""").fetchone()[0]
            select="DISTINCT c.ad_type" if typed else "'SP'::text"
            tail="AND c.ad_type IN ('SP','SB','SBV','SD') ORDER BY 1" if typed else "LIMIT 1"
            types=[v for v, in db.execute(f"""SELECT {select}
                FROM w5.publish_day d JOIN w5.dm_campaign_daily c
                USING(store_id,sid,marketplace,pacific_date,batch_id)
                WHERE d.store_id=%s AND d.release_id=%s AND d.domain='ads'
                  AND d.pacific_date BETWEEN %s AND %s {tail}""",
                (ctx["store_id"],ctx["release_id"],ctx["first"],ctx["last"]))]
        return response(dict(store_id=ctx["store_id"],first_day=ctx["first"],last_day=ctx["last"],
                     release_id=ctx["release_id"],closed_through=ctx["closed_through"],
                     server_time=now,today=now.date(),published_at=ctx["published"],ad_types=types))


def _year(day):
    try:
        return day.replace(year=day.year-1)
    except ValueError:
        return None


@router.get("/overview/trend")
def trend(request:Request):
    q=check(request,(COMMON-{"export"})|{"compare_mode","include_today"})
    if q.get("compare_mode","metric") not in ("time","metric") or q.get("include_today","0") not in ("0","1"):
        invalid()
    with snapshot(request,"overview:read") as (db,ctx,access):
        a,b=period(q,ctx)
        if q.get("include_today","0")=="0":
            b=min(b,ctx["closed_through"])
        if b<a:
            return response(dict(release_id=ctx["release_id"],summary=metrics([]),items=[],total=0,
                previous=metrics([]),year_ago=metrics([]),alerts={},categories=[],highlights=[]))
        length=b-a+DAY
        before=(a-length,b-length)
        year=(_year(a),_year(b))
        valid=all(year) and year[1]-year[0]==b-a
        facts=Facts(db,ctx,access,q,a,b,[before,*([year] if valid else [])],"trend")
        data=_result(request,access,facts,"trend")
        data["rank_moves"]=w8_keywords.moves(db,ctx,access,facts.groups)
        items=[dict(day=d,previous_day=d-length,metrics=facts.aggregate(d,d),
                    previous=facts.aggregate(d-length,d-length),rolling=d>ctx["last"]-3*DAY)
               for d in days(a,b)] if facts.children else []
        categories=sorted({facts.parents[p][0] for p in facts.groups})
        highlights=[dict(facts.item(p,c),alert=alert) for p,c,alert in facts.highlights]
        data.update(total=len(items),items=items,alerts=facts.alerts,previous=facts.aggregate(*before),
            year_ago=facts.aggregate(*year) if valid else metrics([]),highlights=highlights[:3],
            categories=[dict(category=c,metrics=facts.aggregate(a,b,category=c)) for c in categories])
        return response(data)


@router.get("/daily/summary")
def ledger(request:Request):
    q=check(request,COMMON|{"granularity","compare_base"})
    gran,base=q.get("granularity","day"),q.get("compare_base","t2")
    if gran not in ("day","week","month") or base not in ("t2","avg7"):
        invalid()
    with snapshot(request,"overview:read") as (db,ctx,access):
        a,b=period(q,ctx)
        spans=_series(a,b,gran)
        start=min(previous(first,last,base)[0] for first,last in spans)
        facts=Facts(db,ctx,access,q,a,b,[(max(ctx["first"],start),a-DAY)],"daily")
        data=_result(request,access,facts,"daily")
        items=[]
        if "export" not in q and facts.children:
            start=(data["page"]-1)*data["page_size"]
            data["total"]=len(spans)
            spans=list(reversed(spans))[start:start+data["page_size"]]
        else:
            spans=list(reversed(spans))
        for first,last in spans if facts.children else []:
            main=facts.aggregate(first,last)
            reference=baseline(facts,first,last,base)
            left,right=previous(first,last,base)
            items.append(dict(start_date=first,end_date=last,metrics=main,baseline=reference,
                              compare_start=left,compare_end=right,delta=change(main,reference)))
        if "export" in q:
            head=["美西起始日","美西截止日",*HEADERS,"基准起始日","基准截止日",
                  *["基准"+h for h in HEADERS],*["变化率% "+h for h in HEADERS],"范围提示"]
            return csv_file("daily",head,([i["start_date"],i["end_date"],*_cells(i["metrics"]),
                 i["compare_start"],i["compare_end"],*_cells(i["baseline"]),*_cells(i["delta"]),
                 i["metrics"]["reason"]] for i in items))
        data["items"]=items
        return response(data)


def matrix_items(facts,view,sort,order):
    items=[]
    for p,children in facts.groups.items():
        rows=[facts.item(p,c) for c in children]
        if view=="parent":
            items.append(dict(facts.item(p),children=rows))
        else:
            items.extend(rows)
    items.sort(key=lambda x:(x["parent_asin"],x["child_asin"] or ""))
    if sort=="asin":
        items.sort(key=lambda x:x["child_asin"] or x["parent_asin"],reverse=order=="desc")
    else:
        items.sort(key=lambda x:x["metrics"][sort] or 0,reverse=order=="desc")
        items.sort(key=lambda x:x["metrics"][sort] is None)
    return items


@router.get("/matrix")
def matrix(request:Request):
    q=check(request,COMMON|{"view"})
    view,sort,order=q.get("view","parent"),q.get("sort_by","spend"),q.get("order","desc")
    if view not in ("parent","child") or sort not in (*KEYS,"asin"):
        invalid()
    with snapshot(request,"matrix:read") as (db,ctx,access):
        a,b=period(q,ctx)
        facts=Facts(db,ctx,access,q,a,b,[])
        data=_result(request,access,facts,"matrix")
        items=facts.page if getattr(facts,"page",None) is not None else matrix_items(facts,view,sort,order)
        if "export" not in q and db is not None:
            w8_keywords.annotate(db,ctx,access,items)
        if "export" in q:
            rows=[]
            for root in items:
                for item in [root,*root.get("children",[])]:
                    kind="子体" if item["child_asin"] else "所选子体小计" if item["subtotal"] else "父体"
                    rows.append([a,b,kind,item["parent_asin"],item["child_asin"],CATEGORIES[item["category"]],
                                 item["title"],item["target_acos"],*_cells(item["metrics"]),item["metrics"]["reason"]])
            return csv_file("matrix",["开始日","截止日","层级","父 ASIN","子 ASIN","品类","商品","目标 ACOS%",
                                        *HEADERS,"范围提示"],rows)
        if getattr(facts,"page",None) is not None:
            data.update(items=items,total=facts.page_count)
            return response(data)
        return _page(data,items)


@router.get("/entities")
def entities(request:Request):
    kind=request.query_params.get("kind","product")
    if kind in ("campaign","group"):
        import w4_ads
        scope(request,"ads:read")
        return w4_ads.entities(request)
    q=check(request,COMMON|{"kind"})
    if kind not in ("product","category") or "export" in q:
        invalid()
    with snapshot(request,"matrix:read") as (db,ctx,access):
        if kind=="category":
            term=q.get("q","").casefold()
            categories={k for k,rev in labels(db,ctx,access,{}).values()}
            result=[dict(id=k,label=v) for k,v in CATEGORIES.items() if k in categories
                    and (term in v or term in k)]
        else:
            a,b=period(q,ctx) if "start_date" in q else (ctx["closed_through"],ctx["closed_through"])
            facts=Facts(db,ctx,access,q,a,b,[],"entities")
            result=[]
            for parent,children in facts.groups.items():
                if len(result)>=20:
                    break
                for asin in [None,*children]:
                    if len(result)>=20:
                        break
                    item=facts.item(parent,asin)
                    result.append(dict(id=asin or parent,label=item["title"] or (asin or parent),
                        parent_asin=parent,child_asin=asin,finish=item["finish"],asin=asin or parent,
                        spend=item["metrics"]["spend"]))
        total=len(result) if kind=="category" else facts.entity_total
        return response(dict(items=result[:20],total=total,page_size=20,release_id=ctx["release_id"]))
