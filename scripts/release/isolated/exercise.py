"""Replay signed, bounded on-host captures in disposable PG. No supplier network or business writes."""
from datetime import timedelta
import json
import os
from pathlib import Path
from time import perf_counter
from types import SimpleNamespace

import psycopg
import v6_focus as focus
import v6_focus_openapi as api
import v6_focus_release as publication
import v6_focus_schema as schema
from v6_lingxing_pg import bound
from v6_metrics import PT,PERFORMANCE,InvalidEvidence
from v6_release import require
from v6_store import canonical,connect,digest
import w11_archive as cold
import w11_close as close
import w11_slot as slot

DAY=timedelta(days=1)
PILOT=Path(__file__).parent/"pilot"
SOURCE="host=/tmp port=5432 dbname=ruiyi user=ruiyi application_name=read-closed-receipts"
EMPTY="""
    CREATE TABLE v6.sys_release_day(store_id text,sid bigint,scope_id text,batch_id text,release_id bigint,
        report_date date);
    CREATE TABLE v6.sys_batch(store_id text,scope_id text,sid bigint,batch_id text,endpoint text,source_kind text,
        state text,issues jsonb,currency text,received_at timestamptz,source_updated_at timestamptz,
        verified_at timestamptz,expected_rows integer,received_rows integer,first_day date,last_day date);
"""


def load(day,today):
    options="-c default_transaction_read_only=on -c search_path=pg_catalog -c timezone=UTC -c statement_timeout=18000"
    with psycopg.connect(SOURCE,options=options) as src:
        src.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        require(src.execute("SHOW transaction_read_only").fetchone()==("on",),"business read guard")
        scope=bound(src)
        base=dict(store_id=scope[0],sid=scope[1],stage="preview")
        version=src.execute("""SELECT min(release_id) FROM v6.focus_manifest
                  WHERE store_id=%s AND sid=%s AND last_day=%s""",(*scope[:2],day)).fetchone()[0]
        prior=publication.head(src,base,version)
        def native(date,seen,after,limit):
            receipts=src.execute("""SELECT t.acquired_at,t.content,t.byte_sha256,t.attrs
                FROM v6.focus_origin o JOIN lx_source.receipt t USING(store_id,receipt_id)
                WHERE o.store_id=%s AND o.sid=%s AND o.scope_id=%s AND o.report_date=%s
                AND t.attrs->>'kind'='focus_product_capture_v1' AND t.attrs->>'source_kind'='response'
                AND t.origin='lingxing-openapi' AND t.object_name=%s AND t.acquired_at>%s
                AND (t.acquired_at AT TIME ZONE 'America/Los_Angeles')::date=%s
                ORDER BY t.acquired_at LIMIT %s""",
                (*scope[:2],prior["scope_id"],date,PERFORMANCE,after,seen,limit)).fetchall()
            require(len(receipts)==limit,"insufficient scoped original receipts")
            for at,raw,sha,attrs in receipts:
                require(digest(raw)==sha and attrs["query"]==api.query(scope[1],date),"original receipt")
                api.decode(scope,date,attrs["query"],raw)
            return receipts
        process=native(day,day,prior["published"],3)
        seals={d:native(d,today,prior["published"],1)[0] for d in (day,today)}
        anchor=seals[day][3]["release_id"]
        require(anchor==seals[today][3]["release_id"],"legacy reference changed")
        legacy=dict(base,release_id=anchor,batches={d:r[3]["product_batch"] for d,r in seals.items()})
        return scope,prior,legacy,process,{d:r[:2] for d,r in seals.items()}


def install(db,scope,ctx,live):
    def sql(name):
        return (PILOT/name).read_text("utf8")
    db.execute(sql("v6_lingxing_pg.sql").split("CREATE TABLE IF NOT EXISTS lx_source.ad_capture")[0])
    db.execute("""INSERT INTO lx_source.binding(store_id,sid,profile_id,marketplace,timezone,registration_basis)
        VALUES(%s,%s,%s,'US','America/Los_Angeles','campaign_receipt_and_scoped_mcp_read')""",scope)
    db.execute(EMPTY)
    daily=sql("v6_pg_schema.sql").split("CREATE TABLE IF NOT EXISTS v6.dwd_product_performance_daily (")[1]
    db.execute("CREATE TABLE v6.dwd_product_performance_daily ("+daily.split(";")[0])
    db.execute(schema.schema())
    db.execute(sql("w4_parent.sql"))
    db.execute(sql("w11_intraday.sql"))
    db.execute(sql("w12_hours.sql"))
    # Retain the signed roster and digest. The fixture starts a private chain at the previous day's head.
    db.execute("""INSERT INTO v6.focus_manifest(store_id,sid,scope_id,first_day,effective_day,last_day,
                legacy_release_id,product_received_at,published_at,batches,manifest_sha256)
                VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s::jsonb,%s)""",
               (*scope[:2],ctx["scope_id"],ctx["first"],ctx["effective_day"],ctx["last"],
                ctx["legacy_release_id"],ctx["product_received_at"],ctx["published"],
                canonical({str(d):key for d,key in ctx["batches"].items()}),ctx["manifest_sha256"]))
    prior=publication.head(db,ctx)
    db.execute("UPDATE w5.publish_manifest SET head=false WHERE release_id=%s AND head",(live,))
    db.execute("""INSERT INTO w5.publish_manifest(store_id,sid,marketplace,release_id,source_release_id,scope_id,
                   scope_version,manifest_sha256,product_digest,ad_cutoff,first_day,last_day,closed_through,
                   published_at,head,data_version)
            SELECT store_id,sid,'US',release_id-5,%s,scope_id,scope_version,%s,%s,%s,
                   last_day-366,last_day-1,last_day-2,%s,true,release_id-5
            FROM w5.publish_manifest WHERE release_id=%s""",
           (prior["release_id"],digest("isolated/previous"),prior["manifest_sha256"],
            prior["published"],prior["published"],live))
    return prior


def readback(version,rule,day,expected):
    from w5_runtime import head
    from w5_product_sql import STORE_DAYS,period_source
    def access(whole,parents):
        return SimpleNamespace(unrestricted=whole,parents=parents,scope_version=rule)
    with connect(os.environ["RUIYI_W5_DSN"]) as web,web.transaction():
        web.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        ctx=head(web,access(True,focus.PARENTS),version)
        args=dict(store=ctx["store_id"],sid=ctx["sid"],market="US",dates=[day],keys=[ctx["slot_key"]],
                  signature=ctx["slot_key"],b=day)
        total=web.execute(slot.overlay(STORE_DAYS),args).fetchall()
        require(len(total)==1 and total[0][1]==28 and total[0][2:7]==expected,"slot reader disagreement")
        src=slot.overlay(period_source("child",1,False,False))
        require(len(web.execute(src,args).fetchall())==28,"child visibility")
        parent=min(focus.PARENTS)
        head(web,access(False,{parent}),version)
        limited=web.execute(src,args).fetchall()
        require({r[1] for r in limited}==focus.members(parent)
                and not web.execute(slot.overlay(STORE_DAYS),args).fetchall(),"slot RLS")
        require(web.execute("""SELECT has_table_privilege(current_user,c.oid,'SELECT')
                FROM pg_catalog.pg_class c JOIN pg_catalog.pg_namespace n ON n.oid=c.relnamespace
                WHERE n.nspname='v6' AND c.relname='focus_item'""").fetchone()==(False,),
                "private evidence visible")
        return len(limited)


def replay(root,identity,check):
    focus.require_private_roster()
    os.environ["RUIYI_INTRADAY_SLOT"]="1"
    directory=root/"cold"
    directory.mkdir(mode=0o700)
    with connect(os.environ["RUIYI_V6_INTEGRATION_DSN"]) as db:
        check(db,identity)
        live,rule,today,clock=db.execute("""SELECT release_id,scope_version,last_day,
              (clock_timestamp() AT TIME ZONE 'America/Los_Angeles')::date FROM w5.publish_manifest WHERE head""").fetchone()
        require(today==clock,"wait for Pacific close")
        day=today-DAY
        scope,ctx,legacy,process,seals=load(day,today)
        with db.transaction():
            prior=install(db,scope,ctx,live)
        def sizes():
            return db.execute("""SELECT (SELECT count(*) FROM v6.focus_manifest),
                (SELECT count(*) FROM v6.focus_origin),(SELECT count(*) FROM lx_source.receipt),
                (SELECT count(*) FROM w5.publish_day),(SELECT count(*) FROM w5.product_window)""").fetchone()
        before=sizes()
        for at,raw,sha,_ in process:
            with db.transaction():
                saved=slot.advance(db,scope,prior,day,at,raw,directory)
        require(before==sizes(),"permanent storage grew during intraday")
        key,n=db.execute("SELECT batch_id,member_count FROM w5.intraday_head").fetchone()
        require(n==3 and db.execute("""SELECT (SELECT count(*) FROM w5.intraday_child),
            (SELECT count(*) FROM w5.intraday_parent),(SELECT count(*) FROM w5.intraday_store)""").fetchone()
            ==(28,4,1),"rolling slot is unbounded")
        _,rows=api.decode(scope,day,api.query(scope[1],day),raw)
        start=perf_counter()
        limited=readback(saved["release_id"],rule,day,slot.amounts(rows))
        elapsed=round((perf_counter()-start)*1000,2)
        try:
            with db.transaction():
                close.commit(db,scope,legacy,prior,today,{day:seals[day],today:(seals[today][0],b"{}")})
        except InvalidEvidence:
            require(sizes()==before,"partial rollover persisted")
        else:
            raise RuntimeError("invalid close was accepted")
        with db.transaction():
            version=close.commit(db,scope,legacy,prior,today,seals)
        frozen=publication.head(db,legacy)
        require(version==frozen["release_id"] and not close.plan(frozen,today),"non-idempotent close")
        publication._verify_dates(db,frozen,day,today)
        # Exercise the release-bound product projection, including exact per-day membership and totals.
        from w5_product_project import project
        keys={d:digest("isolated/"+frozen["batches"][d]) for d in (day,today)}
        with db.transaction():
            result=project(db,dict(frozen,first=day,scope_version=rule,publish_days=keys))
            require(result["children"]==56 and result["parents"]==8,"close projection incomplete")
            for d in keys:
                _,expected=api.decode(scope,d,api.query(scope[1],d),seals[d][1])
                require(db.execute("""SELECT sales,spend,ad_sales,orders,units FROM w5.product_store_day
                    WHERE store_id=%s AND batch_id=%s AND pacific_date=%s""",
                    (scope[0],keys[d],d)).fetchone()==slot.amounts(expected),"permanent readback difference")
        # Restart after the PG commit. A second pass does no work.
        require(cold.pending(db,scope,directory)==1 and cold.pending(db,scope,directory)==0,"pending replay")
        index=(directory/f"{day}.index.json").read_bytes()
        require(db.execute("""SELECT c.close_minute,i.sha256 FROM v6.focus_day_close c
            JOIN v6.focus_cold_index i USING(store_id,report_date)""").fetchone()==
            (close.bounds(day)[1]-timedelta(minutes=1),digest(index)),"seal mismatch")
        members=json.loads(index)["entries"]
        for entry,captured in zip(members,process,strict=True):
            _,payload=cold.restore(directory,scope,day,entry["member_sha256"])
            require(payload==captured[1],"restore mismatch")
        # Storage estimate uses only isolated bytes and the approved four-family distribution.
        compressed=sum((directory/m["file"]).stat().st_size for m in members)
        original=sum(len(r[1]) for r in process)
        totals=db.execute("""SELECT (SELECT sum(pg_column_size(t)) FROM v6.focus_item t),
            (SELECT sum(pg_column_size(t)) FROM w5.intraday_child t),
            (SELECT sum(pg_column_size(t)) FROM w5.intraday_parent t),
            (SELECT sum(pg_column_size(t)) FROM w5.intraday_store t),
            (SELECT sum(pg_column_size(t)) FROM lx_source.receipt t),
            (SELECT count(DISTINCT fact_key) FROM v6.focus_item)""").fetchone()
        item,children,parents,shop,receipts,count=(int(v) for v in totals)
        fact_bytes=item/count+children+parents+shop+receipts/2
        with db.transaction():
            db.execute("UPDATE w5.publish_manifest SET head=false WHERE head")
            db.execute("UPDATE w5.publish_manifest SET head=true WHERE release_id=%s",(live,))
        return dict(passed=True,day=str(day),slot_rows=[28,4,1],versions=n,restored=n,
              original_bytes=original,compressed_bytes=compressed,index_bytes=len(index),index_sha256=digest(index),
              permanent_row_changes_during_refresh=0,close_minute="23:59",daily_final=1,bootstrap=1,
              failed_close_rolled_back=True,repeat_new_closes=0,repeat_new_indexes=0,read_and_rls_ms=elapsed,
              limited_children=limited,projected=result,per_snapshot_pg_payload_bytes=round(fact_bytes),
              estimate_520=dict(families=520,children=3640,observations=96,
                 rolling_payload_mib=round((children+parents+shop)*130/2**20,3),
                 compressed_mib_day=round((compressed+len(index))/n*96*130/2**20,3),
                 anchor_and_final_payload_mib_day=round(fact_bytes*2*130/2**20,3)))
