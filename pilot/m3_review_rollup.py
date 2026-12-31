"""Owner-side, immutable 30-day summaries. Only facts, never cross-scope decisions."""
from collections import defaultdict
from datetime import timedelta
from decimal import Decimal, localcontext
import json
import re

from psycopg.types.json import Jsonb

from m3_action_verify import field_value
from v6_metrics import PT
from v6_release import require
from v6_store import digest
from w12_term_scope import MASKED
from v6_operation_summary import _safe

STORE = "GOTONOVO-US"
DAY = timedelta(days=1)
ZERO = Decimal(0)


def norm(text):
    return " ".join(text.casefold().split())


def phrase(word, part):
    return bool(part and " "+part+" " in " "+word+" ")


def _ads(db, args, table, selection, *, daily=False, extra=""):
    # Tables and predicates are constants in this module. Each pin is a physical day.
    span = "BETWEEN %(lo)s AND %(d)s" if daily else "=%(now)s"
    return db.execute(f"""SELECT p.pacific_date,x.* FROM w5.publish_day p CROSS JOIN LATERAL (
        SELECT {selection} FROM w5.{table} a WHERE
        (a.store_id,a.sid,a.marketplace,a.pacific_date,a.batch_id)=
        (p.store_id,p.sid,p.marketplace,p.pacific_date,p.batch_id) {extra} OFFSET 0
      ) x WHERE p.store_id=%(s)s AND p.release_id=%(r)s AND p.sid=%(sid)s
          AND p.marketplace='US' AND p.domain='ads' AND p.pacific_date {span}""", args)


def _calendar(db, a):
    rows = list(_ads(db,a,"review_day","complete,rechecked",daily=True))
    complete = {d for d,ok,_ in rows if ok}
    checked = {d for d,ok,seen in rows if ok and seen and d<=a["early"]}
    groups = defaultdict(dict)
    for c,g,pp,aa,active,days in db.execute("""SELECT campaign_id,group_id,parents,asins,active_asins,days
           FROM w5.term_release t JOIN w5.term_membership m USING(store_id,sid,marketplace,calendar_id)
          WHERE t.store_id=%(s)s AND t.release_id=%(r)s AND t.sid=%(sid)s AND t.marketplace='US'""",a):
        if not _valid(a,pp,aa,active):
            continue
        for d in complete.intersection(days):
            require(d not in groups[c,g],"review_duplicate_day")
            groups[c,g][d]=(frozenset(pp),frozenset(aa),frozenset(active))
    return complete,checked,groups


def _valid(a,parents,items,active):
    return bool(items and parents and active and set(active)<=set(items)<=a["roster"].keys()
                and {a["roster"][b] for b in items}==set(parents))


def _totals(db,a,checked,groups):
    valid={}
    for d,c,g,pp,aa,active in _ads(db,a,"dm_ad_group_daily",
            "campaign_id,group_id,parents,asins,active_asins",daily=True):
        owner=groups[c,g].get(d)
        if (owner and _valid(a,pp,aa,active) and set(aa)<=owner[1] and set(active)<=owner[2]
                and set(pp)<=owner[0]):
            valid[d,c,g]=set(pp)
    words=defaultdict(dict)
    invalid=set()
    cols="campaign_id,group_id,term,target_kind,target_id,parents,clicks,spend,orders[2],sales[2]"
    for d,c,g,t,kind,oid,pp,cl,sp,o,sale in _ads(db,a,"dm_search_term_daily",cols,daily=True):
        k=c,g
        if kind=="masked_product" or not t or t==MASKED or "受限商品" in t or re.search(r"(?i)\bb[0-9][a-z0-9]{8}\b",t):
            continue
        if (set(pp)!=valid.get((d,c,g)) or not norm(t)
                or any(z is None or z<0 or not Decimal(z).is_finite() for z in (cl,sp,o,sale))):
            invalid.add((k,t))
            continue
        if t not in words[k]:
            words[k][t]=[0,ZERO,0,ZERO,0,ZERO,0,ZERO,ZERO,{},set()]
        row=words[k][t]
        row[0]+=cl
        row[1]+=sp
        row[2]+=o
        row[3]+=sale
        if d<=a["early"]:
            row[4]+=cl
            row[5]+=sp
        else:
            row[8]+=sp
        if d in checked:
            row[6]+=cl
            row[7]+=sp
        if sp>0:
            row[9][kind,oid]=max(d,row[9].get((kind,oid),d))
        row[10].update(groups[k][d][2])
    for k,t in invalid:
        words[k].pop(t,None)
    return words


def _logs(db,a):
    states=defaultdict(dict)
    changed={}
    negative={}
    incomplete=set()
    query="""AND a.pacific_date BETWEEN %(now)s::date-6 AND %(now)s AND a.changed_at_utc<=%(cut)s
          AND a.changed_at_utc<=transaction_timestamp()
          AND a.pacific_date=(a.changed_at_utc AT TIME ZONE 'America/Los_Angeles')::date
          AND a.observation_type IN ('operation','snapshot') AND a.kind IN ('state','negative')"""
    data="""a.campaign_id,a.group_id,a.entity_type,a.entity_id,a.kind,a.changed_at_utc,a.change_source,
            a.observation_type,a.slot_complete,a.after_value,a.parents"""
    for c,g,ent,oid,kind,at,src,cat,ok,value,pp in db.execute(f"""SELECT {data} FROM w5.publish_day p
         JOIN w5.dwd_ad_config_change_log a USING(store_id,sid,marketplace,pacific_date,batch_id)
         WHERE p.store_id=%(s)s AND p.sid=%(sid)s AND p.marketplace='US'
           AND p.release_id=%(r)s AND p.domain='ads' {query} ORDER BY a.changed_at_utc,a.event_key""",a):
        k=c,g
        if not pp or not set(pp)<=a["owners"].get(k,set()):
            incomplete.add(k)
            continue
        if not ok:
            incomplete.add(k)
        if cat=='operation':
            changed[k]=at
            if kind=="negative":
                negative[k]=at
        if kind!="state" or at.astimezone(PT).date()!=a["now"]:
            continue
        v=field_value(kind,value)
        key={"ad_group":"group","product_target":"target"}.get(ent,ent),oid
        prev=states[k].get(key)
        manual=cat=="operation" and src=="manual"
        if prev and prev[0]==v and cat=='snapshot':
            manual=prev[1]
        if prev and prev[2]==at and prev[0]!=v:
            incomplete.add(k)
        states[k][key]=(v,manual,at)
    return states,changed,negative,incomplete


def _directory(db,a):
    result={}
    for c,g,pp,aa,name,state in db.execute("""SELECT campaign_id,group_id,parents,asins,name,state
        FROM w5.ad_directory WHERE store_id=%(s)s AND catalog_id=%(cat)s AND ad_type='SP'
        AND observed_day=%(now)s""",a):
        if aa and pp and set(aa)<=a["roster"].keys() and {a["roster"][x] for x in aa}<=set(pp):
            result[c,g]=(set(pp),set(aa),name,state)
    a['owners']={k:v[0] for k,v in result.items()}
    return result


def _settings(db,a):
    campaigns={c:(set(pp),state) for _,c,pp,state in _ads(db,a,"dm_campaign_daily","campaign_id,parents,state")}
    groups={(c,g):(pp,wide,aa,active,state,co,neg) for _,c,g,pp,wide,aa,active,state,co,neg in
            _ads(db,a,"dm_ad_group_daily","campaign_id,group_id,parents,campaign_parents,asins,"
                 "active_asins,state,config_complete,negative_complete")}
    proofs={(c,g):(pp,ok,at) for _,c,g,pp,ok,at in
            _ads(db,a,"review_negative","campaign_id,group_id,parents,complete,observed_at")}
    seals=list(_ads(db,a,"ad_day_seal","log_complete"))
    targets=defaultdict(dict)
    for _,c,g,pp,kind,oid,t,m,state in _ads(db,a,"ad_target_day",
          "campaign_id,group_id,parents,target_kind,target_id,label,match_type,state",extra="AND a.configured"):
        targets[c,g][kind,oid]=(norm(t or ''),m,state,set(pp))
    blocked=defaultdict(list)
    for _,c,g,pp,level,t,m,at in _ads(db,a,"ad_negative_day",
          "campaign_id,group_id,parents,origin_level,label,match_type,observed_at",extra="AND a.kind='否定关键词'"):
        blocked[c,g].append((set(pp),level,norm(t or ''),m,at))
    return campaigns,groups,proofs,targets,blocked,bool(seals and seals[0][1])


def _config(k,book,cfg,logs,a):
    c,g=k
    campaigns,groups,proofs,targets,blocked,sealed=cfg
    states,changed,negative,incomplete=logs
    if k not in groups or c not in campaigns or k not in book or (c,'') not in book:
        return
    pp,wide,aa,active,state,co,neg=groups[k]
    cp,ca,cn,cs=book[c,'']
    gp,ga,gn,gs=book[k]
    if (not _valid(a,pp,aa,active) or not wide or not set(pp)<=set(wide)==cp==gp==campaigns[c][0]
            or not set(aa)==ga<=ca or {a['roster'][x] for x in ca}!=cp):
        return
    if any(v!='ENABLED' for v in (cs,gs,campaigns[c][1],state)):
        return
    for pair,key in [((c,''),('campaign',c)),(k,('group',g))]:
        ev=states[pair].get(key)
        if ev and ev[0]!='已开启':
            return
    times=[changed[i] for i in (k,(c,'')) if i in changed]
    neg_ops=[negative[i] for i in (k,(c,'')) if i in negative]
    pn,ok,at=proofs.get(k,([],False,None))
    fresh=bool(ok and neg and set(pn)==cp and at and at<=a["cut"]
               and at.astimezone(PT).date()==a["now"] and (not neg_ops or max(neg_ops)<at))
    covered=set()
    phrases=set()
    for scope,level,t,m,seen in blocked[k]:
        if (not scope or level not in ('group','campaign') or not scope<=cp
                or not t or '受限商品' in t or m not in ('精准否定','词组否定')
                or seen>a['cut'] or seen.astimezone(PT).date()!=a['now']):
            fresh=False
            continue
        (phrases if m=='词组否定' else covered).add(t)
    ready=co and sealed and not incomplete.intersection((k,(c,'')))
    positives=set()
    roots=set()
    for key,(t,m,status,scope) in targets[k].items():
        if not scope or not scope<=cp:
            ready=False
            continue
        if key[0]!='keyword':
            continue
        if not t or '受限商品' in t or m not in ('exact','phrase','broad'):
            ready=False
        elif status=='ENABLED' and m in ('exact','phrase'):
            (roots if m=='phrase' else positives).add(t)
    return dict(group=gn,campaign=cn,parents=sorted(cp),active=sorted(active),ready=ready,
                behind=bool(neg_ops and (not at or max(neg_ops)>=at)),
                fresh=fresh,changed=max(times).isoformat() if times else None,
                exact=covered,phrases=phrases,positive=positives,roots=roots)


def _source(k,row,cfg,logs,early):
    recent=[]
    for key,day in sorted(row[9].items()):
        if day<=early:
            continue
        kind,oid=key
        config=cfg[3][k].get(key)
        ev=logs[0][k].get(key)
        state=config[2] if config else None
        mode="product" if kind=="target" else "keyword" if kind=="keyword" else "unknown"
        if (not config or not config[3] or not config[3]<=cfg[0][k[0]][0]
                or state not in ('ENABLED','PAUSED','ARCHIVED')):
            status="unknown"
        elif state!="ENABLED":
            status="manual_pause" if ev and ev[0]=='已暂停' and ev[1] else "paused"
        elif ev and ev[0]!="已开启":
            status="unknown"
        elif ev and ev[1] and day<=ev[2].astimezone(PT).date():
            status="reopened"
        else:
            status="active"
        recent.append([mode,status])
    return recent


def _summaries(db,a,checked,members,words):
    book=_directory(db,a)
    cfg=_settings(db,a)
    logs=_logs(db,a)
    for k,items in sorted(words.items()):
        authors=members[k]
        if not items or not authors:
            continue
        owners=set().union(*(x[0] for x in authors.values()))
        # History stays scoped even for inactive and no-longer-listed groups.
        if k in book:
            owners.update(book[k][0])
        if (k[0],"") in book:
            owners.update(book[k[0],""][0])
        if not owners or not owners<=set(a["roster"].values()):
            continue
        config=_config(k,book,cfg,logs,a) if len(authors)==30 else None
        good=[]
        zero=[]
        for term,row in sorted(items.items()):
            if _safe(term,[])!=term:
                continue
            cl,sp,o,sale,old_n,old,paid_n,paid,recent,refs,active=row
            if o:
                good.append([term,str(sp),o,str(sale)])
                continue
            if not config or cl<3 or sp<5:
                continue
            text=norm(term)
            covered=(text in config["exact"] or any(phrase(text,p) for p in config["phrases"]))
            positive=(text in config["positive"] or any(phrase(text,p) for p in config["roots"]))
            zero.append(dict(term=term,clicks=cl,spend=str(sp),recent_spend=str(recent),
                 reviewed_spend=str(paid),mature=old_n>=3 and old>=5 and paid_n>=3 and paid>=5,
                 covered=covered,positive=positive,sources=_source(k,row,cfg,logs,a["early"]),
                 shared=active!=set(config["active"]),children=sorted(active),
                 product=any(kind=="target" for kind,oid in refs)))
        if not good and not zero:
            continue
        data=dict(wins=good,terms=zero)
        if zero:
            data.update({key:config[key] for key in ("campaign","group","active","changed","fresh","ready","behind")})
        yield k,sorted(owners),data


def project(db,release_id):
    """Call inside the original owner transaction after the two receipt projections."""
    require(int(db.info.transaction_status)!=0, "review_transaction_required")
    meta=db.execute("""SELECT sid,scope_version,last_day,closed_through,catalog_id,ad_cutoff
        FROM w5.publish_manifest LEFT JOIN w5.ad_catalog_release USING(store_id,sid,marketplace,release_id)
        WHERE store_id=%s AND marketplace='US' AND release_id=%s""",(STORE,release_id)).fetchone()
    require(meta and meta[3] and meta[2]==meta[3]+DAY,"review_manifest")
    sid,scope,now,d,cat,cut=meta
    roster=dict(db.execute("""SELECT child_asin,parent_asin FROM w5.sys_scope_rule
           WHERE store_id=%s AND sid=%s AND marketplace='US' AND scope_version=%s AND active""",
           (STORE,sid,scope)))
    a=dict(s=STORE,r=release_id,sid=sid,lo=d-29*DAY,d=d,early=d-7*DAY,now=now,
           cat=cat,cut=cut,roster=roster)
    days,checked,members=_calendar(db,a)
    complete=bool(cat and roster and len(days)==30)
    rows=[]
    if complete:
        with localcontext() as ctx:
            ctx.prec=90
            totals=_totals(db,a,checked,members)
            for (c,g),parents,data in _summaries(db,a,checked,members,totals):
                stamp=digest(json.dumps([c,g,parents,data],sort_keys=True,separators=(",",":")))
                rows.append((STORE,stamp,parents,c,g,Jsonb(data)))
    signatures=[r[1] for r in rows]
    binding=(STORE,release_id,a["lo"],d,complete,signatures)
    old=db.execute("""SELECT first_day,end_day,complete,signatures FROM w5.review_window
           WHERE store_id=%s AND release_id=%s""",binding[:2]).fetchone()
    if old:
        require(old==binding[2:],"review_window_drift")
    else:
        if rows:
            with db.cursor() as cur:
                cur.executemany("""INSERT INTO w5.review_group(store_id,signature,parents,campaign_id,group_id,data)
                    VALUES(%s,%s,%s,%s,%s,%s) ON CONFLICT (store_id,signature) DO NOTHING""",rows)
        db.execute("""INSERT INTO w5.review_window(store_id,release_id,first_day,end_day,complete,signatures)
                   VALUES(%s,%s,%s,%s,%s,%s)""",binding)
    return dict(complete=complete,groups=len(rows),checked_days=len(checked))
