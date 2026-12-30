"""No provider operations in the HTTP process."""
from datetime import date,datetime,timedelta
from uuid import UUID
import os
import re

from fastapi import APIRouter,Request
from starlette.concurrency import run_in_threadpool
from w3_auth import json_body
from m1_db import ADMIN,READ,guard,session
from m2_common import STORE,KINDS,STATUS,REASONS,at,day,rows,one
import m2_admin as admin

ROOT="/api/v2/admin/alerts/notifications/"
router=APIRouter(prefix=ROOT.rstrip("/"),include_in_schema=False)
GROUPS={
    "waiting":["queued","leased","deferred","retry_wait","dispatching","bundled"],
    "accepted":["accepted"],"cancelled":["cancelled","suppressed"],"failed":["failed"],
    "unknown":["unknown"],"confirmed":["confirmed"]
}
FIELDS="""SELECT j.id,j.kind,j.created_at,j.public_id,j.reason,j.status,j.attempt,r.label
    FROM alerting.notify_job j JOIN alerting.notify_route r USING(store_id,epoch,target)
    WHERE j.store_id=%s"""


def check():
    guard(os.getenv("RUIYI_M2_ENABLED")=="1",404,"通知功能尚未开启。")


async def mutate(request,fn,limit=8192):
    check()
    body=await json_body(request,limit)
    def run():
        with session(request,ADMIN,write=True) as s:
            return fn(s,body)
    return await run_in_threadpool(run)


@router.get("/channel")
def channel(request:Request):
    check()
    with session(request,ADMIN) as s:
        return admin.view(s)


@router.put("/channel")
async def save(request:Request):
    return await mutate(request,admin.save)


@router.get("/routes")
def routes(request:Request):
    check()
    with session(request,ADMIN) as s:
        return admin.routes(s)


@router.put("/routes")
async def update_routes(request:Request):
    return await mutate(request,admin.update_routes,262144)


@router.post("/test",status_code=202)
async def test_message(request:Request):
    return await mutate(request,admin.test_message)


def status(item):
    return dict(status=STATUS.get(item["status"],"待核对"),reason=REASONS.get(item["reason"],"请核对发送记录"))


def safe(row):
    return dict(id=str(row["id"]),kind=KINDS[row["kind"]],created_at=row["created_at"].isoformat(),
                target=row["label"],summary={"brief":"预警中心每日摘要","test":"本人单聊连通确认",
                "p0":"紧急事项待处理","digest":"免打扰期间的紧急事项"}[row["kind"]],**status(row))


def parse_date(raw):
    guard(re.fullmatch("[0-9]{4}-[0-9]{2}-[0-9]{2}",raw))
    try:
        d=date.fromisoformat(raw)
        guard(2000<=d.year<=2100)
        return d
    except ValueError:
        guard(False)


@router.get("/ledger")
def ledger(request:Request):
    check()
    with session(request,ADMIN) as s:
        q=request.query_params
        end=parse_date(q.get("to",str(day(s.now))))
        start=parse_date(q.get("from",str(end-timedelta(days=6))))
        guard(0<=(end-start).days<31,422,"单次最多查看 31 天。")
        limit=q.get("limit","20")
        guard(limit in ("20","50"))
        args=[STORE,at(start,"00:00"),at(end+timedelta(days=1),"00:00")]
        query=FIELDS+" AND j.created_at>=%s AND j.created_at<%s"
        if "kind" in q:
            guard(q["kind"] in KINDS)
            query+=" AND j.kind=%s"
            args.append(q["kind"])
        if "status" in q:
            guard(q["status"] in GROUPS)
            query+=" AND j.status=ANY(%s::text[])"
            args.append(GROUPS[q["status"]])
        if "cursor" in q:
            guard(len(q["cursor"])<=96)
            try:
                text,key=q["cursor"].split("|")
                stamp=datetime.fromisoformat(text)
                uid=UUID(key)
                guard(stamp.tzinfo is not None and args[1]<=stamp<args[2] and str(uid)==key)
            except (ValueError,OverflowError):
                guard(False)
            query+=" AND (j.created_at,j.id)<(%s,%s)"
            args.extend([stamp,uid])
        result=rows(s.db,query+" ORDER BY j.created_at DESC,j.id DESC LIMIT %s",args+[int(limit)+1])
        items=list(map(safe,result[:int(limit)]))
        cursor=items[-1]["created_at"]+"|"+items[-1]["id"] if len(result)>int(limit) else None
        return dict(items=items,next_cursor=cursor)


@router.get("/ledger/{key}")
def detail(request:Request,key:UUID):
    check()
    with session(request,ADMIN) as s:
        item=one(s.db,FIELDS+" AND j.id=%s",(STORE,key))
        guard(item,404,"这条记录暂不可查看。")
        public=None
        if READ in s.caps and item["public_id"]:
            # The original RLS filters both category and the full set of parents.
            current=s.db.execute("""SELECT public_id FROM alerting.incident WHERE store_id=%s
                AND public_id=%s AND admitted AND verdict<>'waiting'""",(STORE,item["public_id"])).fetchone()
            if current:
                public=current[0]
        history=rows(s.db,"""SELECT at,status,reason,attempt FROM alerting.notify_event
            WHERE store_id=%s AND job_id=%s ORDER BY seq""",(STORE,key))
        return dict(**safe(item),public_id=public,
                    events=[dict(at=x["at"].isoformat(),attempt=x["attempt"],**status(x)) for x in history])
