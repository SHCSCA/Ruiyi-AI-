"""Scheduled rank and keyword refresh. No network-capable imports in the Web readers."""
from datetime import datetime,timedelta,timezone
from decimal import Decimal
from itertools import islice
from types import SimpleNamespace
import sys

import v6_focus as focus
from v6_metrics import PT
from w3_identity import STORE
from w4_xiyou_client import Source
import w8_rank_backfill as backfill
import w4_rank_window as window
from w4_rank_attempt import reserve_daily, worker_lock
from xiyou_rank_history import daily_status, parse_daily_ranks
from xiyou_keyword import keyword_fields

UTC=timezone.utc
# Per 4-hour slot, bounded even with a stale provider quota response.
# 120 x 6 x 31 = 22,320 monthly and 5,040 weekly.
BUDGET=120


def slot(instant):
    t=instant.astimezone(UTC)
    return t.replace(hour=t.hour//4*4,minute=0,second=0,microsecond=0)


def chunks(words,limit=100):
    if not 1<=limit<=100:
        raise ValueError("invalid batch size")
    it=iter(dict.fromkeys(word.strip().casefold() for word in words if word and word.strip()))
    while group:=list(islice(it,limit)):
        yield group


def parse_bids(payload,words):
    rows=payload["data"]["list"]
    if payload["data"]["total"]!=len(rows):
        raise ValueError("incomplete keyword response")
    seen={}
    for row in rows:
        term=row["searchTerm"].strip().casefold()
        if term not in words or term in seen:
            raise ValueError("unexpected term")
        item=keyword_fields(row)
        cpc,low,high=[Decimal(str(item[k])) if item[k] is not None else None
                      for k in ("cpc","minimum_suggested_bid","maximum_suggested_bid")]
        if any(v is not None and (not v.is_finite() or v<0) for v in (cpc,low,high)):
            raise ValueError("invalid bid")
        seen[term]=(cpc,low,high,item["aba_rank"],item["weekly_search_volume"],
                    row.get("competitiveDifficulty"),item["aba_week_start"],item["aba_week_end"])
    return seen


def write(db,when,ordinal,words,*,asin=None,day=None,payload=None,failed_cost=None,rejected=None):
    """Persist a complete parsed response or an explicit failure, never a synthetic position."""
    t=slot(when)
    ok=payload is not None
    credit=payload["cost_credits"] if ok else failed_cost
    with db.transaction():
        db.execute("SELECT set_config('w4.store',%s,true)",(STORE,))
        if asin:
            if asin not in focus.CHILDREN or not day or len(words)>5:
                raise ValueError("unauthorized child")
            backfill.bind_child(db,asin)
            result=parse_daily_ranks([payload],words,day,when.isoformat()) if ok else {}
            for word in words:
                obs=result.get(word)
                organic,ad,*pages=backfill.columns(obs["rows"] if obs else [])
                state=daily_status(obs) if ok else "failed"
                db.execute(backfill.INSERT_CACHE,(STORE,t,asin,word,day,state,organic,ad,when,*pages))
        else:
            bids=parse_bids(payload,words) if ok else {}
            with db.cursor() as cursor:
                cursor.executemany("""INSERT INTO w4.xiyou_keyword_bid_cache
                    VALUES (%s,'US',%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
                    [(STORE,t,w,("failed" if not ok else "returned" if w in bids else "unobserved"),
                      *bids.get(w,(None,)*8),when) for w in words])
        backfill.cost_row(db,t,ordinal,len(words),credit,ok,"rank" if asin else "bid")
    # This boundary is deliberately outside the billable operation's transaction.
    # A diagnostic fault must never reach collect()'s failed-cost path.
    if asin and (ok or rejected is not None):
        try:
            from w4_rank_diag import append
            append(db,t,ordinal,asin,words,day,payload if ok else rejected)
        except Exception:
            pass


def available(quota):
    if (quota.get("callable") is not True or any(type(quota.get(k)) is not int or quota[k]<0
            for k in ("week","month","cost"))):
        return 0
    return max(0,min(BUDGET-quota["cost"],quota["week"]-500,quota["month"]-1500))


def actual_cost(payload):
    value=payload["cost_credits"]
    if type(value) is not int or value<0:
        raise ValueError("unverified cost")
    return value


def collect(db,source,t,day,watch,terms,left):
    left=min(BUDGET,left)
    with db.transaction():
        pending,daily=backfill.missing(db,watch,day,slot=t)
    ordinal=0
    deferred=False
    for asin,word in pending:
        when=datetime.now(UTC)
        if slot(when)!=t:
            return "budget_or_slot_end"
        if left<backfill.COST+sum(job.first for job in daily.values()):
            if not daily:
                return "budget_or_slot_end"
            deferred=True
            break
        if not backfill.reserve(db,t,ordinal,asin,word,day):
            continue
        cost=None
        try:
            response=source.trends(asin,word,day)
            cost=actual_cost(response)
            latest=backfill.complete(db,t,ordinal,asin,word,day,when,response)
        except Exception:
            with db.transaction():
                backfill.cost_row(db,t,ordinal,1,cost,False)
            return "pricing_changed" if cost is not None and cost>backfill.COST else "source_error"
        ordinal+=1
        left-=max(backfill.COST,cost)
        if cost>backfill.COST:
            return "pricing_changed"
        if not latest and window.due(day,t):
            window.enqueue(daily,day,asin,word,first=True)
    # Core bids get priority. Rotate the remaining campaign words, never the roster.
    core=sorted({w.casefold() for words in watch.values() for w in words})
    rest=sorted(set(terms)-set(core))
    if rest:
        pivot=(int(t.timestamp())//14400*max(1,BUDGET-len(watch)-len(core)))%len(rest)
        rest=rest[pivot:]+rest[:pivot]
    jobs=[*window.ordered(daily,left),*((None,None,group) for group in chunks(core+rest))]
    for report_day,asin,words in jobs:
        when=datetime.now(UTC)
        if left<1 or slot(when)!=t:
            return "budget_or_slot_end"
        selected=words if asin else words[:left]
        estimate=1 if asin else len(selected)
        if asin:
            if not reserve_daily(db,t,ordinal,asin,selected,report_day):
                continue
            when=datetime.now(UTC)
            if slot(when)!=t:
                return "budget_or_slot_end"
        cost=payload=None
        try:
            payload=source.ranks(asin,selected,report_day) if asin else source.bids(selected)
            cost=actual_cost(payload)
            write(db,when,ordinal,selected,asin=asin,day=report_day,payload=payload)
        except Exception:
            write(db,when,ordinal,selected,asin=asin,day=report_day,failed_cost=cost,rejected=payload)
            return "pricing_changed" if cost is not None and cost>estimate else "source_error"
        ordinal+=1
        left-=max(estimate,cost)
        if cost>estimate:
            return "pricing_changed"
        if len(selected)<len(words):
            return "budget_or_slot_end"
    return "budget_or_slot_end" if deferred else "complete"


def run(db):
    focus.require_private_roster()
    if not focus.independent() or not db.autocommit:
        raise RuntimeError("worker binding")
    with worker_lock(db) as held:
        return _run(db) if held else "already_claimed"


def _run(db):
    from w4_access import bind
    from w4_ads import bid_keywords
    from v6_profiles import _profiles
    from v6_deployment import HISTORY_LIMIT_MIB,DATA_RESERVE_MIB
    import shutil
    with db.transaction():
        now,size=db.execute("SELECT clock_timestamp(),pg_database_size(current_database())").fetchone()
        if size>=(HISTORY_LIMIT_MIB-16)*2**20 or shutil.disk_usage("/data").free<(DATA_RESERVE_MIB+16)*2**20:
            return "capacity_pause"
        t=slot(now)
        if not db.execute("""INSERT INTO w4.xiyou_run(store_id,marketplace,slot)
            VALUES (%s,'US',%s) ON CONFLICT DO NOTHING RETURNING 1""",(STORE,t)).fetchone():
            return "already_claimed"
    with db.transaction():
        db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        ctx=bind(db)
        scope=db.execute("""SELECT r.parent_asin,r.child_asin,m.closed_through
            FROM w5.publish_manifest m JOIN w5.sys_scope_rule r
                 USING(store_id,sid,marketplace,scope_version)
            WHERE m.store_id=%s AND m.sid=%s AND m.marketplace='US' AND m.head AND r.active
              AND m.published_at<=transaction_timestamp()""",(STORE,ctx["sid"])).fetchall()
        if (len(scope)!=28 or len(focus.PARENTS)!=4 or
                {(p,c) for p,c,_ in scope}!={(p,c) for p in focus.PARENTS for c in focus.members(p)}):
            raise RuntimeError("unapproved published roster")
        day=min(scope[0][2],ctx["closed_through"],now.astimezone(PT).date()-timedelta(days=1))
        selected=_profiles(db,STORE,sorted(focus.CHILDREN))
        watch={a:list(dict.fromkeys(v.rank_keywords)) for a,(v,_) in selected.items() if v.rank_keywords}
        if not set(watch)<=focus.CHILDREN or any(len(words)>5 for words in watch.values()):
            raise RuntimeError("invalid keyword settings")
        access=SimpleNamespace(parents=focus.PARENTS)
        terms=sorted(set(bid_keywords(db,ctx,access)))
    if not watch and not terms:
        return "no_terms"
    source=Source()
    left=available(source.quota())
    if left<1:
        return "quota_pause"
    outcome=collect(db,source,t,day,watch,terms,left)
    if outcome=="complete":
        from w4_rank_repair import after_regular
        return after_regular(db,source,t,day,watch,left)
    return outcome


if __name__=="__main__":
    from v6_ad_host import host_connection
    focus.require_private_roster()
    focus.enable(independent=True)
    try:
        with host_connection("history") as connection:
            status=run(connection)
            if status in ("complete","source_error","budget_or_slot_end","pricing_changed","repair_held"):
                from w5_signal import published
                published(connection)
            print(status)
            if status in ("pricing_changed","source_error"):
                sys.exit(1)
    except Exception:
        print("worker_blocked")
        sys.exit(1)
