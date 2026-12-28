"""Replay the latest sealed MCP search-term reports inside one read-only snapshot."""
from __future__ import annotations

from datetime import date
from decimal import Decimal, localcontext

import v6_mcp_terms as terms
import v6_term_seal as seal
from v6_context import current
from v6_data_routes import public
from v6_deployment import STORE
from v6_lingxing_pg import bound
from v6_metrics import InvalidEvidence, PT
from v6_read import snapshot
from v6_release import days, require
from v6_store import canonical


# The seal stores sales before orders. The page uses orders before sales.
_COLUMNS=seal._ITEM.split(",")
_VALUES=tuple(_COLUMNS.index(k) for k in (*terms._TOTALS,*terms._RATIOS))
_GROUP=tuple(_COLUMNS.index(k) for k in ("ad_type","campaign_id","group_id","query_raw"))


class _Summary:
    def __init__(self):
        self.n=0
        self.groups=set()
        self.sums=[Decimal(0)]*len(terms._TOTALS)
        self.ratios=None

    def add(self,rows):
        for row in rows:
            # Match the page's COLLATE "C": no trimming, case folding or
            # merging of the same customer term across ad groups.
            self.groups.add(tuple(row[i] for i in _GROUP))
            values=tuple(row[i] for i in _VALUES)
            for i,amount in enumerate(values[:len(self.sums)]):
                if amount is None:
                    self.sums[i]=None
                elif self.sums[i] is not None:
                    self.sums[i]+=amount
            self.ratios=values[len(self.sums):]
            self.n+=1

    def result(self):
        # Only a single source row can supply its direct ratios. For multiple
        # rows _metrics applies the same null and denominator rules as the UI.
        metrics=terms._metrics(self.n,(*self.sums,*self.ratios)) if self.n else None
        return dict(rows=self.n,combinations=len(self.groups),metrics=metrics)


def _verified(db,scope,day,selected):
    key,manifest,seen,n,_=selected
    cap=db.execute(seal._CAPTURE,(*scope,key,seal.TERM,day,day)).fetchone()
    pages=db.execute(seal._PAGES,(scope[0],key,seal.TERM))
    # Replay only. seal.seal() would issue writes, even for existing receipts.
    facts,meta=seal._verify(scope,day,key,cap,pages)
    require((meta[6],meta[7],meta[9])==(seen,n,manifest) and n==len(facts),
            "term_audit_selection_mismatch")
    args=scope[0],key
    saved=db.execute(f"""SELECT {seal._BATCH} FROM lx_source.term_batch
                  WHERE store_id=%s AND capture_id=%s""",args).fetchone()
    items=db.execute(f"""SELECT {seal._ITEM} FROM lx_source.term_item
                  WHERE store_id=%s AND capture_id=%s ORDER BY page_no,row_no""",args).fetchall()
    require(saved and saved[:-1]==meta[:-1] and canonical(saved[-1])==canonical(meta[-1])
            and items==facts,"term_audit_projection_mismatch")
    return facts,meta[8],meta[-1]


def _reports(db,scope,dates,now):
    candidates=db.execute(terms._BATCHES,(*scope,dates[0],dates[-1],terms._TOOL)).fetchall()
    chosen=terms._inventory(candidates,scope,dates)
    require(all(r[4]<=now for r in candidates),"term_audit_future_seal")
    result=[]
    summary=_Summary()
    pages=intraday=empty=0
    for day in dates:
        if day not in chosen:
            result.append(dict(day=day,status="missing",pages=None,rows=None,combinations=None,
                               metrics=None,sheet_totals=None))
            continue
        facts,count,header=_verified(db,scope,day,chosen[day])
        daily=_Summary()
        daily.add(facts)
        summary.add(facts)
        pages+=count
        state=chosen[day][4]
        intraday+=state=="intraday"
        empty+=state=="empty"
        result.append(dict(day=day,status=state,pages=count,sheet_totals=header,**daily.result()))
    missing=len(dates)-len(chosen)
    status=("unavailable" if not chosen else "partial" if missing or intraday
            else "ready" if summary.n else "empty")
    return dict(status=status,days=result,expected_days=len(dates),covered_days=len(chosen),
                missing_days=missing,empty_days=empty,intraday_days=intraday,pages=pages,
                **summary.result())


def audit(db,ctx,scope,first,last):
    """Read at most seven closed PT dates, allowing independent later ad seals."""
    require(type(first) is date and type(last) is date and 0<=(last-first).days<7,
            "term_audit_date_range")
    with snapshot(db),localcontext() as precision:
        precision.prec=64
        require(bound(db)==scope and scope[0].lower()==STORE and scope[:2]==(ctx["store_id"],ctx["sid"])
                and ctx["stage"]=="preview","store_not_authorized")
        pinned=current(db,scope[0],release_id=ctx["release_id"])
        now=db.execute("SELECT clock_timestamp()").fetchone()[0]
        dates=days(first,last)
        require(all(pinned[k]==ctx[k] for k in ("store_id","sid","scope_id","stage","release_id","published"))
                and pinned["published"]<=now and pinned["closed_through"]
                and pinned["first"]<=first<=last<=pinned["closed_through"] and last<now.astimezone(PT).date()
                and all(pinned["batches"][d]==ctx["batches"].get(d) for d in dates),
                "invalid_term_audit_release")
        try:
            report=_reports(db,scope,dates,now)
        except InvalidEvidence:
            raise
        except (ValueError,TypeError,IndexError,KeyError,ArithmeticError,AttributeError):
            raise InvalidEvidence("invalid_term_audit_evidence") from None
        return public(dict(version=pinned["release_id"],**report))
