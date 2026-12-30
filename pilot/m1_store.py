"""Append-only evidence and events, one current row per subject. No external delivery."""
from hashlib import sha256
import json
from zoneinfo import ZoneInfo
from uuid import uuid4

from psycopg.types.json import Jsonb

from m1_db import STORE

PT=ZoneInfo("America/Los_Angeles")
DEFAULTS=dict(budget=True,efficiency=True,impression=True,term=True,schedule=True,rank=True,
              budget_pct=90,hours_left=4,cpc_mult=1.5,acos_pp=10,impression_pct=30,
              impression_min=1000,waste_spend=20,growth_orders=3,grace=30,confirmations=2,rank_scope="both")


def settings(db):
    src=db.execute("""SELECT payload FROM alerting.source_proof
        WHERE store_id=%s AND kind='settings' AND object_key='rules'
        ORDER BY day DESC,observed_at DESC LIMIT 1""",(STORE,)).fetchone()
    base=src[0] if src else {}
    saved=db.execute("""SELECT revision,parent_asin,config FROM alerting.rule_revision
        WHERE store_id=%s AND revision=(SELECT max(revision) FROM alerting.rule_revision WHERE store_id=%s)
        ORDER BY parent_asin""",(STORE,STORE)).fetchall()
    return dict(revision=saved[0][0] if saved else 0, rules=(DEFAULTS|saved[0][2]) if saved else dict(DEFAULTS),
                overrides=[r[2] for r in saved[1:]],click_waste=base.get("click_waste"),
                scale_acos_max=base.get("scale_acos_max"))


def plans(db):
    from m1_templates import published
    return published(db)


def event(db,pid,revision,parents,category,day,now,action,data,actor=None):
    db.execute("""INSERT INTO alerting.incident_event(store_id,public_id,revision,parents,category,
         day,created_at,actor,action,data) VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
         (STORE,pid,revision,parents,category,day,now,actor,action,Jsonb(data)))


def _wake(db,now):
    today=now.astimezone(PT).date()
    due=db.execute("""UPDATE alerting.incident SET workflow='pending',followup_at=NULL,
           snooze_until=NULL,updated_at=%s,revision=revision+1,actor=NULL
         WHERE store_id=%s AND (followup_at<=%s OR snooze_until<=%s)
         RETURNING public_id,revision,parents,category""",(now,STORE,now,now))
    for pid,rev,parents,cat in due:
        event(db,pid,rev,parents,cat,today,now,"due",{"text":"提醒已到期，请再次核查。"})


def series(item):
    # Share one chart across dates/occurrences, but never across channels, words or scopes.
    sc=item["scene"]
    key=[item["category"],item["rule"],sorted(item["parents"])]
    key.extend(sc.get(k) for k in ("ad_type","campaign_id","group_id","term","child_asin","keyword"))
    return sha256(json.dumps(key,ensure_ascii=False).encode()).hexdigest()


def unconfirmed(db):
    """Only never-admitted waiting subjects can be retired by evidence repair."""
    return [row for row, in db.execute("""SELECT body FROM alerting.incident
        WHERE store_id=%s AND NOT admitted AND verdict='waiting' AND workflow='pending'
          AND body->>'rule' IN ('zero','collapse','acos','cpc','waste','growth','term_group_feed')
          AND body->>'key'=subject AND body->>'category'=category
          AND body->'parents'=to_jsonb(parents) ORDER BY subject""",(STORE,))]


def publish(db,now,records):
    """A publication only changes the evidence or a due state. Polling is never an observation."""
    _wake(db,now)
    wanted={r["key"]:r for r in records if r}
    if not wanted:
        return
    rows=db.execute("""SELECT subject,public_id,revision,workflow,verdict,body,parents,category,admitted
        FROM alerting.incident WHERE store_id=%s AND subject=ANY(%s)
        ORDER BY subject FOR UPDATE""",(STORE,sorted(wanted)))
    existing={k:r for k,*r in rows}
    silent=dict(db.execute("""SELECT series_key,max(snooze_until) FROM alerting.incident
              WHERE store_id=%s AND workflow='snoozed' AND snooze_until>%s
              GROUP BY series_key""",(STORE,now)))
    for key,item in sorted(wanted.items()):
        verdict=item["verdict"]
        if verdict not in ("normal","waiting","hit","revoked","manual"):
            raise ValueError("invalid decision")
        parents=item["parents"]
        cat=item["category"]
        old=existing.get(key)
        if not old and verdict not in ("waiting","hit"):
            continue
        if old:
            pid,rev,status,prior,body,scope,kind,admitted=old
            if scope!=parents or kind!=cat:
                raise ValueError("subject scope mismatch")
            if item.get("not_applicable") and (admitted or prior!="waiting" or status!="pending"):
                continue
            if verdict=="normal" and prior=="normal" and not admitted:
                continue
            if prior=="revoked" and verdict=="hit" and item["day"]>body["day"]:
                # Preserve a revoked episode and all its links. A new qualifying window gets a new ID.
                db.execute("""UPDATE alerting.incident SET subject=subject||':'||public_id
                    WHERE store_id=%s AND public_id=%s""",(STORE,pid))
                old=None
                pid,rev,status=uuid4().hex,0,"pending"
                prior="normal"
            if prior=="revoked" or item==body:
                continue
            if verdict=="normal" and prior=="normal" and item["day"]==body["day"]:
                continue
            if verdict=="waiting" and prior=="normal":
                status="pending"
            if verdict=="hit" and prior in ("normal","manual"):
                status="pending"
            rev+=1
        else:
            pid,rev,status=uuid4().hex,1,"pending"
        if verdict in ("normal","manual","revoked"):
            status="revoked" if verdict=="revoked" else "resolved"
        muted=silent.get(series(item)) if verdict=="hit" and status=="pending" else None
        if muted:
            status="snoozed"
        params=(STORE,pid,key,cat,parents,verdict,status,item["severity"],item["day"],now,rev,Jsonb(item))
        if old:
            db.execute("""UPDATE alerting.incident SET admitted=(admitted OR %s),verdict=%s, workflow=%s, severity=%s,
                business_day=%s, updated_at=%s,revision=%s,body=%s,
                followup_at=CASE WHEN %s='followup' THEN followup_at END,
                snooze_until=CASE WHEN %s='snoozed' THEN coalesce(%s,snooze_until) END
                WHERE store_id=%s AND public_id=%s""",(verdict=="hit",*params[5:],status,status,muted,STORE,pid))
        else:
            db.execute("""INSERT INTO alerting.incident(store_id,public_id,subject,category,parents,verdict,
                workflow,severity,business_day,updated_at,revision,body,series_key,admitted,snooze_until)
                VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
                       (*params,series(item),verdict=="hit",muted))
        event(db,pid,rev,parents,cat,item["day"],now,verdict,item)


def preferences(s):
    row=s.db.execute("SELECT revision,prefs FROM alerting.user_pref WHERE store_id=%s AND actor=%s",
                     (STORE,s.actor)).fetchone()
    if row:
        return dict(row[1],revision=row[0],parents=[p for p in row[1]["parents"] if p in s.access.parents])
    return dict(revision=0,queue="pending",parents=[],urgent_only=False,quiet_start="22:00",quiet_end="08:00")
