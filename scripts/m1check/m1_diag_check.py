"""Isolated PG18 diagnostic smoke test. Local fixtures only, no source or network calls."""
from datetime import datetime, timedelta, timezone
import os

import psycopg


def _guard(db, expected):
    assert db.info.dbname == "test_m1" and db.info.host in ("127.0.0.1", "::1", "localhost")
    assert db.info.port not in (5432, 55471) and db.autocommit
    assert db.execute("""SELECT current_database(),current_user,session_user,
                   inet_client_addr() IN ('127.0.0.1','::1'),inet_server_addr() IN ('127.0.0.1','::1'),
                   current_setting('server_version_num')::integer/10000""").fetchone() == (
                       "test_m1", expected, expected, True, True, 18)


def run(env):
    from w3_identity import STORE
    import v6_focus as focus
    from w4_cache_job import write
    from w4_rank_diag import append

    if not __debug__ or focus.PAIRS is not focus._EXAMPLE or os.getenv("RUIYI_FOCUS_OPENAPI"):
        raise RuntimeError("diagnostic fixture requires isolated test identities")
    child = min(focus.CHILDREN)
    words = ["synthetic daily term", "synthetic other term"]
    # Keep the fixture observations outside the application's current reporting window.
    start = datetime(2003, 12, 30, 8, tzinfo=timezone.utc)
    day = (start - timedelta(days=1)).date()
    payload = dict(status=200, cost_credits=1, data=dict(
        queryPeriod=dict(startDate=str(day), endDate=str(day)), total=3,
        list=[dict(country="US", searchTerm=words[0], ranks=[
            dict(rankTime="2003-12-30T02:30:00+00:00",position="or",page=1,pageRank=4,totalRank=4)])]))
    with (psycopg.connect(env.owner,autocommit=True) as owner,
          psycopg.connect(env.app,autocommit=True,application_name="ruiyi-ads-history") as app):
        _guard(owner, "postgres")
        _guard(app, "ruiyi_pc_app")
        assert owner.execute("""SELECT relrowsecurity,relforcerowsecurity,
                 has_table_privilege('ruiyi_pc_app',oid,'INSERT'),
                 has_table_privilege('ruiyi_pc_app',oid,'SELECT,UPDATE,DELETE,TRUNCATE'),
                 has_table_privilege('ruiyi_web_reader',oid,'SELECT,INSERT,UPDATE,DELETE,TRUNCATE')
                 FROM pg_class WHERE oid='w4.xiyou_daily_diag'::regclass""").fetchone()==(
                     True,True,True,False,False)

        def record(offset):
            slot=start+timedelta(hours=4*offset)
            app.execute("INSERT INTO w4.xiyou_run(store_id,marketplace,slot) VALUES (%s,'US',%s)",
                        (STORE,slot))
            write(app,slot,0,words,asin=child,day=day,payload=payload)

        record(0)
        with owner.transaction():
            owner.execute("SELECT pg_advisory_xact_lock(hashtextextended('w4:rank_diag',0))")
            record(1)
        # The locked slot already has cache and cost, but no metadata. Deliberately
        # collide the second diagnostic key and verify the first insert rolls back.
        locked_slot=start+timedelta(hours=4)
        assert owner.execute("SELECT count(*) FROM w4.xiyou_daily_diag WHERE slot=%s",
                             (locked_slot,)).fetchone()==(0,)
        try:
            append(app,locked_slot,0,child,[words[0],words[0]],day,payload)
        except psycopg.errors.UniqueViolation:
            pass
        else:
            raise AssertionError("duplicate diagnostic key did not abort")
        assert app.info.transaction_status==psycopg.pq.TransactionStatus.IDLE
        assert owner.execute("SELECT count(*) FROM w4.xiyou_daily_diag WHERE slot=%s",
                             (locked_slot,)).fetchone()==(0,)
        record(2)
        app.execute("SET application_name='synthetic-nonworker'")
        record(3)
        counts=owner.execute("""SELECT count(*),count(DISTINCT combo),count(DISTINCT slot),
                 count(*) FILTER(WHERE offset_hits=0 AND pacific_hits=1 AND reason='pacific_only'),
                 count(*) FILTER(WHERE truncated AND NOT exact_match AND reason='truncated_missing')
                 FROM w4.xiyou_daily_diag WHERE report_day=%s""",(day,)).fetchone()
        assert counts==(4,2,2,2,2), "diag_counts"
        assert owner.execute("""SELECT count(*),sum(credits) FROM w4.xiyou_cost WHERE
                 slot BETWEEN %s AND %s AND operation='rank' AND result='ok'""",
                             (start,start+timedelta(hours=12))).fetchone()==(4,4)
        assert owner.execute("""SELECT count(*) FROM w4.xiyou_keyword_rank_cache
                 WHERE report_day=%s AND status='unobserved'""",(day,)).fetchone()==(8,)
        size,=owner.execute("SELECT pg_total_relation_size('w4.xiyou_daily_diag')").fetchone()
        assert 0<size<4*1024**2
        try:
            app.execute("SELECT count(*) FROM w4.xiyou_daily_diag")
        except psycopg.errors.InsufficientPrivilege:
            pass
        else:
            raise AssertionError("application read privilege")
    return dict(passed=True,forced_rls=True,diag_rows=4,observations=8,cost_rows=4,
                lock_skip=True,write_rollback=True,identity_skip=True,denied_read=True,table_bytes=size)
