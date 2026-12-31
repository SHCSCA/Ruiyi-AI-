"""Worker-only, append-only receipts for one charged history request per configured keyword."""
from datetime import timedelta

from w3_identity import STORE
import v6_focus as focus
from xiyou_rank_history import observation, trend_days

COST = 2
CLAIM = """INSERT INTO w4.xiyou_rank_backfill
    (store_id,marketplace,child_asin,keyword,slot,ordinal,through_day)
    VALUES (%s,'US',%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING RETURNING 1"""
INSERT_DAY = """INSERT INTO w4.xiyou_rank_trend_days
    (store_id,marketplace,child_asin,keyword,report_day,observed_at,status,organic,advertising,
     organic_page,organic_page_rank,ad_page,ad_page_rank)
    VALUES (%s,'US',%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)"""
INSERT_CACHE = """INSERT INTO w4.xiyou_keyword_rank_cache
    (store_id,marketplace,slot,child_asin,keyword,report_day,status,organic,advertising,observed_at,
     organic_page,organic_page_rank,ad_page,ad_page_rank)
    VALUES (%s,'US',%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)"""


def bind_child(db, asin):
    if asin not in focus.CHILDREN:
        raise ValueError("outside current ranking scope")
    db.execute("SELECT set_config('w4.store',%s,true),set_config('w4.selected_child',%s,true)",
               (STORE,asin))


def _pending(words,reserved,rows,slot):
    """Legacy one-date inquiry. The scheduled worker always supplies a slot to missing()."""
    outcomes={}
    for term,stamp,status in rows:
        outcomes.setdefault(term,[]).append((stamp,status))
    trends,daily=[],[]
    for word in dict.fromkeys(words):
        attempts=sorted(outcomes.get(word,[]))
        if any(state in ("ranked","unranked") for _,state in attempts):
            continue
        if slot is not None and any(t>=slot for t,_ in attempts):
            continue
        empty=next((t for t,state in attempts if state=="unobserved"),None)
        if empty is not None:
            # An empty follow-up (or a failed one) must not consume a third slot.
            if any(t>empty for t,_ in attempts):
                continue
            daily.append(word)
        elif word not in reserved:
            trends.append(word)
        else:
            daily.append(word)
    return trends,daily


def missing(db, watch, day, *, slot=None):
    """A slot requests the rolling schedule, no slot is the W8 single-day inquiry."""
    if slot is not None:
        from w4_rank_window import plan
        return plan(db, watch, day, slot)
    trends, daily = [], {}
    for asin, words in sorted(watch.items()):
        bind_child(db, asin)
        reserved={k for k, in db.execute("""SELECT keyword FROM w4.xiyou_rank_backfill
            WHERE store_id=%s AND marketplace='US' AND child_asin=%s AND keyword=ANY(%s::text[])""",
            (STORE,asin,words))}
        rows=db.execute("""SELECT keyword,slot,status FROM w4.xiyou_keyword_rank_cache
            WHERE store_id=%s AND marketplace='US' AND child_asin=%s AND keyword=ANY(%s::text[])
              AND report_day=%s""",(STORE,asin,words,day))
        history,remaining=_pending(words,reserved,rows,slot)
        trends.extend((asin,word) for word in history)
        if remaining:
            daily[asin]=remaining
    return trends,daily


def reserve(db, t, ordinal, asin, word, day):
    if not db.autocommit or int(db.info.transaction_status)!=0:
        raise RuntimeError("durable reservation requires idle connection")
    with db.transaction():
        bind_child(db,asin)
        return db.execute(CLAIM,(STORE,asin,word,t,ordinal,day)).fetchone()==(1,)


def columns(rows):
    values={r["rank_type"]:r for r in rows}
    def channel(kind):
        item=values.get(kind,{})
        page,within=item.get("page"),item.get("page_rank")
        if not (page and within):
            page=within=None
        return item.get("rank"),page,within
    organic,op,opr=channel("organic")
    ad,ap,apr=channel("advertising")
    return organic,ad,op,opr,ap,apr


def decode(payload,asin,word,day):
    data=payload["data"]
    if data.get("asin")!=asin or data.get("country")!="US":
        raise ValueError("rank identity mismatch")
    for term in (data.get("searchTerm"),data.get("keyword",word)):
        if not isinstance(term,str) or term.strip().lower()!=word:
            raise ValueError("rank term mismatch")
    start=day-timedelta(days=29)
    period=data.get("queryPeriod")
    if period is not None and (period.get("startDate"),period.get("endDate"))!=(str(start),str(day)):
        raise ValueError("rank period mismatch")
    snapshots,dates=trend_days([payload],start,day)
    result={}
    for d in sorted(dates):
        entries=[observation(d,kind,snapshots[d,kind]) for kind in ("organic","advertising")
                 if (d,kind) in snapshots]
        result[d]=("ranked" if entries else "unranked",*columns(entries))
    return result


def cost_row(db,t,ordinal,size,credits,ok,kind="rank"):
    db.execute("""INSERT INTO w4.xiyou_cost
        (store_id,marketplace,slot,operation,ordinal,credits,result,request_size)
        VALUES (%s,'US',%s,%s,%s,%s,%s,%s)""",
        (STORE,t,kind,ordinal,credits,"ok" if ok else "failed",size))


def complete(db,t,ordinal,asin,word,day,when,payload):
    """All source days and the success receipt commit together. A gap has no inferred rank."""
    rows=decode(payload,asin,word,day)
    with db.transaction():
        bind_child(db,asin)
        if rows:
            with db.cursor() as cursor:
                cursor.executemany(INSERT_DAY,
                    [(STORE,asin,word,d,when,*values) for d,values in rows.items()])
        if day in rows:
            state,organic,ad,*pages=rows[day]
            db.execute(INSERT_CACHE,(STORE,t,asin,word,day,state,organic,ad,when,*pages))
        cost_row(db,t,ordinal,1,payload["cost_credits"],True)
    return day in rows
