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
from xiyou_rank_history import parse_daily_ranks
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


def write(db,when,ordinal,words,*,asin=None,day=None,payload=None):
    """Persist a complete parsed response or an explicit failure, never a synthetic position."""
    t=slot(when)
    ok=payload is not None
    credit=payload["cost_credits"] if ok else None
    with db.transaction():
        db.execute("SELECT set_config('w4.store',%s,true)",(STORE,))
        if asin:
            if asin not in focus.CHILDREN or not day or len(words)>5:
                raise ValueError("unauthorized child")
            db.execute("SELECT set_config('w4.selected_child',%s,true)",(asin,))
            result=parse_daily_ranks([payload],words,day,when.isoformat()) if ok else {}
            for word in words:
                obs=result.get(word)
                ranks={r["rank_type"]:r["rank"] for r in obs["rows"]} if obs else {}
                state=("failed" if not ok else "ranked" if ranks else
                       "unranked" if obs and obs["source_days"] else "unobserved")
                db.execute("""INSERT INTO w4.xiyou_keyword_rank_cache
                    VALUES (%s,'US',%s,%s,%s,%s,%s,%s,%s,%s)""",
                    (STORE,t,asin,word,day,state,ranks.get("organic"),ranks.get("advertising"),when))
        else:
            bids=parse_bids(payload,words) if ok else {}
            with db.cursor() as cursor:
                cursor.executemany("""INSERT INTO w4.xiyou_keyword_bid_cache
                    VALUES (%s,'US',%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
                    [(STORE,t,w,("failed" if not ok else "returned" if w in bids else "unobserved"),
                      *bids.get(w,(None,)*8),when) for w in words])
        db.execute("""INSERT INTO w4.xiyou_cost
            (store_id,marketplace,slot,operation,ordinal,credits,result,request_size)
            VALUES (%s,'US',%s,%s,%s,%s,%s,%s)""",
            (STORE,t,"rank" if asin else "bid",ordinal,credit,"ok" if ok else "failed",len(words)))


def run(db):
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
        selected=_profiles(db,STORE,sorted(focus.CHILDREN))
        watch={a:list(dict.fromkeys(v.rank_keywords)) for a,(v,_) in selected.items() if v.rank_keywords}
        access=SimpleNamespace(parents=focus.PARENTS)
        terms=sorted(set(bid_keywords(db,ctx,access)))
        core=[w for a in sorted(watch) for w in watch[a]]
    if not watch and not terms:
        return "no_terms"
    source=Source()
    quota=source.quota()
    if not quota["callable"]:
        return "quota_pause"
    left=min(BUDGET,quota["week"]-500,quota["month"]-1500)
    # Rotate excess terms rather than perpetually serving only the first page.
    terms=sorted(set(core+terms))
    if terms:
        pivot=(int(t.timestamp())//14400*max(1,BUDGET-len(watch)))%len(terms)
        terms=terms[pivot:]+terms[:pivot]
    day=min(ctx["closed_through"],now.astimezone(PT).date()-timedelta(days=1))
    jobs=[(a,words) for a,words in sorted(watch.items())]
    jobs.extend((None,group) for group in chunks(terms))
    for idx,(asin,words) in enumerate(jobs):
        if left<=0 or slot(datetime.now(UTC))!=t:
            return "budget_or_slot_end"
        words=words if asin else words[:left]
        when=datetime.now(UTC)
        try:
            payload=source.ranks(asin,words,day) if asin else source.bids(words)
            write(db,when,idx,words,asin=asin,day=day,payload=payload)
            cost=payload["cost_credits"]
        except Exception:
            write(db,when,idx,words,asin=asin,day=day)
            return "source_error"
        left-=max(1 if asin else len(words),cost)
        if cost>(1 if asin else len(words)):
            return "pricing_changed"
    return "complete"


if __name__=="__main__":
    from v6_ad_host import host_connection
    focus.require_private_roster()
    focus.enable(independent=True)
    try:
        with host_connection("history") as connection:
            status=run(connection)
            if status in ("complete","source_error","budget_or_slot_end","pricing_changed"):
                from w5_signal import published
                published(connection)
            print(status)
    except Exception:
        print("worker_blocked")
        sys.exit(1)
