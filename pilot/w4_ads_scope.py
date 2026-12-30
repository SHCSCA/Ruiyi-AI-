"""Read only approved daily projections. The manager's inventory never enters the Web role."""
from collections import defaultdict
from dataclasses import dataclass
from datetime import timedelta

from fastapi import HTTPException
import v6_focus as focus
from w4_ads_common import ID,invalid,safe,total
from w4_filters import days,period
from w5_directory import labels


@dataclass(frozen=True)
class Link:
    members: frozenset
    selected: frozenset
    facts: dict


def permitted_members(allowed, selected, members):
    # Every promoted child, including those with zero clicks or a paused state,
    # must belong to both the pilot AND the current principal's family scope.
    return bool(members and members <= allowed and members.intersection(selected))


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




def selection(session):
    q=session.q
    allowed=session.access.parents
    if q.get("category") not in (None,"","ALL"):
        allowed=set(labels(session.db,session.ctx,session.access,q))
    if q.get("parent_asin"):
        allowed=allowed & {q["parent_asin"]}
    pairs=session.access.roster
    all_items={child for parent,child in pairs if parent in session.access.parents}
    children={child for parent,child in pairs if parent in allowed}
    if q.get("child_asin"):
        children.intersection_update([q["child_asin"]])
    return all_items,children


def params(s):
    return dict(store=s.ctx["store_id"],sid=s.ctx["sid"],market=s.ctx["marketplace"],
            release=s.ctx.get("base_id",s.ctx["release_id"]),first=s.dates[0],last=s.dates[-1],part=(1,7,14,30).index(s.window)+1)


def pinned(table,projection,where="",*,keys=""):
    # Join each selected date against the exact approved source hash, including RLS.
    return f"""SELECT p.pacific_date,d.* FROM w5.publish_day p
          CROSS JOIN LATERAL (
            SELECT {projection} FROM w5.{table} a
             WHERE a.store_id=%(store)s AND a.sid=%(sid)s AND a.marketplace=%(market)s
               AND a.batch_id=p.batch_id AND a.pacific_date=p.pacific_date
               {where} OFFSET 0
          ) d
         WHERE p.store_id=%(store)s AND p.release_id=%(release)s AND p.domain='ads'
          AND p.sid=%(sid)s AND p.marketplace=%(market)s
          AND p.pacific_date BETWEEN %(first)s AND %(last)s {keys}"""


def amounts(impressions,clicks,spend,orders,sales):
    return dict(impressions=impressions,clicks=clicks,spend=spend,orders=orders,sales=sales)


DAILY="a.impressions,a.clicks,a.spend,a.orders[%(part)s::integer],a.sales[%(part)s::integer]"


class Session:
    def __init__(self,db,ctx,access,q,*,calendar=None,group_id=None,campaign_id=None,directory=False):
        self.db,self.ctx,self.access,self.q=db,ctx,access,q
        self.profile=""
        self.scope=ctx["store_id"],ctx["sid"],self.profile
        self.window=int(q.get("window","7"))
        if self.window not in (1,7,14,30):
            invalid()
        if calendar:
            self.dates=calendar
        elif "start_date" not in q and "end_date" not in q:
            self.dates=days(max(ctx["first"],ctx["closed_through"]-timedelta(days=6)),ctx["closed_through"])
        else:
            self.dates=days(*period(q,ctx))
        year=(len(self.dates)==366 and self.dates[0].year==self.dates[-1].year)
        full_calendar=len(self.dates)==366 and q.get("mode") in ("daily","compare_daily")
        if not self.dates or len(self.dates)>365 and not (year or full_calendar):
            invalid()
        self.allowed,self.selected=selection(self)
        self.names=access.parents | self.allowed
        self.links,self.blocked,self.native,self.states={},set(),{},{}
        self.group_states={}
        self.negatives={}
        if not directory:
            self._read(group_id,campaign_id)

    def clean(self,text):
        return safe(text,self.profile,self.names)

    def _read(self,group_id,campaign_id):
        if not self.selected or self.q.get("ad_type","ALL") not in ("SP","ALL"):
            return
        extra=""
        args=params(self)
        if campaign_id:
            extra+=" AND a.campaign_id=%(cid)s"
            args["cid"]=campaign_id
        if group_id:
            extra+=" AND a.group_id=%(gid)s"
            args["gid"]=group_id
        if self.selected!=self.allowed:
            extra+=" AND a.active_asins && %(asins)s::text[]"
            args["asins"]=sorted(self.selected)
        projection="""a.campaign_id,a.group_id,a.asins,a.active_asins,
            coalesce(w5.asins_allowed(a.store_id,a.campaign_parents),false),a.term_state,a.negative_complete,"""+DAILY
        query=pinned("dm_ad_group_daily",projection,extra)
        for d,c,g,all_asins,active,wide,state,negative,*values in self.db.execute(query,args):
            members=frozenset(all_asins)
            if not (members<=self.allowed and set(active)<=members and self.selected.intersection(active)):
                continue
            self.links[d,c,g]=Link(members,frozenset(self.selected.intersection(active)),amounts(*values))
            self.negatives[d,c,g]=negative
            self.group_states[d,c,g]=state
            self.states[d]=state
            self.native[d]=True
            if not wide:
                self.blocked.add((d,c))

    def keyed(self,cid,gid=None,*,wide=False):
        return {d for d,c,g in self.links if c==cid and (gid is None or g==gid)
                and (not wide or (d,c) not in self.blocked)}

    def validate_group(self,cid,gid):
        if not ID.fullmatch(cid or "") or not ID.fullmatch(gid or "") or self.profile in (cid,gid):
            invalid()

    def group(self,cid,gid,*,wide=False):
        self.validate_group(cid,gid)
        permitted=self.keyed(cid,gid,wide=wide)
        if not permitted:
            raise HTTPException(403,"所选时间内无法核实完整的广告组权限。")
        return permitted

    def span(self,approved):
        if any(d not in approved for d in self.dates):
            return "仅列出成员归属完整、已获授权的日期，未将其他日期计为零。"
        return None
