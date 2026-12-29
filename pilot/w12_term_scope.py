"""Preserve verified product-target traffic without publishing restricted ASINs as keywords."""
from collections import defaultdict
import re
from w4_ads_common import total,values

MASKED="商品定向汇总（商品编号已隐藏）"
KIND="masked_product"
ASIN=re.compile(r"[Bb][0-9][a-zA-Z0-9]{8}")


def project(records,clean):
    """The caller has verified both #10 variants and every group/member before reaching here."""
    visible=[]
    buckets=defaultdict(list)
    for day,cid,gid,word,match,text,kind,target,facts in records:
        cleaned=clean(word)
        if word and cleaned==word and word!=MASKED:
            visible.append((day,cid,gid,word,match,text,kind,target,values(facts)))
        elif kind=="target" and cleaned=="[受限商品]" and ASIN.fullmatch(word or ""):
            buckets[day,cid,gid].append(values(facts))
    for group,rows in buckets.items():
        visible.append((*group,MASKED,"",None,KIND,"",total(rows)))
    return visible
