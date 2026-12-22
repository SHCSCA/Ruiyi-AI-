"""Bound, immutable evidence for historical SP gaps in the four-family pilot.

Page bytes occur only in lx_source.receipt. No whole-shop coverage, advertising
group ownership, attribution or release state may be inferred from these rows.
"""
from collections import defaultdict
from datetime import date, timezone

import v6_focus as focus
import v6_focus_ad_lineage as lineage
import v6_focus_sp as source
from v6_lingxing_pg import bound, receipt
from v6_lingxing_read import AD_PRODUCT, Reader
from v6_metrics import PT
from v6_release import require
from v6_store import canonical, digest

KIND="focus_sp_child_v1"
_ORIGIN="lingxing-mcp"


def _check(ok):
    require(ok,"invalid_focus_sp_receipt")


def _utc(at):
    _check(at.utcoffset() is not None)
    return at.astimezone(timezone.utc).isoformat()


def _attributes(scope,day,parent,child,batch,pages):
    manifest=digest(canonical([KIND,focus.SCOPE,*scope,str(day),parent,child,batch,
        [[_utc(at),query,digest(raw)] for at,query,raw,_ in pages]]))
    return [dict(kind=KIND,scope=focus.SCOPE,day=str(day),parent=parent,child=child,
                 batch=batch,page=i,pages=len(pages),request=query,manifest=manifest)
            for i,(_,query,_,_) in enumerate(pages,1)]


def _read(db,scope,targets,*,through=None,ctx=None):
    """Map (day,child) to (verified pages, totals, original page ids).

    Only previously unrepresented dates and explicitly selected children are
    passed here. Reject duplicate, truncated, cross-day or substituted pages.
    """
    if not targets:
        return {}
    keys=sorted(targets)
    # Readers can hold a receipt cutoff across page changes. Writers always
    # see all committed evidence, including a page arriving during a PC visit.
    cutoff=" AND r.received_at<=%s" if through is not None else ""
    args=([str(d) for d,_ in keys],[c for _,c in keys],scope[0],_ORIGIN,AD_PRODUCT,KIND)
    rows=db.execute("""
        SELECT a.day,a.child,r.receipt_id,r.acquired_at,r.byte_sha256,r.attrs,r.content,
               (r.acquired_at<=r.received_at AND r.received_at<=statement_timestamp()) AS timely
        FROM unnest(%s::text[],%s::text[]) AS a(day,child)
        JOIN lx_source.receipt r ON r.attrs->>'day'=a.day AND r.attrs->>'child'=a.child
        WHERE r.store_id=%s AND r.origin=%s AND r.object_name=%s AND r.attrs->>'kind'=%s"""+cutoff,
        (*args,through) if through is not None else args)
    grouped=defaultdict(dict)
    for raw_day,child,rid,at,sha,attrs,body,timely in rows:
        key=date.fromisoformat(raw_day),child
        page=attrs.get("page")
        _check(timely is True and key in targets and type(page) is int and 1<=page<=source.sp.MAX_PAGES
               and page not in grouped[key] and digest(body)==sha
               and digest(canonical([scope[0],_ORIGIN,AD_PRODUCT,sha,attrs]))==rid)
        grouped[key][page]=(rid,at,attrs,body)
    revisions=set()
    for (day,child),parts in grouped.items():
        batch=targets[day,child][1]
        _check(1 in parts)
        original=parts[1][2].get("batch")
        _check(isinstance(original,str) and all(part[2].get("batch")==original for part in parts.values()))
        if original!=batch:
            revisions.add((day,original,batch))
    controls=lineage.controls(db,ctx,scope,revisions)
    result={}
    for (day,child),parts in grouped.items():
        parent,batch,expected=targets[day,child]
        _check(child in focus.members(parent) and set(parts)==set(range(1,len(parts)+1)))
        records=[parts[i] for i in sorted(parts)]
        original=records[0][2]["batch"]
        if original!=batch:
            # Replay using the exact child and control from the original
            # release. The caller compares the report to its *current* cost.
            expected=controls[day,original][child]
        packets=[(at,attrs.get("request"),body) for _,at,attrs,body in records]
        pages,head=source.replay(scope,day,packets,child,expected,require_match=False)
        attrs=_attributes(scope,day,parent,child,original,pages)
        _check(canonical(attrs)==canonical([r[2] for r in records]))
        result[day,child]=(pages,head,[r[0] for r in records])
    return result


def supplement(db,ctx,profile,selected,members,prices,*,through=None):
    """Product evidence only. Never called by group, term or shop selectors."""
    if not focus.independent() or ctx.get("release_kind")!="focus":
        return {}
    _check(ctx["stage"]=="preview" and ctx["scope_id"]==focus.data_scope(ctx["sid"]))
    scope=(ctx["store_id"],ctx["sid"],profile)
    _check(scope==bound(db))
    targets={}
    for (day,child),parent in members.items():
        _check(child in focus.members(parent) and ctx["first"]<=day<=ctx["last"])
        batch,_,cost=prices[day,child]
        _check(batch==ctx["batches"][day])
        if day not in selected and cost is not None and cost>0:
            targets[day,child]=(parent,batch,cost)
    return _read(db,scope,targets,through=through,ctx=ctx)


def _pin(db,scope,day,child,*,release_id=None):
    from v6_campaigns import Options
    from v6_context import current
    from v6_mcp_product_routes import _members,_selected
    ctx=current(db)
    require(focus.independent() and ctx.get("release_kind")=="focus" and ctx["stage"]=="preview"
            and bound(db)==scope and scope[:2]==(ctx["store_id"],ctx["sid"])
            and ctx["scope_id"]==focus.data_scope(scope[1]) and child in focus.CHILDREN
            and ctx["first"]<=day<=ctx["closed_through"],"invalid_focus_sp_binding")
    if release_id is not None:
        pinned=current(db,release_id=release_id)
        require(pinned["scope_id"]==ctx["scope_id"] and pinned["release_id"]==release_id
                and pinned["batches"].get(day)==ctx["batches"][day],"focus_sp_control_changed")
    require(not _selected(db,ctx,scope[2],day,day),"focus_sp_store_receipt_exists")
    opt=Options(profile_id=scope[2],child_asin=child,ad_type="SP")
    members,prices=_members(db,ctx,opt,day,day)
    require(set(members)=={(day,child)} and child in focus.members(members[day,child]),
            "missing_focus_sp_membership")
    bid,_,cost=prices[day,child]
    require(cost is not None and cost>0,"invalid_focus_sp_control")
    return ctx,{(day,child):(members[day,child],bid,cost)}


def _moment(db,day):
    from v6_focus_capture import _clock
    from v6_report_gaps import _capacity
    _capacity(db)
    now=_clock(db)
    require(focus.independent() and type(day) is date and 3<=(now.astimezone(PT).date()-day).days<=365,
            "outside_recovery_window")
    return now


def _guard(db,scope,day):
    from v6_history_worker import _reserved
    now=_moment(db,day)
    reason=_reserved(db,dict(scope=scope,now=now))
    require(reason is None,reason or "focus_sp_busy")
    return now


class _PriorityReader:
    """Wait before each remote call, never after an original has arrived."""
    def __init__(self,reader,ready):
        self.reader=reader
        self.ready=ready

    def schema(self,tool):
        self.ready()
        return self.reader.schema(tool)

    def _tool(self,method,body):
        self.ready()
        return self.reader._tool(method,body)


def _result(data,targets,created):
    (day,child),=targets
    parent,_,expected=targets[day,child]
    pages,head,ids=data[day,child]
    return dict(day=str(day),parent=parent,child=child,created=created,receipts=ids,
                rows=sum(len(p[3]) for p in pages),received=_utc(pages[-1][0]),
                product=str(expected),independent=str(head["spends"]),
                status="matched" if expected==head["spends"] else "different")


def capture(db,day,child,*,reader=None,release_id=None,wait_slot=None):
    """One positive-spend gap. Host-only, serialized against the history worker."""
    from v6_focus_capture import _service
    from v6_history_worker import LOCK
    from v6_read import snapshot
    _service(db)
    require(focus.independent() and type(day) is date and isinstance(child,str)
            and child in focus.CHILDREN,"invalid_focus_sp_query")
    require(db.execute("SELECT pg_try_advisory_lock(hashtextextended(%s,0))",
                       (LOCK,)).fetchone()==(True,),"already_running")
    try:
        scope=bound(db)
        def ready():
            if wait_slot is None:
                return _guard(db,scope,day)
            wait_slot(scope)
            return _moment(db,day)
        ready()
        constraints={} if release_id is None else {"release_id":release_id}
        with snapshot(db):
            ctx,targets=_pin(db,scope,day,child,**constraints)
            existing=_read(db,scope,targets,ctx=ctx)
        if existing:
            return _result(existing,targets,False)
        parent,bid,expected=targets[day,child]
        if reader is None:
            ready()
            reader=Reader()
        pages,head=source.collect(_PriorityReader(reader,ready),scope,day,lambda:_moment(db,day),
                                  child,expected,require_match=False)
        attrs=_attributes(scope,day,parent,child,bid,pages)
        # The already delivered page still passes time, capacity, range,
        # version and transaction checks even if the live collector just woke.
        _moment(db,day)
        with db.transaction():
            ctx,again=_pin(db,scope,day,child,**constraints)
            require(targets==again and not _read(db,scope,targets,ctx=ctx),
                    "focus_sp_control_changed")
            ids=[]
            for (at,_,body,_),meta in zip(pages,attrs,strict=True):
                rid,created=receipt(db,scope[0],_ORIGIN,AD_PRODUCT,at,body,meta)
                _check(created)
                ids.append(rid)
            saved=_read(db,scope,targets)
            _check(saved.get((day,child))==(pages,head,ids))
        with snapshot(db):
            _check(_read(db,scope,targets)==saved)
        return _result(saved,targets,True)
    finally:
        _check(db.execute("SELECT pg_advisory_unlock(hashtextextended(%s,0))",
                          (LOCK,)).fetchone()==(True,))
