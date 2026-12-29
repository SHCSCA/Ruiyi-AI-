"""Publication-bound SQL for the W5 product endpoints. Read-role access only."""
from collections import defaultdict
from datetime import timedelta
import re

from v6_release import require
from w4_filters import days,invalid,BOUNDS,matches
from w5_directory import labels
from w11_slot import overlay
from w5_product_sql import ALL,PERIOD,PINS,STORE_DAYS,day_key,daily,period_source,summed

DAY=timedelta(days=1)


def _summary_sql(partial):
    # A partial family may contribute only its selected additive fields.
    # There is no arithmetic reconstruction of de-duplicated sessions.
    kind="child" if partial else "parent"
    selected=" AND f."+kind+"_asin=ANY(%(selection)s::text[])"
    return f"""
        SELECT t.pacific_date,sum(t.child_count),{summed("t",(*PERIOD,"stock"))}
        FROM ({daily(kind).format(scope=selected)}) t
        GROUP BY t.pacific_date ORDER BY t.pacific_date"""


def _ranges(dates):
    dates=sorted(dates)
    if not dates:
        return
    start=last=dates[0]
    for d in dates[1:]:
        if d!=last+DAY:
            yield start,last
            start=d
        last=d
    yield start,last


def _protected(title,children,parents):
    if not title:
        return None
    return re.sub(r"(?i)\bB0[A-Z0-9]{8}\b",lambda m:m[0] if m[0].upper() in children
                  or m[0].upper() in parents else "…",title[:280])


def _allow(groups,members):
    return all(len(c)==len(members[p]) for p,c in groups.items())


def _sort(sort,direct):
    from w4_facts import RATES,KEYS
    if sort not in (*KEYS,"asin"):
        invalid()
    if sort=="asin":
        return "coalesce(nullif(child_asin,''),parent_asin)"
    if sort not in RATES:
        return sort
    scale=1 if sort in ("roas","cpc") else 100
    if direct and sort!="natural_share":
        return f"({sort}*{scale})"
    numerator,denominator=RATES[sort]
    return f"CASE WHEN {denominator}>0 THEN round({numerator}::numeric*{scale}/{denominator},2) END"


class Report:
    def __init__(self,db,ctx,access,q,first,end,periods,mode):
        self.db,self.ctx,self.access,self.q=db,ctx,access,q
        self.first,self.end,self.mode=first,end,mode
        self.parents=labels(db,ctx,access,q)
        self.members=defaultdict(list)
        for p,c in access.roster:
            if p in self.parents:
                self.members[p].append(c)
        self.groups={p:cs for p,cs in self.members.items()}
        self.owner={c:p for p,cs in self.members.items() for c in cs}
        self.rows={}
        self.saved={}
        self.alerts=dict(over_acos=0,no_orders=0,high_spend=0)
        self.flags={}
        self.highlights=[]
        self.page=None
        self.page_count=None
        self.categories={}
        self.category_totals={}
        self.allow_all=access.unrestricted and len(self.parents)==len(access.parents)
        self.filtered=bool(q.get("child_asin") or q.get("q","").strip() or q.get("alert") or set(q)&BOUNDS)
        if q.get("alert") and q["alert"] not in self.alerts:
            invalid()
        self.params=dict(store=ctx["store_id"],sid=ctx["sid"],market=ctx["marketplace"],release=ctx.get("base_id",ctx["release_id"]))
        wanted=set(days(first,end))
        for a,b in periods:
            wanted.update(days(max(a,ctx["first"]),min(b,ctx["last"])))
        self.pins=dict(db.execute(PINS,dict(self.params,first=min(wanted),last=max(wanted))))
        require(wanted<=self.pins.keys(),"unpublished_product_day")
        if "slot_key" in ctx and ctx["last"] in self.pins:
            self.pins[ctx["last"]]=ctx["slot_key"]
        self.focus={}
        if self.groups and (mode=="trend" or self.filtered):
            self.select_children()
        self.children={c for cs in self.groups.values() for c in cs}
        self.calendar={}
        self.entity_total=len(self.groups)+len(self.children)
        if not self.children:
            return
        if mode!="entities":
            for a,b in _ranges(wanted):
                self.calendar.update(self.series(a,b,self.groups))
        if mode=="trend":
            self.top_by_category()
        if mode in ("matrix","entities"):
            self.select_page()


    def _days(self,a,b):
        dates=days(a,b)
        keys=[self.pins[d] for d in dates]
        return dict(self.params,a=a,b=b,dates=dates,keys=keys,span=len(dates),
                    signature=keys[0] if len(dates)==1 else day_key(a,keys))


    def _source(self,kind,parents=None):
        args=self._days(self.first,self.end)
        hot=args["span"] in (7,30,365) and 0<=(self.ctx["last"]-self.end).days<=3
        selected=set(self.groups if parents is None else parents)
        restricted=not self.allow_all or len(selected)!=len(self.parents)
        if restricted:
            args["parents"]=sorted(selected)
        live="slot_key" in self.ctx and self.end==self.ctx["last"]
        sql=period_source(kind,args["span"],hot and not live,restricted)
        return (overlay(sql) if live else sql),args


    def _record(self,row):
        p,c,n,*values=row
        require(p in self.parents and ((c and self.owner.get(c)==p and n==1) or
                (not c and n==len(self.members[p]))),"product_outside_scope")
        raw=dict(zip(ALL,values,strict=True))
        raw["title"]=_protected(raw["title"],self.owner,self.parents)
        self.rows[p,c]=raw
        return raw


    def select_children(self):
        """A bounded interval query returns one record per child, not daily rows.

        The common unfiltered overview computes alert totals in SQL and returns only the
        three largest priorities. A user-defined filter must retain the selected set.
        """
        from w4_facts import _title_matches,metrics
        alert=self.q.get("alert")
        src,args=self._source("child")
        only=self.q.get("child_asin")
        args.update(single=self.first==self.end)
        base=f"""
          WITH targets AS MATERIALIZED (
            SELECT jsonb_object_agg(child_asin,jsonb_build_array(target_acos,revision)) AS by_child
            FROM w5.profiles WHERE store_id=%(store)s
          ), mapped AS MATERIALIZED (
            SELECT s.*, (SELECT by_child FROM targets)->s.child_asin AS preferences
              FROM ({src}) s
          ), candidates AS MATERIALIZED (
            SELECT s.*, (s.preferences->>0)::numeric AS target_acos, (s.preferences->>1)::bigint AS revision,
                   CASE WHEN %(single)s THEN s.acos*100 WHEN s.ad_sales>0
                        THEN round(s.spend*100/s.ad_sales,2) END AS percent_cost
            FROM mapped s
          ), flags AS MATERIALIZED (
            SELECT c.*, coalesce(c.percent_cost>c.target_acos,false) AS over_acos,
                   coalesce(c.spend>0 AND c.ad_orders=0,false) AS no_orders,
                   coalesce(c.spend>0 AND c.ad_orders=0 AND c.clicks >=
                      (SELECT click_waste FROM w5.rules WHERE store_id=%(store)s),false) AS high_spend
             FROM candidates c
          )"""
        fields=",".join(("parent_asin","child_asin","child_count",*ALL))
        projection=f"{fields},target_acos,revision,over_acos,no_orders,high_spend"
        if not self.filtered:
            sql=base+f"""
              SELECT x.*,n.affected,n.zero_orders,n.waste
                FROM (SELECT count(*) FILTER(WHERE over_acos) affected,
                      count(*) FILTER(WHERE no_orders) zero_orders,
                      count(*) FILTER(WHERE high_spend) waste FROM flags) n
                LEFT JOIN LATERAL (SELECT {projection} FROM flags WHERE over_acos OR no_orders
                           ORDER BY spend DESC NULLS LAST,child_asin LIMIT 3) x ON true"""
        else:
            sql=base+f"""SELECT {projection},0,0,0 FROM flags ORDER BY spend DESC NULLS LAST,child_asin"""
        groups=defaultdict(list)
        for *record,target,rev,over,none,high,over_count,none_count,high_count in self.db.execute(sql,args):
            if not self.filtered:
                self.alerts.update(over_acos=over_count,no_orders=none_count,high_spend=high_count)
            if record[0] is None:
                continue
            p,c=record[:2]
            if only and c!=only:
                continue
            raw=self._record(record)
            if self.filtered:
                if not _title_matches(raw["title"],c,p,self.q.get("q","")):
                    continue
                if set(self.q)&BOUNDS and not matches(self.q,metrics([raw],direct=self.first==self.end)):
                    continue
                for key,yes in zip(("over_acos","no_orders","high_spend"),(over,none,high)):
                    self.alerts[key]+=int(yes)
            flags=dict(over_acos=over,no_orders=none,high_spend=high)
            if alert and not flags[alert]:
                continue
            self.flags[c]=flags
            groups[p].append(c)
            issue=next((k for k in ("high_spend","over_acos","no_orders") if flags[k]),None)
            if issue and len(self.highlights)<3:
                self.highlights.append((p,c,issue))
            self.focus[c]=(target,rev or 0)
        if self.filtered:
            self.groups={p:sorted(children) for p,children in groups.items()}


    def series(self,a,b,groups):
        """Merge two calendar segments as additive components. Never average precomputed rates."""
        from w5_cache import segment
        through=self.ctx["last"]-3*DAY
        merged={}
        selected={c for vals in groups.values() for c in vals}
        partial=not _allow(groups,self.members)
        whole=self.allow_all and not partial and len(groups)==len(self.parents)
        only_child=partial and len(selected)==1
        selection=sorted(selected if partial else groups)
        if only_child:
            sql=daily("child").format(scope=" AND f.child_asin=ANY(%(selection)s::text[])")
        else:
            sql=STORE_DAYS if whole else _summary_sql(partial)
        for lo,hi in ((a,min(b,through)),(max(a,through+DAY),b)):
            if lo>hi:
                continue
            args=dict(self._days(lo,hi),selection=selection)
            params=dict(purpose="component-day-v1",kind="partial" if partial else "full",
                        selection=selection if not whole else "whole",batches=day_key(lo,args["keys"]))
            def load():
                live="slot_key" in self.ctx and hi==self.ctx["last"]
                return self.db.execute(overlay(sql) if live else sql,args).fetchall()
            records=segment(self.ctx,self.access,"product",lo,hi,params,load)
            require(len(records)==(hi-lo).days+1,"missing_product_facts")
            if only_child:
                for p,c,n,d,*values in records:
                    require(n==1 and c in selected and self.owner.get(c)==p,"invalid_product_day")
                    merged[d]=dict(zip(ALL,values,strict=True))
            else:
                for d,count,*values in records:
                    require(count==len(selected),"missing_product_members")
                    row=dict(zip((*PERIOD,"stock"),values,strict=True),dos=None)
                    if partial:
                        row.update(sessions=None,page_views=None)
                    merged[d]=row
        return merged


    def top_by_category(self):
        from w4_facts import metrics
        grouped=defaultdict(dict)
        for p,children in self.groups.items():
            grouped[self.parents[p][0]][p]=children
        if len(grouped)>1 and not self.filtered:
            # This panel needs one total per category, not 365 daily rows for every
            # category. Aggregate the same day-bound window that feeds the matrix.
            source,args=self._source("parent")
            # Use the already-authorized category map, not a second scan of its security view.
            from psycopg.types.json import Jsonb
            args["by_parent"]=Jsonb({p:code for p,(code,_) in self.parents.items()})
            sql=f"""
                SELECT %(by_parent)s::jsonb->>p.parent_asin,{summed('p',(*PERIOD,'stock'))}
                  FROM ({source}) p GROUP BY 1"""
            for category,*values in self.db.execute(sql,args):
                row=dict(zip((*PERIOD,"stock"),values,strict=True),dos=None)
                reason="缺少同日、同批次的父体流量凭证" if None in (row["sessions"],row["page_views"]) else None
                self.category_totals[category]=metrics([row],reason=reason)
            require(self.category_totals.keys()==grouped.keys(),"unverified_category")
            return
        for code,groups in grouped.items():
            self.categories[code]=self.calendar if len(grouped)==1 else self.series(self.first,self.end,groups)


    def aggregate(self,first,end,parent=None,category=None):
        from w4_facts import interval,metrics
        if parent:
            if len(self.groups[parent])==len(self.members[parent]):
                r=self.rows[parent,""]
                reason="缺少同日、同批次的父体流量凭证" if None in (r["sessions"],r["page_views"]) else None
                return metrics([r],reason=reason)
            rows=[self.rows[parent,c] for c in self.groups[parent]]
            return metrics(rows,visits=(None,None),tail=rows,reason="所选子体小计，未引用整款父体流量")
        if category and self.category_totals and first==self.first and end==self.end:
            return self.category_totals[category]
        calendar=self.categories.get(category,self.calendar)
        window=interval(self.ctx,first,end)
        if not window or not self.children or not all(d in calendar for d in window):
            return metrics([])
        rows=[calendar[d] for d in window]
        direct=len(rows)==1 and "acos" in rows[0]
        incomplete=any(None in (r["sessions"],r["page_views"]) for r in rows)
        return metrics(rows,direct=direct,reason="缺少同日、同批次的流量凭证" if incomplete else None)


    def item(self,p,c=None):
        from w4_facts import metrics,FINISHES
        row=self.rows.get((p,c or ""),{})
        title=row.get("title")
        finish=next((k for k,pattern in FINISHES if re.search(pattern,title or "",re.I)),None)
        category,revision=self.parents[p]
        target,profile_rev=self.focus.get(c,(None,0))
        return dict(parent_asin=p,child_asin=c,title=title,finish=finish,has_image=row.get("has_image",False),
                    category=category,category_revision=revision,profile_revision=profile_rev,
                    target_acos=target,subtotal=not c and len(self.groups[p])!=len(self.members[p]),
                    metrics=metrics([row],direct=self.first==self.end) if c else self.aggregate(self.first,self.end,p))


    def select_page(self):
        q=self.q
        kind="child" if q.get("view")=="child" else "parent"
        limit=int(q.get("page_size",20))
        start=(int(q.get("page",1))-1)*limit
        order="DESC" if q.get("order","desc")=="desc" else "ASC"
        export=bool(q.get("export"))
        if self.filtered:
            self._load("parent",self.groups)
            self.page_count=len(self.children) if kind=="child" else len(self.groups)
            # The existing matrix sorter handles partial-parent subtotals from
            # the reduced set. No daily child data is transferred to Python.
            return
        self.page_count=len(self.children) if kind=="child" else len(self.groups)
        if self.mode=="entities":
            ordered=sorted(self.groups)
            selected={}
            count=0
            for p in ordered:
                selected[p]=self.groups[p]
                count+=1+len(selected[p])
                if count>=20:
                    break
            self.groups=selected
            self._load("parent",selected)
            self._load("child",selected)
            return
        source,args=self._source(kind)
        expr=_sort(q.get("sort_by","spend"),kind=="child" and self.first==self.end)
        sql=f"SELECT * FROM ({source}) x ORDER BY {expr} {order} NULLS LAST,parent_asin,child_asin"
        if not export:
            sql+=" LIMIT %(size)s OFFSET %(offset)s"
            args.update(size=limit,offset=start)
        roots=[]
        for row in self.db.execute(sql,args):
            self._record(row)
            roots.append((row[0],row[1] or None))
        if kind=="parent" and roots:
            self._load("child",[p for p,c in roots])
        ids=[c for p,c in self.rows if c]
        if ids:
            for c,target,rev in self.db.execute("""SELECT child_asin,target_acos,revision FROM w5.profiles
                     WHERE store_id=%s AND child_asin=ANY(%s::text[])""",(self.ctx["store_id"],ids)):
                self.focus[c]=(target,rev)
        self.page=[]
        for p,c in roots:
            item=self.item(p,c)
            if not c:
                item["children"]=[self.item(p,child) for child in self.groups[p]]
            self.page.append(item)


    def _load(self,kind,parents):
        source,args=self._source(kind,parents)
        for row in self.db.execute(source,args):
            self._record(row)
