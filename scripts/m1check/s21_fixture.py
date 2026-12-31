"""Anonymized W20 19-term control totals in cents. Dates, texts and identities are synthetic."""
from datetime import timedelta
from decimal import Decimal
import psycopg
import seed
from sample import sql_file

# Group, full clicks/cents, early clicks/cents, observed-after-window clicks/cents, disposition.
CASES=(
    (1,13,2097,9,1417,6,933,"cross"),
    (2,55,1782,39,1080,24,462,"attribution"),
    (3,8,1660,8,1660,5,940,"protect"),
    (1,9,1525,8,1355,6,1015,"observe"),
    (1,9,1493,6,983,4,652,"cross"),
    (1,8,1360,5,850,4,680,"observe"),
    (1,8,1330,8,1330,4,650,"quiet"),
    (3,4,910,3,660,3,660,"protect"),
    (1,5,850,5,850,1,170,"attribution"),
    (4,5,790,4,632,1,158,"attribution"),
    (5,5,773,5,773,5,773,"covered"),
    (6,4,747,4,747,4,747,"cross"),
    (5,4,698,2,326,2,326,"attribution"),
    (3,3,690,2,440,2,440,"attribution"),
    (4,4,632,2,316,2,316,"attribution"),
    (6,3,610,3,610,2,415,"attribution"),
    (5,3,527,1,155,0,0,"attribution"),
    (1,3,510,3,510,3,510,"quiet"),
    (1,3,510,3,510,1,170,"attribution"),
)
NAMES=("shower tub faucet set","gold basin waterfall","rain system with handheld","tub and shower faucet combo",
       "shower faucet set","bathtub shower faucet set","shower and tub faucet set","rain system set",
       "bathtub faucet","faucet for vanity sink","antique tap bundle","black faucet vanity","rain kit nickel",
       "chrome spray head","waterfall tap","black sink faucet vanity","lever trim set","shower only set with valve",
       "tub shower faucet set")
GROUPS=("淋浴套装 · 广泛匹配","瀑布面盆 · 金色","手持花洒 · 词组","台盆龙头 · 广泛匹配",
        "花洒配件 · 自动投放","哑黑面盆 · 商品定向")
FAMILY=(3,1,2,1,2,4)
DAY=timedelta(days=1)


def ids(i):
    return str(813000000+i),str(814000000+i)


def fixtures(env):
    from m1_diag_check import _guard
    with psycopg.connect(env.owner,autocommit=True) as db:
        _guard(db,"postgres")
        with db.transaction():
            today=db.execute("SELECT last_day FROM w5.publish_manifest WHERE head").fetchone()[0]
            end=today-DAY
            parents=sorted(env.families)
            db.execute(sql_file("w5_rank_query"))
            for i,group in enumerate(GROUPS,1):
                p=parents[FAMILY[i-1]-1]
                child=env.families[p][0]
                c,g=ids(i)
                args=dict(p=p,a=child,c=c,g=g,group=group,last=today,cat=seed.CATALOG)
                db.execute("""INSERT INTO w5.ad_directory (store_id,catalog_id,parents,ad_type,campaign_id,
                    group_id,asins,observed_day,name,state,method,daily_budget,default_bid)
                    SELECT 'GOTONOVO-US',%(cat)s,ARRAY[%(p)s],'SP',%(c)s,u.g,ARRAY[%(a)s],%(last)s,
                    CASE WHEN u.g='' THEN '卫浴商品推广' ELSE %(group)s END,'ENABLED','MANUAL_KW',20,1.20
                    FROM unnest(ARRAY['',%(g)s]) u(g)""",args)
                db.execute("""INSERT INTO w5.dm_campaign_daily(store_id,sid,marketplace,pacific_date,batch_id,
                    data_version,parents,campaign_id,asins,name,state,method,budget,placement_complete)
                    SELECT store_id,sid,marketplace,pacific_date,batch_id,data_version,ARRAY[%(p)s],%(c)s,
                     ARRAY[%(a)s],'卫浴商品推广','ENABLED','MANUAL_KW',20,true FROM w5.publish_day
                     WHERE domain='ads' AND pacific_date>=%(last)s::date-30""",args)
                db.execute("""INSERT INTO w5.dm_ad_group_daily(store_id,sid,marketplace,pacific_date,batch_id,
                    data_version,parents,campaign_id,group_id,asins,active_asins,campaign_parents,name,state,
                    term_state,config_complete,negative_complete)
                    SELECT store_id,sid,marketplace,pacific_date,batch_id,data_version,ARRAY[%(p)s],%(c)s,%(g)s,
                     ARRAY[%(a)s],ARRAY[%(a)s],ARRAY[%(p)s],%(group)s,'ENABLED','ready',true,true FROM w5.publish_day
                     WHERE domain='ads' AND pacific_date>=%(last)s::date-30""",args)
                db.execute("""INSERT INTO w5.term_membership
                    SELECT 'GOTONOVO-US',42,'US',repeat('a',64),%(c)s,%(g)s,1,ARRAY[%(p)s],
                    ARRAY[%(a)s],ARRAY[%(a)s],array_agg(pacific_date ORDER BY pacific_date)
                    FROM w5.publish_day WHERE domain='ads' AND pacific_date>=%(last)s::date-30""",args)
                args.update(t="rain system" if i==3 else "faucet kit",state="PAUSED" if i==1 else "ENABLED",
                            mode="phrase" if i==3 else "broad",kind="target" if i==6 else "keyword")
                db.execute("""INSERT INTO w5.ad_target_day(store_id,sid,marketplace,pacific_date,batch_id,
                    data_version,parents,campaign_id,group_id,target_kind,target_id,label,match_type,state,configured)
                    SELECT store_id,sid,marketplace,pacific_date,batch_id,data_version,ARRAY[%(p)s],%(c)s,%(g)s,
                    %(kind)s,'901',%(t)s,%(mode)s,%(state)s,true FROM w5.publish_day
                    WHERE domain='ads' AND pacific_date=%(last)s""",args)
                if i==1:
                    db.execute("""UPDATE w5.dm_child_daily SET title='Matte Black Shower Kit with Tub Spout and Valve'
                            WHERE child_asin=%(a)s AND pacific_date=%(last)s::date-1""",args)
                    db.execute("""INSERT INTO w5.dwd_ad_config_change_log(store_id,sid,marketplace,pacific_date,batch_id,
                        data_version,parents,campaign_id,group_id,entity_type,entity_id,changed_at_utc,event_key,
                        observation_type,change_source,slot_complete,kind,action,source_label,before_value,after_value)
                        SELECT store_id,sid,marketplace,pacific_date,batch_id,data_version,ARRAY[%(p)s],%(c)s,%(g)s,
                         t,'901', (pacific_date::timestamp AT TIME ZONE 'America/Los_Angeles')+interval '1 second',
                         'review-'||t,'operation','manual',true,CASE WHEN t='keyword' THEN 'state' ELSE 'negative' END,
                         '调整','网页手动','开启','暂停' FROM w5.publish_day CROSS JOIN
                         unnest(ARRAY['keyword','negative_keyword']) t WHERE domain='ads' AND pacific_date=%(last)s""",args)
                if i==5:
                    db.execute("""INSERT INTO w5.ad_negative_day(store_id,sid,marketplace,pacific_date,batch_id,
                      data_version,parents,campaign_id,group_id,origin_level,object_id,label,match_type,kind,source,observed_at)
                      SELECT store_id,sid,marketplace,pacific_date,batch_id,data_version,ARRAY[%(p)s],%(c)s,%(g)s,
                      'group','902','antique tap','词组否定','否定关键词','合成',
                      pacific_date::timestamp AT TIME ZONE 'America/Los_Angeles' FROM w5.publish_day
                       WHERE domain='ads' AND pacific_date=%(last)s""",args)
            _terms(db,end)
    return dict(terms=len(CASES),groups=6,source="synthetic dates, exact aggregate controls")


def _terms(db,end):
    def add(i,word,ago,n,cents,order,ordinal):
        c,g=ids(i)
        db.execute("""INSERT INTO w5.dm_search_term_daily(store_id,sid,marketplace,pacific_date,batch_id,
            data_version,parents,campaign_id,group_id,term,target_id,match_type,target_kind,ordinal,
            impressions,clicks,spend,orders,sales)
            SELECT store_id,sid,marketplace,pacific_date,batch_id,data_version,parents,campaign_id,group_id,
            %s,'901','broad',%s,%s,100,%s,%s,array_fill(%s::bigint,ARRAY[4]),array_fill(%s::numeric,ARRAY[4])
            FROM w5.dm_ad_group_daily WHERE campaign_id=%s AND group_id=%s AND pacific_date=%s""",
            (word,"target" if i==6 else "keyword",ordinal,n,Decimal(cents)/100,order,order*89,c,g,end-ago*DAY))
    for j,((i,n,sp,m,early,r,paid,label),word) in enumerate(zip(CASES,NAMES,strict=True)):
        for ago,clicks,amount in ((24,r,paid),(9,m-r,early-paid),(2,n-m,sp-early)):
            if not clicks:
                assert not amount
                continue
            if clicks>1 and ago!=9:
                left=amount//3
                add(i,word,ago+1,1,left,0,j+1)
                amount-=left
                clicks-=1
            add(i,word,ago,clicks,amount,0,j+1)
        if label=="cross":
            add(4 if i!=4 else 5,word,20,1,241,1,100+j)
    add(1,"tub shower valve",12,2,310,1,201)
    add(1,"black tub faucet",12,3,510,1,202)
    add(1,"shower set with faucet",11,5,810,1,203)
    add(1,"a late order",24,8,1600,0,204)
    add(1,"a late order",1,1,150,1,204)


def install(env):
    from m3_review_rollup import project
    with psycopg.connect(env.owner) as db:
        assert db.info.host=='127.0.0.1' and db.info.dbname=='test_m1' and db.info.port not in (5432,55471)
        for _ in range(2):
            for name in ("m3_review_access","m3_review_rollup"):
                db.execute(sql_file(name))
        db.execute("""INSERT INTO w5.review_day
          SELECT store_id,sid,marketplace,pacific_date,batch_id,true,(pacific_date<=%s::date-8
          AND %s::date-1-pacific_date NOT IN (7,8,9,10,11,17,23))
          FROM w5.term_receipt WHERE pacific_date BETWEEN %s::date-30 AND %s::date-1""",(env.today,)*4)
        db.execute("""INSERT INTO w5.review_negative
            SELECT store_id,sid,marketplace,pacific_date,batch_id,campaign_id,group_id,campaign_parents,true,
            pacific_date::timestamp AT TIME ZONE 'America/Los_Angeles'
            FROM w5.dm_ad_group_daily WHERE pacific_date=%s AND cardinality(campaign_parents)>0""",(env.today,))
        result=project(db,seed.RELEASE)
        assert result['complete'] and result['checked_days']==16
        assert result==project(db,seed.RELEASE)
        return result
