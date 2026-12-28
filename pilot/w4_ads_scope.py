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


def allowed_parents(db,ctx,access,q):
    from w4_facts import labels
    return set(labels(db,ctx,access,q)) & focus.PARENTS


@dataclass(frozen=True)
class Link:
    members: frozenset
    selected: frozenset
    facts: dict


def permitted_members(allowed, selected, members):
    # Every promoted child, including those with zero clicks or a paused state,
    # must belong to both the pilot AND the current principal's family scope.
    return bool(members and members <= allowed and members.intersection(selected))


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


def classify(rows, secondary, allowed, selected):
    # Build the permission mask at the same grain as the money. A product
    # filter only narrows eligible groups and never allocates a shared group.
    rosters = defaultdict(set)
    facts = defaultdict(list)
    primary = defaultdict(set)
    withheld = set()
    for day,cid,gid,asin,parent,valid,imps,clicks,cost,orders,sales in rows:
        key = day,cid,gid
        rosters[key].add(asin)
        primary[key].add(asin)
        if not (valid and asin in focus.members(parent) and ID.fullmatch(cid or "") and ID.fullmatch(gid or "")):
            withheld.add(key)
        facts[key].append(dict(impressions=imps,clicks=clicks,spend=cost,orders=orders,sales=sales))
    for day,cid,gid,asin in secondary:
        rosters[day,cid,gid].add(asin)
    groups, blocked = {}, set()
    for key,members in rosters.items():
        if key in withheld or not members <= allowed or not ID.fullmatch(key[2] or ""):
            blocked.add(key[:2])
            continue
        if key not in facts or not permitted_members(allowed,selected,primary[key]):
            continue
        groups[key]=Link(frozenset(members),frozenset(primary[key] & selected),total(facts[key]))
    return groups, blocked


class Session:
    def __init__(self,db,ctx,access,q,*,calendar=None):
        _verified(ctx)
        self.db,self.ctx,self.access,self.q = db,ctx,access,q
        self.profile = _focus_profile(db,ctx,None)
        self.scope = ctx["store_id"],ctx["sid"],self.profile
        self.window = int(q.get("window","7"))
        if self.window not in (1,7,14,30):
            invalid()
        if calendar:
            self.dates = calendar
        elif "start_date" not in q and "end_date" not in q:
            self.dates = days(max(ctx["first"],ctx["closed_through"]-timedelta(days=6)),ctx["closed_through"])
        else:
            self.dates = days(*period(q,ctx))
        if len(self.dates)>365:
            invalid()
        self.allowed = {asin for p in access.parents for asin in focus.members(p)}
        self.selected = {asin for p in allowed_parents(db,ctx,access,q) for asin in focus.members(p)}
        if q.get("child_asin"):
            self.selected.intersection_update([q["child_asin"]])
        self.names = access.parents | self.allowed
        self.links,self.blocked = {},set()
        self.native = {}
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

    def span(self,approved):
        if any(d not in approved for d in self.dates):
            return "仅列出成员归属完整、已获授权的日期，未将其他日期计为零。"
        return None
