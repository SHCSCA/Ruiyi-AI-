"""Batch verification inputs from the signed W5 calendar and M1's scoped slot accessor."""
from m1_rule import DAY, PT, midnight, stamp
from m3_action_verify import LEVELS, Operation, Readback, Review, campaign_field, field_value
from w4_ads_common import ID
from w4_ads_scope import pinned


def _arguments(ctx,ids,first):
    return dict(store=ctx["store_id"],sid=ctx["sid"],market=ctx["marketplace"],
                release=ctx.get("base_id",ctx["release_id"]),cids=sorted(ids),
                first=first,last=ctx["last"],cut=ctx["ad_cutoff"],lo=midnight(first),
                hi=midnight(ctx["last"]+DAY),book=ctx.get("catalog_id"))


def _membership(db,args,access,views,selected,brief):
    # A requested parent is a display filter, never a permission to see its siblings.
    roster={child:parent for parent,child in access.roster if parent in access.parents}
    blocked=set()
    def permit(cid,d,parents,asins):
        return (cid in views and asins and set(asins)<=roster.keys()
                and (not selected.isdisjoint(asins) or d>args.get("through",args["last"]))
                and parents and set(parents)<=access.parents
                and {roster[a] for a in asins}<=set(parents))

    rows=pinned("dm_campaign_daily","a.campaign_id,a.parents,a.asins",
                "AND a.campaign_id=ANY(%(cids)s::text[])")
    for d,cid,pp,asins in db.execute(rows,args):
        if permit(cid,d,pp,asins):
            views[cid].wide[d]=frozenset(pp)
    if args["book"]:
        for cid,d,pp,asins,amount,state in db.execute("""SELECT campaign_id,observed_day,parents,
                    asins,daily_budget,state FROM w5.ad_directory
                 WHERE store_id=%(store)s AND catalog_id=%(book)s AND group_id='' AND ad_type='SP'
                   AND observed_day=%(last)s AND campaign_id=ANY(%(cids)s::text[])""",args):
            if not permit(cid,d,pp,asins):
                blocked.add((cid,d))
                continue
            v=views[cid]
            if d in v.wide and v.wide[d]!=frozenset(pp):
                blocked.add((cid,d))
                continue
            v.wide[d]=frozenset(pp)
            v.current_day=d
            v.current_parents=frozenset(pp)
            v.current_budget=field_value("budget",amount)
            # Directory rows only carry a Pacific date. Never invent a capture time.
            for key,value in (("budget",amount),("state",state)):
                v.values[campaign_field(cid,key)].append(Readback(d,field_value(key,value)))
    query=pinned("dm_ad_group_daily",
                 "a.campaign_id,a.group_id,a.parents,a.asins,a.campaign_parents",
                 "AND a.campaign_id=ANY(%(cids)s::text[])")
    for d,cid,gid,pp,asins,whole in db.execute(query,args):
        v=views[cid]
        if not whole or not set(whole)<=access.parents or d in v.wide and v.wide[d]!=frozenset(whole):
            blocked.add((cid,d))
        if not brief and permit(cid,d,pp,asins):
            v.groups.add((d,gid))
    for cid,d in blocked:
        v=views[cid]
        v.wide.pop(d,None)
        if v.current_day==d:
            v.current_day=v.current_parents=v.current_budget=None
            for key in ("budget","state"):
                field=campaign_field(cid,key)
                v.values.pop(field,None)
    if not brief:
        seal=pinned("ad_day_seal","a.log_complete")
        complete={d for d,ok in db.execute(seal,args) if ok}
        for v in views.values():
            v.sealed=complete.intersection(v.wide)


def _records(db,args,views,brief,partial):
    # Same physical release and event identity as the original paginated endpoint.
    stmt="""WITH cal AS MATERIALIZED (
      SELECT p.pacific_date,p.batch_id FROM w5.publish_day p WHERE p.store_id=%(store)s
       AND p.sid=%(sid)s AND p.marketplace=%(market)s AND p.domain='ads'
       AND p.release_id=%(release)s AND p.pacific_date BETWEEN %(first)s AND %(last)s)
      SELECT a.pacific_date,a.campaign_id,a.group_id,a.entity_type,a.entity_id,
             a.kind,a.changed_at_utc,a.change_source,a.event_key,a.before_value,a.after_value,
             a.observation_type,a.slot_complete,a.parents
        FROM w5.dwd_ad_config_change_log a JOIN cal USING(pacific_date,batch_id)
       WHERE a.store_id=%(store)s AND a.sid=%(sid)s AND a.marketplace=%(market)s
         AND a.campaign_id=ANY(%(cids)s::text[])
         AND a.changed_at_utc>=%(lo)s AND a.changed_at_utc<%(hi)s AND a.changed_at_utc<=%(cut)s
         AND a.changed_at_utc<=transaction_timestamp()
         AND a.pacific_date=(a.changed_at_utc AT TIME ZONE 'America/Los_Angeles')::date
         AND a.observation_type IN ('operation','snapshot')"""
    if brief:
        stmt+=" AND a.group_id='' AND a.entity_type='campaign' AND a.kind IN ('budget','state')"
    for d,cid,gid,entity,oid,kind,at,origin,key,before,after,category,complete,pp in db.execute(stmt,args):
        v=views[cid]
        own=v.wide.get(d)
        if not own:
            if not gid or (d,gid) not in partial or (d,gid) not in v.groups:
                continue
        elif not pp or not set(pp)<=own or not gid and frozenset(pp)!=own:
            continue
        if gid and (d,gid) not in v.groups:
            continue
        entity=LEVELS.get(entity,entity)
        if entity=="campaign" and (gid or oid!=cid):
            continue
        field=(gid,entity,oid,kind)
        seen=stamp(at)
        if kind=="name":
            # Names never pass through the free-text confirmation/override channel.
            before=after=None
        target=field_value(kind,after)
        if category=="snapshot":
            if complete and target is not None and origin=="snapshot":
                v.values[field].append(Readback(seen,target))
            continue
        v.events.append(Operation((d,key),seen,origin,field,field_value(kind,before),target,complete))


def _object_readbacks(db,args,views):
    kinds={e.kind for v in views.values() for e in v.events}
    if kinds.intersection(("bid","state")):
        stmt=pinned("ad_target_day","a.campaign_id,a.group_id,a.target_kind,a.target_id,a.bid,a.state",
                    "AND a.campaign_id=ANY(%(cids)s::text[]) AND a.configured")
        for d,cid,gid,entity,oid,amount,state in db.execute(stmt,args):
            v=views[cid]
            if d not in v.wide or (d,gid) not in v.groups:
                continue
            for name,value in (("bid",amount),("state",state)):
                field=(gid,LEVELS.get(entity,entity),oid,name)
                v.values[field].append(Readback(d,field_value(name,value)))
    if "negative" in kinds:
        stmt=pinned("ad_negative_day",
               "a.campaign_id,a.group_id,a.origin_level,a.kind,a.object_id,a.observed_at",
               """AND a.campaign_id=ANY(%(cids)s::text[])
                  AND a.observed_at<=%(cut)s AND a.observed_at<=transaction_timestamp()""")
        for d,cid,gid,level,kind,oid,at in db.execute(stmt,args):
            v=views[cid]
            if d not in v.wide or at.astimezone(PT).date()!=d or (d,gid) not in v.groups:
                continue
            typ={"否定商品":"negative_target","否定关键词":"negative_keyword"}.get(kind)
            if typ and level in ("campaign","group"):
                field=("" if level=="campaign" else gid,typ,oid,"negative")
                v.values[field].append(Readback(stamp(at),"已开启"))


def _slots(db,ctx,args,access,views):
    from m1_db import enabled
    if not enabled():
        return
    db.execute("""SELECT set_config('alerting.store',%(store)s,true),
           set_config('alerting.parents',%(parents)s,true),set_config('w5.m3_ads','1',true),
           set_config('w5.m3_release',%(release)s::text,true),set_config('w5.m3_scope',%(scope)s::text,true),
           set_config('w5.m3_cutoff',%(cut)s::text,true)""",
           dict(args,scope=ctx["scope_version"],parents=",".join(sorted(access.parents))))
    for cid,d,at,amount,state,pp in db.execute("""SELECT cid,day,observed_at,budget,state,parents
        FROM alerting.m3_slot_values(%(cids)s::text[],%(first)s::date,%(last)s::date)""",args):
        v=views[cid]
        if not pp or v.wide.get(d)!=frozenset(pp):
            continue
        for name,value in (("budget",amount),("state",state)):
            v.values[campaign_field(cid,name)].append(Readback(stamp(at),field_value(name,value)))


def campaigns(db,ctx,access,cids,first,*,brief=False,selected=None,partial=(),through=None):
    if not access.allows("ads:read") or not cids or len(cids)>100 or first>ctx["last"]:
        return {}
    if selected is None:
        selected={a for p,a in access.roster if p in access.parents}
    if not selected:
        return {}
    args=_arguments(ctx,cids,first)
    args["through"]=through or ctx["last"]
    views={cid:Review(cid,ctx["closed_through"]) for cid in cids if isinstance(cid,str) and ID.fullmatch(cid)}
    if not views:
        return {}
    args["cids"]=sorted(views)
    _membership(db,args,access,views,selected,brief)
    _records(db,args,views,brief,partial)
    if not brief:
        _object_readbacks(db,args,views)
    _slots(db,ctx,args,access,views)
    return {cid:v.freeze() for cid,v in views.items()}
