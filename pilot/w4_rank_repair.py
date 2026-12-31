"""The two approved historical days, charged only inside successful normal history slots."""
from datetime import datetime, timezone, timedelta
from hashlib import sha256
import json

from v6_metrics import PT
import v6_focus as focus
from w3_identity import STORE
from w4_rank_attempt import CATCH_UP_DAYS, reserve_repair
from w8_rank_backfill import bind_child, columns
from xiyou_rank_history import parse_daily_ranks

# Bind all seven parent/child/keyword triples without publishing the private roster.
SCOPE_PIN="c3fecb28190cb63e7f03a2043d2eec8e9e504375c9c7e353050aacbb771e1b66"
TARGET_PIN="25e00989f406db5c252e1c352c9284628e72b94efcdbdbacf83d5f803eae0c9b"
DATES=tuple(sorted(CATCH_UP_DAYS))
LIMIT={"verify":2,"expand":10}
EXPECTED={DATES[0]:(68,2,20),DATES[1]:(55,2,7,5,3,5)}
UTC=timezone.utc


class Held(Exception):
    """An unresolved charge or contradictory receipt requires operator review."""


def require(ok):
    if not ok:
        raise Held()


def fingerprint(obj):
    return sha256(json.dumps(obj,sort_keys=True,separators=(",",":")).encode()).hexdigest()


def pinned(watch,parents):
    rows=sorted((parents[child],child,word) for child,words in watch.items() for word in words)
    require(len(watch)==6 and len(rows)==7 and len(set(rows))==7 and len(parents)==28 and
            len(set(parents.values()))==4 and fingerprint(rows)==SCOPE_PIN)
    pairs=[(a,w) for _,a,w in rows if fingerprint([a,w])==TARGET_PIN]
    require(len(pairs)==1 and len(watch[pairs[0][0]])==2)
    return pairs[0]


def portfolio(db):
    """Require the same closed, active, published 4/28 cohort and the current six-child watch."""
    from v6_profiles import _profiles
    members=db.execute("""SELECT s.child_asin,s.parent_asin,m.closed_through
         FROM w5.publish_manifest m JOIN w5.sys_scope_rule s
           USING(store_id,sid,marketplace,scope_version)
         WHERE m.store_id=%s AND m.marketplace='US' AND m.head AND s.active
           AND m.published_at<=transaction_timestamp()""",(STORE,)).fetchall()
    parents={a:p for a,p,_ in members}
    require(len(members)==28 and parents=={c:p for p in focus.PARENTS for c in focus.members(p)})
    settings=_profiles(db,STORE,sorted(parents))
    watch={a:list(v.rank_keywords) for a,(v,_) in settings.items() if v.rank_keywords}
    target=pinned(watch,parents)
    return watch,target,members[0][2]


def _check_positions(d,values):
    organic,ad,op,opr,ap,apr=values
    expected=EXPECTED[d]
    require((organic,op,opr,ad,ap,apr)[:len(expected)]==expected)


def validate(payload,asin,words,day,when,target):
    data=payload.get("data") or {}
    require(data.get("asin",asin)==asin and data.get("country","US")=="US")
    require(isinstance(data.get("list"),list) and data.get("total")==len(data["list"]))
    values=parse_daily_ranks([payload],words,day,when.isoformat())
    for word in words:
        matches=[r for r in data["list"] if r["searchTerm"].strip().lower()==word]
        require(len(matches)==1 and matches[0].get('asin',asin)==asin)
        if (asin,word)==target:
            _check_positions(day,columns(values[word]["rows"]))


def _gates(db):
    db.execute("SELECT set_config('w4.store',%s,true)",(STORE,))
    rows=db.execute("""SELECT phase,roster_digest FROM w4.xiyou_rank_repair_gate
             WHERE store_id=%s AND marketplace='US'""",(STORE,)).fetchall()
    require(all(h==SCOPE_PIN for _,h in rows))
    gates={p for p,_ in rows}
    require("expand" not in gates or "verify" in gates)
    return gates


def _child(db,asin,words,target):
    bind_child(db,asin)
    done={}
    for d,t,i,w,credits,ok,size,status,*values in db.execute("""
        SELECT r.report_day,r.slot,r.ordinal,r.keyword,c.credits,c.result,c.request_size,
               k.status,k.organic,k.advertising,k.organic_page,k.organic_page_rank,k.ad_page,k.ad_page_rank
        FROM w4.xiyou_rank_attempt r
        LEFT JOIN w4.xiyou_cost c ON (c.store_id,c.marketplace,c.slot,c.operation,c.ordinal)=
                                      (r.store_id,r.marketplace,r.slot,'rank',r.ordinal)
        LEFT JOIN w4.xiyou_keyword_rank_cache k ON (k.store_id,k.marketplace,k.slot,k.child_asin,k.keyword,k.report_day)=
                                    (r.store_id,r.marketplace,r.slot,r.child_asin,r.keyword,r.report_day)
        WHERE r.store_id=%s AND r.marketplace='US' AND r.child_asin=%s AND r.lane='repair'""",(STORE,asin)):
        require(credits in (0,1) and ok=="ok" and size==len(words) and status in ("ranked","unobserved")
                and w in words and d in DATES)
        if (asin,w)==target:
            require(status=="ranked")
            _check_positions(d,values)
        done.setdefault(d,set()).add((t,i,w))
    for group in done.values():
        require(len({(t,i) for t,i,_ in group})==1 and {w for _,_,w in group}==set(words))
    return set(done)


def completed(db,watch,target):
    done=set()
    for asin,words in watch.items():
        for d in _child(db,asin,words,target):
            done.add((asin,d))
    require(sum(a==target[0] for a,_ in done)<=LIMIT["verify"] and
            sum(a!=target[0] for a,_ in done)<=LIMIT["expand"] and len(done)<=12)
    return done


def plan(db,day,watch):
    gates=_gates(db)
    if not gates:
        return None,[]
    live,target,closed=portfolio(db)
    require(live==watch and min(closed,day)>=DATES[-1])
    done=completed(db,watch,target)
    stage1=[(target[0],d) for d in DATES if (target[0],d) not in done]
    if stage1:
        require("expand" not in gates)
        return target,stage1[:1]
    if "expand" not in gates:
        return target,[]
    jobs=[]
    for a in sorted(watch):
        if a!=target[0]:
            remaining=[d for d in DATES if (a,d) not in done]
            if remaining:
                jobs.append((a,remaining[0]))
    return target,jobs


def remaining(db,t,left,watch):
    # Respect per-child RLS when distinguishing old six-credit trends from daily jobs.
    from w4_cache_job import BUDGET
    trend=set()
    for asin in watch:
        bind_child(db,asin)
        trend.update(i for i, in db.execute("""SELECT ordinal FROM w4.xiyou_rank_backfill
            WHERE store_id=%s AND marketplace='US' AND slot=%s AND child_asin=%s""",(STORE,t,asin)))
    ordinal=spent=0
    for op,i,cost,result,size in db.execute("""SELECT operation,ordinal,credits,result,request_size
          FROM w4.xiyou_cost WHERE store_id=%s AND marketplace='US' AND slot=%s""",(STORE,t)):
        require(result=="ok" and cost is not None)
        estimate=size if op=="bid" else 6 if i in trend else 1
        spent+=max(estimate,cost)
        ordinal=max(ordinal,i+1)
    return ordinal,max(0,min(BUDGET,left)-spent)


def execute(db,source,t,day,watch,left,clock):
    from w4_cache_job import slot,actual_cost,write
    require(db.autocommit and int(db.info.transaction_status)==0)
    with db.transaction():
        db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        if day>DATES[0]+timedelta(days=29):
            return "complete"
        target,jobs=plan(db,day,watch)
        if not jobs:
            return "complete"
        ordinal,balance=remaining(db,t,left,watch)
    for asin,d in jobs:
        if not balance or slot(clock())!=t:
            break
        words=watch[asin]
        if not reserve_repair(db,t,ordinal,asin,words,d):
            continue
        when=clock()
        require(slot(when)==t and d<when.astimezone(PT).date())
        cost=payload=None
        try:
            payload=source.ranks(asin,words,d)
            cost=actual_cost(payload)
            require(cost<=1)
            validate(payload,asin,words,d,when,target)
        except Exception:
            write(db,when,ordinal,words,asin=asin,day=d,failed_cost=cost,rejected=payload)
            return "pricing_changed" if cost is not None and cost>1 else "source_error"
        # A failure to persist must leave a claimed but incomplete request. Never call twice.
        write(db,when,ordinal,words,asin=asin,day=d,payload=payload)
        ordinal+=1
        balance-=1
    return "complete"


def after_regular(db,source,t,day,watch,left):
    try:
        return execute(db,source,t,day,watch,left,lambda:datetime.now(UTC))
    except Held:
        return "repair_held"
