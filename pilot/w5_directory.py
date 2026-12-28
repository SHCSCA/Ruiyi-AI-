"""Immutable scope versions come from the approved directory. Old sessions cannot expand it."""
from collections import defaultdict
from functools import lru_cache
from threading import Lock
from fastapi import HTTPException
from asin_profiles import Profile

_lock=Lock()
_rosters={}
CATEGORIES={"shower":"淋浴","faucet":"龙头","tub":"浴缸","unclassified":"未分类"}


def roster(db,store):
    head=db.execute("""SELECT sid,marketplace,scope_version FROM w5.publish_manifest
                       WHERE store_id=%s AND head""",(store,)).fetchone()
    if not head:
        raise RuntimeError("no approved store scope")
    cache_key=(db.info.host,db.info.port,db.info.dbname,store,*head)
    with _lock:
        cached=_rosters.get(cache_key)
    if cached is None:
        rows=tuple(db.execute("""SELECT parent_asin,child_asin FROM w5.sys_scope_rule
            WHERE store_id=%s AND sid=%s AND marketplace=%s AND scope_version=%s AND active
            ORDER BY parent_asin,child_asin""",(store,*head)))
        if not rows or len({c for _,c in rows})!=len(rows):
            raise RuntimeError("unverified family directory")
        with _lock:
            if len(_rosters)>=16:
                _rosters.clear()
            _rosters[cache_key]=rows
        cached=rows
    return head[2],cached


@lru_cache(maxsize=32)
def _mapping(rows):
    groups=defaultdict(set)
    for parent,child in rows:
        groups[parent].add(child)
    return {p:frozenset(children) for p,children in groups.items()}


def members(access,parent):
    if parent not in access.parents:
        return frozenset()
    return _mapping(access.roster).get(parent,frozenset())


def labels(db,ctx,access,q):
    if not access.parents:
        return {}
    category=q.get("category") or "ALL"
    if category!="ALL" and category not in CATEGORIES:
        raise HTTPException(422,"请检查商品品类。")
    rows={p:(label or "unclassified",rev) for p,label,rev in db.execute("""
      SELECT parent_asin,category,revision FROM w5.categories WHERE store_id=%s""",(ctx["store_id"],))}
    return {p:rows.get(p,("unclassified",0)) for p in sorted(access.parents)
            if (not q.get("parent_asin") or p==q["parent_asin"]) and
            (category=="ALL" or rows.get(p,("unclassified",0))[0]==category)}


def profiles(db,store,children):
    if not children:
        return {}
    return {c:(Profile(variant_role=role,target_acos=target,return_reserve_rate=reserve,rank_keywords=words),rev)
            for c,role,target,reserve,words,rev in db.execute("""SELECT child_asin,variant_role,target_acos,
                 return_reserve_rate,rank_keywords,revision FROM w5.profiles
                 WHERE store_id=%s AND child_asin=ANY(%s::text[])""",(store,sorted(children)))}
