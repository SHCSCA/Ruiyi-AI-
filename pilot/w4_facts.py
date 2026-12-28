"""Published ASIN facts. Never aggregate revisions of a day or infer native parent visits."""
from collections import defaultdict
from decimal import Decimal,localcontext
import re

import v6_focus as focus
import v6_profiles as profiles
from v6_metrics import InvalidEvidence
from v6_release import require
from v6_traffic_fields import number,quotient
from w4_filters import days,matches,invalid

SUMS=("sales","spend","ad_sales","orders","units","impressions","clicks","ad_orders","ad_units","natural_orders")
VISITS=("sessions","page_views")
RATES={"acos":("spend","ad_sales"),"tacos":("spend","sales"),"roas":("ad_sales","spend"),
       "ctr":("clicks","impressions"),"cpc":("spend","clicks"),"ad_cvr":("ad_orders","clicks"),
       "cvr":("orders","sessions"),"volume_cvr":("units","sessions"),"natural_share":("natural_orders","orders")}
KEYS=(*SUMS,*VISITS,*RATES,"stock","dos")
CATEGORIES={"shower":"淋浴","faucet":"龙头","tub":"浴缸","unclassified":"未分类"}
FINISHES=(("拉丝镍",r"拉丝镍|brushed nickel"),("哑光黑",r"哑光黑|matte black"),
          ("亮铬",r"亮铬|polished chrome"),("青铜",r"青铜|bronze"),("拉丝金",r"拉丝金|brushed gold"))
# Expand only the authorized dates of the validated manifest, never the whole publication history.
SQL="""
 WITH wanted AS (
    SELECT * FROM unnest(%(dates)s::date[],%(batches)s::text[]) AS t(day,bid)
 )
 SELECT w.day,d.parent_asin,d.child_asin,
    d.amount,d.spend,d.ad_sales_amount,d.order_items,d.volume,d.impressions,d.clicks,
    d.ad_order_quantity,d.ads_sales_volume_quantity,d.natural_orders,d.sessions_total,d.page_views_total,
    d.acos,d.tacos,d.roas,d.ad_ctr,d.ad_cpc,d.ad_cvr,d.volume_cvr,
    coalesce(d.raw_payload#>>'{_matrix_v1,cvr}',d.raw_payload->>'cvr'),
    coalesce(d.raw_payload#>>'{_matrix_v1,afn_fulfillable_quantity}',d.raw_payload->>'afn_fulfillable_quantity'),
    coalesce(d.raw_payload#>>'{_matrix_v1,available_days}',d.raw_payload->>'available_days'),
    CASE WHEN w.day=%(tail)s THEN coalesce(nullif(d.raw_payload->>'item_name',''),d.raw_payload->>'local_name') END
 FROM wanted w CROSS JOIN LATERAL (
    SELECT f.* FROM v6.focus_product_daily f
    WHERE f.store_id=%(store)s AND f.scope_id=%(scope)s AND f.sid=%(sid)s
      AND f.report_date=w.day AND f.batch_id=w.bid AND f.child_asin=ANY(%(children)s::text[])
      AND f.report_date BETWEEN %(first)s AND %(tail)s AND f.captured_at<=%(cutoff)s
      AND f.currency_code='USD' AND f.source_scope='asin' OFFSET 0
 ) d
"""


def total(rows,key):
    values=[r[key] for r in rows]
    return sum(values) if values and None not in values else None


def metrics(rows,*,direct=False,visits=None,tail=None,reason=None):
    if not rows:
        return {**dict.fromkeys(KEYS),"reason":reason or "未取得完整数据"}
    with localcontext() as precision:
        precision.prec=82
        result={k:total(rows,k) for k in SUMS}
        result.update(dict(zip(VISITS,visits,strict=True)) if visits is not None else
                      {k:total(rows,k) for k in VISITS})
        for name,(n,d) in RATES.items():
            scale=1 if name in ("roas","cpc") else 100
            if direct and len(rows)==1 and name!="natural_share":
                ratio=rows[0][name]
                result[name]=None if ratio is None else Decimal(ratio)*scale
            else:
                result[name]=quotient(result[n],result[d],scale)
        last=tail if tail is not None else rows[-1:]
        result["stock"]=total(last,"stock")
        result["dos"]=last[0]["dos"] if len(last)==1 else None
        result["reason"]=reason
        return result


def interval(ctx,first,end):
    if first<ctx["first"] or end>ctx["last"] or first>end:
        return []
    return days(first,end)


def _optional(text,field):
    try:
        return number(text,field,count=field=="stock")
    except InvalidEvidence:
        return None


def read(db,ctx,children,periods):
    dates=sorted(set(d for a,b in periods for d in interval(ctx,a,b)))
    rows=defaultdict(dict)
    titles={}
    if not dates or not children:
        return rows,titles
    args=dict(dates=dates,batches=[ctx["batches"][d] for d in dates],first=dates[0],tail=dates[-1],
              sid=ctx["sid"],store=ctx["store_id"],scope=ctx["scope_id"],
              cutoff=ctx["published"],children=sorted(children))
    for day,parent,child,*values in db.execute(SQL,args):
        require(child in children and focus.allowed(parent,child) and day not in rows[child],
                "invalid_product_identity")
        title=values.pop()
        if title and isinstance(title,str):
            titles[child]=re.sub(r"(?i)\bB0[A-Z0-9]{8}\b",lambda m: m[0] if m[0].upper() in children
                                  or m[0].upper()==parent else "…",title[:280])
        row=dict(zip((*SUMS,*VISITS,"acos","tacos","roas","ctr","cpc","ad_cvr","volume_cvr","cvr","stock","dos"),
                     values,strict=True))
        for k in ("cvr","stock","dos"):
            row[k]=_optional(row[k],k)
        rows[child][day]=row
    return rows,titles


def labels(db,ctx,access,q):
    if not access.parents:
        return {}
    categories=profiles._categories(db,ctx["store_id"])
    category=q.get("category") or "ALL"
    if category!="ALL" and category not in CATEGORIES:
        invalid()
    return {p:(value or "unclassified",rev) for p in sorted(access.parents)
            for value,rev in [categories.get(p,(None,0))]
            if (category=="ALL" or (value or "unclassified")==category)
            and (not q.get("parent_asin") or p==q["parent_asin"])}


def _title_matches(label,child,parent,query):
    if not query.strip():
        return True
    parts=[p.strip().casefold() for p in re.split(r"[,，;；\n]+",query) if p.strip()]
    return any(q in (" ".join([label or "",child,parent])).casefold() for q in parts)


def control(rows):
    return tuple(total(rows,k) for k in ("orders","units","sales","spend","ad_sales"))


class Facts:
    def __init__(self,db,ctx,access,q,first,end,periods):
        import w4_parent
        self.ctx,self.first,self.end=ctx,first,end
        store=ctx["store_id"]
        self.parents=labels(db,ctx,access,q)
        allowed={a:p for p in self.parents for a in focus.members(p)
                 if not q.get("child_asin") or a==q.get("child_asin")}
        self.rows,self.titles=read(db,ctx,allowed,[(first,end),*periods])
        self.saved=profiles._profiles(db,store,sorted(allowed)) if allowed else {}
        self.groups=defaultdict(list)
        self.flags={}
        self.alerts=dict(over_acos=0,no_orders=0,high_spend=0)
        rules=profiles._rules(db,store)
        self.rule_version=rules.revision
        self.threshold=rules.values.search_term_rules.click_waste
        alert=q.get("alert")
        if alert and alert not in self.alerts:
            invalid()
        for child,p in sorted(allowed.items()):
            if not _title_matches(self.titles.get(child),child,p,q.get("q","")):
                continue
            values=self.child(child,first,end)
            if not matches(q,values):
                continue
            number=self.target(child)
            no_orders=(values["spend"] or 0)>0 and values["ad_orders"]==0
            flags=dict(over_acos=number is not None and values["acos"] is not None and values["acos"]>number,
                       no_orders=no_orders,high_spend=no_orders and (values["clicks"] or 0)>=self.threshold)
            for name,active in flags.items():
                if active:
                    self.alerts[name]+=1
            if not alert or flags[alert]:
                self.groups[p].append(child)
                self.flags[child]=flags
        self.children=sorted(c for group in self.groups.values() for c in group)
        self.proofs={}
        complete=[p for p,v in self.groups.items() if set(v)==focus.members(p)]
        if complete:
            for a,b in [(first,end),*periods]:
                if interval(ctx,a,b):
                    self.proofs.update(w4_parent.read(db,ctx,a,b,complete))

    def target(self,child):
        return self.saved[child][0].target_acos if child in self.saved else None

    def child(self,child,first,end):
        window=interval(self.ctx,first,end)
        rows=[self.rows[child].get(d) for d in window]
        if None in rows:
            return metrics([],reason="缺少商品日数据")
        return metrics(rows,direct=len(rows)==1)

    def aggregate(self,first,end,parent=None,category=None):
        selected={parent:self.groups[parent]} if parent else self.groups
        if category:
            selected={p:v for p,v in selected.items() if self.parents[p][0]==category}
        window=interval(self.ctx,first,end)
        members=[c for group in selected.values() for c in group]
        if not members or not window:
            return metrics([])
        if len(members)==1 and not parent and not category:
            return self.child(members[0],first,end)
        rows=[]
        traffic=[0,0]
        reason=None
        for p,children in selected.items():
            complete=set(children)==focus.members(p)
            for day in window:
                chunk=[self.rows[c].get(day) for c in children]
                if None in chunk:
                    return metrics([],reason="缺少商品日数据")
                rows.extend(chunk)
                proof=self.proofs.get((p,day))
                if not complete:
                    reason="所选子体小计，未引用整款父体流量"
                elif not proof or proof[0]!=len(children) or proof[3]!=control(chunk) or None in proof[1:3]:
                    reason="缺少同日、同批次的父体流量凭证"
                else:
                    traffic[0]+=proof[1]
                    traffic[1]+=proof[2]
        return metrics(rows,visits=(None,None) if reason else traffic,
                       tail=[self.rows[c][end] for c in members],reason=reason)

    def item(self,p,child=None):
        kids=self.groups[p]
        title=self.titles.get(child or kids[0])
        category,revision=self.parents[p]
        finish=next((k for k,pattern in FINISHES if re.search(pattern,title or "",re.I)),None)
        return dict(parent_asin=p,child_asin=child,title=title if child else None,finish=finish if child else None,
                    category=category,category_revision=revision,profile_revision=self.saved.get(child,(None,0))[1],
                    target_acos=self.target(child),subtotal=not child and set(kids)!=focus.members(p),
                    metrics=self.child(child,self.first,self.end) if child else self.aggregate(self.first,self.end,p))
