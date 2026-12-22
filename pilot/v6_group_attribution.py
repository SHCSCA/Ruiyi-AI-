"""On-demand attribution from one pair of already pinned SP group-day receipts."""
from datetime import date

from fastapi import HTTPException

from lx_contract import strict_loads
from v6_group_compare import compare
from v6_metrics import PT
from v6_release import require


_BINDING=("store_id","stage","release_id","campaign_id","group_id","ad_type","start_date","end_date",
          "timezone","currency","evidence_id","targeted_as_of")


def _check(condition):
    require(condition,"invalid_group_attribution")


def _exact_rows(record,day,cid,gid,advertised,*,product):
    """Extract detail only after the archive verifier has replayed every page.

    A group request returns a repeated summary on each page. These headers
    never participate in the sum, even when a group has just one detail.
    """
    out=[]
    total=len(record.rows)
    for page,(_,_,raw,verified) in enumerate(record.pages,1):
        data=strict_loads(raw)["data"]
        entries=data["data"]
        _check(type(data["recordsFiltered"]) is int and data["recordsFiltered"]==total
               and isinstance(entries,list) and len(entries)==1+len(verified) and verified)
        for position,(row,item) in enumerate(zip(entries[1:],verified,strict=True),2):
            _check(isinstance(row,dict) and row.get("sponsored_type")=="sp"
                   and str(row.get("campaign_id"))==cid and str(row.get("ad_group_id"))==gid
                   and row.get("currency_code") in (None,"USD"))
            if product:
                _check(str(row["ad_id"])==item[3] and row["asin"]==item[4] and item[4] in advertised)
            else:
                _check((page,position)==item[2:4] and row["query"]==item[9])
            out.append(row)
    _check(record.seen.astimezone(PT).date()>day)
    return out


def _part(db,scope,products,key,side,*,product):
    from v6_attribution_math import split
    day,cid,gid=key
    advertised=set(products["links"][key][0])
    if side["source"]=="openapi":
        # same_* is a separate vendor dimension. It is not evidence of the
        # MCP direct/indirect fields, even when the sales totals coincide.
        return dict(status="missing",source="openapi",received_at=side["received_at"],rows=side["rows"],
                    direct_sales=None,indirect_sales=None,direct_orders=None,indirect_orders=None)
    if side["source"]=="account":
        from v6_attribution_account import account_rows
        if product:
            meta=products["comparison_batches"][day]
            capture=tuple(meta[k] for k in ("capture_id","manifest_sha256","last_seen","row_count"))
        else:
            capture=products["common_terms"][day][:4]
        _check(capture[2]==side["received_at"])
        rows=account_rows(db,scope,day,cid,gid,capture,product=product)
    else:
        _check(side["source"]=="group")
        record=products["group_roster" if product else "group_words"][key]
        _check(record.seen==side["received_at"])
        rows=_exact_rows(record,day,cid,gid,advertised,product=product)
    _check(len(rows)==side["rows"]>0 and all(
        str(r.get("campaign_id"))==cid and str(r.get("ad_group_id"))==gid
        and r.get("sponsored_type")=="sp" and (not product or r.get("asin") in advertised)
        for r in rows))
    values=split(rows,side["values"],product=product)
    _check(values["status"] in ("ready","missing") and
           set(values)=={"status","direct_sales","indirect_sales","direct_orders","indirect_orders"})
    return dict(values,source=side["source"],received_at=side["received_at"],rows=side["rows"])


def breakdown(db,ctx,scope,products,selected,report,day):
    """The caller verifies the entire period and filter pin before this read.

    Retain the original period/signature, while replaying raw pages only for
    the requested day. Do not backfill a missing side from another snapshot.
    """
    binding={k:report[k] for k in _BINDING}
    _check(type(day) is date and report["start_date"]<=day<=report["end_date"]
           and report["ad_type"]=="SP" and report["timezone"]==PT.key and report["currency"]=="USD"
           and report["release_id"]==ctx["release_id"] and report["stage"]==ctx["stage"]
           and report["store_id"]==scope[0]==ctx["store_id"] and ctx["sid"]==scope[1]
           and report["evidence_id"] and report["targeted_as_of"])
    cid,gid=report["campaign_id"],report["group_id"]
    evidence=compare(db,ctx,scope[2],[day],products,selected,cid,gid)
    row,=evidence["days"]
    _check(row["day"]==day and evidence["basis"]=="whole_group")
    if not row["linked"] or any(row[k]["status"]!="ready" or
            any(row[k]["values"][m] is None for m in ("sales","orders")) for k in ("product","terms")):
        raise HTTPException(409,"该日尚无两份可比的归因数据，请重新核对日期与回执。")
    parts={k:_part(db,scope,products,(day,cid,gid),row[k],product=k=="product")
           for k in ("product","terms")}
    return dict(binding,basis="whole_group",day=day,shared=row["shared"],**parts)
