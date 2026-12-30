"""Versioned alert-only administration. No access to provider settings or legacy role updates."""
from datetime import date
from decimal import Decimal
from psycopg.types.json import Jsonb

from m1_db import STORE, READ, HANDLE, ADMIN, guard, permit, unchanged
from m1_store import DEFAULTS, settings, plans


BOUNDS={"budget_pct":(1,100),"hours_left":(0,23),"cpc_mult":(1,100),"acos_pp":(0,1000),
        "impression_pct":(0,100),"impression_min":(1,10**9),"waste_spend":(0.01,1000000),
        "growth_orders":(1,100000),"grace":(0,1440),"confirmations":(2,4)}
OVERRIDE={"budget_pct","cpc_mult","acos_pp","impression_pct","waste_spend","growth_orders"}


def numeric(value,low,high,*,integer=False):
    guard(type(value) in (int,float,Decimal))
    amount=Decimal(str(value))
    guard(amount.is_finite() and Decimal(str(low))<=amount<=Decimal(str(high))
          and amount==amount.quantize(Decimal("1" if integer else ".01")),422,"请检查数值范围与小数位。")
    return int(amount) if integer else float(amount)


def exact_date(raw,optional=False):
    if optional and raw is None:
        return None
    try:
        parsed=date.fromisoformat(raw)
    except (ValueError,TypeError):
        guard(False,422,"请选择有效日期。")
    guard(parsed.isoformat()==raw)
    return raw


def clean_rules(values,patch=False):
    guard(isinstance(values,dict))
    guard((bool(values) and values.keys()<=OVERRIDE) if patch else values.keys()==DEFAULTS.keys())
    out={}
    for key,value in values.items():
        if key in BOUNDS:
            out[key]=numeric(value,*BOUNDS[key],integer=key in
                         ("hours_left","impression_min","growth_orders","grace","confirmations"))
        elif key=="rank_scope":
            guard(value in ("both","organic"))
            out[key]=value
        else:
            guard(type(value) is bool)
            out[key]=value
    return out


def validate(s,doc,base):
    guard(doc.keys()=={"revision","rules","overrides"} and type(doc["revision"]) is int)
    unchanged(doc["revision"]==base["revision"])
    rules=clean_rules(doc["rules"])
    guard(isinstance(doc["overrides"],list) and len(doc["overrides"])<=len(s.access.parents))
    selected={}
    for row in doc["overrides"]:
        guard(isinstance(row,dict) and row.keys()=={"parent_asin","start_date","end_date","patch","reason"})
        p=row["parent_asin"]
        permit(isinstance(p,str) and p in s.access.parents)
        guard(p not in selected and isinstance(row["reason"],str) and 0<len(row["reason"].strip())<=300)
        first=exact_date(row["start_date"])
        last=exact_date(row["end_date"],True)
        guard(not last or first<=last,422,"结束日期不能早于开始日期。")
        selected[p]=dict(row,patch=clean_rules(row["patch"],True))
    return dict(base,rules=rules,overrides=[selected[k] for k in sorted(selected)])


def save_rules(s,doc):
    current=settings(s.db)
    draft=validate(s,doc,current)
    if current==draft:
        return current
    revision=current["revision"]+1
    rows=[("",draft["rules"])]+[(r["parent_asin"],r) for r in draft["overrides"]]
    with s.db.cursor() as cur:
        cur.executemany("""INSERT INTO alerting.rule_revision(store_id,revision,parent_asin,config,actor)
                VALUES(%s,%s,%s,%s,%s)""",[(STORE,revision,p,Jsonb(rule),s.actor) for p,rule in rows])
    return settings(s.db)


def preview(s,doc):
    from m1_eval import backtest
    days=doc.pop("days",None)
    guard(type(days) is int and days in (7,30))
    current=settings(s.db)
    draft=validate(s,doc,current)
    book=plans(s.db)
    before=backtest(s.db,s.now,days,current,book)
    after=backtest(s.db,s.now,days,draft,book)
    return dict(before=before,after=after)


def capabilities(s):
    rows=s.db.execute("""SELECT role_code,max(revision),array_agg(capability ORDER BY capability)
          FILTER(WHERE enabled) FROM alerting.role_capability WHERE store_id=%s GROUP BY role_code
          ORDER BY role_code""",(STORE,))
    return dict(items=[dict(role_code=k,revision=v,capabilities=c or []) for k,v,c in rows])


def save_capabilities(s,doc):
    guard(doc.keys()=={"role_code","capabilities","revision"} and type(doc["revision"]) is int)
    code,chosen=doc["role_code"],doc["capabilities"]
    guard(isinstance(code,str) and isinstance(chosen,list) and len(chosen)<=3 and
          all(c in (READ,HANDLE,ADMIN) for c in chosen) and len(chosen)==len(set(chosen)))
    permit(s.db.execute("SELECT 1 FROM w3.sys_role WHERE code=%s AND retired_at IS NULL",(code,)).fetchone())
    permit((ADMIN in chosen)==(code=="admin") and not (code=="viewer" and HANDLE in chosen))
    guard(HANDLE not in chosen or READ in chosen,422,"处理异常前需要先允许查看。")
    previous=s.db.execute("""SELECT revision FROM alerting.role_capability WHERE store_id=%s
                       AND role_code=%s ORDER BY capability FOR UPDATE""",(STORE,code)).fetchall()
    unchanged((not previous and doc["revision"]==0) or
              (len(previous)==3 and all(v==doc["revision"] for v, in previous)))
    rev=doc["revision"]+1
    s.db.execute("""INSERT INTO alerting.change_log(store_id,actor,subject,revision,data)
                 VALUES(%s,%s,%s,%s,%s)""",(STORE,s.actor,"role:"+code,rev,Jsonb(doc)))
    for capability in (ADMIN,HANDLE,READ):
        s.db.execute("""INSERT INTO alerting.role_capability(store_id,role_code,capability,enabled,revision)
                 VALUES(%s,%s,%s,%s,%s) ON CONFLICT(store_id,role_code,capability) DO UPDATE
                 SET enabled=excluded.enabled,revision=excluded.revision""",
                 (STORE,code,capability,capability in chosen,rev))
    return capabilities(s)
