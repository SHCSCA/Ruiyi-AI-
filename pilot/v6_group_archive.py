"""Immutable exact-group receipts for the single-store historical pilot.

No account capture or aggregate table is written. A complete roster is
validated independently of the child query. It grants no campaign access.
"""
from collections import defaultdict
from datetime import date,datetime,timezone
from dataclasses import dataclass
import re
import zlib

import v6_focus as focus
import v6_focus_ad_lineage as lineage
import v6_focus_sp_receipt as child_receipts
import v6_group_roster as roster
import v6_group_words as words
from v6_lingxing_pg import bound,receipt
from v6_lingxing_read import AD_PRODUCT,TERM
from v6_release import require
from v6_store import canonical,digest

ROSTER="focus_group_roster_v1"
WORDS="focus_group_words_v1"
_ORIGIN="lingxing-mcp"
_TOOL={ROSTER:AD_PRODUCT,WORDS:TERM}
_ID=re.compile("[1-9][0-9]{0,30}")
_MAX=16*1024**2


@dataclass(frozen=True)
class Record:
    pages: list
    totals: dict
    ids: tuple

    @property
    def seen(self):
        return self.pages[-1][0]

    @property
    def rows(self):
        return [row for page in self.pages for row in page[3]]


def _valid(ok):
    require(ok,"invalid_group_archive")


def _scope(db,ctx):
    scope=bound(db)
    _valid(focus.independent() and ctx.get("release_kind")=="focus" and ctx["stage"]=="preview"
           and scope[:2]==(ctx["store_id"],ctx["sid"]) and scope[0].lower()=="gotonovo-us"
           and focus.data_scope(scope[1])==ctx["scope_id"])
    return scope


def _stamp(at):
    _valid(isinstance(at,datetime) and at.utcoffset() is not None)
    return at.astimezone(timezone.utc).isoformat()


def _meta(scope,kind,key,batch,base,parents,pages):
    d,c,g=key
    full=digest(canonical([kind,focus.SCOPE,*scope,str(d),c,g,batch,base,parents,
        [(_stamp(at),req,digest(raw)) for at,req,raw,_ in pages]]))
    return [dict(kind=kind,scope=focus.SCOPE,day=str(d),campaign=c,group=g,batch=batch,
                 seed=base,children=parents,request=req,manifest=full,page=idx,pages=len(pages),
                 original_sha=digest(raw),encoding="seed-deflate" if kind==ROSTER else "raw")
            for idx,(_,req,raw,_) in enumerate(pages,1)]


def _pack(raw,dictionary):
    if not dictionary:
        return raw
    compressor=zlib.compressobj(6,zdict=dictionary)
    return compressor.compress(raw)+compressor.flush()


def _unpack(content,dictionary):
    if not dictionary:
        return content
    try:
        reader=zlib.decompressobj(zdict=dictionary)
        raw=reader.decompress(content,_MAX+1)
        _valid(len(raw)<=_MAX and reader.eof and not reader.unused_data and not reader.unconsumed_tail)
        return raw
    except zlib.error:
        _valid(False)


def seeds(pages,cid,gid):
    return [r for _,_,_,items in pages for r in items if r[1:3]==(cid,gid)]


def _dictionary(pages):
    # Reuse bytes of the already stored SP child receipt. The group page can
    # be reconstructed exactly, without persisting the same ad fields twice.
    return b"".join(p[2][-32768:] for p in pages)[-32768:]


def persist(db,ctx,kind,key,pages,child=None):
    scope=_scope(db,ctx)
    day,cid,gid=key
    _valid(kind in _TOOL and _ID.fullmatch(cid) and _ID.fullmatch(gid)
           and ctx["first"]<=day<=ctx["closed_through"] and pages)
    base=None
    dictionary=None
    if kind==ROSTER:
        _valid(child is not None)
        seed,payload=child
        _valid(seed in focus.CHILDREN and payload[2])
        base=dict(child=seed,ids=list(payload[2]))
        dictionary=_dictionary(payload[0])
        _valid(dictionary)
    children=sorted({x[4] for _,_,_,items in pages for x in items}) if kind==ROSTER else []
    _valid(kind==WORDS or children and set(children)<=focus.CHILDREN)
    metas=_meta(scope,kind,key,ctx["batches"][day],base,children,pages)
    ids=[]
    for (at,_,raw,_),attrs in zip(pages,metas,strict=True):
        rid,created=receipt(db,scope[0],_ORIGIN,_TOOL[kind],at,_pack(raw,dictionary),attrs)
        _valid(created)
        ids.append(rid)
    return tuple(ids)


def _cutoff(through):
    """Pass a PG instant only when requested; preserve unpinned reader calls."""
    if through is None:
        return {}
    _valid(isinstance(through,datetime) and through.utcoffset() is not None)
    return {"through":through.astimezone(timezone.utc)}


def _entries(db,ctx,kind,dates,cid=None,gid=None,*,permitted=None,through=None):
    cutoff=_cutoff(through)
    scope=_scope(db,ctx)
    if not dates:
        return {}
    _valid(kind in _TOOL and all(type(d) is date and d in ctx["batches"] for d in dates))
    clauses=""
    args=[scope[0],_ORIGIN,_TOOL[kind],kind,list(map(str,dates))]
    if permitted is not None:
        if not permitted:
            return {}
        keys=sorted(permitted)
        clauses+=""" AND (attrs->>'day',attrs->>'campaign',attrs->>'group') IN
                      (SELECT * FROM unnest(%s::text[],%s::text[],%s::text[]))"""
        args.extend([[str(v) for v in values] for values in zip(*keys,strict=True)])
    for k,v in (("campaign",cid),("group",gid)):
        if v is not None:
            _valid(_ID.fullmatch(v))
            clauses+=f" AND attrs->>'{k}'=%s"
            args.append(v)
    if cutoff:
        # The receipt's upstream clock can precede the insert by minutes.
        # Exclude the entire page set if any page was inserted after the
        # boundary. A paired roster and words written in one transaction
        # must cross together; an earlier standalone roster stays visible.
        clauses+="""
          AND NOT EXISTS (
            SELECT FROM lx_source.receipt later
            WHERE later.store_id=src.store_id AND later.origin=src.origin
              AND later.attrs->>'day'=src.attrs->>'day'
              AND later.attrs->>'campaign'=src.attrs->>'campaign'
              AND later.attrs->>'group'=src.attrs->>'group'
              AND later.received_at>%s
              AND ((later.object_name=src.object_name AND later.attrs->>'kind'=src.attrs->>'kind'
                    AND later.attrs->>'manifest'=src.attrs->>'manifest')
                   OR (later.xmin=src.xmin AND later.attrs->>'kind' IN (%s,%s)))
          )"""
        args.extend((cutoff["through"],ROSTER,WORDS))
    headers=db.execute("""SELECT receipt_id,acquired_at,byte_sha256,attrs,content,
                       acquired_at<=received_at AND received_at<=statement_timestamp()
             FROM lx_source.receipt src WHERE store_id=%s AND origin=%s AND object_name=%s
               AND attrs->>'kind'=%s AND attrs->>'day'=ANY(%s::text[])"""+clauses,tuple(args))
    grouped=defaultdict(dict)
    for rid,at,sha,attrs,content,timely in headers:
        d=date.fromisoformat(attrs["day"])
        c,g=attrs["campaign"],attrs["group"]
        key=d,c,g
        n=attrs["page"]
        _valid(timely is True and d in dates and _ID.fullmatch(c) and _ID.fullmatch(g)
               and (not cid or c==cid) and (not gid or g==gid) and isinstance(attrs.get("batch"),str)
               and type(n) is int and 1<=n<=40 and n not in grouped[key]
               and digest(content)==sha and digest(canonical([scope[0],_ORIGIN,_TOOL[kind],sha,attrs]))==rid)
        grouped[key][n]=(rid,at,attrs,content)
    revisions=set()
    for (day,_,_),parts in grouped.items():
        _valid(1 in parts)
        original=parts[1][2]["batch"]
        _valid(all(part[2]["batch"]==original for part in parts.values()))
        batch=ctx["batches"][day]
        if original!=batch:
            revisions.add((day,original,batch))
    lineage.controls(db,ctx,scope,revisions)
    return {k:[v[n] for n in sorted(v)] for k,v in grouped.items()}


def _read(db,ctx,kind,dates,cid=None,gid=None,*,permitted=None,through=None):
    cutoff=_cutoff(through)
    if not dates:
        return {}
    scope=_scope(db,ctx)
    entries=_entries(db,ctx,kind,dates,cid,gid,permitted=permitted,**cutoff)
    if permitted is not None:
        entries={k:v for k,v in entries.items() if k in permitted}
    if not entries:
        return {}
    controls={}
    if kind==ROSTER:
        from v6_mcp_product_routes import _members
        from v6_campaigns import Options
        these=[k[0] for k in entries]
        members,prices=_members(db,ctx,Options(ad_type="SP"),min(these),max(these))
        targets={}
        reviewed={d for (d,_,_),parts in entries.items() if parts[0][2]["batch"]!=ctx["batches"][d]}
        for (d,_,_),parts in entries.items():
            seed=parts[0][2]["seed"]["child"]
            parent=members.get((d,seed))
            _valid(seed in focus.members(parent))
            batch,_,cost=prices[d,seed]
            _valid(batch==ctx["batches"][d] and cost is not None and
                   (cost>0 or d in reviewed and cost==0))
            targets[d,seed]=(parent,batch,cost)
        required=set(targets)
        # Validate later child receipts against the original complete roster
        # as well. A previously unseen ad must never authorize a second ASIN.
        for key in prices:
            if key[0] in dates and prices[key][2] is not None and (
                    prices[key][2]>0 or key[0] in reviewed and prices[key][2]==0):
                targets[key]=(members[key],prices[key][0],prices[key][2])
        # A display cutoff cannot hide later evidence against group ownership.
        # Even if a revised control is now zero, a seed needs a verified
        # positive control from its own original, as enforced by SP replay.
        controls=child_receipts._read(db,scope,targets,ctx=ctx)
        _valid(required<=controls.keys())
        by_group=defaultdict(list)
        for (seed_day,_),(seed_pages,_,_) in controls.items():
            for _,_,_,original in seed_pages:
                for row in original:
                    if (seed_day,row[1],row[2]) in entries:
                        by_group[seed_day,row[1],row[2]].append(row)
    out={}
    for (d,c,g),parts in entries.items():
        seed_meta=None
        dictionary=None
        if kind==ROSTER:
            seed=parts[0][2]["seed"]["child"]
            prior,_,prior_ids=controls[d,seed]
            seed_meta=dict(child=seed,ids=list(prior_ids))
            dictionary=_dictionary(prior)
            _valid(dictionary)
        packets=[(at,a["request"],_unpack(content,dictionary)) for _,at,a,content in parts]
        if kind==ROSTER:
            witness=seeds(prior,c,g)
            _valid(any(r[10]>0 for r in witness))
            pages,header=roster.replay(scope,d,packets,c,g,by_group[d,c,g])
            children=sorted({r[4] for _,_,_,items in pages for r in items})
            _valid(children and all(s in focus.members(members.get((d,s))) for s in children))
        else:
            pages,header=words.replay(scope,d,packets,c,g)
            children=[]
        meta=_meta(scope,kind,(d,c,g),parts[0][2]["batch"],seed_meta,children,pages)
        _valid(canonical(meta)==canonical([r[2] for r in parts]))
        out[d,c,g]=Record(pages,header,tuple(r[0] for r in parts))
    return out
