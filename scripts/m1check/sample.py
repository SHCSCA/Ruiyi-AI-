"""Synthetic source, controlled projection, immutable evidence and reversible actions."""
from datetime import timedelta
from pathlib import Path
import os
from psycopg.types.json import Jsonb
import psycopg

from cluster import PILOT
from seed import STORE

DAY=timedelta(days=1)


def sql_file(name):
    return (PILOT/(name+".sql")).read_text("utf8")


def verify_legacy_heads(old_pilot):
    """Use the actual W18 reader with W19 JSON and the unchanged budget/ads rules."""
    from runpy import run_path
    legacy=run_path(str(Path(old_pilot)/"m1_eval.py"))
    fixture=run_path(str(PILOT/"tests"/"test_m1_spend.py"))
    result=fixture["legacy_check"](legacy["Proofs"],legacy["decisions"])
    return dict(result,passed=True)


def signature(db):
    return db.execute("""SELECT (SELECT manifest_sha256 FROM w5.publish_manifest WHERE head),
          (SELECT count(*) FROM w5.publish_day),(SELECT count(*) FROM w3.sys_permission),
          (SELECT sum(sales) FROM w5.dm_child_daily),(SELECT sum(spend) FROM w5.ad_channel_day),
          (SELECT data_version FROM w5.preference_version)""").fetchone()


def prepare(env):
    """Finish the synthetic W9 receipt before opening either UI. No customer data involved."""
    from m1_rule import fingerprint,midnight,PT
    with psycopg.connect(env.owner) as db:
        today,cut=db.execute("SELECT last_day,ad_cutoff FROM w5.publish_manifest WHERE head").fetchone()
        day_start=midnight(today)
        # Preserve two strictly ordered synthetic receipts even near Pacific midnight.
        at=max(day_start+timedelta(microseconds=1),
               min(cut-timedelta(seconds=90),day_start+timedelta(hours=17)))
        assert at<=cut
        env.at=at
        env.today=today
        assert at.astimezone(PT).date()==today
        evidence=[]
        for ep in [3,48]:
            evidence.append(dict(day=str(today),endpoint=ep,source="v6",observed_at=at.isoformat(),
                     proof=fingerprint("sample",ep),body_sha256=[fingerprint("page",ep)]))
        # Keep the immutable catalog copy and its native SP activity rows in agreement.
        db.execute("""UPDATE w5.ad_catalog_receipt SET evidence=jsonb_build_object(
              'evidence',%s::jsonb, 'campaigns',(SELECT jsonb_agg(jsonb_build_object(
                  'campaign_id',c.campaign_id,'ad_type',c.ad_type,'parents',c.parents,'asins',c.asins,
                  'status',c.state,'daily_budget',c.daily_budget::text,'portfolio_id',c.portfolio_id,
                  'observed_day',c.observed_day,'groups',(SELECT jsonb_agg(jsonb_build_object(
                      'group_id',g.group_id,'status',g.state,'asins',g.asins)) FROM w5.ad_directory g
                      WHERE g.store_id=c.store_id AND g.catalog_id=c.catalog_id AND g.ad_type=c.ad_type
                      AND g.campaign_id=c.campaign_id AND g.group_id<>'')))
                  FROM w5.ad_directory c WHERE c.group_id=''),
              'days', (SELECT jsonb_agg(jsonb_build_object(
                   'day',pacific_date,'campaign_id',campaign_id,'ad_type',ad_type,'spend',spend::text,
                   'impressions',880,'clicks',12)) FROM (
                       SELECT pacific_date,campaign_id,ad_type,CASE campaign_id
                          WHEN '710000001' THEN 21 WHEN '710000002' THEN 19 ELSE 3 END AS spend
                       FROM w5.ad_channel_day WHERE pacific_date=%s) s))""",
                   (Jsonb(dict(receipts=evidence)), today))
        db.execute("""UPDATE w5.ad_channel_day SET spend=CASE campaign_id WHEN '710000001' THEN 21
                WHEN '710000002' THEN 19 ELSE 3 END,clicks=12,impressions=880 WHERE pacific_date=%s""",(today,))
        db.execute("""UPDATE w5.ad_directory SET name=CASE campaign_id WHEN '710000001' THEN '瀑布龙头 · 精准词'
           WHEN '710000002' THEN '花洒 · 自动投放' WHEN '710000003' THEN '浴缸龙头 · 广泛词'
           ELSE '面盆龙头 · 品牌词' END WHERE group_id=''""")
        db.execute("""UPDATE w5.dm_search_term_daily SET orders=ARRAY[0,0,0,0],sales=ARRAY[0,0,0,0],
           spend=4,clicks=10 WHERE campaign_id='710000001' AND pacific_date BETWEEN %s AND %s""",
           (today-7*DAY,today-DAY))
        env.baseline=signature(db)


def add_samples(db,env):
    from m1_rule import fingerprint,PT,midnight
    first=env.at-timedelta(minutes=30)
    if first.astimezone(PT).date()!=env.today:
        first=env.at-timedelta(microseconds=1)
    families=list(env.families)
    def evidence(kind,key,day,at,parents,payload):
        db.execute("""INSERT INTO alerting.source_proof
            (kind,object_key,day,observed_at,parents,source_digest,payload)
            VALUES(%s,%s,%s,%s,%s,%s,%s)""",(kind,key,day,at,parents,
                     fingerprint(kind,key,day,at),Jsonb(dict(payload,_scope=1))))
    rows={f"71000000{i}":[amount,10,700,"20","ENABLED",[p]]
          for i,(p,amount) in enumerate(zip(families,[20.01,18.45,2,2]),1)}
    evidence("spend","SP",env.today,first,families,dict(rows=rows,setting_at=first.isoformat()))
    for n in range(1,4):
        pid=families[n-1]
        cid=f"71000000{n}"
        evidence("binding",cid,env.today,first,[pid],dict(field="budget",name="工作日早间预算",
               plan_key="morning",baseline=10*n,campaign_id=cid,campaign_name="早间活动 "+str(n),
               start_date=str(env.today-10*DAY),end_date=None))
        evidence("history",cid,env.today,first,[pid],dict(campaign_id=cid,at=first.astimezone(PT).isoformat(),
                text="分时预算调整 · $20"))
    # Two real independent inputs per replayed synthetic day, without borrowing the active day's target.
    for days_ago in range(1,31):
        d=env.today-days_ago*DAY
        cid="710000001"
        heads={cid:dict(name="瀑布龙头 · 精准词",parents=[families[0]],ad_type="SP",state="ENABLED",target=35)}
        last=midnight(d)+timedelta(hours=16)
        evidence("head","current",d,last,families,dict(covered=True,closed=str(d-DAY)))
        evidence("directory","ads",d,last,families,dict(heads=heads,targets={},titles={}))
        for n in (0,1):
            at=last-(1-n)*timedelta(minutes=12)
            values={cid:[18.5+n,9,350,20,"ENABLED",[families[0]]]}
            evidence("spend","SP",d,at,families,dict(rows=values,setting_at=at.isoformat()))
    for n in (1,2):
        a=families[0]
        evidence("ranks","daily",env.today-n*DAY,first,families,
                 dict(rows=[[env.families[a][0],a,"test keyword 1",2 if n==1 else 1,7,1,12,str(first)]]))


def illustrative(db,env,now):
    # These records exercise interaction states independently of the real evaluator.
    from m1_rule import Item
    from m1_store import publish
    a,b,c,d=list(env.families)
    records=[]
    def signal(i,parents,category,title,reason,actual,standard,severity="P1",verdict="hit",group=None,**scene):
        data=Item(env.today,parents,"试点产品 "+str(i),"日常投放 · "+str(i),scene)
        records.append(data.result(category,"sample"+str(i),verdict,title,reason,actual,standard,
                                   severity=severity,group_key=group))
    signal(1,[a,b],"impression","曝光明显下降","昨天的曝光量低于此前两周。","218 次","平时 1,530 次",campaign_id="710000001")
    signal(2,[b],"efficiency","单次点击成本上涨","近两周平均每次点击为 $1.10。","$1.94","$1.65",campaign_id="710000002")
    signal(3,[c],"term","起量好词 · 出单翻倍","近一周订单从 2 单增加至 6 单。","6 单","上周 2 单","OPP",
           campaign_id="710000003",group_id="720000003",term="test keyword 3")
    signal(4,[d],"budget","主力活动已暂停","请核对是否按计划调整。","已暂停","近两日均花费 $12","P0",
           ad_type="SP",campaign_id="710000004")
    # One shared cause across five distinct records verifies the three-example truncation,
    # the remaining count and filtering by the operator's authorized parents.
    for i in range(5):
        signal(5,[a if i<4 else b],"schedule","分时设置待同步",
               "时段内数据不足，等待结束后核对恢复情况。","","",verdict="waiting",
               ad_type="SP",campaign_id=str(820000000+i))
        records[-1]["object"]="早间预算 · "+str(i+1)
    for i in range(6):
        signal(10+i,[b],"schedule","结束后预算未恢复","已连续两次看到预算高于预期。","$20","$10",
               group="morning-end",ad_type="SP",campaign_id=str(810000000+i))
    publish(db,now,records)


def install(env,*,fixture_only=False):
    from m1_db import connection
    from m1_proof import project
    from m1_eval import evaluate
    from m1_store import settings,plans
    with psycopg.connect(env.owner) as db:
        db.execute(sql_file("m1_alerting"))
        db.execute(sql_file("m1_bootstrap"))
        db.execute("GRANT ruiyi_alert_eval TO m1_evaluator")
        db.execute("""INSERT INTO alerting.role_capability(role_code,capability,enabled,revision)
          SELECT r,c,c='alerts:read' OR (r='operator' AND c='alerts:handle'),1
          FROM unnest(ARRAY['operator','viewer']) r CROSS JOIN
          unnest(ARRAY['alerts:read','alerts:admin','alerts:handle']) c""")
        add_samples(db,env)
        assert signature(db)==env.baseline
        forced=db.execute("""SELECT count(*),bool_and(relrowsecurity AND relforcerowsecurity)
                 FROM pg_class WHERE relnamespace='alerting'::regnamespace AND relkind='r'""").fetchone()
        assert forced[1] and forced[0]==13
    os.environ.update(RUIYI_M1_ENABLED="1",RUIYI_M1_PROJECT_DSN=env.owner,RUIYI_M1_EVAL_DSN=env.evaluator)
    with connection("project") as db:
        projected=project(db)
    with connection("eval") as db:
        now=db.execute("SELECT transaction_timestamp()").fetchone()[0]
        checked=evaluate(db,now,settings(db),plans(db))
        confirmed=db.execute("""SELECT public_id FROM alerting.incident
          WHERE body->>'rule'='spend' AND severity='P0' AND verdict='hit'""").fetchone()
        assert confirmed,"budget never confirmed"
        env.budget_id=confirmed[0]
        repeated=None
        if not fixture_only:
            count=db.execute("SELECT count(*) FROM alerting.incident_event").fetchone()
            evaluate(db,now,settings(db),plans(db))
            repeated=db.execute("SELECT count(*) FROM alerting.incident_event").fetchone()==count
            assert repeated
        illustrative(db,env,now)
    return dict(forced_rls_tables=forced[0],projected=projected,decisions=checked,budget_hit=bool(confirmed),
                repeat_unchanged=repeated,permissions=env.baseline[2],domain_days=env.baseline[1])
