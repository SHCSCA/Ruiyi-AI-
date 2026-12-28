"""Deterministic SP fixture. Refuse any existing business database or network listener."""

COMMON="store_id,sid,marketplace,pacific_date,batch_id,data_version,parents,campaign_id"
BASE="%(store)s,%(sid)s,%(market)s,d.day,d.bid,%(version)s,ARRAY[r.parent_asin],r.cid"
METRICS="impressions,clicks,spend,orders,sales"
VALUES="""100+d.i+seq,10+(seq%%4),round((100+d.i+seq)*0.033,2),
            ARRAY[1,2,3,4]::bigint[],ARRAY[7.11,17.14,22.45,24.98]::numeric[]"""
_SOURCE="""
WITH d AS MATERIALIZED (
    SELECT pacific_date AS day,batch_id AS bid,pacific_date-%(first)s::date AS i
      FROM w5.publish_day WHERE store_id=%(store)s AND sid=%(sid)s AND marketplace=%(market)s
       AND release_id=%(version)s AND domain='ads'
), family AS MATERIALIZED (
    SELECT parent_asin,array_agg(child_asin ORDER BY child_asin) AS kids,
           row_number() OVER(ORDER BY parent_asin)::integer AS seq
      FROM w5.sys_scope_rule WHERE store_id=%(store)s AND sid=%(sid)s AND marketplace=%(market)s AND active
       AND scope_version=%(scope_version)s GROUP BY 1
), roster AS (
    SELECT *, (710000000+seq)::text AS cid,(720000000+seq)::text AS gid FROM family
)
"""
_SQL={
"dm_campaign_daily":f"""
 INSERT INTO w5.dm_campaign_daily ({COMMON},asins,name,state,method,budget,placement_complete,{METRICS})
 SELECT {BASE},kids,'Campaign '||seq,'ENABLED','MANUAL_KW',20,true,{VALUES}
   FROM d CROSS JOIN roster r ORDER BY d.day,cid""",
"dm_ad_group_daily":f"""
 INSERT INTO w5.dm_ad_group_daily ({COMMON},group_id,asins,active_asins,campaign_parents,name,state,default_bid,
         term_state,config_complete,negative_complete,{METRICS})
 SELECT {BASE},gid,kids,kids,ARRAY[r.parent_asin],'Group '||seq,'ENABLED',1.21,'ready',true,true,{VALUES}
   FROM d CROSS JOIN roster r ORDER BY d.day,cid,gid""",
"dm_search_term_daily":f"""
 INSERT INTO w5.dm_search_term_daily ({COMMON},group_id,term,target_id,match_type,target_label,
                                      target_kind,ordinal,{METRICS})
 SELECT {BASE},gid,'test keyword '||seq,(730000000+seq)::text,'exact','target '||seq,
            'keyword',1,{VALUES}
   FROM d CROSS JOIN roster r ORDER BY d.day,cid,gid""",
"dm_placement_daily":f"""
 INSERT INTO w5.dm_placement_daily ({COMMON},placement,modifier,{METRICS})
 SELECT {BASE},'TOP OF SEARCH ON-AMAZON',10,{VALUES}
   FROM d CROSS JOIN roster r ORDER BY cid,d.day""",
"ad_target_day":f"""
 INSERT INTO w5.ad_target_day ({COMMON},group_id,target_id,target_kind,label,match_type,state,bid,configured,{METRICS})
 SELECT {BASE},gid,(730000000+seq)::text,'keyword','target '||seq,'exact','ENABLED',1.15,true,{VALUES}
   FROM d CROSS JOIN roster r WHERE d.day>=%(last)s::date-31 OR seq=1""",
"ad_negative_day":f"""
 INSERT INTO w5.ad_negative_day ({COMMON},group_id,origin_level,object_id,label,match_type,kind,source,observed_at)
 SELECT {BASE},gid,'group',(740000000+seq)::text,'exclude '||seq,'精准否定','否定关键词','合成',d.day::timestamptz
   FROM d CROSS JOIN roster r WHERE d.day>=%(last)s::date-31 OR seq=1""",
"ad_group_hour":f"""
 INSERT INTO w5.ad_group_hour ({COMMON},group_id,hour_label,impressions,clicks,spend,orders,sales)
 SELECT {BASE},gid,h,100+h,2,1.31,1,8
   FROM d CROSS JOIN roster r CROSS JOIN generate_series(0,23) h
  WHERE (d.day>=%(last)s::date-6 AND h<16) OR seq=1""",
"dwd_ad_config_change_log":f"""
 INSERT INTO w5.dwd_ad_config_change_log ({COMMON},group_id,entity_type,entity_id,changed_at_utc,
    event_key,observation_type,change_source,slot_complete,kind,action,source_label,before_value,after_value)
 SELECT {BASE},gid,'ad_group',gid,(d.day+h*interval '1 hour') AT TIME ZONE 'America/Los_Angeles',
        gid||'/'||h,'operation','manual',true,'bid','改竞价','手动调整',(1.0+h/100.0)::text,(1.01+h/100.0)::text
   FROM d CROSS JOIN roster r CROSS JOIN generate_series(0,15) h
  WHERE (d.day>=%(last)s::date-6 OR h=0 OR seq=1)""",
"budget_slots":f"""
 INSERT INTO w5.dwd_ad_config_change_log ({COMMON},entity_type,entity_id,changed_at_utc,
    event_key,observation_type,change_source,slot_complete,kind,action,source_label,after_value,raw_log_count)
 SELECT {BASE},'campaign',cid,(d.day+h*interval '1 hour') AT TIME ZONE 'America/Los_Angeles',
        cid||'/'||h,'snapshot','snapshot',true,'budget','日预算','配置观测','20',0
   FROM d CROSS JOIN roster r CROSS JOIN generate_series(0,15) h
  WHERE d.day>=%(last)s::date-6 OR seq=1""",
}


def seed(db,ctx):
    name,port,addr=db.execute(
        "SELECT current_database(),current_setting('port')::int,inet_server_addr()").fetchone()
    if not name.startswith("test_") or port in (5432,55471) or addr is not None:
        raise RuntimeError("private fixture database required")
    params=dict(store=ctx["store_id"],sid=ctx["sid"],market=ctx["marketplace"],
                first=ctx["first"],last=ctx["last"],version=ctx["release_id"],scope_version=ctx.get("scope_version",1))
    if db.execute("SELECT count(*) FROM w5.dm_campaign_daily").fetchone()!=(0,):
        raise RuntimeError("testing requires an unused fixture")
    counts={}
    for table,statement in _SQL.items():
        counts[table]=db.execute(_SOURCE+statement,params).rowcount
        if not counts[table]:
            raise RuntimeError("missing synthetic ad dates")
    counts["ad_day_seal"]=db.execute(_SOURCE+"""
        INSERT INTO w5.ad_day_seal (store_id,sid,marketplace,pacific_date,batch_id,data_version,
                                    parents,group_count,log_complete,expected_slots,proof_count)
        SELECT %(store)s,%(sid)s,%(market)s,d.day,d.bid,%(version)s,
               ARRAY(SELECT parent_asin FROM roster),520,true,24,
               CASE WHEN d.day>=%(last)s::date-6 THEN 16*520 ELSE 519+16 END
        FROM d""",params).rowcount
    return counts
