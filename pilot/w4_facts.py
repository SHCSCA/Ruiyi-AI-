"""Exact product arithmetic. Runtime reads use only the approved W5 product projections."""
from decimal import Decimal,localcontext
import re

from w4_filters import days
from v6_traffic_fields import quotient
from w5_directory import labels
from w5_product_read import Report

SUMS=("sales","spend","ad_sales","orders","units","impressions","clicks","ad_orders","ad_units","natural_orders")
VISITS=("sessions","page_views")
RATES={"acos":("spend","ad_sales"),"tacos":("spend","sales"),"roas":("ad_sales","spend"),
       "ctr":("clicks","impressions"),"cpc":("spend","clicks"),"ad_cvr":("ad_orders","clicks"),
       "cvr":("orders","sessions"),"volume_cvr":("units","sessions"),"natural_share":("natural_orders","orders")}
KEYS=(*SUMS,*VISITS,*RATES,"stock","dos")
CATEGORIES={"shower":"淋浴","faucet":"龙头","tub":"浴缸","unclassified":"未分类"}
FINISHES=(("拉丝镍",r"拉丝镍|brushed nickel"),("哑光黑",r"哑光黑|matte black"),
          ("亮铬",r"亮铬|polished chrome"),("青铜",r"青铜|bronze"),("拉丝金",r"拉丝金|brushed gold"))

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


def _title_matches(label,child,parent,query):
    if not query.strip():
        return True
    parts=[p.strip().casefold() for p in re.split(r"[,，;；\n]+",query) if p.strip()]
    return any(q in (" ".join([label or "",child,parent])).casefold() for q in parts)


def control(rows):
    return tuple(total(rows,k) for k in ("orders","units","sales","spend","ad_sales"))


class Facts(Report):
    """Use projected rows in the application and the same pure reducer for in-memory evidence."""

    def __init__(self,db,ctx,access,q,first,end,periods,mode="matrix"):
        super().__init__(db,ctx,access,q,first,end,periods,mode)
        self.rule_version=ctx["preference_version"]
        self.proofs={}

    def target(self,child):
        return self.saved[child][0].target_acos if child in self.saved else None

    def child(self,child,first,end):
        window=interval(self.ctx,first,end)
        rows=[self.rows[child].get(d) for d in window]
        if None in rows:
            return metrics([],reason="缺少商品日数据")
        return metrics(rows,direct=len(rows)==1)

    def aggregate(self,first,end,parent=None,category=None):
        if hasattr(self,"calendar"):
            return super().aggregate(first,end,parent,category)
        from v6_focus import members as family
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
            complete=set(children)==family(p)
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
        if hasattr(self,"calendar"):
            return super().item(p,child)
        from v6_focus import members as family
        kids=self.groups[p]
        title=self.titles.get(child or kids[0])
        category,revision=self.parents[p]
        finish=next((k for k,pattern in FINISHES if re.search(pattern,title or "",re.I)),None)
        return dict(parent_asin=p,child_asin=child,title=title if child else None,finish=finish if child else None,
                    category=category,category_revision=revision,profile_revision=self.saved.get(child,(None,0))[1],
                    target_acos=self.target(child),subtotal=not child and set(kids)!=family(p),
                    metrics=self.child(child,self.first,self.end) if child else self.aggregate(self.first,self.end,p))
