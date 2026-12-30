"""Administrative lists and previews. Every request revalidates the session in its read snapshot."""
from contextlib import contextmanager
from datetime import date,datetime,timedelta,timezone
import re

from fastapi import APIRouter,HTTPException,Request
from psycopg import Error as DatabaseError
from starlette.concurrency import run_in_threadpool

import w3_identity as identity
from w3_auth import json_body
from w3_policy import RBAC,MANAGE
from w4_access import authorize,deny
from w5_directory import CATEGORIES,labels,members,roster
from w5_runtime import pool,web,head,confirm_current
import w6_rbac_edit

router=APIRouter(prefix=RBAC.rstrip("/"))
router.include_router(w6_rbac_edit.router)
CST=timezone(timedelta(hours=8))
STORE=identity.STORE


@contextmanager
def _read(request):
    try:
        with pool("auth").connection() as db,db.transaction():
            db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
            access=authorize(db,request,MANAGE)
            if not access.allows(MANAGE,admin=True):
                deny(MANAGE)
            yield db
    except DatabaseError:
        raise HTTPException(503,"权限服务暂时不可用。") from None


def _check(request,permitted=()):
    q=request.query_params
    if not set(q)<=set(permitted) or len(q)!=len(q.multi_items()):
        raise HTTPException(422,"请检查筛选条件。")
    return q


def _page(request,*filters):
    q=_check(request,{"page","page_size",*filters})
    page,size=q.get("page","1"),q.get("page_size","20")
    if (not re.fullmatch("[1-9][0-9]{0,5}",page)
            or not re.fullmatch("[1-9][0-9]?|100",size)):
        raise HTTPException(422,"请检查页码和每页条数。")
    return q,dict(page=int(page),page_size=int(size))


def _search(q,key="q"):
    value=q.get(key,"").strip()
    if len(value)>128 or "\x00" in value:
        raise HTTPException(422,"请缩短筛选关键词。")
    return value


def _window(page):
    size=page["page_size"]
    return (page["page"]-1)*size,size


@router.get("/parents")
def parents(request:Request):
    q,page=_page(request,"q","category","selected")
    search=_search(q).casefold()
    access=request.state.access
    if not access.allows(MANAGE,admin=True):
        deny(MANAGE)
    category=q.get("category","")
    selected=q.get("selected")
    if category and category not in CATEGORIES:
        raise HTTPException(422,"请选择有效品类。")
    if selected is not None:
        chosen=[] if selected=="-" else selected.split(".")
        if (len(chosen)!=len(set(chosen)) or not set(chosen)<=access.parents):
            raise HTTPException(422,"请重新核对已选产品。")
    start,size=_window(page)
    with web() as db:
        ctx=head(db,access)
        confirm_current(db,access)
        cats=labels(db,ctx,access,{})
        allowed=set(cats) if selected is None else set(chosen)
        candidates=[p for p,(code,_) in cats.items() if p in allowed and (not category or category==code)]
        # Resolve selections before paging. Limit title lookup to the displayed families
        # unless the search also needs to find matches in child product names.
        meta={p for p in candidates if search in f"{p} {cats[p][0]} {CATEGORIES[cats[p][0]]}".casefold()}
        lookup=candidates if search else candidates[start:start+size]
        titles=dict(db.execute("""
             SELECT DISTINCT ON (d.parent_asin) d.parent_asin,left(d.title,280)
             FROM w5.dm_child_daily d
             JOIN w5.publish_day h USING(store_id,sid,marketplace,pacific_date,batch_id)
             WHERE h.store_id=%s AND h.release_id=%s AND h.domain='product'
               AND d.pacific_date=%s AND d.title IS NOT NULL
               AND d.parent_asin=ANY(%s::text[])
               AND (d.parent_asin=ANY(%s::text[]) OR strpos(lower(left(d.title,280)),%s)>0)
             ORDER BY d.parent_asin,(strpos(lower(left(d.title,280)),%s)>0) DESC,d.child_asin""",
             (STORE,ctx.get("base_id",ctx["release_id"]),ctx["last"],lookup,
              sorted(meta.intersection(lookup)),search,search)))
    matched=[p for p in candidates if p in meta or p in titles]
    items=[dict(parent_asin=p,category=cats[p][0],title=titles.get(p,""),
                child_count=len(members(access,p))) for p in matched[start:start+size]]
    return dict(**page,total=len(matched),items=items,
                categories=[dict(code=k,label=v,count=sum(code==k for code,_ in cats.values()))
                            for k,v in CATEGORIES.items()])


def _directory(db):
    _,members=roster(db,STORE)
    mapping={p:"unclassified" for p,_ in members}
    mapping.update(db.execute("""SELECT parent_asin,coalesce(category,'unclassified')
            FROM v6.dim_parent_categories WHERE store_id=%s AND parent_asin=ANY(%s::text[])""",
            (STORE,list(mapping))))
    return mapping


def describe_user(db,item,mapping=None):
    mapping=_directory(db) if mapping is None else mapping
    mode=item["scope_mode"]
    keys=set(item["scope_keys"])
    visible=sorted(p for p,cat in mapping.items() if mode=="ALL_PILOT"
                   or (mode=="CATEGORY" and cat in keys) or (mode=="CUSTOM_ASIN" and p in keys))
    item.update(parents=visible,parent_count=len(visible))
    return item


def _preview(request,doc):
    if set(doc)!={"scope_mode","scope_keys"}:
        raise HTTPException(422,"请指定范围类型和对应清单。")
    w6_rbac_edit.check_scope(doc)
    with _read(request) as db:
        mapping=_directory(db)
        if doc["scope_mode"]=="CUSTOM_ASIN" and not set(doc["scope_keys"])<=mapping.keys():
            raise HTTPException(422,"只能选择当前试点父体。")
        item=describe_user(db,doc,mapping)
        return dict(parents=item["parents"],parent_count=item["parent_count"])


@router.post("/users/preview")
async def preview(request:Request):
    _check(request)
    return await run_in_threadpool(_preview,request,await json_body(request,65536))


@router.get("/users")
def users(request:Request):
    q,page=_page(request,"q")
    search=_search(q)
    where=""" FROM w3.rbac_user_safe u WHERE u.store_id=%s
             AND strpos(lower(u.username||' '||u.display_name||' '||u.role),lower(%s))>0"""
    with _read(request) as db:
        total=db.execute("SELECT count(*)"+where,(STORE,search)).fetchone()[0]
        admins=db.execute("""SELECT count(*) FROM w3.rbac_user_safe
          WHERE store_id=%s AND role='admin' AND active AND scope_mode='ALL_PILOT'""",(STORE,)).fetchone()[0]
        records=db.execute("""SELECT to_jsonb(u),
                (SELECT max(s.issued_at) FROM w3.sys_session s
                 WHERE s.username=u.username AND s.store_id=u.store_id)"""+where+
                " ORDER BY active DESC,username OFFSET %s LIMIT %s",(STORE,search,*_window(page)))
        mapping=_directory(db)
        items=[describe_user(db,dict(user,last_login=last),mapping) for user,last in records]
    return dict(**page,items=items,total=total,admin_count=admins)


@router.get("/roles")
def roles(request:Request):
    _check(request)
    with _read(request) as db:
        items=[r[0] for r in db.execute("""SELECT to_jsonb(v) FROM w3.rbac_role_safe v
                   ORDER BY v.builtin DESC,v.code""")]
        permissions=[dict(code=code,label=label,admin_only=code in identity.ADMIN_ONLY)
                     for code,label in db.execute("SELECT code,label FROM w3.sys_permission ORDER BY code")
                     if code in identity.PERMISSIONS]
    return dict(items=items,permissions=permissions)


def _period(q,key):
    if not q.get(key):
        return None
    try:
        day=date.fromisoformat(q[key])
        if not 2000<=day.year<=9998 or day.isoformat()!=q[key]:
            raise ValueError()
        return datetime.combine(day,datetime.min.time(),CST)
    except ValueError:
        raise HTTPException(422,"日期格式须为 YYYY-MM-DD。") from None


@router.get("/audit-logs")
def logs(request:Request):
    q,page=_page(request,"actor","target","outcome","start_date","end_date")
    clauses=["store_id=%s"]
    args=[STORE]
    for key in ("actor","target"):
        value=_search(q,key)
        if value:
            clauses.append(f"strpos(lower({key}),lower(%s))>0")
            args.append(value)
    if q.get("outcome"):
        if not re.fullmatch("[1-5][0-9]{2}",q["outcome"]):
            raise HTTPException(422,"请指定有效的响应状态码。")
        clauses.append("outcome=%s")
        args.append(int(q["outcome"]))
    start,end=(_period(q,key) for key in ("start_date","end_date"))
    if start and end and start>end:
        raise HTTPException(422,"开始日期须不晚于结束日期。")
    if start:
        clauses.append("created_at>=%s")
        args.append(start)
    if end:
        clauses.append("created_at<%s")
        args.append(end+timedelta(days=1))
    sql=" FROM w3.rbac_audit_safe WHERE "+" AND ".join(clauses)
    with _read(request) as db:
        count=db.execute("SELECT count(*)"+sql,args).fetchone()[0]
        rows=db.execute("""SELECT id,actor,target,action,permission,outcome,reason,
                     request_id,before_state,after_state,created_at"""+sql+
                    " ORDER BY created_at DESC,id DESC OFFSET %s LIMIT %s",[*args,*_window(page)])
        fields="id actor target action permission outcome reason request_id before after created_at".split()
        items=[dict(zip(fields,row,strict=True)) for row in rows]
    return dict(**page,total=count,items=items)
