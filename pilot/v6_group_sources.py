"""Ephemeral union for a product request. Never add a group to account coverage."""
from collections import Counter,defaultdict
from types import SimpleNamespace

import v6_focus as focus
import v6_group_archive as archive
from v6_group_rollup import FIELDS
from v6_release import manifest_hash, require
from v6_store import canonical,digest


def enabled(ctx):
    return (focus.independent() and ctx.get("release_kind")=="focus"
            and ctx.get("stage")=="preview" and bool(ctx.get("manifest_sha256")))


def _verified(ctx):
    require(enabled(ctx) and ctx["manifest_sha256"]==manifest_hash(ctx["stage"],ctx["store_id"],
            ctx["scope_id"],ctx["batches"]),"invalid_group_archive_version")


def extend(db,ctx,profile,dates,opts,links,refs,supplemental,*,through=None):
    """An authenticated group-day never grants access to a whole campaign."""
    if not enabled(ctx) or not (opts.parent_asin or opts.child_asin):
        return {}
    _verified(ctx)
    missing={d for d in dates if refs[d].state=="missing" and refs[d].reason!="empty_profile_unproven"
             and d not in supplemental and d<=ctx["closed_through"]}
    if not missing:
        return {}
    require(archive._scope(db,ctx)[2]==profile,"invalid_group_archive_binding")
    records=archive._read(db,ctx,archive.ROSTER,missing,opts.campaign_id,opts.ad_group_id,
                          **archive._cutoff(through))
    if not records:
        return {}
    # Make the final projection only after validating every sibling in each
    # original roster. A shared group remains shared even for a single child.
    from v6_mcp_product_routes import _members
    found=[k[0] for k in records]
    permitted,_=_members(db,ctx,opts,min(found),max(found))
    added={}
    for k,record in records.items():
        d,c,g=k
        seen={i[4] for i in record.rows}
        targets={i[4] for i in record.rows if (d,i[4]) in permitted and any(n is not None and n>0 for n in i[9:12])}
        require(k not in links and seen and seen<=focus.CHILDREN and d in missing,
                "group_archive_overlap")
        if targets:
            links[k]=(sorted(seen),sorted(targets))
            added[k]=record
    return added


def choose(db,ctx,links,selected,*,through=None):
    """Presence of a sealed account day wins, including a confirmed empty day."""
    if not enabled(ctx) or not links:
        return {}
    _verified(ctx)
    gaps={k for k in links if k[0] not in selected and k[0]<=ctx["closed_through"]}
    if not gaps:
        return {}
    campaigns={k[1] for k in gaps}
    groups={k[2] for k in gaps}
    records=archive._read(db,ctx,archive.WORDS,{k[0] for k in gaps},
                          next(iter(campaigns)) if len(campaigns)==1 else None,
                          next(iter(groups)) if len(groups)==1 else None,permitted=gaps,
                          **archive._cutoff(through))
    require(records.keys()<=gaps,"unapproved_group_term_source")
    return records


def empty_words(record):
    """Only a replayed, one-page receipt can attest an empty group query."""
    require(isinstance(record,archive.Record) and len(record.pages)==len(record.ids)>0,
            "invalid_group_term_receipt")
    if record.pages[0][3]:
        return False
    require(len(record.pages)==1 and record.pages[0][3]==[] and record.totals==dict.fromkeys(FIELDS),
            "invalid_empty_group_receipt")
    return True


def combine(db,ctx,products,selected,*,through=None):
    """Group-only day keys exist for this query only, never as physical rows."""
    products.pop("group_words",None)
    products.pop("group_rows",None)
    extra=choose(db,ctx,products["links"],selected,**archive._cutoff(through))
    if not extra:
        return selected
    grouped=defaultdict(list)
    for k,record in sorted(extra.items()):
        grouped[k[0]].append((k[1:],record))
    result=dict(selected)
    used={s[0] for s in selected.values()}
    rows=[]
    for d,pack in sorted(grouped.items()):
        trace=[(pair,r.ids) for pair,r in pack]
        token=digest(canonical(["group-term-day/1",ctx["scope_id"],ctx["batches"][d],str(d),trace]))
        require(token not in used and d not in selected,"duplicate_group_term_source")
        used.add(token)
        count=0
        for (c,g),record in pack:
            if empty_words(record):
                continue
            for row in record.rows:
                require(row[:2]==(ctx["store_id"],"") and row[4:6]==("SP",c) and row[7]==g,
                        "invalid_group_term_projection")
                rows.append((row[0],token,*row[2:]))
                count+=1
        # Include empty originals in both the pin and the clock. They add no
        # synthetic term row, attributed money or campaign authorization.
        result[d]=(token,digest(canonical(trace)),max(r.seen for _,r in pack),count,"ready" if count else "empty")
    products["group_words"]=extra
    products["group_rows"]=rows
    return dict(sorted(result.items()))


def signature(entries):
    return [[str(d),c,g,r.ids] for (d,c,g),r in sorted(entries.items())]


def calendar(products,selected):
    roster=products.get("group_roster",{})
    words=products.get("group_words",{})
    stamps={}
    for (d,_,_),original in roster.items():
        stamps[d]=max(stamps.get(d,original.seen),original.seen)
    received=Counter(k[0] for k in words)
    empty={k for k,record in words.items() if empty_words(record)}
    empty_counts=Counter(k[0] for k in empty)
    requested=Counter(k[0] for k in products["links"])
    counts={}
    for d in set(stamps)|received.keys():
        n=requested[d]
        known=received[d] if d in received else (n if d in selected else 0)
        require(0<=known<=n and n>0,"invalid_group_term_coverage")
        if d in received:
            empty_day=empty_counts[d]==known
            require(d in selected and (selected[d][3]==0 if empty_day else selected[d][3]>0)
                    and selected[d][4]==("empty" if empty_day else "ready"),"invalid_group_term_coverage")
        counts[d]=(n,known)
    return SimpleNamespace(roster=stamps,words=set(received),counts=counts,empty=empty,
                           empty_counts=empty_counts)
