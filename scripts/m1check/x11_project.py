"""W20 -> S1.1 -> W20. Pin each read to a real newly published synthetic batch."""
from collections import defaultdict
from datetime import datetime
from hashlib import sha256
from types import SimpleNamespace
import runpy
from unittest.mock import patch

import psycopg
from psycopg import sql
from seed import STORE
from http_checks import login,expect
import s1_integrity
from m1_diag_check import _guard
from x11_fixture import D1,D2,DAY,WORD,OTHER,time_on,legacy_row


def publish(env,old=None):
    from v6_store import digest,canonical
    import w5_publish as release
    import w5_rank_project as rank
    with psycopg.connect(env.owner,autocommit=True) as db:
        _guard(db,"postgres")
        with db.transaction():
            db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
            source,product,scope,ver,first,last,closed,published,cut,head,sid=db.execute("""
                SELECT source_release_id,product_digest,scope_id,scope_version,first_day,last_day,
                       closed_through,published_at,ad_cutoff,release_id,sid FROM w5.publish_manifest
                 WHERE store_id=%s AND head FOR UPDATE""",(STORE,)).fetchone()
            cohort=db.execute("""SELECT parent_asin,child_asin,scope_version FROM w5.sys_scope_rule
                                 WHERE active AND scope_version=%s ORDER BY 1,2""",(ver,)).fetchall()
            ctx=dict(release_id=source,store_id=STORE,marketplace="US",scope_id=scope,scope_version=ver,
                manifest_sha256=product,sid=sid,first=first,last=last,closed_through=closed,published=published,
                ad_cutoff=cut)
            h=digest(canonical(cohort))
            if old:
                legacy=runpy.run_path(str(old/"w5_rank_project.py"))
                slot,marker=legacy["watermark"](db,ctx)
                batch=digest(canonical(["w5-rank/1",h,marker]))
                project=legacy["project"]
            else:
                slot,batch=release._keywords(db,ctx,h)
                project=rank.project
            mapping=defaultdict(dict)
            days=db.execute("""SELECT domain,pacific_date,batch_id FROM w5.publish_day WHERE release_id=%s
                ORDER BY array_position(ARRAY['product','parent','ads','xiyou'],domain),pacific_date""",
                (head,)).fetchall()
            for domain,day,original in days:
                mapping[domain][day]=batch if domain=="xiyou" else original
            assert len(days)==1460 and closed==D2
            origin=dict(db.execute("""SELECT pacific_date,source_batch FROM w5.publish_day
                           WHERE release_id=%s AND domain='product'""",(head,)))
            ctx.update(batches=origin,rank_key=batch,rank_cutoff=slot)
            fingerprint=digest(canonical([source,product,h,[[k,str(d),b] for k,v in mapping.items()
                                                            for d,b in v.items()]]))
            release._stage(db,ctx,fingerprint,mapping,(head,))
            result=project(db,ctx)
            assert result["ranks"]>=14
            target=ctx["publish_id"]
            db.execute("""INSERT INTO w5.ad_catalog_release SELECT store_id,sid,marketplace,%s,catalog_id
                             FROM w5.ad_catalog_release WHERE release_id=%s""",(target,head))
            db.execute("""INSERT INTO w5.term_release SELECT store_id,sid,marketplace,%s,calendar_id
                             FROM w5.term_release WHERE release_id=%s""",(target,head))
            db.execute("UPDATE w5.publish_manifest SET head=false WHERE release_id=%s",(head,))
            db.execute("UPDATE w5.publish_manifest SET head=true WHERE release_id=%s",(target,))
            rows=db.execute("""SELECT pacific_date,status,organic,organic_page,organic_page_rank,
                              advertising,ad_page,ad_page_rank,observed_at FROM w5.keyword_rank
                  WHERE store_id=%s AND batch_id=%s AND child_asin=%s AND keyword=%s
                   AND pacific_date IN (%s,%s) ORDER BY pacific_date""",
                      (STORE,batch,env.target_child,WORD,D1,D2)).fetchall()
            env.release=target
            env.cutoff=slot
            env.batch=batch
    return dict(passed=True,version=target,key=batch,cutoff=slot,points=rows,**result)


def old_head(env,old):
    doc=publish(env,old)
    assert [r[1] for r in doc["points"]]==["unobserved","unranked"]
    return doc


def corrected(env):
    doc=publish(env)
    a,b=doc["points"]
    assert a[1:8]==("ranked",68,2,20,None,None,None) and a[8]==time_on(D2+DAY,8)
    assert b[1:8]==("ranked",55,2,7,5,3,5) and b[8]==time_on(D2+DAY,12)
    return doc


def no_regression(env):
    initial=env.batch
    with psycopg.connect(env.owner,autocommit=True) as db:
        _guard(db,"postgres")
        with db.transaction():
            # Additional old-format observations simulate a delayed negative, a
            # one-sided update and a late failure without another provider call.
            for j,(word,hour,status) in enumerate(((WORD,16,"unranked"),(WORD,20,"unobserved"),
                                                    (OTHER,20,"failed"))):
                legacy_row(db,env.target_child,word,D2,time_on(D2+DAY,hour),status,ordinal=71+j)
            legacy_row(db,env.target_child,OTHER,D2,time_on(D2+DAY,16),"ranked",
                       (23,None,1,23,None,None),ordinal=74)
    new=corrected(env)
    assert initial!=env.batch
    with psycopg.connect(env.owner) as db:
        pairs=db.execute("""SELECT k.keyword,k.organic,k.advertising,k.observed_at,q.query_at,q.origin,
                  k.organic_page,k.organic_page_rank,k.ad_page,k.ad_page_rank,
                  octet_length(q.source_ref),octet_length(q.query_ref)
                  FROM w5.keyword_rank k JOIN w5.keyword_rank_query q
                    USING(store_id,sid,marketplace,child_asin,keyword,pacific_date,batch_id)
                  WHERE k.batch_id=%s AND k.child_asin=%s AND k.pacific_date=%s""",
                  (env.batch,env.target_child,D2)).fetchall()
        assert len(pairs)==2 and all(x[1:]==(55,5,time_on(D2+DAY,12),time_on(D2+DAY,20),
                                               "repair",2,7,3,5,32,32) for x in pairs)
        assert db.execute("""SELECT count(*) FROM w5.keyword_rank WHERE batch_id=%s
                              AND keyword=%s AND status='ranked' AND pacific_date=%s""",
                              (initial,WORD,D2)).fetchone()==(1,)
    return dict(**new,prior=initial,negative_results_preserved=3,partial_rejected=True,independent_times=True)


def alerts(env):
    from m1_source_daily import rank_days
    from m1_rule_terms import ranks
    from m1_store import DEFAULTS
    child,word=env.control
    watch={**env.watch,child:env.watch[child]+[word]}
    owners={a:p for p,children in env.families.items() for a in children}
    facts={}
    with psycopg.connect(env.owner) as db:
        def put(kind,key,d,payload):
            facts[d]=payload
        rank_days(SimpleNamespace(db=db,args=dict(rank_cut=env.cutoff,closed=D2,store=STORE,
                  release=env.release),roster=owners,watch=watch,closed=D2,put=put))
    def get(kind,d,key):
        return dict(watch=watch,owners=owners) if kind=="head" else facts.get(d,{})
    scope=SimpleNamespace(meta=lambda d:{"titles":{}},replaying=True,get=get)
    assert not facts[D2]["rows"] and not facts[D1]["rows"]
    signals=list(ranks(scope,D2,dict(rules=DEFAULTS)))
    assert not any(r["verdict"]=="hit" for r in signals)
    assert sum(r["rule"]=="rank_feed" and r["verdict"]=="waiting" for r in signals)==4
    positives=list(ranks(scope,D2-7*DAY,dict(rules=DEFAULTS)))
    assert any(r["rule"]=="organic" and r["verdict"]=="hit" and r["object"]==word for r in positives)
    return dict(passed=True,repair_alerts=0,still_waiting=4,real_next_day_gate=True,
                two_day_positive_control=True)


def lookup(env,url,new,corrected):
    at="/api/v2/products/"
    path=at+env.target_child+"/core-keywords"
    with login(env,url,"admin") as c:
        assert c.get("/workbench-next").status_code==200
        ctx=expect(c.get("/api/v2/operations/context"))
        assert ctx["release_id"]==env.release
        kid=expect(c.get(path,params={"release_id":env.release}))
        family=expect(c.get(at+"parents/"+env.parent+"/core-keywords",params={"release_id":env.release}))
        assert kid["through"]==family["through"]==str(D2)
        entry,=[x for x in kid["items"] if x["term"]==WORD]
        group,=[x for x in family["items"] if x["term"]==WORD]
        twin,=[x for x in group["children"] if x["child_asin"]==env.target_child]
        assert twin["history"]==entry["history"] and len(entry["history"])==30
        points={a["day"]:a for a in entry["history"]}
        pair=[points[str(d)] for d in (D1,D2)]
        if corrected:
            assert [[v[k] for k in ("organic","organic_page","organic_page_rank","advertising","ad_page",
                    "ad_page_rank")] for v in pair]==[[68,2,20,None,None,None],[55,2,7,5,3,5]]
        else:
            assert [x["status"] for x in pair]==["unobserved","unranked"]
        if new:
            assert datetime.fromisoformat(entry['last_query_at'])==time_on(D2+DAY,20)
            assert entry["last_ranked_day"]==str(D2)
            assert [points[str(D2-i*DAY)]["status"] for i in range(5)]==[
                     "ranked","ranked","unobserved","failed","not_queried"]
            assert kid["next_day"]==family["next_day"]==str(D2+DAY)
        with login(env,url,"viewer") as viewer:
            assert viewer.get(path).status_code==403
        with login(env,url,"operator") as own:
            assert expect(own.get(path))["items"] and own.get(at+env.control[0]+"/core-keywords").status_code==403
    return dict(passed=True,release=env.release,history=30,child_parent_agree=True,
                statuses=[x["status"] for x in pair],restricted=True)


def snapshot(env):
    with patch.object(s1_integrity,"RELEASE",env.release):
        snap=s1_integrity.snapshot(env)
    with psycopg.connect(env.owner) as db:
        for table in ("w4.xiyou_rank_attempt","w4.xiyou_rank_repair_gate","w4.xiyou_cost",
                      "w4.xiyou_keyword_rank_cache","w4.xiyou_rank_trend_days","w4.xiyou_rank_backfill",
                      "w4.xiyou_run","w5.keyword_rank","w5.keyword_rank_query","w5.publish_day","w5.publish_manifest"):
            h=sha256()
            n=0
            for row, in db.execute(sql.SQL("SELECT to_jsonb(t)::text FROM {} t ORDER BY 1").format(
                    sql.Identifier(*table.split(".")))):
                n+=1
                h.update(row.encode()+b"\n")
            snap["tables"][table]=dict(count=n,sha256=h.hexdigest())
    return snap
