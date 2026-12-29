"""Owner-side intake of the scoped W9 advertising catalog. No network imports in Web readers."""
from datetime import timedelta
import json
import os
from pathlib import Path
import sys

import v6_focus as focus
from v6_lingxing_pg import bound
from v6_metrics import PT
from v6_store import canonical,connect,digest
from v6_release import require
from w5_publish import capacity
from w9_catalog import stage

OWNER="host=/tmp port=5432 dbname=ruiyi user=ruiyi application_name=w9-channels connect_timeout=6"


def operations(db,book):
    """Replay only complete, authenticated brand/display campaign log receipts, never actor details."""
    from v6_ad_facts import _pacific
    from datetime import date
    from lx_collect_routes import PATHS
    import re
    store,sid,profile=bound(db)
    catalog={r["campaign_id"]:r["ad_type"] for r in book["campaigns"] if r["ad_type"]!="SP"}
    if not catalog:
        return []
    end=date.fromisoformat(book["through"])
    batches=db.execute("""SELECT DISTINCT ON(first_day,scope#>>'{filters,sponsored_type}')
                      first_day,scope#>>'{filters,sponsored_type}',batch_id,received_rows
        FROM v6.sys_batch WHERE store_id=%s AND sid=%s AND first_day=last_day
        AND endpoint=%s AND first_day BETWEEN %s AND %s
        AND scope#>>'{filters,sponsored_type}' IN ('sb','sd') AND scope#>>'{filters,operate_type}'='campaigns'
        AND scope#>>'{filters,log_source}'='all' AND verified_at<=transaction_timestamp()
        AND received_at<=verified_at AND state IN ('captured','empty') AND expected_rows=received_rows
        AND issues->'blocking'='[]'::jsonb
        ORDER BY first_day,scope#>>'{filters,sponsored_type}',received_at DESC,batch_id""",
        (store,sid,PATHS[1],end-timedelta(days=364),end)).fetchall()
    events=[]
    for day,channel,bid,count in batches:
        rows=db.execute("""SELECT raw_payload,page_no,row_no FROM v6.ods_record_resolved WHERE batch_id=%s""",
                        (bid,)).fetchall()
        require(len(rows)==count,"incomplete_channel_log")
        for r,page,no in rows:
            c=str(r.get("campaign_id"))
            if c not in catalog or str(r.get("profile_id"))!=profile:
                continue
            k=catalog[c]
            if channel!=("sd" if k=="SD" else "sb") or r.get("sponsored_type")!=channel:
                continue
            at=_pacific(r["operate_time"])
            if at.date()!=day:
                continue
            def clean(values):
                if not isinstance(values,list) or len(values)!=1 or not isinstance(values[0],dict):
                    return None,None
                code=str(values[0].get("code","")).upper()
                v=str(values[0].get("value",""))
                if code in ("BUDGET","IN_BUDGET","DAILY_BUDGET") and re.fullmatch(r"[0-9]{1,12}(?:[.][0-9]+)?",v):
                    return "budget",v
                if code in ("STATE","STATUS") and v.upper() in ("ENABLED","PAUSED","ARCHIVED"):
                    return "state",v.upper()
                return None,None
            old,a=clean(r.get("operate_before"))
            new,b=clean(r.get("operate_after"))
            kind=old if old and old==new else "other"
            source={"TimingTactics":"分时策略","WebPage":"手动操作","RuleEngine":"自动规则"}.get(r.get("function_name"),"领星操作日志")
            events.append(dict(ad_type=k,campaign_id=c,day=str(day),at=at.isoformat(),key=digest(canonical([bid,page,no])),
                 kind=kind,action={"state":"启停","budget":"改预算","other":"活动操作"}[kind],source=source,
                 before=a if kind!="other" else None,after=b if kind!="other" else None))
    return sorted(events,key=lambda x:x["key"])


def capture(db,backfill):
    from w9_collect import collect
    from w9_tenure import membership
    from w9_catalog import previous
    prior=previous(db)
    mapping=prior["mapping"] if prior else json.loads(os.environ["RUIYI_W9_PORTFOLIOS"])
    os.environ["RUIYI_W9_PORTFOLIOS"]=canonical(mapping)
    book=collect(db,backfill=backfill)
    book["mapping"]=mapping.copy()
    with db.transaction():
        db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        book["events"]=operations(db,book)
        book["membership"]=membership(db,book)
    return book


def restore_local(db):
    """Append only vetted historical slices from the local PG archive. No relay credentials or calls."""
    from w9_collect import _preflight,_scope
    from w9_history import verified
    _preflight(db)
    with db.transaction():
        db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
        db.execute("SET LOCAL lock_timeout='3s'")
        db.execute("SET LOCAL statement_timeout='60s'")
        db.execute("SELECT pg_advisory_xact_lock(hashtextextended('w9:catalog',0))")
        scope,ctx,_,today=_scope(db)
        old,version,book=db.execute("""SELECT c.catalog_id,c.scope_version,c.evidence
            FROM w5.ad_catalog_receipt c JOIN w5.publish_manifest m USING(store_id,sid,marketplace,scope_version)
            WHERE m.head AND m.store_id=%s AND m.sid=%s AND m.marketplace='US' AND m.scope_id=%s
              AND c.through_day=m.last_day AND c.verified_at<=transaction_timestamp()
            ORDER BY c.verified_at DESC,c.catalog_id LIMIT 1""",(*scope[:2],ctx["scope_id"])).fetchone()
        verified(book,old,scope[1],version)
        require(book["through"]==str(today),"stale_history_anchor")
        before=capacity(db)
        key=stage(db,book,restore_scope=scope)
        days=db.execute("""SELECT ad_type,count(*),min(pacific_date)::text,max(pacific_date)::text
           FROM w5.ad_history_seal s JOIN w5.ad_history_pin b USING(store_id,scope_key)
           WHERE b.store_id=%s AND b.catalog_id=%s AND s.seq<=b.watermark
             AND s.pacific_date BETWEEN b.first_day AND b.last_day GROUP BY ad_type ORDER BY ad_type""",
           (scope[0],key)).fetchall()
        after=capacity(db)
    return dict(status="retained" if key==old else "restored",catalog=key,prior=old,
                requests=0,history=days,change_bytes=after-before)


def run():
    import v6_ad_host
    v6_ad_host._runtime()
    focus.require_private_roster()
    focus.enable(independent=True)
    require(sys.argv[1:] in ([],["--restore-local"]),"invalid_channel_operation")
    with connect(OWNER) as db:
        if sys.argv[1:]:
            print(json.dumps(restore_local(db)),flush=True)
            return
        book=capture(db,False)
        with db.transaction():
            capacity(db)
            key=stage(db,book)
            capacity(db)
        print(json.dumps(dict(day=book["through"],catalog=key,channels=len(book["campaigns"]),
                         requests=book["evidence"]["requests"],days=len(book["days"]))))


if __name__=="__main__":
    try:
        run()
    except Exception as error:
        import traceback
        print(json.dumps(dict(reason=type(error).__name__,frames=[
            [Path(t.filename).name,t.lineno] for t in traceback.extract_tb(error.__traceback__)[-6:]])))
        sys.exit(1)
