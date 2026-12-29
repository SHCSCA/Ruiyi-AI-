"""A synthetic four-family pilot in disposable PG18. No business DB or upstream access."""
from datetime import date, timedelta
from pathlib import Path
from time import monotonic
from types import SimpleNamespace

import v6_focus as focus
from v6_metrics import InvalidEvidence, PT
from v6_release import require
from v6_store import canonical, digest
import w8_parent_journal as journal
import w8_parent_sync as sync


DAY = timedelta(days=1)
NOV = date(2026,11,9)
SCHEMA = """
CREATE SCHEMA v6;
CREATE TABLE v6.focus_manifest(
    store_id text, sid bigint, scope_id text, release_id bigint PRIMARY KEY,
    published_at timestamptz, last_day date, batches jsonb);
CREATE TABLE v6.focus_product_daily(
    store_id text,sid bigint,scope_id text,batch_id text,report_date date,
    parent_asin text,child_asin text,order_items bigint,volume bigint,amount numeric,
    spend numeric,ad_sales_amount numeric,currency_code text,source_scope text,
    PRIMARY KEY(batch_id,child_asin));
CREATE TABLE v6.focus_recheck(
    store_id text,sid bigint,scope_id text,report_date date,run_day date,checkpoint integer,
    checked_at timestamptz,release_id bigint,prior_batch_id text,batch_id text,changes jsonb);
"""


def _seed(db, ctx, selected):
    binding = (ctx["store_id"], ctx["sid"], ctx["scope_id"])
    mapping = {str(d): b for d,b in ctx["batches"].items()}
    db.execute("""INSERT INTO v6.focus_manifest VALUES (%s,%s,%s,%s,%s,%s,%s::jsonb)""",
               (*binding,ctx["release_id"],ctx["published"],ctx["last"],canonical(mapping)))
    with db.cursor() as cur:
        cur.executemany("""INSERT INTO v6.focus_product_daily
            VALUES (%s,%s,%s,%s,%s,%s,%s,1,2,3,4,5,'USD','asin')""",
            [(*binding,ctx["batches"][d],d,p,c) for d in selected
             for p in focus.PARENTS for c in focus.members(p)])


def _packet(sid, mismatch=False):
    rows = []
    for p in sorted(focus.PARENTS):
        children = sorted(focus.members(p))
        data = {k: n*len(children) for n,k in enumerate(sync.parent.FIELDS,1)}
        rows.append(dict(parent_asins=[dict(parent_asin=p,sid=sid)],sids=[sid],currency_code="USD",
                         asins=[dict(sid=sid,asin=c) for c in children], **data,
                         sessions_total=0 if not rows else 40,page_views_total=60))
    if mismatch:
        rows[0]["ad_sales_amount"] += 3
        rows[1]["spend"] -= 1
    raw = canonical(dict(code=0,data=dict(total=4,list=rows))).encode()
    return SimpleNamespace(status_code=200,content=raw)


def _append(db, scope, ctx, day):
    packet = _packet(scope[1])
    meta = sync.prepare(db,ctx,day)
    args = sync.validate(meta,packet,sync._clock(db))
    sync.append(db,scope,ctx,args)
    return args


def run(root, db, src):
    require(db.autocommit and db is not src and db.execute("""
        SELECT current_database(),current_user,current_setting('server_version_num')::int/10000,
               inet_server_addr() IS NULL,to_regnamespace('v6'),to_regnamespace('w4')
    """).fetchone()==("test_parent","ruiyi",18,True,None,None),"wrong_parent_fixture")
    folder = Path(root)/"parent-evidence"
    folder.mkdir(mode=0o700)
    db.execute(SCHEMA)
    db.execute((Path(root)/"pilot"/"w4_parent.sql").read_text("utf8"))
    stamp = sync._clock(db)
    today = stamp.astimezone(PT).date()
    closed = [today-n*DAY for n in range(1,31)]
    require(NOV<closed[-1], "invalid_parent_test_clock")
    scope = ("GOTONOVO-US",1234,"12345")
    ctx = dict(store_id=scope[0],sid=scope[1],scope_id=focus.data_scope(scope[1]),
               stage="preview",release_kind="focus",release_id=focus.MIN_RELEASE,
               first=NOV,last=today,published=stamp,closed_through=closed[0],
               batches={d:digest(str(d)) for d in [*closed,NOV]})
    _seed(db,ctx,ctx["batches"])
    db.execute("""INSERT INTO v6.focus_recheck
        VALUES (%s,%s,%s,%s,DATE '2026-12-29',0,%s,%s,%s,%s,'{"field":"spend"}'::jsonb)""",
        (*scope[:2],ctx["scope_id"],NOV,stamp,ctx["release_id"],digest("prior"),ctx["batches"][NOV]))
    ctx["parent_revisions"] = sync.november(db,ctx)
    require(ctx["parent_revisions"]==(NOV,), "missing_november_binding")
    with sync.locked(db):
        for day in closed[7:]:
            _append(db,scope,ctx,day)
        needs = sync.missing(db,ctx)
        before = {}
        sync.coverage(ctx,needs,before)
        require(before["verified"]==92 and needs==closed[:7]+[NOV],"invalid_parent_test_seed")

        day = closed[0]
        old = journal.path_for(folder,ctx,day,ctx["batches"][day])
        journal.claim(old)
        invalid = _packet(scope[1],mismatch=True)
        try:
            sync.validate(sync.prepare(db,ctx,day),invalid,sync._clock(db))
        except InvalidEvidence as exc:
            require(str(exc)=="parent_control_difference" and len(exc.differences)==2,
                    "missing_parent_differences")
            journal.finish(folder,ctx,day,str(exc),monotonic(),sha=digest(invalid.content),
                           details=exc.differences)
        else:
            raise AssertionError("broken controls accepted")
        require(journal.classify(db,folder,ctx,needs)=={day:"parent_control_difference"},
                "same_batch_retry")
        ctx.update(release_id=ctx["release_id"]+1,published=sync._clock(db))
        ctx["batches"][day] = digest("revised")
        _seed(db,ctx,[day])
        require(not journal.classify(db,folder,ctx,needs), "revised_day_not_admitted")
        for d in needs:
            journal.claim(journal.path_for(folder,ctx,d,ctx["batches"][d]))
            args = _append(db,scope,ctx,d)
            journal.finish(folder,ctx,d,"success",monotonic(),sha=args[6])
        sync.append(db,scope,ctx,args)  # same approved import is strictly idempotent
        remaining = sync.missing(db,ctx)
        after = {}
        sync.coverage(ctx,remaining,after)
        counts = db.execute("""SELECT count(*), count(*) FILTER (WHERE sessions_total=0)
                               FROM w4.parent_traffic_day""").fetchone()
        require(not remaining and after["verified"]==120 and after["november_verified"]==4
                and counts==(124,31) and old.is_file(), "parent_readback")
    return dict(passed=True, synthetic=True, before=before["verified"], after=after["verified"],
                expected=after["expected"], november_verified=after["november_verified"],
                native_zeroes=counts[1], mismatched_fields=2, retained_failure=True,
                same_batch_blocked=True, duplicate_rows=0, upstream_calls=0)
