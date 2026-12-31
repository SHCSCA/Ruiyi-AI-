"""Bounded, durable reservations. A lost response never becomes a free retry."""
from contextlib import contextmanager
from datetime import date

from w3_identity import STORE

CATCH_UP_DAYS=frozenset((date(2026,12,28),date(2026,12,29)))
DAILY_LIMIT=2
_LOCK="w4:rank-worker:US:GOTONOVO-US"


@contextmanager
def worker_lock(db):
    if not db.autocommit or int(db.info.transaction_status)!=0:
        raise RuntimeError("history must use a dedicated idle connection")
    held=db.execute("SELECT pg_try_advisory_lock(hashtextextended(%s,0))",(_LOCK,)).fetchone()==(True,)
    try:
        yield held
    finally:
        if held and not db.closed:
            if db.execute("SELECT pg_advisory_unlock(hashtextextended(%s,0))",(_LOCK,)).fetchone()!=(True,):
                raise RuntimeError("rank worker lock lost")


class Ineligible(Exception):
    pass


def _request(db,t,ordinal,asin,words,day,lane):
    if (not db.autocommit or int(db.info.transaction_status)!=0 or not 1<=len(words)<=5
            or len(set(words))!=len(words) or lane not in ("rolling","repair")
            or (day in CATCH_UP_DAYS)!=(lane=="repair")):
        return False
    with db.transaction():
        from w8_rank_backfill import bind_child
        bind_child(db,asin)
        if db.execute("""SELECT current_user='ruiyi_pc_app' AND session_user=current_user
                   AND current_setting('application_name')='ruiyi-ads-history'""").fetchone()!=(True,):
            raise RuntimeError("rank worker identity")
        # The slot key, not report_day, protects the cache. A request reserves every
        # member of the batch or none. Older attempts predate the reservation table.
        q=dict(store=STORE,t=t,a=asin,d=day,words=list(words),ord=ordinal)
        if db.execute("""SELECT 1 FROM w4.xiyou_cost WHERE store_id=%(store)s
                AND marketplace='US' AND slot=%(t)s AND operation='rank' AND ordinal=%(ord)s
              UNION ALL SELECT 1 FROM w4.xiyou_rank_attempt WHERE store_id=%(store)s
                AND marketplace='US' AND child_asin=%(a)s AND slot=%(t)s AND ordinal=%(ord)s
              UNION ALL SELECT 1 FROM w4.xiyou_rank_trend_days WHERE store_id=%(store)s
                AND marketplace='US' AND child_asin=%(a)s AND keyword=ANY(%(words)s)
                AND report_day=%(d)s AND status='ranked' LIMIT 1""",q).fetchone():
            return False
        slots={w:set() for w in words}
        for word,slot,status in db.execute("""SELECT keyword,slot,status FROM w4.xiyou_keyword_rank_cache
                WHERE store_id=%(store)s AND marketplace='US' AND child_asin=%(a)s
                 AND keyword=ANY(%(words)s) AND (report_day=%(d)s OR slot=%(t)s)""",q):
            if slot>=t or status=="ranked":
                return False
            slots[word].add(slot)
        for word,slot,kind,missing in db.execute("""SELECT r.keyword,r.slot,r.lane,
                c.credits IS NULL OR k.keyword IS NULL OR c.credits>1
              FROM w4.xiyou_rank_attempt r LEFT JOIN w4.xiyou_cost c
                ON (r.store_id,r.marketplace,r.slot,r.ordinal,'rank')=
                   (c.store_id,c.marketplace,c.slot,c.ordinal,c.operation)
              LEFT JOIN w4.xiyou_keyword_rank_cache k
                ON (k.store_id,k.marketplace,k.slot,k.child_asin,k.keyword,k.report_day)=
                   (r.store_id,r.marketplace,r.slot,r.child_asin,r.keyword,r.report_day)
              WHERE r.store_id=%(store)s AND r.marketplace='US' AND r.child_asin=%(a)s
                AND r.keyword=ANY(%(words)s) AND (r.report_day=%(d)s OR r.slot=%(t)s)""",q):
            if slot>=t or missing or kind=="repair":
                return False
            slots[word].add(slot)
        if lane=="rolling" and any(len(s)>=DAILY_LIMIT for s in slots.values()):
            return False
        for word in words:
            count=len(slots[word])+1 if lane=="rolling" else 1
            if not db.execute("""INSERT INTO w4.xiyou_rank_attempt
               (store_id,marketplace,slot,ordinal,child_asin,keyword,report_day,lane,attempt)
               VALUES (%s,'US',%s,%s,%s,%s,%s,%s,%s)
               ON CONFLICT DO NOTHING RETURNING 1""",(STORE,t,ordinal,asin,word,day,lane,count)).fetchone():
                raise Ineligible()
    return True


def reserve_daily(db,t,ordinal,asin,words,day):
    try:
        return _request(db,t,ordinal,asin,words,day,"rolling")
    except Ineligible:
        return False


def reserve_repair(db,t,ordinal,asin,words,day):
    try:
        return _request(db,t,ordinal,asin,words,day,"repair")
    except Ineligible:
        return False
