"""One selected child's published D0..D2 changes, never a review or a new fetch.

Read the selected manifest's own ancestry. Only a changed batch in its
three-day Pacific window is a new observation. Full-family projections are
verified together but only the selected child's numeric changes leave here.
"""
from collections import defaultdict
from datetime import date, datetime, timezone
from typing import NamedTuple

from psycopg import Error as DatabaseError

from lx_contract import strict_loads
import v6_focus as focus
import v6_focus_calendar as calendar
import v6_focus_capture as capture
import v6_focus_openapi as api
import v6_focus_release as publication
from v6_ad_pulse import _hour
from v6_focus_project import _value
from v6_focus_recheck_rules import ROLLING_FROM, compare
from v6_group_sources import _verified
from v6_product_review_trail import _VALUES
from v6_metrics import PT
from v6_release import product_scope, require
from v6_store import PRODUCT_FIELDS, canonical, digest
from v6_traffic_fields import ALIASES, EXTRA, project as project_traffic


# Walk past later reviews and include one predecessor of the first eligible
# date. Fetch full manifests only for the hot window, its selected head and
# any broken link. Never join a sibling branch by publication time or batch.
_PATH = """
    WITH RECURSIVE chain(id,prev,stamp,tail) AS (
        SELECT m.release_id,m.previous_id,m.published_at,m.last_day FROM v6.focus_manifest m
        WHERE m.release_id=%(version)s AND m.published_at=%(cutoff)s
          AND m.manifest_sha256=%(signature)s AND m.published_at<=statement_timestamp()
          AND m.store_id=%(store)s AND m.sid=%(sid)s AND m.scope_id=%(scope)s
        UNION ALL
        SELECT p.release_id,p.previous_id,p.published_at,p.last_day
        FROM chain c JOIN v6.focus_manifest p ON p.release_id=c.prev
        WHERE c.tail>=%(day)s AND p.release_id<c.id AND p.published_at<=c.stamp AND p.last_day<=c.tail
          AND p.store_id=%(store)s AND p.sid=%(sid)s AND p.scope_id=%(scope)s
          AND p.first_day=%(first)s AND p.effective_day=%(effective)s AND p.legacy_release_id=%(anchor)s
    )
    SELECT m.release_id,m.store_id,m.sid,m.scope_id,m.first_day,m.effective_day,m.last_day,
           m.product_received_at,m.published_at,m.batches,m.manifest_sha256,m.legacy_release_id,
           m.previous_id,p.id
    FROM chain c JOIN v6.focus_manifest m ON m.release_id=c.id
    LEFT JOIN chain p ON p.id=c.prev
    WHERE c.tail>=%(day)s AND (c.tail<=%(limit)s OR c.id=%(version)s OR p.id IS DISTINCT FROM c.prev)
    ORDER BY c.id
"""
_ORIGINS = """
    SELECT batch_id,received_at,verified_at,fact_key FROM v6.focus_origin
    WHERE store_id=%s AND sid=%s AND scope_id=%s AND report_date=%s
      AND batch_id=ANY(%s::text[]) AND receipt_id=batch_id AND legacy_release_id IS NULL
"""
# Resolve at most one pointer hop. The original might never have been
# published itself, but the observation referencing it must have been.
_RECEIPTS = """
    WITH wanted(id) AS (
        SELECT unnest(%(bids)s::text[])
        UNION
        SELECT attrs->>'original' FROM lx_source.receipt
        WHERE store_id=%(store)s AND receipt_id=ANY(%(bids)s::text[])
          AND attrs->>'kind'='focus_product_capture_v1' AND attrs->>'day'=%(iso)s
    )
    SELECT t.receipt_id,t.origin,t.object_name,t.acquired_at,t.content,t.byte_sha256,t.attrs,d.batch_id
    FROM wanted w JOIN lx_source.receipt t ON t.store_id=%(store)s AND t.receipt_id=w.id
    LEFT JOIN v6.sys_release_day d ON d.store_id=t.store_id AND d.scope_id=%(legacy)s
        AND d.release_id=(t.attrs->>'release_id')::bigint AND d.report_date=%(day)s
    WHERE t.attrs->>'kind'='focus_product_capture_v1' AND t.attrs->>'day'=%(iso)s
"""
_ITEMS = f"""SELECT fact_key,{','.join(publication._COLS)}
             FROM v6.focus_item WHERE fact_key=ANY(%s::text[]) ORDER BY fact_key,row_no"""
_REVIEWS = """
    SELECT release_id, prior_release_id, batch_id, prior_batch_id, checked_at, run_day
    FROM v6.focus_recheck
    WHERE store_id=%s AND sid=%s AND scope_id=%s AND report_date=%s
      AND release_id=ANY(%s::bigint[]) AND batch_id<>prior_batch_id
"""


class _Version(NamedTuple):
    release: int
    published: datetime
    tail: date
    observed: datetime
    bid: str


def _check(ok):
    require(ok, "invalid_product_rolling_trail")


def _utc(at):
    _check(isinstance(at,datetime) and at.utcoffset() is not None)
    return at.astimezone(timezone.utc)


def _window(db, ctx, day):
    final = day+2*calendar.DAY
    args = dict(store=ctx["store_id"],sid=ctx["sid"],scope=ctx["scope_id"],day=day,
                limit=final,version=ctx["release_id"],signature=ctx["manifest_sha256"],
                cutoff=ctx["published"],first=ctx["first"],effective=ctx["effective_day"],
                anchor=ctx["legacy_release_id"])
    versions = []
    head = None
    for *record,parent in db.execute(_PATH,args):
        _check(parent == record[-1])
        head = publication._checked(ctx,record)
        _check(day <= head["last"] and _utc(head["published"]) <= _utc(ctx["published"]))
        if head["last"] > final:
            _check(head["release_id"] == ctx["release_id"])
            continue
        v = _Version(head["release_id"],head["published"],head["last"],
                     head["product_received_at"],head["batches"][day])
        if versions:
            prior=versions[-1]
            _check(parent == prior.release < v.release and prior.tail <= v.tail
                   and _utc(prior.published) <= _utc(v.published))
        versions.append(v)
    _check(head and all(head[k]==ctx[k] for k in
                        ("release_id","first","last","effective_day","legacy_release_id",
                         "published","manifest_sha256","batches","product_received_at")))
    return versions


def _wire_rows(scope, day, query, body, origin):
    """Recheck the entire published envelope without copying unused fields."""
    _check(0<len(body)<16*1024**2)
    doc=strict_loads(body)
    _check(type(doc) is dict and type(doc["data"]) is dict)
    data=doc["data"]
    sid=scope[1]
    if origin==capture.MCP_ORIGIN:
        payload=data["data"]
        _check(doc["success"] is True and type(doc["code"]) is int and doc["code"]==1)
        for part in (doc,data,payload):
            capture._validate_labels(part,sid,day)
            _check(part.get("success",True) is True and type(part.get("code",1)) is int and part.get("code",1)==1)
    else:
        payload=data
        _check(origin==capture.OPENAPI_ORIGIN and "code" in doc)
        for part in (doc,data):
            api._labels(part,scope,day)
            code=part.get("code",0)
            _check(type(code) in (int,str) and code in (0,"0") and part.get("success",True) is True
                   and not part.get("next_token") and not part.get("has_more")
                   and part.get("search_field") in (None,"asin")
                   and part.get("search_value") in (None,query["search_value"])
                   and part.get("sids") in (None,str(sid),[sid],[str(sid)]))
            for k,n in (("offset",0),("page",1),("length",28),("total",28)):
                _check(k not in part or type(part[k]) is int and part[k]==n)
    rows=payload["list"]
    _check(type(payload["total"]) is int and type(rows) is list
           and len(rows)==payload["total"]==len(focus.CHILDREN)==28)
    return rows


def _project(scope, day, attrs, body, origin, stored, child):
    # The immutable receipt was already sanitized and its complete bytes
    # just rehashed. Replay every business value for every ASIN, plus the raw
    # row hash for this child. Do not rebuild private sibling label objects.
    rows=_wire_rows(scope,day,attrs["query"],body,origin)
    seen=set()
    result=[]
    for n,(row,item) in enumerate(zip(rows,stored,strict=True),1):
        if origin==capture.OPENAPI_ORIGIN:
            api._labels(row,scope,day)
        else:
            capture._validate_labels(row,scope[1],day)
        identity,totals=capture._values(row,scope[1])
        _check(identity.child not in seen and item["row_no"]==n and item["child_asin"]==identity.child
               and item["parent_asin"]==identity.parent and item["seller_skus"]==list(identity.skus)
               and all(isinstance(s,str) and s.strip() and "\x00" not in s for s in identity.skus))
        seen.add(identity.child)
        values={column:_value(row,key) for key,column in PRODUCT_FIELDS.items()}
        if EXTRA in item["raw_payload"]:
            labels={}
            project_traffic(row,values,labels)
            _check(labels.get(EXTRA)==item["raw_payload"][EXTRA])
        _check(all(values[PRODUCT_FIELDS[k]]==v for k,v in totals.items()))
        fingerprint=item["raw_payload"]["_focus_row_sha256"]
        _check(capture._HASH.fullmatch(fingerprint))
        if identity.child==child:
            _check(digest(canonical(row))==fingerprint)
        result.append(dict(item,**values))
    _check(seen==focus.CHILDREN and capture.check_rates(result)["status"]=="matched")
    return result


def _decode(db, scope, day, bids, observed, stored, child):
    direct = {}
    refs = {}
    received = {}
    origins = {}
    args=dict(store=scope[0],legacy=product_scope(scope[1]),day=day,iso=str(day),bids=sorted(bids))
    for bid,origin,name,at,body,sha,attrs,legacy_batch in db.execute(_RECEIPTS,args):
        _check(bid not in received and origin in capture._OBJECTS and type(attrs) is dict
               and type(attrs["release_id"]) is int and 0 < attrs["release_id"] < focus.MIN_RELEASE
               and type(body) is bytes and digest(body)==sha
               and digest(canonical([scope[0],origin,name,sha,attrs]))==bid)
        received[bid]=_utc(at)
        origins[bid]=origin
        # This is the legacy context at capture, not the pilot's seed ID.
        legacy=dict(release_id=attrs["release_id"],batches={day:legacy_batch})
        original=attrs["original"]
        _check(0 <= (at.astimezone(PT).date()-day).days <= 2
               and canonical(attrs)==canonical(capture._attrs(scope,day,legacy,_utc(at),original,origin=origin)))
        if original is not None:
            _check(bid in bids and name==capture._POINTER and capture._HASH.fullmatch(original)
                   and body==canonical({"original":original}).encode())
            refs[bid]=original
        else:
            _check(name==capture._OBJECTS[origin])
            direct[bid]=(attrs,body,origin)
    _check(received.keys()==bids | set(refs.values()))
    for bid,key in refs.items():
        _check(key not in refs and origins[bid]==origins[key] and _hour(received[key])<_hour(received[bid]))
    # Each distinct direct response is checked once, even if pointed to
    # repeatedly across hours. Use the full ingestion decoder on the first
    # original per provider, cross-checking the decoder and stored schema.
    providers=set()
    checked={}
    for bid in sorted(bids,key=received.__getitem__):
        at,_,key=observed[bid]
        _check(at==received[bid])
        original=refs.get(bid,bid)
        shape=(original,any(EXTRA in item["raw_payload"] for item in stored[key]))
        if shape in checked:
            _check(checked[shape]==key)
            continue
        attrs,body,origin=direct[original]
        if origin in providers:
            rows=_project(scope,day,attrs,body,origin,stored[key],child)
        else:
            _,rows=capture._decode(scope,day,attrs["query"],body,origin,projected=True)
            # Historical fact keys predate the compact traffic fields. Rebuild
            # their original schema from the verified wire, never from the DB.
            if any(EXTRA in r["raw_payload"] for r in rows) and not any(
                    EXTRA in item["raw_payload"] for item in stored[key]):
                wire=_wire_rows(scope,day,attrs["query"],body,origin)
                for record,raw in zip(rows,wire,strict=True):
                    record["raw_payload"].pop(EXTRA,None)
                    record.update({k:_value(raw,k) for k in ALIASES})
            providers.add(origin)
        _check(len(rows)==len(focus.CHILDREN)==28 and stored[key]==rows
               and digest(canonical([focus.data_scope(scope[1]),str(day),rows]))==key)
        checked[shape]=key


def _observations(db, ctx, scope, day, versions, child):
    bids={v.bid for v in versions}
    observed={}
    for bid,at,checked,key in db.execute(_ORIGINS, (*scope[:2],ctx["scope_id"],day,sorted(bids))):
        _check(bid in bids and bid not in observed and capture._HASH.fullmatch(key)
               and _utc(at)<=_utc(checked))
        observed[bid]=(_utc(at),_utc(checked),key)
    _check(observed.keys()==bids)
    keys={r[2] for r in observed.values()}
    stored=defaultdict(list)
    for key,*row in db.execute(_ITEMS, (sorted(keys),)):
        _check(key in keys)
        stored[key].append(dict(zip(publication._COLS,row,strict=True)))
    _check(stored.keys()==keys)
    _decode(db,scope,day,bids,observed,stored,child)
    return observed,stored


def _trail(db, ctx, scope, day, child):
    from w10_product_marker import markers
    if day < ctx["effective_day"]:
        return []
    versions=_window(db,ctx,day)
    if not versions:
        return []
    observed,stored=_observations(db,ctx,scope,day,versions,child)
    polls=markers(db,scope,versions=[v.release for v in versions])
    early=[v.release for v in versions if day<v.tail and v.tail>=ROLLING_FROM]
    revisions=set(db.execute(_REVIEWS,(*scope[:2],ctx["scope_id"],day,early))) if early else set()
    clocks={(tail,_utc(stamp)) for _,tail,stamp in polls.values()}
    items=[]
    prior=None
    for v in versions:
        at,verified,key=observed[v.bid]
        if prior and day<v.tail and v.tail>=ROLLING_FROM:
            # A sealed D-1 can move into D-2 unchanged, or carry over during a
            # review of another date. A *new* receipt for it must be attributed
            # to the exact revision edge, and only shown in the review trail.
            if prior.bid==v.bid:
                _check(verified<=_utc(prior.published) and prior.tail>day)
                prior=v
                continue
            if (v.release,prior.release,v.bid,prior.bid,at,v.tail) in revisions:
                _check(prior.tail==v.tail==at.astimezone(PT).date()
                       and _utc(prior.published)<=at<=verified<=_utc(v.published))
                prior=v
                continue
        direct=polls.get(v.release)==(v.bid,day,at)
        inherited=(prior is not None and day<v.tail==prior.tail and prior.bid==v.bid
                   and (v.tail,_utc(v.observed)) in clocks and at<=_utc(v.observed))
        _check(verified<=_utc(v.published) and at.astimezone(PT).date()==v.tail
               and (_hour(at)==_hour(v.observed) or inherited) and (day!=v.tail or at==_utc(v.observed)))
        # A review of an older date can republish the same rolling batch.
        # Keep that version as the predecessor without inventing a fresh clock.
        if prior is not None and v.bid==prior.bid:
            prior=v
            continue
        _check(_hour(at)==_hour(v.published))
        if prior is not None:
            earlier,_,first=observed[prior.bid]
            _check((_hour(earlier)<_hour(at) or direct and earlier<at) and _utc(prior.published)<=at)
            if first!=key:
                left,right=stored[first],stored[key]
                diff=compare(left,right)
                if any(k!="seller_skus" for k in diff.get(child,())):
                    _,changes,products=calendar._compare(left,right,diff)
                    fields,=[c["fields"] for c in changes if c["child_asin"]==child]
                    product,=[p for p in products if p["child_asin"]==child]
                    items.append(dict(from_id=prior.release,to_id=v.release,
                        before_published_at=prior.published,after_published_at=v.published,
                        before_received_at=earlier,after_received_at=at,
                        fields=[f for f in fields if f["key"]!="seller_skus"],
                        before={k:product["before"][k] for k in _VALUES},
                        after={k:product["after"][k] for k in _VALUES}))
        prior=v
    return items[::-1]


def read(db, ctx, day, child):
    """Require the caller's authenticated, pinned, read-only transaction."""
    _verified(ctx)
    _check(db.info.dbname==calendar.DATABASE and ctx["store_id"].lower()==calendar.STORE
           and ctx["scope_id"]==focus.data_scope(ctx["sid"])
           and type(ctx["release_id"]) is int and focus.MIN_RELEASE<=ctx["release_id"]<=focus.MAX_RELEASE
           and ctx["last"]==_utc(ctx["published"]).astimezone(PT).date()
           and type(day) is date and ctx["first"]<=day<=ctx["last"] and day in ctx["batches"]
           and type(child) is str and child in focus.CHILDREN)
    scope=calendar.bound(db)
    _check(scope[:2]==(ctx["store_id"],ctx["sid"]))
    try:
        with db.transaction():
            items=_trail(db,ctx,scope,day,child)
    except (DatabaseError,ValueError,TypeError,KeyError,IndexError,ArithmeticError,AttributeError,RecursionError):
        return dict(status="unverified",items=[])
    return dict(status="ready" if items else "empty",items=items)
