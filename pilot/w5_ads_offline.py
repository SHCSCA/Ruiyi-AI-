"""Resolve the complete set of sibling ASINs *before* slicing any group or campaign."""
from collections import defaultdict
from dataclasses import dataclass
from datetime import timedelta

from fastapi import HTTPException
from v6_ad_routes import PRODUCT, select_batches
from v6_campaigns import Options, _focus_profile, PATHS
import v6_focus as focus
from v6_group_sources import _verified
from v6_native_group_window import _batch
from v6_settings_reuse import sql as materialized
from w4_ads_common import ID, invalid, safe, total
from w4_filters import days, period


from w4_ads_scope import classify
from w4_ads_common import ID, MATCH, STATE, safe
from v6_campaigns import Options
from datetime import datetime, timezone
from v6_ad_routes import QUERY,OK,Scope,_negative_page_allowed
from v6_metrics import PT,InvalidEvidence
from v6_native_group_window import _columns,_identity,_measure
from v6_group_compare import _FIELDS
from v6_release import require
from w4_ads_common import values

_ROSTER = """
    WITH pinned AS MATERIALIZED (
        SELECT * FROM unnest(%(dates)s::date[],%(products)s::text[],
                              %(bids)s::text[],%(scopes)s::text[]) p(day,base,bid,scope)
    ), directory AS MATERIALIZED (
        SELECT p.day, d.child_asin, d.parent_asin FROM pinned p
        CROSS JOIN LATERAL (
            SELECT child_asin,parent_asin FROM v6.focus_product_daily f
             WHERE f.store_id=%(store)s AND f.sid=%(sid)s AND f.currency_code='USD'
               AND f.scope_id=%(scope)s AND f.report_date=p.day AND f.source_scope='asin'
               AND f.report_date BETWEEN %(first)s AND %(last)s AND f.captured_at<=%(cutoff)s
               AND f.batch_id=p.base OFFSET 0
        ) d
    ), product_ads AS MATERIALIZED (
        SELECT p.day,d.campaign_id AS cid,d.ad_group_id AS gid,d.child_asin AS asin,
               d.impressions,d.clicks,d.cost,d.orders_{window}d AS orders,d.sales_{window}d AS sales,
               (d.raw_payload->>'asin'=d.child_asin
                AND d.raw_payload->>'campaign_id'=d.campaign_id
                AND d.raw_payload->>'ad_group_id'=d.ad_group_id
                AND d.raw_payload->>'profile_id'=d.profile_id
                AND d.raw_payload->>'report_date'=p.day::text) IS TRUE AS valid
        FROM pinned p JOIN v6.dwd_ad_product_daily d
          ON d.report_date=p.day AND d.batch_id=p.bid AND d.scope_id=p.scope
        WHERE d.store_id=%(store)s AND d.sid=%(sid)s AND d.profile_id=%(profile)s
          AND d.ad_type='SP' AND d.source_report='SP_PRODUCT_AD'
          AND d.report_date BETWEEN %(first)s AND %(last)s
    ), candidates AS (
        SELECT DISTINCT day,cid FROM product_ads WHERE asin=ANY(%(asins)s::text[])
    )
    SELECT a.day,a.cid,a.gid,a.asin,dir.parent_asin,bool_and(a.valid),
        sum(a.impressions),sum(a.clicks),sum(a.cost),
        CASE WHEN count(*)=count(a.orders) THEN sum(a.orders) END,
        CASE WHEN count(*)=count(a.sales) THEN sum(a.sales) END
    FROM product_ads a JOIN candidates USING(day,cid)
    LEFT JOIN directory dir ON dir.day=a.day AND dir.child_asin=a.asin
    GROUP BY a.day,a.cid,a.gid,a.asin,dir.parent_asin
"""

# The saved account receipt, if present for a day, can veto exclusivity.
# Never combine it with OpenAPI amounts or use it to grant a missing group.
_SECONDARY = """
    WITH accepted AS (
        SELECT b.report_day,b.capture_id FROM lx_source.product_day_batch b
        WHERE b.store_id=%(store)s AND b.sid=%(sid)s AND b.profile_id=%(profile)s
          AND b.report_day=ANY(%(dates)s::date[]) AND b.status='checked'
          AND b.tool_id='ad_campaign_product_report' AND b.last_seen<=b.sealed_at
          AND b.sealed_at<=%(cutoff)s
    )
    SELECT DISTINCT b.report_day,i.campaign_id,i.group_id,i.child_asin
      FROM accepted b JOIN lx_source.product_day_item i
        ON i.store_id=%(store)s AND i.capture_id=b.capture_id
     WHERE i.campaign_id=ANY(%(cids)s::text[]) AND i.ad_type='SP'
"""

# The same-day ad configuration may list paused siblings with no activity
# rows. It is additional negative evidence, never a substitute for #6.
_CONFIG = """
    WITH candidates AS MATERIALIZED (
        SELECT DISTINCT ON (first_day) first_day, batch_id
          FROM v6.sys_batch
         WHERE store_id=%(store)s AND sid=%(sid)s AND first_day=ANY(%(dates)s::date[])
           AND first_day=last_day AND endpoint=%(endpoint)s
           AND received_at<=%(cutoff)s AND verified_at<=%(cutoff)s
           AND scope->>'profile_id'=%(profile)s
         ORDER BY first_day,received_at DESC,batch_id DESC
    )
    SELECT DISTINCT b.first_day, x.cid, x.gid, x.asin FROM candidates b
      CROSS JOIN LATERAL (
          SELECT o.raw_payload->>'campaign_id' AS cid, o.raw_payload->>'ad_group_id' AS gid,
                 o.raw_payload->>'asin' AS asin
            FROM v6.ods_record o WHERE o.batch_id=b.batch_id
             AND o.raw_payload->>'campaign_id'=ANY(%(cids)s::text[]) OFFSET 0
      ) x
"""



class Session:
    def __init__(self,db,ctx,profile,dates,window):
        self.db,self.ctx,self.q=db,ctx,{}
        self.profile=profile
        self.scope=ctx["store_id"],ctx["sid"],profile
        self.window=window
        self.dates=dates
        self.allowed=self.selected=set(focus.CHILDREN)
        self.names=focus.PARENTS | focus.CHILDREN
        self.links,self.blocked={},set()
        self.native={}
        self._read()

    def clean(self,text):
        return safe(text,self.profile,self.names)

    def _read(self):
        if not self.selected or self.q.get("ad_type","ALL") not in ("SP","ALL"):
            return
        db,ctx = self.db,self.ctx
        selected=select_batches(db,ctx,self.dates[0],self.dates[-1],self.profile,[PRODUCT])
        for key,ref in selected.items():
            if _batch(ctx,key,ref)=="ok" and ref.state=="captured":
                if ref.day in self.dates:
                    self.native[ref.day]=ref
        if not self.native:
            return
        dates=sorted(self.native)
        args=dict(store=ctx["store_id"],sid=ctx["sid"],profile=self.profile,scope=ctx["scope_id"],
                  cutoff=ctx["published"],dates=dates,first=dates[0],last=dates[-1],
                  products=[ctx["batches"][d] for d in dates],asins=sorted(self.selected),
                  bids=[self.native[d].batch_id for d in dates],scopes=[self.native[d].scope_id for d in dates])
        records=db.execute(_ROSTER.format(window=self.window),args).fetchall()
        if not records:
            return
        args["cids"]=sorted({r[1] for r in records if r[1]})
        second=db.execute(_SECONDARY,args).fetchall()
        args["endpoint"]=PATHS[50]
        second.extend(db.execute(materialized(db,_CONFIG),args).fetchall())
        self.links,self.blocked=classify(records,second,self.allowed,self.selected)

    def keyed(self,cid,gid=None,*,wide=False):
        return {d for d,c,g in self.links if c==cid and (gid is None or g==gid)
                and (not wide or (d,c) not in self.blocked)}

    def group(self,cid,gid,*,wide=False):
        if not ID.fullmatch(cid or "") or not ID.fullmatch(gid or "") or self.profile in (cid,gid):
            invalid()
        permitted=self.keyed(cid,gid,wide=wide)
        if not permitted:
            raise HTTPException(403,"所选时间内无法核实完整的广告组权限。")
        return permitted

    def options(self,day,cid,gid=None,*,first=None):
        choices=set()
        for (d,c,g),link in self.links.items():
            if d==day and c==cid and (not gid or g==gid):
                choices |= link.selected
        if not choices:
            raise HTTPException(403,"该日缺少已授权的广告组商品。")
        return Options(store_id=self.scope[0],release_id=self.ctx["release_id"],profile_id=self.profile,
                       start_date=first or day,end_date=day,campaign_id=cid,ad_group_id=gid,ad_type="SP",
                       child_asin=sorted(choices)[0],window=self.window)



import v6_campaigns as campaigns
import v6_focus_settings as settings
from v6_focus_timing import directory_bindings
from v6_metrics import PT, decimal
from v6_settings_reuse import sql as materialized
from w4_ads_common import ID, STATE, accepted, contains, result, sorted_rows, total

_ROWS = """
    SELECT x.endpoint,o.raw_payload
      FROM unnest(%s::int[],%s::text[]) AS x(endpoint,bid)
      JOIN v6.ods_record o ON o.batch_id=x.bid
     WHERE o.batch_id=ANY(%s::text[]) AND o.raw_payload->>'campaign_id'=ANY(%s::text[])
     ORDER BY x.endpoint,o.page_no,o.row_no
"""


def _same(raw,profile,shop_id):
    return (str(raw.get("profile_id"))==profile and str(raw.get("profileId",profile))==profile
            and str(raw.get("sid",shop_id))==str(shop_id)
            and raw.get("currency_code") in (None,"USD")
            and str(raw.get("sponsored_type","sp")).lower()=="sp")


def _state(row):
    raw=str(row.get("state","")).upper()
    return raw if raw in STATE else None


def _modifiers(raw):
    from v6_group_observations import _PLACES
    from lx_contract import strict_loads
    bidding=raw.get("bidding")
    if isinstance(bidding,str):
        bidding=strict_loads(bidding)
    places={}
    if isinstance(bidding,dict):
        for change in bidding.get("adjustments") or ():
            code=_PLACES.get(change["predicate"])
            if code and code not in places:
                places[code]=decimal(change.get("percentage"),"percentage",optional=True)
    return places


class Configuration:
    def __init__(self,session,day,cids,*,targets=False,templates=True):
        self.session,self.day=session,day
        self.campaigns,self.groups={},{}
        self.modifiers={}
        self.members=defaultdict(set)
        self.objects=defaultdict(list)
        self.refs,self.templates={},{}
        self.wide,self.permitted=set(),set()
        self.complete=False
        candidates={cid for d,cid,gid in session.links if d==day and cid in cids}
        if not candidates:
            return
        options=campaigns.Options(profile_id=session.profile,ad_type="SP",start_date=day,end_date=day)
        endpoints={48,49,50,51,52} if targets else {48,49,50}
        db=session.db
        sources=campaigns.snapshots(db,session.ctx,options,observed_day=day,endpoint_ids=endpoints)
        for (_,ep,_),source in sources.items():
            if (settings._grade(source,ep,session.scope,session.ctx) in campaigns.OK
                    and source.received_at.astimezone(PT).date()==day):
                self.refs[ep]=source
        if 50 not in self.refs:
            return
        self.complete=endpoints<=self.refs.keys()
        batches=[r.batch for r in self.refs.values()]
        args=(list(self.refs),batches,batches,sorted(candidates))
        # Filter down to candidate *campaigns*, not candidate groups, before
        # building the veto mask. Archived and paused products still count.
        rows=db.execute(materialized(db,_ROWS),args).fetchall()
        self.project(rows)
        ordered=sorted(self.wide) if templates else []
        for i in range(0,len(ordered),200):
            batch=set(ordered[i:i+200])
            links=directory_bindings(db,session.ctx,session.scope,day,batch)
            self.templates.update({cid:t for cid,t in links.items() if cid in batch})

    def project(self,rows):
        s=self.session
        blocked=set()
        seen=set()
        owner={}
        for ep,raw in rows:
            cid,gid=str(raw["campaign_id"]),str(raw.get("ad_group_id",""))
            if (not _same(raw,s.profile,s.scope[1]) or str(raw.get("campaignId",cid))!=cid
                    or ep!=48 and (not ID.fullmatch(gid) or str(raw.get("adGroupId",gid))!=gid)):
                blocked.add(cid)
                continue
            key=(cid,gid)
            if ep==50:
                aid=str(raw.get("ad_id"))
                if not ID.fullmatch(aid) or aid in seen:
                    blocked.add(cid)
                seen.add(aid)
                if gid in owner and owner[gid]!=cid:
                    blocked.update((cid,owner[gid]))
                owner[gid]=cid
                self.members[key].add(raw.get("asin"))
            elif ep==48:
                if cid in self.campaigns:
                    blocked.add(cid)
                self.campaigns[cid]=raw
            elif ep==49:
                if key in self.groups:
                    blocked.add(cid)
                self.groups[key]=raw
            elif ep in (51,52):
                self.objects[key].append((ep,raw))
        for key,members in self.members.items():
            cid,gid=key
            if not members or not members<=s.allowed or (self.day,cid) in s.blocked:
                blocked.add(cid)
            if members<=s.allowed and members&s.selected and (self.day,cid,gid) in s.links:
                self.permitted.add(key)
        self.wide={c for c,g in self.permitted if c not in blocked}
        for cid in self.wide:
            if cid in self.campaigns:
                self.modifiers[cid]=_modifiers(self.campaigns[cid])

    def header(self,cid):
        raw=self.campaigns.get(cid,{}) if cid in self.wide else {}
        t=self.templates.get(cid,{})
        daily=raw.get("daily_budget")
        if daily in (None,""):
            daily=raw.get("budget")
        if daily in (None,""):
            daily=t.get("daily_budget")
        return dict(name=self.session.clean(raw.get("name")) or self.session.clean(t.get("campaign_name")),
                    status=_state(raw),daily_budget=decimal(daily,"budget",optional=True) if daily!="" else None,
                    base_budget=t.get("base_budget"),template=self.session.clean(t.get("name")),
                    budget_tool="TIMING" if t else None,
                    method=self.method(cid,raw),observed_day=self.day if raw or t else None)

    def method(self,cid,row):
        kind=str(row.get("targeting_type","")).lower()
        if kind=="auto":
            return "AUTO"
        if kind!="manual":
            return None
        kinds={ep for (c,g),records in self.objects.items() if c==cid and (c,g) in self.permitted
               for ep,raw in records if _state(raw) in ("ENABLED","PAUSED")}
        return {frozenset({51}):"MANUAL_KW",frozenset({52}):"MANUAL_ASIN"}.get(frozenset(kinds))




_WORDS = """
    WITH approved AS (
        SELECT * FROM unnest(%(dates)s::date[],%(bids)s::text[],%(scopes)s::text[],%(kinds)s::text[])
           AS a(day,bid,scope,kind)
    ), eligible AS (
        SELECT * FROM unnest(%(day)s::date[],%(cids)s::text[],%(gids)s::text[]) AS e(day,cid,gid)
    )
    SELECT a.day,e.cid,e.gid,a.kind,t.query_raw,t.target_id,t.match_type,t.target_text,t.raw_payload,{columns}
      FROM approved a JOIN eligible e ON e.day=a.day
      JOIN v6.dwd_ad_search_term_daily t ON t.batch_id=a.bid AND t.scope_id=a.scope
        AND t.report_date=a.day AND t.target_type=a.kind AND t.campaign_id=e.cid AND t.ad_group_id=e.gid
     WHERE t.store_id=%(store)s AND t.profile_id=%(profile)s AND t.sid=%(sid)s
       AND t.source_report='SP_QUERY_WORD' AND t.ad_type='SP' AND t.report_date BETWEEN %(first)s AND %(last)s
"""


def words(s,links):
    """Reject a half-observed day. A query can belong to multiple targets in the same group."""
    if not links:
        return [],{}
    first,last=s.dates[0],s.dates[-1]
    all_refs=select_batches(s.db,s.ctx,first,last,s.profile,[QUERY])
    states,refs={},[]
    for day in {k[0] for k in links}:
        parts=[all_refs[day,QUERY,kind] for kind in ("keyword","target")]
        if all(_batch(s.ctx,(day,QUERY,r.variant),r)=="ok" for r in parts):
            states[day]="empty" if all(not r.rows for r in parts) else "no_record"
            refs.extend(r for r in parts if r.rows)
    if not refs:
        return [],states
    args=dict(dates=[r.day for r in refs],bids=[r.batch_id for r in refs],scopes=[r.scope_id for r in refs],
              kinds=[r.variant for r in refs],day=[k[0] for k in links],cids=[k[1] for k in links],
              gids=[k[2] for k in links],first=first,last=last,store=s.scope[0],profile=s.profile,sid=s.scope[1])
    columns=_columns(s.window)
    statement=_WORDS.format(columns=",".join("t."+k for k in columns))
    records=[]
    for day,cid,gid,kind,word,target,match,text,raw,*amounts in s.db.execute(statement,args):
        link=links[day,cid,gid]
        identity=_identity(raw,s.scope,day,cid,gid,kind,link.members)
        require(identity==(target,match,word) and text==raw["target_text"],"invalid_term_link")
        facts={key:_measure(raw,col,value,key) for col,value,key in zip(columns,amounts,_FIELDS,strict=True)}
        if not word or s.clean(word)!=word:
            continue
        records.append((day,cid,gid,word,match,text,kind,target,values(facts)))
    return records,states



def _text(s,raw,kind):
    from v6_focus_settings import _expression
    if kind=="keyword":
        return s.clean(raw.get("keyword_text"))
    try:
        phrase=_expression(raw.get("expression"),[s.profile])
    except (ValueError,KeyError,TypeError):
        return None
    if not phrase:
        return None
    parts=[]
    for part in phrase.split(" · "):
        code,_,value=part.partition(" = ")
        label=MATCH.get(code,"商品定向")
        parts.append(label+(" "+value if value else ""))
    return s.clean(" · ".join(parts))
