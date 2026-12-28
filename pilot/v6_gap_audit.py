"""Read-only replay of up to seven closed Pacific days of sealed MCP ads.

The chosen product release is immutable. The ad captures are independent and
can be newer. Only aggregate amounts and counts leave this module.
"""
from __future__ import annotations

from collections import defaultdict
from datetime import date
from decimal import Decimal, localcontext
import gzip
import hashlib
from io import BytesIO
import zlib

import v6_mcp_brand as brand
import v6_mcp_product as sp
from v6_ad_cost_check import _products
from v6_context import current
from v6_deployment import STORE
from v6_lingxing_pg import bound
from v6_metrics import PT, InvalidEvidence, decimal
from v6_partial_brand import _Replay
from v6_read import snapshot
from v6_release import days, require
from v6_store import canonical, digest


def _original(body, compressed_hash, raw_hash):
    require(hashlib.sha256(body).digest()==compressed_hash,"audit_compressed_digest")
    try:
        with gzip.GzipFile(fileobj=BytesIO(body)) as stream:
            raw=stream.read(16*1024**2+1)
    except (EOFError,OSError,zlib.error):
        raise InvalidEvidence("audit_invalid_compression") from None
    require(0<len(raw)<=16*1024**2 and digest(raw)==raw_hash,"audit_original_digest")
    return raw


def _replay(db,scope,day,entry,now,*,is_brand):
    """selected() already checks the typed page hashes against the actual PG tuples."""
    if not entry:
        return dict(status="missing",rows=None,pages=None,recovered=None),[]
    table,tool,_,_,columns=sp._layout(is_brand)
    module=brand if is_brand else sp
    key=entry["capture_id"]
    prefix=(scope[0],key)
    meta=db.execute(f"""SELECT recovered,sealed_at,sheet_totals,page_count
          FROM lx_source.{table}_batch WHERE store_id=%s AND sid=%s AND profile_id=%s
            AND report_day=%s AND capture_id=%s AND tool_id=%s""", (*scope,day,key,tool)).fetchone()
    require(meta and type(meta[0]) is bool and entry["first_seen"]<=entry["last_seen"]<=meta[1]<=now
            and 1<=meta[3]<=module.MAX_PAGES,"audit_invalid_batch")
    recovery,_,totals,count=meta
    packets,parts,trace=[],[],[]
    for no,n,at,q,body,zsha,sha,items_sha in db.execute(f"""
            SELECT page_no,row_count,received_at,request,body_gzip,gzip_sha256,body_sha256,items_sha256
            FROM lx_source.{table}_page WHERE store_id=%s AND capture_id=%s ORDER BY page_no""",prefix):
        require(no==len(packets)+1 and no<=count and entry["first_seen"]<=at<=entry["last_seen"],
                "audit_page_sequence")
        packets.append((at,q,_original(body,zsha,sha)))
        parts.append([no,n,zsha.hex(),items_sha])
        trace.append([sp._instant(at),q,sha])
    require(len(packets)==count and packets[0][0]==entry["first_seen"] and packets[-1][0]==entry["last_seen"]
            and sp._identity(scope,day,trace,tool)==key,"audit_capture_identity")
    # Replay the original receipt clock, never today's clock. Normal captures
    # and explicit gap fills retain their distinct date windows.
    source=_Replay(packets,tool)
    pages,header=module.collect(scope,day,source,source.clock,pause=lambda _:None,_recovery=recovery)
    require(source.index==len(pages)==count and canonical(header)==canonical(totals)
            and sp._manifest(scope,day,key,parts,header,tool)==entry["manifest_sha256"],
            "audit_report_manifest")
    expected=[]
    for page,(_,_,_,rows) in enumerate(pages,1):
        require(len(rows)==parts[page-1][1],"audit_page_count")
        expected.extend((*prefix,page,i,*row) for i,row in enumerate(rows,2))
    saved=db.execute(f"""SELECT {columns} FROM lx_source.{table}_item
             WHERE store_id=%s AND capture_id=%s ORDER BY page_no,row_no""",prefix).fetchall()
    require(saved==expected and len(saved)==entry["row_count"],"audit_item_mismatch")
    status="intraday" if entry["last_seen"].astimezone(PT).date()==day else "ready" if saved else "empty"
    return dict(status=status,rows=len(saved),pages=count,recovered=recovery),[r[4:] for r in expected]


def _amounts(values):
    return sum(values,Decimal(0)) if values and None not in values else None


def _compare(cost,values,*,unsplit=False):
    actual=_amounts(values)
    if unsplit:
        status="unsplit"
    elif not values:
        status="no_rows"
    elif cost is None or actual is None:
        status="incomplete"
    else:
        status="matched" if cost==actual else "different"
    difference=cost-actual if status in ("matched","different") else None
    return dict(status=status,product=cost,report=None if unsplit else actual,difference=difference)


def _costs(product,ads,brands):
    sb=product["shared_ads_sb_cost"]
    sbv=product["shared_ads_sbv_cost"]
    # A pair of nonzero, unclassified campaigns may net to zero. They still
    # prevent a definitive breakdown, while the combined total is measurable.
    blocked=any(r[3] not in ("SB","SBV") and r[-7]!=0 for r in brands)
    return {"SP":_compare(product["ads_sp_cost"],[r[-7] for r in ads]),
            "SB+SBV":_compare(_amounts([sb,sbv]),[r[-7] for r in brands]),
            "SB":_compare(sb,[r[-7] for r in brands if r[3]=="SB"],unsplit=blocked),
            "SBV":_compare(sbv,[r[-7] for r in brands if r[3]=="SBV"],unsplit=blocked)}


def _children(products,ads):
    """Reconcile the union of spending children. Preserve absence outside that set."""
    grouped=defaultdict(list)
    for r in ads:
        grouped[r[4]].append(r[-7])
    unknown=grouped.pop(None,[])
    orphan=[v for v in unknown if v!=0]
    counts=dict(assessed=0,matched=0,different=0,missing_product=0,missing_ad=0,missing_cost=0,
                zero_both=0,zero_without_product=0,zero_without_ad=0,
                unassigned_spent_rows=len(orphan),unassigned_zero_rows=len(unknown)-len(orphan))
    differences=[]
    for child in products.keys() | grouped.keys():
        value=products.get(child)
        charges=grouped.get(child,[])
        if child in products and value is None:
            counts["missing_cost"]+=1
        if value in (0,None) and not any(v!=0 for v in charges):
            if child not in products:
                counts["zero_without_product"]+=1
            elif value==0:
                counts["zero_both" if charges else "zero_without_ad"]+=1
            continue
        counts["assessed"]+=1
        if child not in products:
            counts["missing_product"]+=1
        elif not charges:
            counts["missing_ad"]+=1
        elif value is not None:
            delta=value-_amounts(charges)
            differences.append(delta)
            counts["different" if delta else "matched"]+=1
    status=("different" if counts["different"] else
            "incomplete" if orphan or counts["missing_cost"] or counts["missing_product"] or counts["missing_ad"]
            else "matched" if counts["assessed"] else "no_spend")
    return dict(status=status,**counts,unassigned_spend=_amounts(unknown),
                compared_absolute_delta=_amounts([abs(v) for v in differences]))


def _conclusion(states):
    return "different" if "different" in states else "matched" if set(states)=={"matched"} else "incomplete"


def audit(db,ctx,scope,first,last):
    require(type(first) is date and type(last) is date and 0<=(last-first).days<7,"audit_date_range")
    with snapshot(db),localcontext() as precision:
        precision.prec=64
        require(bound(db)==scope and scope[0].lower()==STORE and scope[:2]==(ctx["store_id"],ctx["sid"])
                and ctx["stage"]=="preview","store_not_authorized")
        pinned=current(db,scope[0],release_id=ctx["release_id"])
        now=db.execute("SELECT clock_timestamp()").fetchone()[0]
        require(all(pinned[k]==ctx[k] for k in ("store_id","sid","scope_id","stage","release_id","published"))
                and pinned["published"]<=now and pinned["closed_through"]
                and pinned["first"]<=first<=last<=pinned["closed_through"] and last<now.astimezone(PT).date()
                and all(pinned["batches"][d]==ctx["batches"].get(d) for d in days(first,last)),
                "invalid_audit_release")
        selected=sp.selected(db,pinned,scope[2],first,last)
        campaigns=brand.selected(db,pinned,scope[2],first,last)
        reports=[]
        for day in days(first,last):
            _,product=_products(db,pinned,day)
            products={}
            for child,cost in db.execute("""SELECT child_asin,ads_sp_cost
                    FROM v6.dwd_product_performance_daily WHERE store_id=%s AND sid=%s
                    AND scope_id=%s AND report_date=%s AND batch_id=%s""",
                    (*scope[:2],pinned["scope_id"],day,pinned["batches"][day])):
                require(child not in products and sp.ASIN.fullmatch(child),"audit_product_identity")
                products[child]=decimal(cost,"ads_sp_cost",optional=True)
            require(products and _amounts(list(products.values()))==product["ads_sp_cost"],"audit_product_total")
            sp_meta,ads=_replay(db,scope,day,selected.get(day),now,is_brand=False)
            brand_meta,brands=_replay(db,scope,day,campaigns.get(day),now,is_brand=True)
            costs=_costs(product,ads,brands)
            children=_children(products,ads)
            states=[v["status"] for v in (*costs.values(),children)]
            if any(m["status"]!="ready" for m in (sp_meta,brand_meta)):
                states.append("incomplete")
            reports.append(dict(day=day,sp=sp_meta,brand=brand_meta,costs=costs,sp_children=children,
                                status=_conclusion(states)))
        return dict(version=pinned["release_id"],status=_conclusion([r["status"] for r in reports]),days=reports)
