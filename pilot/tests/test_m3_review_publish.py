"""Review proof tests. pg_contract is explicitly run inside a disposable test_m1 only."""
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from unittest import TestCase
from unittest.mock import Mock,patch

from psycopg.types.json import Jsonb
import psycopg

from lx_collect_routes import Job
import m3_review_publish as proof
from v6_ad_routes import Batch
from v6_focus_negative_snapshot import _VERSION
from v6_metrics import bounds
from v6_store import canonical,digest,scope_of

DAY=timedelta(days=1)
PROFILE="77"
DAY0=date(2026,12,21)
SID=42
STORE=proof.STORE


def report(day,variant,state,seen,*,size=1,ep=10,profile=PROFILE):
    job=Job(ep,SID,str(day),profile,target_type=variant)
    scope=dict(scope_of(job.path,job.filters),profile_id=profile)
    header=(digest(str((day,variant,seen))),job.path,digest(canonical(scope)),scope,SID,"USD",_VERSION,
            seen,"response",state,True,size,size,1,False,day,day)
    req=job.request(100,1,0,None)
    return header,[(1,req,size,size,seen)]


class Reread(TestCase):
    def test_both_reports_required_and_no_passage_of_time_upgrade(self):
        gate=bounds(DAY0+8*DAY)[0]
        for first,last,expected in ((gate,None,(False,False)),(gate-DAY,gate,(True,False)),
                                    (gate,gate-DAY,(True,False)),(gate,gate,(True,True))):
            self.assertEqual(proof._daily(DAY0,DAY0+45*DAY,first,last),expected)
        self.assertEqual(proof._daily(DAY0,DAY0+6*DAY,gate,gate),(True,False))

    def test_pacific_midnight_not_elapsed_192_hours(self):
        for d in (date(2026,3,1),date(2026,10,25)):
            gate=bounds(d+8*DAY)[0]
            self.assertNotEqual(gate-bounds(d)[0],8*DAY)
            self.assertEqual(proof._daily(d,d+7*DAY,gate,gate),(True,True))
            self.assertEqual(proof._daily(d,d+7*DAY,gate-timedelta(microseconds=1),gate),(True,False))

    def test_earliest_page_wins_and_bad_requests_never_qualify(self):
        seen=bounds(DAY0+8*DAY)[0]+timedelta(minutes=14)
        ctx=dict(sid=SID,published=seen,profile=PROFILE)
        head,rows=report(DAY0,"keyword","captured",seen,size=2)
        multi=(*head[:13],2,*head[14:])
        req=rows[0][1]
        pages=[(1,dict(req,offset=0),2,1,seen-timedelta(minutes=10)),(2,dict(req,offset=1),2,1,seen)]
        def grade(h,p):
            return proof._report(ctx,DAY0,"keyword","captured",head[0],h,p)
        self.assertEqual(grade(multi,pages),pages[0][-1])
        self.assertIsNone(grade(multi,pages[:1]))
        self.assertIsNone(grade(multi,[(*pages[0][:4],seen-DAY),pages[1]]))
        self.assertIsNone(grade(multi,[pages[0],(2,dict(req,report_date="2026-11-01"),2,1,seen)]))
        for i,value in ((0,"b"*64),(1,"other"),(2,"a"*64),(4,99),(5,"EUR"),(6,""),(8,"legacy"),
                        (9,"empty"),(10,False),(11,42),(13,2),(14,True),(15,DAY0-DAY)):
            broken=list(head)
            broken[i]=value
            self.assertIsNone(grade(tuple(broken),rows),i)
        self.assertIsNone(proof._report(ctx,DAY0,"target","captured",head[0],head,rows))

    def test_empty_leg_still_needs_a_valid_page_and_scope(self):
        seen=bounds(DAY0+7*DAY)[0]
        ctx=dict(sid=SID,published=seen,profile=PROFILE)
        header,pages=report(DAY0,"target","empty",seen,size=0)
        def grade(h,p):
            return proof._report(ctx,DAY0,"target","empty",header[0],h,p)
        self.assertEqual(grade(header,pages),seen)
        self.assertIsNone(grade(header,[]))
        missing,_=report(DAY0,"target","empty",seen,size=0,profile=None)
        self.assertIsNone(grade(missing,pages))

    def test_negative_pair_uses_oldest_even_for_two_empty_lists(self):
        at=bounds(DAY0)[0]
        def item(kind,t,status="empty",bid="b"):
            return Batch(DAY0,"negative",kind,status,bid*64,first_received_at=t,received_at=t)
        a=item("keyword",at+timedelta(minutes=3),bid="a")
        b=item("target",at)
        self.assertEqual(proof.negative_time(DAY0,[a,b],at+DAY),at)
        for bad in ([a],[b,b],[a,item("target",at-DAY)],[a,item("target",at,"conflict")],
                    [a,item("target",at,bid="a")]):
            self.assertIsNone(proof.negative_time(DAY0,bad,at+DAY))

    def test_rollup_inherits_exact_physical_release(self):
        db=Mock()
        db.execute.return_value.fetchone.return_value=(True,)
        module=Mock()
        with patch.dict("sys.modules",m3_review_rollup=module),patch.object(proof,"_context",
                return_value={"release_id":1500000002}),patch.object(proof,"_project_days",
                return_value=0),patch.object(proof,"_negatives",return_value=0):
            proof.project(db,1500000002)
        module.project.assert_called_once_with(db,1500000002)


def _sample(db):
    # Minimal synthetic originals. The W12 fixture has two independently signed
    # report references per day. Only the last 30 closed dates may be projected.
    db.execute("""CREATE TABLE v6.sys_batch(batch_id text PRIMARY KEY,store_id text,sid bigint,endpoint text,
              scope_id text,scope jsonb,currency text,contract_version text,received_at timestamptz,
              source_kind text,state text,verified_at timestamptz,expected_rows bigint,received_rows bigint,
              page_count integer,issues jsonb,first_day date,last_day date);
         CREATE TABLE v6.ods_response(batch_id text,page_no integer,request jsonb,total bigint,
              row_count bigint,observed_at timestamptz,PRIMARY KEY(batch_id,page_no));
         CREATE TABLE v6.ods_record(batch_id text,page_no integer,row_no integer,raw_payload jsonb)""")
    head,latest,closed,cut=db.execute("""SELECT release_id,last_day,closed_through,ad_cutoff
                           FROM w5.publish_manifest WHERE head""").fetchone()
    assert latest==closed+DAY
    def add(day,kind,key,state,stamp,ep=10):
        (h,pages)=report(day,kind,state,stamp,size=0 if state=="empty" else 1,ep=ep)
        b,endpoint,scope_id,scope,_,currency,version,observed,origin,status,_,exp,n,pn,*_=h
        db.execute("""INSERT INTO v6.sys_batch VALUES
                (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,'{"blocking":[]}',%s,%s)""",
                 (key,STORE,SID,endpoint,scope_id,Jsonb(scope),currency,version,observed,origin,status,
                  observed,exp,n,pn,day,day))
        if day!=closed-11*DAY or kind!="keyword":
            for page,request,total,count,at in pages:
                db.execute("INSERT INTO v6.ods_response VALUES (%s,%s,%s,%s,%s,%s)",
                           (key,page,Jsonb(request),total,count,at))
    for d,kw,target in db.execute("""SELECT pacific_date,keyword_batch,target_batch FROM w5.term_receipt
                                 WHERE pacific_date BETWEEN %s AND %s""",(closed-29*DAY,closed)).fetchall():
        when=bounds(min(d+8*DAY,latest))[0]
        add(d,"keyword",kw,"captured",when)
        add(d,"target",target,"empty",when-DAY if d==closed-10*DAY else when)
    # Two verified empty #53 observations produce real timing evidence, even
    # though there are no enabled rows to infer a last-seen timestamp from.
    early=bounds(latest)[0]
    late=min(cut,early+timedelta(seconds=2))
    assert early<=late
    for variant,seen in (("keyword",early),("target",late)):
        add(latest,variant,digest("negative/"+variant),"empty",seen,53)
    return head,latest,closed,early


def _access(db,head,latest,closed,early):
    db.execute("SET LOCAL ROLE ruiyi_web_reader")
    db.execute("""SELECT set_config('w5.store',%s,true),set_config('w5.release',%s,true),
           set_config('w5.parents',%s,true),set_config('w5.all_parents','0',true)""",
           (STORE,str(head),db.scope_parent if hasattr(db,"scope_parent") else ""))
    assert db.execute("SELECT count(*) FROM w5.review_day_proof").fetchone()==(0,)
    parent=db.execute("SELECT current_setting('w5.parents',true)").fetchone()[0]
    assert not parent
    db.execute("RESET ROLE")
    parent=db.execute("SELECT min(parent_asin) FROM w5.sys_scope_rule").fetchone()[0]
    db.execute("SET LOCAL ROLE ruiyi_web_reader")
    db.execute("SELECT set_config('w5.parents',%s,true)",(parent,))
    days=db.execute("""SELECT pacific_date,complete,rechecked FROM w5.review_day_proof
                       ORDER BY pacific_date""").fetchall()
    assert len(days)==30 and sum(r[1] for r in days)==29 and sum(r[2] for r in days)==21
    mapping={d:(ok,eligible) for d,ok,eligible in days}
    assert mapping[closed-7*DAY]==(True,True) and mapping[closed-6*DAY]==(True,False)
    assert mapping[closed-10*DAY]==(True,False) and mapping[closed-11*DAY]==(False,False)
    assert db.execute("""SELECT parents,complete,observed_at FROM w5.review_negative_proof""").fetchall()==[
        ([parent],True,early)]
    db.execute("SELECT set_config('w5.release',%s,true)",(str(head-1),))
    for view in ("review_day_proof","review_negative_proof"):
        assert db.execute("SELECT count(*) FROM w5."+view).fetchone()==(0,)
    db.execute("RESET ROLE")
    return dict(visible_days=len(days),complete_days=29,rechecked_days=21,negative_empty_time=True)


def pg_contract(env):
    """Call from an unmodified cluster.instance() before running other test fixtures."""
    from m1_diag_check import _guard
    ddl=(Path(__file__).resolve().parents[1]/"m3_review_access.sql").read_text("utf8")
    with psycopg.connect(env.owner,autocommit=True) as db:
        _guard(db,"postgres")
        with db.transaction(force_rollback=True):
            db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
            db.execute("SET LOCAL search_path=pg_catalog")
            head,latest,closed,early=_sample(db)
            db.execute(ddl)
            db.execute(ddl)
            before=db.execute("""SELECT count(*),bool_and(relrowsecurity AND relforcerowsecurity AND
                    NOT has_table_privilege('ruiyi_web_reader',oid,'SELECT,INSERT,UPDATE,DELETE,TRUNCATE')
                    AND NOT has_table_privilege('ruiyi_pc_app',oid,'SELECT,INSERT,UPDATE,DELETE,TRUNCATE'))
                  FROM pg_class WHERE oid IN ('w5.review_day'::regclass,'w5.review_negative'::regclass)""").fetchone()
            assert before==(2,True)
            first=proof.project(db,profile=PROFILE)
            assert first["new_days"]==30 and first["new_groups"]==4
            assert proof.project(db,head,profile=PROFILE)==dict(new_days=0,new_groups=0,rollup=None)
            scope=_access(db,head,latest,closed,early)
            return dict(passed=True,**scope,repeat_unchanged=True,raw_access=False,forced_rls=2)
