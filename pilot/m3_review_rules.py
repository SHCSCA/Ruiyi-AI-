"""Independent matchers for monitoring, literal title evidence and converted searches."""
from decimal import Decimal
import re

from m3_review_rollup import norm, phrase, DAY, ZERO

LABELS = dict(observe="先观察", negate="建议否词", attribution="归因观察中",
              protect="核心词保护", covered="无需操作", quiet="无需操作",
              cross="其他组已出单", verify="待核实")
ORDER = ("negate","observe","protect","cross","attribution","verify","covered","quiet")
QUALIFIER = frozenset("only except without not no less".split())
FEATURE = re.compile(
    r"(?<!\w)(?:brushed[\s-]+(?:gold|nickel)|matte[\s-]+black|stainless[\s-]+steel|"
    r"(?:tub[\s-]+spout|slide[\s-]+bar|rain[\s-]+head)|"
    r"gold|black|chrome|nickel|bronze|waterfall|handheld|tub|bathtub|valve|"
    r"centerset|widespread|diverter|(?<![\d./])\d+(?:\.\d+)?[\s-]*(?:inch(?:es)?|holes?|mm|cm))(?!\w)",
    re.IGNORECASE)
ATOM = re.compile(r"\b(gold|black|nickel|tub)\b",re.IGNORECASE)


def features(text):
    for found in FEATURE.finditer(text):
        raw=found[0]
        yield re.sub(r"[\s-]+"," ",raw.casefold()),found.span()
        for atom in ATOM.finditer(raw):
            if atom[0]!=raw:
                yield atom[0].casefold(),(found.start()+atom.start(),found.start()+atom.end())


def qualifiers(text):
    return not QUALIFIER.isdisjoint(re.findall(r"[a-z0-9]+",text.casefold()))


def cautions(words,wins,titles):
    terms=set()
    display=set()
    for item in words:
        word=item["term"]
        parts={key for key,_ in features(word)}
        display.update(parts)
        if not qualifiers(word):
            terms.update(parts)
    ranked={}
    for word,spend,orders,sales in wins:
        if orders<=0 or qualifiers(word):
            continue
        matched={k for k,_ in features(word)} & terms
        if not matched or word in {i["term"] for i in words}:
            continue
        ranked[word]=(len(matched),orders,Decimal(sales),Decimal(spend))
    top=sorted(ranked,key=lambda t:(-ranked[t][0],-ranked[t][1],-ranked[t][2],t))[:3]
    examples=[dict(term=t,orders=ranked[t][1],sales=ranked[t][2],spend=ranked[t][3]) for t in top]
    cites=[]
    for child,title in sorted(titles.items()):
        if not title:
            continue
        for key,(i,j) in features(title):
            if key in display:
                # Exact substring from the active child's title. No synthesized attributes.
                cites.append(dict(asin=child,text=title[max(0,i-24):j+24],match=title[i:j]))
                break
    return examples,cites


def classify(row, group, other, watch, restricted=False):
    if row["covered"] and group["fresh"]:
        return "covered","清单里已有覆盖这个搜索词的否定词。"
    if not row["mature"]:
        return "attribution","较早的点击还需核对订单，先等归因更新。"
    if other:
        return "cross","这个搜索词在其他广告组出过单，请先核对投放范围。"
    if row["positive"] or any(phrase(norm(row["term"]),word) for word in watch):
        return "protect","与在投关键词或核心词组重合，先核对投放意图。"
    if Decimal(row["recent_spend"])<=0:
        return "quiet","近 7 天没有新增花费，暂时无需操作。"
    if restricted:
        return "observe","请与负责该组的同事一起核对投放情况。"
    if row["product"]:
        return "observe","来自商品定向，请先查看投放商品和匹配范围。"
    if row["shared"]:
        return "observe","投放商品组合已有变化，请先核对当前商品。"
    states=[status for kind,status in row["sources"]]
    if states and all(state in ("paused","manual_pause") for state in states):
        return "observe","最近带来花费的投放词已暂停，先看调整后的表现。"
    if "reopened" in states:
        return "observe","投放词刚重新开启，先看调整后的表现。"
    if not group["fresh"]:
        if group.get("behind"):
            return "observe","否定词清单尚未更新至最新操作，请稍后核对。"
        return "observe","当前否定词清单还不完整，请稍后核对。"
    if not states or set(states)!={"active"} or not group["ready"] or row["covered"]:
        return "observe","部分投放来源已变动或状态待核实，暂缓处理。"
    return "negate","仍在投放，近 7 天有花费且未见订单，建议核查后再否词。"


def source_text(row,restricted):
    if restricted:
        return "商品定向" if row["product"] else "关键词投放"
    states={"active":"开启中","manual_pause":"已手动暂停","paused":"已暂停",
            "reopened":"刚重新开启","unknown":"待核实"}
    kinds={"product":"商品定向","keyword":"投放词","unknown":"投放来源"}
    texts=[kinds[k]+" · "+states[state] for k,state in row["sources"]]
    return "、".join(dict.fromkeys(texts)) or ("商品定向" if row["product"] else "近 7 天没有新增花费")


def series(end, raw_days):
    days=[]
    spend=ZERO
    clicks=0
    observed=[]
    for i in reversed(range(30)):
        d=end-i*DAY
        daily,n=raw_days.get(d,(ZERO,0))
        cpc=daily/n if n else None
        if cpc is not None:
            observed.append(cpc)
        spend+=daily
        clicks+=n
        days.append(dict(day=d,spend=daily,clicks=n,cpc=cpc,in_attribution_window=i<7))
    change=None
    if len(observed)>1 and observed[0]:
        change=(observed[-1]-observed[0])*100/observed[0]
    return dict(days=days,avg_cpc=spend/clicks if clicks else None,change_pct=change),spend,clicks
