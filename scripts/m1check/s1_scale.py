"""Bounded load of the actual paginated S1 read paths, isolated from the UI database."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from threading import Barrier
from time import monotonic
from types import SimpleNamespace
from unittest.mock import patch

import psycopg
from psycopg.conninfo import make_conninfo
from psycopg import sql
from psycopg.types.json import Jsonb

import seed
import sample
from s1_fixture import PT, at, proof

BATCH=8


def init(env,n):
    assert n in (4,520)
    target=f"test_s1_{n}"
    with psycopg.connect(env.owner,autocommit=True) as db:
        from m1_diag_check import _guard
        _guard(db,"postgres")
        db.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(target)))
    families={f"Q{i:09}":[f"X{i:09}"] for i in range(n)}
    parents=sorted(families)
    with psycopg.connect(make_conninfo(env.owner,dbname=target)) as db:
        assert db.info.dbname==target and db.info.host=="127.0.0.1"
        seed._schema(db,env.accounts)
        days=seed._calendar(db,families)
        for name in ("m1_alerting","m3_action_access","m3_budget_access"):
            db.execute(sample.sql_file(name))
        d=days[-2]
        db.execute("""INSERT INTO w5.ad_catalog_receipt
            (store_id,sid,marketplace,scope_version,catalog_id,through_day,evidence)
            VALUES (%s,%s,'US',1,%s,%s,'{}')""",(seed.STORE,seed.SID,seed.CATALOG,days[-1]))
        db.execute("INSERT INTO w5.ad_catalog_release VALUES(%s,%s,'US',%s,%s)",
                   (seed.STORE,seed.SID,seed.RELEASE,seed.CATALOG))
        params=(seed.CATALOG,d)
        db.execute("""CREATE TEMP TABLE s1_ads AS SELECT parent_asin AS parent,child_asin AS child,
                  (800000000+row_number() OVER (ORDER BY parent_asin,j))::text AS cid,j
                  FROM w5.sys_scope_rule CROSS JOIN generate_series(1,%s) j""",(BATCH,))
        db.execute("""INSERT INTO w5.ad_directory(store_id,catalog_id,parents,ad_type,campaign_id,group_id,
              asins,observed_day,state,daily_budget,name)
              SELECT 'GOTONOVO-US',%s,ARRAY[parent],'SP',cid,'',ARRAY[child],%s,'ENABLED',10,'活动'||cid
              FROM s1_ads""",(seed.CATALOG,days[-1]))
        db.execute("""INSERT INTO w5.ad_channel_day
              SELECT 'GOTONOVO-US',%s,ARRAY[parent],'SP',cid,'',%s,'',120,15,11,ARRAY[1,1,1,1],
              ARRAY[20,20,20,20] FROM s1_ads""",params)
        db.execute("""INSERT INTO w5.dm_campaign_daily(store_id,sid,marketplace,pacific_date,batch_id,
              data_version,parents,campaign_id,asins,budget,state,placement_complete)
              SELECT store_id,sid,marketplace,pacific_date,batch_id,data_version,ARRAY[parent],
                     cid,ARRAY[child],10,'ENABLED',true FROM w5.publish_day CROSS JOIN s1_ads
              WHERE domain='ads' AND pacific_date=%s""",(d,))
        db.execute("""INSERT INTO w5.dm_ad_group_daily(store_id,sid,marketplace,pacific_date,batch_id,
              data_version,parents,campaign_id,group_id,asins,active_asins,campaign_parents,
              term_state,config_complete,negative_complete)
              SELECT store_id,sid,marketplace,pacific_date,batch_id,data_version,ARRAY[parent],cid,
                     cid||'1',ARRAY[child],ARRAY[child],ARRAY[parent],'ready',true,true
              FROM w5.publish_day CROSS JOIN s1_ads WHERE domain='ads' AND pacific_date=%s""",(d,))
        db.execute("""INSERT INTO w5.dwd_ad_config_change_log(store_id,sid,marketplace,pacific_date,batch_id,
               data_version,parents,campaign_id,entity_type,entity_id,changed_at_utc,event_key,
               observation_type,change_source,slot_complete,kind,action,source_label,before_value,after_value)
               SELECT store_id,sid,marketplace,pacific_date,batch_id,data_version,ARRAY[parent],cid,'campaign',
                  cid,%s,cid||'-manual','operation','manual',true,'budget','调整预算','网页手动','5','10'
               FROM w5.publish_day CROSS JOIN s1_ads WHERE domain='ads' AND pacific_date=%s""",
                   (at(d,"12:00:00"),d))
        records=db.execute("SELECT cid,parent,j FROM s1_ads ORDER BY cid").fetchall()
        refs=[]
        for pos in range(2):
            t=at(d,f"{17+pos}:00:00")
            rows={cid:[11 if pos or j%2 else 9,16,500,10,"ENABLED",[p]] for cid,p,j in records}
            refs.append(proof(db,"spend",d,t,parents,dict(rows=rows,setting_at=t.isoformat())))
        db.execute("""INSERT INTO alerting.incident(public_id,subject,series_key,admitted,category,parents,
             verdict,severity,business_day,updated_at,body)
             SELECT md5(cid),md5('k'||cid),md5('s'||cid),true,'budget',ARRAY[parent],'hit',
                  CASE WHEN j%%2=0 THEN 'P1' ELSE 'P0' END,%s,now(),
                  jsonb_build_object('scene',jsonb_build_object('campaign_id',cid,'ad_type','SP',
                      'parent_asin',parent),'rule','spend','object','活动'||cid,
                      'proofs',%s::jsonb,'title','日预算消耗较快') FROM s1_ads""",(d,Jsonb(refs)))
        db.execute("ANALYZE alerting.incident")
        db.execute("ANALYZE alerting.source_proof")
        db.execute("ANALYZE w5.dwd_ad_config_change_log")
        db.execute("ANALYZE w5.dm_campaign_daily")
    return make_conninfo(env.reader,dbname=target),parents


def measure(env,n):
    from collections import Counter
    from statistics import median
    from threading import BrokenBarrierError

    # Each worker owns one slot. No identity, query, exception text or connection
    # parameters may cross this boundary, even on initialization/teardown errors.
    outcomes={}
    def stats(indices):
        indices=list(indices)
        results=[outcomes[i] for i in indices if i in outcomes]
        errors=Counter(error for error,_ in results if error)
        times=sorted(t for error,t in results if not error)
        def percentile(p):
            # Preserve W19's nearest ranks (positions 25 and 48 for 50 reads).
            return round(times[(len(times)*p+99)//100-1],2) if times else None
        return dict(requests=len(results),completed=len(times),failed=sum(errors.values()),
                    not_started=len(indices)-len(results),errors=dict(sorted(errors.items())),
                    timeouts=sum(v for k,v in errors.items() if k.endswith("_timeout")),
                    scope_errors=errors["scope"],p50_ms=percentile(50),p95_ms=percentile(95),
                    median_ms=round(median(times),2) if times else None,max_ms=percentile(100))

    def receipt(stage_error=None):
        total=stats(range(50))
        groups=dict(all_scope=stats(i for i in range(50) if i%10==0),
                    restricted=stats(i for i in range(50) if i%10!=0),
                    rising_only=stats(i for i in range(50) if i%3==1),
                    all_items=stats(i for i in range(50) if i%3!=1))
        ok=(stage_error is None and total["completed"]==50 and total["failed"]==0
            and total["timeouts"]==total["scope_errors"]==total["not_started"]==0)
        return dict(passed=ok,parents=n,campaigns=n*BATCH,concurrent_readers=total["requests"],
                    all_scope=groups["all_scope"]["requests"],restricted=groups["restricted"]["requests"],
                    rising_requests=groups["rising_only"]["requests"],groups=groups,
                    stage_error=stage_error,latency_samples="completed",**total)

    if not __debug__ or n not in (4,520):
        return receipt("invalid_configuration")
    try:
        from m1_db import Session, set_local
        from m1_read import listing
        from w5_runtime import head
        dsn,parents=init(env,n)
    except Exception:
        return receipt("initialization")
    barrier=Barrier(50,timeout=45)
    class ScopeError(AssertionError):
        pass

    def request(i):
        owned=parents if i%10==0 else [parents[(i*37)%n]]
        access=SimpleNamespace(parents=frozenset(owned),unrestricted=len(owned)==n,scope_version=1,
                  roster=tuple((p,"X"+p[1:]) for p in owned),permissions={"ads:read"},allows=lambda perm,**k:perm=="ads:read")
        with psycopg.connect(dsn,connect_timeout=10) as db:
            db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
            db.execute("SET LOCAL statement_timeout='45s'")
            db.execute("SET LOCAL jit=off")
            ctx=head(db,access,physical=True)
            set_local(db,store=seed.STORE,actor="reader"+str(i),role="operator",admin=0,
                      parents=",".join(owned),categories="budget")
            session=Session(db,access,"reader"+str(i),{"alerts:read"},datetime.now(timezone.utc),ctx)
            rising=i%3==1
            barrier.wait()
            start=monotonic()
            page=listing(session,dict(sort="priority",rising_only=str(int(rising)),page_size="20"))
            elapsed=(monotonic()-start)*1000
            expected=len(owned)*BATCH
            # Check for disclosures before totals/order: a foreign row must
            # still count as an authorization failure when totals are wrong.
            for row in page["items"]:
                if not row["parents"] or not set(row["parents"])<=set(owned) or "proofs" in row:
                    raise ScopeError()
            assert page["counts"]["budget_rising"]==expected//2
            assert page["total"]==expected//(2 if rising else 1)
            assert len(page["items"])==min(20,page["total"])
            for pos,row in enumerate(page["items"]):
                assert row["parents"] and set(row["parents"])<=set(owned)
                ev=row["budget_evidence"]
                assert ev["cause_type"]==("spend_rising" if pos<expected//2 else "spend_flat")
                assert "proofs" not in row
            return elapsed

    def collect(i):
        try:
            elapsed=request(i)
        except ScopeError:
            error="scope"
        except AssertionError:
            error="validation"
        except BrokenBarrierError:
            error="barrier_timeout"
        except (TimeoutError,psycopg.errors.ConnectionTimeout):
            error="connection_timeout"
        except psycopg.errors.QueryCanceled:
            error="statement_timeout"
        except psycopg.Error:
            error="database"
        except Exception:
            error="worker"
        else:
            outcomes[i]=(None,elapsed)
            return
        outcomes[i]=(error,None)

    try:
        with patch.dict("os.environ",RUIYI_M1_ENABLED="1"), ThreadPoolExecutor(max_workers=50) as workers:
            list(workers.map(collect,range(50)))
    except Exception:
        return receipt("executor")
    return receipt()
