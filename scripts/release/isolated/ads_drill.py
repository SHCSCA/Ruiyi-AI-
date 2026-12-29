"""Read three retained pilot pages in a read-only source snapshot. Write only to test_ads."""
from datetime import date
from pathlib import Path
from types import SimpleNamespace

from lx_contract import V3_VERSION
import v6_ad_verified as verified
import v6_focus as focus
from v6_focus_schema import schema
from v6_lingxing_pg import bound
from v6_metrics import PT
from v6_release import require
from v6_store import digest,install,register_dictionary
from w12_hour_repair import CASES,retrieve,write_verified
import w5_ads_objects as projections


def setup(root,db,scope):
    def ddl(name):
        return (Path(root)/"pilot"/name).read_text("utf8")
    install(db,*scope[:2])
    register_dictionary(db,V3_VERSION)
    immutable=schema()
    db.execute(immutable[immutable.index("CREATE FUNCTION v6.focus_immutable()"):immutable.index("CREATE TRIGGER focus_immutable")])
    db.execute(ddl("w5_schema.sql").split("ALTER TABLE w5.sys_scope_rule ENABLE")[0])
    db.execute(ddl("w5_ads.sql"))
    db.execute(ddl("w12_hours.sql"))


def _plan(db,sql,params):
    record=db.execute("EXPLAIN (ANALYZE,BUFFERS,FORMAT JSON) "+sql,params).fetchone()[0][0]
    nodes=[]
    def visit(step):
        node=step["Node Type"]
        nodes.append(dict(node=node,relation=step.get("Relation Name"),index=step.get("Index Name"),
                          rows=int(step["Actual Rows"]),loops=int(step["Actual Loops"]),
                          parallel=bool(step.get("Parallel Aware")),hit=int(step.get("Shared Hit Blocks",0)),
                          read=int(step.get("Shared Read Blocks",0))))
        for next_node in step.get("Plans",()):
            visit(next_node)
    visit(record["Plan"])
    return dict(execution_ms=float(record["Execution Time"]),planning_ms=float(record["Planning Time"]),nodes=nodes)


def compare_plans(db):
    """Same PK, columns, guards, signed-off query shape and rows. No planner overrides."""
    db.execute("""CREATE SCHEMA bench;
        CREATE TABLE bench.ods_record (LIKE v6.ods_record INCLUDING ALL);
        INSERT INTO bench.ods_record(batch_id,page_no,row_no,raw_payload)
        SELECT encode(sha256(convert_to('synthetic-'||b::text,'UTF8')),'hex'),1,n,
          jsonb_build_object('profile_id',123,'report_date','2026-12-27',
                            'campaign_id',1,'ad_group_id',n,'cost',0,'orders',0,'impressions',n)
        FROM generate_series(1,1024) AS batches(b) CROSS JOIN generate_series(1,156) AS groupset(n);
        ANALYZE bench.ods_record""")
    query=SimpleNamespace(profile_id="123",ad_type="SP")
    batch=digest("synthetic-500")
    ref=SimpleNamespace(day=date(2026,12,27),batch_id=batch,variant="")
    account,guard,unique=verified._payload_guard(5,query)
    legacy=f"""WITH picked AS (SELECT * FROM jsonb_to_recordset(%s::jsonb)
             p(bid text,variant text,day text,channel text)),
         origin AS (SELECT p.*,o.raw_payload AS a FROM picked p
                    JOIN bench.ods_record o ON o.batch_id=p.bid)
         SELECT p.bid,count(*),bool_and(coalesce(a->>'{account}'=%s AND ({guard}),false)),{unique}
         FROM origin p GROUP BY p.bid"""
    new,params=verified.verification_query(query,5,[ref])
    new=new.replace("v6.ods_record","bench.ods_record")
    before=_plan(db,legacy,params)
    after=_plan(db,new,params)
    require(db.execute(legacy,params).fetchall()==db.execute(new,params).fetchall()==[(batch,156,True,True)],
            "different_ods_validation")
    require(not any(n["relation"]=="ods_record" and n["node"]=="Seq Scan" for n in after["nodes"])
            and any(n["index"] for n in after["nodes"]),"missing_ods_index")
    return dict(synthetic=True,batches=1024,rows_per_batch=156,expected_rows=156,before=before,after=after,
                outputs_equal=True,after_sequential_scan=False)


def links(src,scope):
    rows=src.execute("""SELECT g.pacific_date,g.campaign_id,g.group_id,g.asins
            FROM w5.publish_manifest m JOIN w5.publish_day d USING(store_id,sid,marketplace,release_id)
            JOIN w5.dm_ad_group_daily g USING(store_id,sid,marketplace,pacific_date,batch_id)
            WHERE m.store_id=%s AND m.sid=%s AND m.marketplace='US' AND m.head AND d.domain='ads'
              AND d.pacific_date=ANY(%s::date[]) AND g.parents <@ %s::text[] AND g.asins <@ %s::text[]""",
            (*scope[:2],list(CASES),sorted(focus.PARENTS),sorted(focus.CHILDREN))).fetchall()
    result={(d,c,g):SimpleNamespace(members=set(a)) for d,c,g,a in rows}
    require(len(rows)==len(result) and {d for d,c,g in result}==set(CASES),"hour_drill_links")
    return result


def project(db,scope,approved,cases):
    # Reuse production W5 projection against the scoped group membership copied above.
    owner={c:p for p in focus.PARENTS for c in focus.members(p)}
    keys={d:digest("isolated-hour-"+str(d)) for d in CASES}
    def add(table,d,parents,c,g,h,*numbers):
        require(table=="ad_group_hour" and set(parents)<=focus.PARENTS and numbers[0]>=0,"invalid_hour")
        db.execute("""INSERT INTO w5.ad_group_hour
            (store_id,sid,marketplace,pacific_date,batch_id,data_version,parents,
             campaign_id,group_id,hour_label,impressions,clicks,spend,orders,sales)
            VALUES(%s,%s,'US',%s,%s,1,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
            (*scope[:2],d,keys[d],parents,c,g,h,*numbers))
    stamp=db.execute("SELECT clock_timestamp()").fetchone()[0]
    ctx=dict(store_id=scope[0],sid=scope[1],last=stamp.astimezone(PT).date(),published=stamp)
    session=SimpleNamespace(db=db,ctx=ctx,profile=scope[2],links=approved)
    writer=SimpleNamespace(db=db,scope=scope,days=keys,add=add,
                           parents=lambda members:sorted({owner[c] for c in members}))
    projections.hours(writer,session)
    for day,entry in zip(CASES,cases,strict=True):
        visible=db.execute("""SELECT campaign_id,group_id,hour_label FROM w5.ad_group_hour
                    WHERE pacific_date=%s""",(day,)).fetchall()
        blocked=db.execute("""SELECT campaign_id,group_id FROM w5.ad_group_hour_issue
                    WHERE pacific_date=%s""",(day,)).fetchall()
        source=db.execute("""SELECT r.raw_payload->>'campaign_id',r.raw_payload->>'group_id',
                 (r.raw_payload->>'hour')::int,(r.raw_payload->>'impressions')::bigint
             FROM v6.ods_record r JOIN v6.sys_batch b USING(batch_id)
             WHERE b.first_day=%s""",(day,)).fetchall()
        expected_bad={(c,g) for c,g,h,i in source if i<0 and (day,c,g) in approved}
        expected={(c,g,h) for c,g,h,i in source if (day,c,g) in approved and (c,g) not in expected_bad}
        require(visible and set(visible)==expected and set(blocked)==expected_bad,"group_projection_mismatch")
        entry.update(projected_rows=len(visible),projected_groups=len({(c,g) for c,g,h in visible}),
                     projected_alerts=len(blocked))


def run(root,db,src):
    require(db is not src and db.autocommit and db.execute("""SELECT current_database(),current_user,
              current_setting('port'),current_setting('server_version_num')::int/10000,inet_server_addr() IS NULL,
              to_regnamespace('v6')""").fetchone()==("test_ads","ruiyi","58917",18,True,None),
              "wrong_ad_fixture")
    require(src.execute("""SELECT current_database(),current_user,current_setting('port'),
              current_setting('transaction_read_only'),current_setting('transaction_isolation')""").fetchone()
              ==("ruiyi","ruiyi","5432","on","repeatable read"),"unguarded_ad_source")
    focus.require_private_roster()
    focus.enable(independent=True)
    scope=bound(src)
    receipts=[retrieve(src,scope,d) for d in CASES]
    approved=links(src,scope)
    setup(root,db,scope)
    with db.transaction():
        cases=[write_verified(db,item) for item in receipts]
        repeated=[write_verified(db,item) for item in receipts]
        require(all(x["replayed"] for x in repeated),"hour_review_idempotence")
        totals=db.execute("""SELECT (SELECT count(*) FROM v6.ods_response),
             (SELECT count(*) FROM v6.ods_record),(SELECT count(*) FROM v6.hour_group_isolation)""").fetchone()
        require(totals==(3,654,4),"missing_hour_receipts")
        project(db,scope,approved,cases)
    return dict(passed=True,source_read_only=True,upstream_calls=0,retained_pages=3,raw_rows=654,
                isolated_groups=4,repeat_new_rows=0,days=cases,plans=compare_plans(db))
