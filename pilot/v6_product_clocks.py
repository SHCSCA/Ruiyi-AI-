"""Source timestamps for product rows carried through partial manual approvals.

A daily batch remains the unit of publication. Its timestamp describes only
the children actually replaced on that day. Resolve all retained rows on the
current page against one snapshot of the approved review chain.
"""
from datetime import date, datetime, timezone

import v6_focus as focus
from v6_release import require
from v6_review_history import _HISTORY


# Reuse the same manifest ancestry and approved day edges as the overview.
# A missing predecessor edge must not make a manual batch look like a
# complete observation. Legacy rows can also have a source-update timestamp.
_QUERY = f"""
    WITH edges(day,bid,prior,version,checkpoint,checked,stamp,old,reviewed,changes)
         AS MATERIALIZED ({_HISTORY})
    SELECT e.day,e.bid,e.prior,e.version,e.stamp,e.old,e.reviewed,e.changes,
           CASE WHEN o.legacy_release_id IS NOT NULL AND b.batch_id IS NOT NULL
                THEN 'legacy' ELSE t.attrs->>'kind' END,b.source_updated_at
    FROM edges e
    JOIN v6.focus_origin o ON o.store_id=%(store)s AND o.sid=%(sid)s AND o.scope_id=%(scope)s
        AND o.report_date=e.day AND o.batch_id=e.prior AND o.received_at=e.old
    LEFT JOIN lx_source.receipt t ON t.store_id=o.store_id AND t.receipt_id=o.receipt_id
        AND t.acquired_at=o.received_at AND t.attrs->>'day'=o.report_date::text
    LEFT JOIN v6.sys_batch b ON b.store_id=o.store_id AND b.sid=o.sid
        AND b.scope_id=o.legacy_scope AND b.batch_id=o.batch_id AND b.received_at=o.received_at
        AND b.first_day=o.report_date AND b.last_day=o.report_date
    WHERE e.checkpoint=-1 AND e.checked=e.stamp
"""
_MANUAL="focus_manual_product_v1"


def _check(valid):
    require(valid,"invalid_focus_product_clock")


def _utc(stamp):
    _check(isinstance(stamp,datetime) and stamp.utcoffset() is not None)
    return stamp.astimezone(timezone.utc)


def _chain(db,release,requests):
    bound=release.meta
    _check(focus.independent() and bound.get("release_kind")=="focus"
           and bound.get("stage")=="preview" and release.store.lower()=="gotonovo-us"
           and release.scope==focus.data_scope(release.sid)
           and focus.MIN_RELEASE<=release.release_id<=focus.MAX_RELEASE)
    published=_utc(release.published)
    wanted={day:release.batches[day] for day,_ in requests}
    selected={child for _,child in requests}
    params=dict(store=release.store,sid=release.sid,scope=release.scope,release=release.release_id,
                signature=bound["manifest_sha256"],published=published,children=sorted(selected),
                days=list(wanted),keys=list(wanted.values()))
    edges={}
    for day,bid,prior,version,stamp,old,reviewed,changes,kind,updated in db.execute(_QUERY,params):
        stamp,old=_utc(stamp),_utc(old)
        _check(day in wanted and bid!=prior and (day,bid) not in edges
               and focus.MIN_RELEASE<=version<=release.release_id and old<=stamp<=published
               and isinstance(changes,dict) and changes.keys()<=set(reviewed)<=selected
               and kind in ("legacy","focus_product_capture_v1",_MANUAL))
        edges[day,bid]=(prior,version,stamp,old,changes,kind,updated)
    return edges


def _clock(edges,day,child,bid,pointer):
    # Only a changed child adopts the new observation; the entire reviewed
    # family can include unchanged siblings. Later full checks without a
    # revision never replace a source. A changed automatic batch ends a path.
    previous_version=previous_stamp=None
    while True:
        _check((day,bid) in edges)
        prior,version,stamp,old,changes,kind,updated=edges[day,bid]
        if previous_version is None:
            _check(prior==pointer and child not in changes)
        else:
            _check(version<previous_version and stamp==previous_stamp)
            if child in changes:
                return stamp,None
        if kind!=_MANUAL:
            return old,updated
        bid=prior
        previous_version,previous_stamp=version,old


def resolve(db,release,rows):
    """Return the six ordinary label columns without any lineage identifiers."""
    requests={}
    groups={}
    for key,*_,carried in rows:
        groups[key]=[]
        for iso,bid,child,prior in carried or ():
            day=date.fromisoformat(iso)
            _check(release.batches.get(day)==bid and child in focus.CHILDREN and
                   (key=="child:"+child or key.startswith("parent:") and child in focus.members(key[7:]))
                   and (day,child) not in requests)
            requests[day,child]=(bid,prior)
            groups[key].append((day,child))
    edges=_chain(db,release,requests)
    labels=[]
    for key,title,image,stamp,updated,skus,_ in rows:
        times=[_clock(edges,*ref,*requests[ref]) for ref in groups[key]]
        if stamp is not None:
            times.append((_utc(stamp),updated))
        _check(times)
        received,updates=zip(*times,strict=True)
        labels.append((key,title,image,max(received),max(updates) if all(updates) else None,skus))
    return labels
