"""S1 acceptance data. Synthetic identities, archived amounts, no provider or remote connection."""
from datetime import datetime, timedelta
from decimal import Decimal
from hashlib import sha256
from zoneinfo import ZoneInfo

import psycopg
from psycopg.types.json import Jsonb

from sample import sql_file, signature
from seed import STORE

PT=ZoneInfo("America/Los_Angeles")
DAY=timedelta(days=1)
# The first two observations of the 12/30 local replay, in cents. Do not replace them
# with the most recent same-day reading after both active campaigns went flat.
CASES=[
    ("CC3C8ED",1,"哑黑双孔瀑布面盆水龙头","拉丝金 · 词组 · gold bathroom faucet",566,566,500,200),
    ("C28B988",2,"12 寸方形雨淋花洒 · 拉丝镍","拉丝镍 · 手动 · shower",930,1116,1000,1000),
    ("CFACFE6",1,"哑黑双孔瀑布面盆水龙头","拉丝镍 · 广泛 · waterfall faucet",930,1085,1000,1000),
    ("C692CED",2,"12 寸方形雨淋花洒 · 拉丝镍","镍色 · 广泛合集",1094,1094,1000,1000),
    ("C4B6DCE",3,"哑黑恒温淋浴套装","圆形花洒 · 纯黑 · 广泛集合",1129,1129,1000,1000),
    ("CA35E1E",3,"哑黑恒温淋浴套装","圆形花洒 · 定向投放",1729,1729,1500,1500),
    ("C7DAACB",4,"卫浴花洒套装","花洒套装 · 广泛投放",0,0,100,100),
]
CID={r[0]:str(710000011+i) for i,r in enumerate(CASES)}
GROUP={k:str(int(v)+10000000) for k,v in CID.items()}
DROP,RISE,SECOND,FLAT,_,_,HISTORY=CID
TIMES=("17:06:28","18:06:29")
def at(d,h):
    return datetime.fromisoformat(f"{d}T{h}").replace(tzinfo=PT)


def cents(n):
    return f"{Decimal(n)/100:.2f}"


def proof(db,kind,d,t,parents,payload):
    digest=sha256(f"{kind}/{d}/{t.isoformat()}".encode()).hexdigest()
    db.execute("""INSERT INTO alerting.source_proof(kind,object_key,day,observed_at,parents,source_digest,payload)
       VALUES (%s,'SP',%s,%s,%s,%s,%s)""",(kind,d,t,parents,digest,Jsonb(dict(payload,_scope=1))))
    return digest


def catalog(db,env):
    # Extend only the synthetic fixtures. Keep existing rows and the four-domain pins intact.
    from psycopg import sql
    for key,n,_,campaign,_,_,_,cap in CASES:
        old=str(710000000+n)
        params=dict(old=old,code=CID[key],gid=GROUP[key],cap=cents(cap),name=campaign)
        for table in ("dm_campaign_daily","dm_ad_group_daily","ad_directory","ad_channel_day","ad_membership"):
            extra="'campaign_id',%(code)s::text"
            if table in ("ad_membership","dm_ad_group_daily","ad_directory"):
                extra+=", 'group_id',CASE WHEN group_id='' THEN '' ELSE %(gid)s::text END"
            if table=="ad_directory":
                extra+=", 'daily_budget',%(cap)s::numeric, 'name',%(name)s::text"
            if table=="dm_campaign_daily":
                extra+=", 'budget',%(cap)s::numeric, 'name',%(name)s::text"
            rel=sql.Identifier("w5",table)
            query=sql.SQL("""INSERT INTO {t} SELECT (jsonb_populate_record(NULL::{t},
                to_jsonb(o)||jsonb_build_object({props}))).* FROM {t} o WHERE campaign_id=%(old)s""")
            assert db.execute(query.format(t=rel,props=sql.SQL(extra)),params).rowcount>0
    db.execute("""UPDATE w5.ad_day_seal s SET group_count=(SELECT count(*) FROM w5.dm_ad_group_daily g
               WHERE g.pacific_date=s.pacific_date AND g.batch_id=s.batch_id)""")
    env.owners={r[0]:list(env.families)[r[1]-1] for r in CASES}


def operations(db,env):
    from collections import defaultdict
    slots=defaultdict(dict)
    def event(key,day,h,source,old,new,*,kind="budget",parents=None):
        stamp=at(day,h)
        cid=CID[key]
        p=parents or [env.owners[key]]
        snapshot=source=="snapshot"
        label={"manual":"网页手动","timing_tactics":"分时策略","snapshot":"配置观测",
               "unknown":"未明确","auto_rule":"自动规则"}[source]
        op="调整日预算" if kind=="budget" else "调整活动状态"
        db.execute("""INSERT INTO w5.dwd_ad_config_change_log
              (store_id,sid,marketplace,pacific_date,batch_id,data_version,parents,campaign_id,
               entity_type,entity_id,changed_at_utc,event_key,observation_type,change_source,
               slot_complete,kind,action,source_label,object_label,before_value,after_value,raw_log_count)
             SELECT store_id,sid,marketplace,pacific_date,batch_id,data_version,%s,%s,
               'campaign',%s,%s,%s,%s,%s,true,%s,%s,%s,%s,%s,%s,%s
             FROM w5.publish_day WHERE domain='ads' AND pacific_date=%s""",
             (p,cid,cid,stamp,key+"/"+h,"snapshot" if snapshot else "operation",source,kind,op,label,
              "活动日预算" if kind=="budget" else "投放状态",old,new,int(not snapshot),day))
        if snapshot:
            slots[stamp][cid]=[new,"ENABLED",True,p,stamp.isoformat()]
    d=env.day
    for k,h,v in ((DROP,"06:04:16","5.00"),(RISE,"06:02:00","10.00"),(SECOND,"06:01:00","10.00")):
        event(k,d,h,"timing_tactics","1.00",v)
        event(k,d,"06:06:00","snapshot",None,v)
    event(DROP,d,"17:39:47","manual","5.00","2.00")
    event(DROP,d,"18:06:38","snapshot",None,"2.00")
    event(FLAT,d,"15:01:00","unknown","8.00","10.00")
    event(SECOND,d,"14:00:00","auto_rule","PAUSED","ENABLED",kind="state")
    # A deliberately mixed-parent row that the P1-only operator must never see.
    event(DROP,d-DAY,"08:00:00","unknown","998.17","999.17",parents=[env.owners[DROP],env.owners[RISE]])
    origin=d-10*DAY
    for offset in (11,12,13,14):
        event(HISTORY,d-offset*DAY,"13:22:36","unknown","PAUSED","ENABLED",kind="state")
    event(HISTORY,origin,"17:08:21","manual","8.00","10.00")
    event(HISTORY,origin,"18:06:00","snapshot",None,"10.00")
    for j in range(1,8):
        day=origin+j*DAY
        event(HISTORY,day,"00:37:34","timing_tactics","10.00","1.00")
        event(HISTORY,day,"00:42:03","snapshot",None,"1.00")
        event(HISTORY,day,"06:00:00","timing_tactics","1.00","10.00")
        event(HISTORY,day,"06:06:00","snapshot",None,"10.00")
    event(HISTORY,origin+2*DAY,"09:11:09","manual","ENABLED","PAUSED",kind="state")
    event(HISTORY,origin+2*DAY,"09:42:12","manual","PAUSED","ENABLED",kind="state")
    event(HISTORY,d,"00:38:01","timing_tactics","10.00","1.00")
    event(HISTORY,d,"00:44:15","snapshot",None,"1.00")
    for t,rows in slots.items():
        proof(db,"slot",t.date(),t,list(env.families),
              dict(rows=rows,slot=t.replace(minute=0,second=0).isoformat()))
    db.execute("""UPDATE w5.ad_day_seal s SET proof_count=(SELECT count(*) FROM w5.dwd_ad_config_change_log l
              WHERE l.observation_type='operation' AND l.batch_id=s.batch_id AND l.pacific_date=s.pacific_date)
              WHERE s.pacific_date>=%s""",(origin,))


def registered(db,env):
    d=env.day
    key="C4B6DCE"
    parent=env.owners[key]
    cid=CID[key]
    day_at=at(d,"00:02:00")
    plan="activity-"+sha256(cid.encode()).hexdigest()
    ref=sha256(plan.encode()).hexdigest()
    heads={CID[k]:dict(ad_type="SP",parents=[p]) for k,p in env.owners.items()}
    db.execute("""INSERT INTO alerting.source_proof(kind,object_key,day,observed_at,parents,source_digest,payload)
        VALUES ('directory','ads',%s,%s,%s,%s,%s)""",(d,day_at,list(env.families),ref,Jsonb(dict(_scope=1,heads=heads))))
    db.execute("""INSERT INTO alerting.plan_revision(plan_key,revision,name,field,start_date,actor,created_at)
              VALUES (%s,1,'早间计划','budget',%s,'admin',%s)""",(plan,d,day_at))
    db.execute("""INSERT INTO alerting.plan_interval(plan_key,revision,ordinal,mask,start_min,end_min,action,value)
              VALUES (%s,1,0,127,360,600,'fixed',15)""",(plan,))
    binding=dict(confirmed=True,manual=True,campaign_id=cid,parents=[parent],baseline="10.00")
    db.execute("""INSERT INTO alerting.plan_binding(plan_key,revision,campaign_id,parents,observed_day,proof,binding)
              VALUES (%s,1,%s,%s,%s,%s,%s)""",(plan,cid,[parent],d,ref,Jsonb(binding)))


def decisions(db,env):
    from m1_rule import Item,Sample,budget
    from m1_store import publish,DEFAULTS
    samples={k:[] for k in CID}
    d=env.day
    for pos,h in enumerate(TIMES):
        t=at(d,h)
        read=t+timedelta(seconds=9)
        observations={CID[row[0]]:[cents(row[4+pos]),10,550,cents(row[6+pos]),"ENABLED",[env.owners[row[0]]]]
                      for row in CASES[:-1]}
        digest=proof(db,"spend",d,t,list(env.families),
                   dict(rows=observations,setting_at=read.isoformat(),
                        setting_digest=sha256(read.isoformat().encode()).hexdigest()))
        for key in samples:
            if key!=HISTORY:
                value=observations[CID[key]]
                samples[key].append(Sample(t,digest,Decimal(value[0]),10,550,Decimal(value[3]),"ENABLED",read))
    results=[]
    for key,_,product,name,*_ in CASES[:-1]:
        parent=env.owners[key]
        item=Item(d,[parent],product,name,dict(ad_type="SP",campaign_id=CID[key],parent_asin=parent))
        result=budget(item,samples[key],dict(rules=DEFAULTS,overrides=[]))
        assert result["verdict"]=="hit" and result["severity"]==("P1" if key in (RISE,SECOND) else "P0")
        results.append(result)
    publish(db,t+timedelta(minutes=4),results)
    # A later same-day observation must not replace either incident reference.
    proof(db,"spend",d,t+timedelta(minutes=10),list(env.families),
          dict(rows=observations,setting_at=read.isoformat(),setting_digest="c"*64))
    records=dict(db.execute("""SELECT body#>>'{scene,campaign_id}',public_id FROM alerting.incident"""))
    env.ids={k:records[c] for k,c in CID.items() if k!=HISTORY}
    env.budget_id=env.ids[DROP]


def prepare(env):
    import m1_diag_check
    with psycopg.connect(env.owner,autocommit=True) as db:
        m1_diag_check._guard(db,"postgres")
        with db.transaction():
            now=db.execute("SELECT now()").fetchone()[0].astimezone(PT)
            env.today=now.date()
            env.day=env.today if now.hour>=19 else env.today-DAY
            for n in ("m1_alerting","m1_bootstrap","w4_cache","w4_rank_diag"):
                db.execute(sql_file(n))
            db.execute("INSERT INTO w3.sys_role(code,label) VALUES ('s1limited','仅查看经营')")
            db.execute("INSERT INTO w3.sys_role_permission VALUES ('s1limited','matrix:read')")
            db.execute("UPDATE w3.sys_user_scope SET role_code='s1limited' WHERE username='viewer'")
            db.execute("""INSERT INTO alerting.role_capability(role_code,capability,enabled,revision)
                       VALUES ('operator','alerts:read',true,1),('s1limited','alerts:read',true,1)""")
            catalog(db,env)
            operations(db,env)
            registered(db,env)
            decisions(db,env)
            env.baseline=signature(db)
    diag=m1_diag_check.run(env)
    return dict(passed=diag["passed"],day=env.day,observations=TIMES,diagnostic=diag,alerts=len(env.ids))
