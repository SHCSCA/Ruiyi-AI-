"""One comparison contract for Lingxing productPerformance ASIN facts.

Compare like-for-like source fields. Never manufacture a replacement for a
missing ratio, and never apply the source zero convention to another report.
No ASIN, date or parent-specific branches are allowed in this calculation.
"""
from collections import Counter
from decimal import Decimal, ROUND_HALF_UP, localcontext

from v6_metrics import RATIOS, decimal

VERSION = "product-asin-daily/1"
_SCALE = {"acos":Decimal("0.0001"),"tacos":Decimal("0.0001"),"roas":Decimal("0.01")}


def check(row,metric):
    """Result applies to one USD daily source row, in provider units."""
    numerator,denominator=RATIOS[metric]
    top=decimal(row.get(numerator),numerator,optional=True)
    bottom=decimal(row.get(denominator),denominator,optional=True)
    direct=decimal(row.get(metric),metric,optional=True)
    if top is None or bottom is None or direct is None:
        return "missing"
    if top<0 or bottom<0:
        return "unclassified"
    if bottom==0:
        # Compare only the *returned* convention; this is not a valid
        # quotient, and must not contribute to an average or threshold.
        expected=Decimal(int(metric!="roas" and top>0))
        return "zero_convention" if direct==expected else "different"
    with localcontext() as ctx:
        ctx.prec=100
        expected=(top/bottom).quantize(_SCALE[metric],rounding=ROUND_HALF_UP)
    return "equal" if direct==expected else "different"


def inspect(rows):
    counts={k:Counter() for k in RATIOS}
    n=0
    for row in rows:
        n+=1
        for key in RATIOS:
            counts[key][check(row,key)]+=1
    equal=sum(v["equal"] for v in counts.values())
    zero=sum(v["zero_convention"] for v in counts.values())
    different=sum(v["different"] for v in counts.values())
    unknown=n*len(counts)-equal-zero-different
    return dict(version=VERSION,rows=n,fields=n*len(counts),equal=equal,zero_convention=zero,
                different=different,unknown=unknown,metrics={k:dict(v) for k,v in counts.items()},
                status="different" if different else "unverified" if not n or unknown else "matched")
