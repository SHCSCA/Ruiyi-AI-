"""Small process-local cache of release facts, never HTTP responses or editable data."""
from collections import OrderedDict
from concurrent.futures import Future
from copy import deepcopy
from hashlib import sha256
from threading import Lock
from time import monotonic
import os
import sys

from v6_deployment import DATABASE, DEPLOYMENT, ENV, STORE


def _size(obj):
    # Count shared subobjects repeatedly to err on the side of early eviction.
    total = sys.getsizeof(obj)
    if isinstance(obj, dict):
        total += sum(_size(k)+_size(v) for k,v in obj.items())
    elif isinstance(obj, (tuple, list)):
        total += sum(_size(v) for v in obj)
    return total


class PageCache:
    def __init__(self, budget=16*1024*1024, count=96, ttl=180):
        self.budget, self.count, self.ttl = budget, count, ttl
        self.lock = Lock()
        self.values = OrderedDict()
        self.pending = {}
        self.bytes = 0

    def read(self,key,load):
        with self.lock:
            now = monotonic()
            stored = self.values.get(key)
            if stored and stored[0] <= now:
                self.bytes -= self.values.pop(key)[1]
                stored = None
            if stored:
                self.values.move_to_end(key)
            else:
                task = self.pending.get(key)
                owner = task is None
                if owner:
                    self.pending[key] = task = Future()
        if stored:
            return deepcopy(stored[2]), True
        if not owner:
            return deepcopy(task.result()), True
        try:
            result = load()
            size = _size(result)+_size(key)
            if size <= self.budget:
                with self.lock:
                    while self.values and (self.bytes+size>self.budget or len(self.values)>=self.count):
                        self.bytes -= self.values.popitem(last=False)[1][1]
                    self.values[key] = (monotonic()+self.ttl,size,result)
                    self.bytes += size
            task.set_result(result)
            return deepcopy(result), False
        except BaseException as error:
            if not task.done():
                task.set_exception(error)
            raise
        finally:
            with self.lock:
                self.pending.pop(key,None)


pages = PageCache()
reports = PageCache(count=64,budget=16*1024*1024,ttl=120)


def _eligible(db,store,stage):
    if os.environ.get("RUIYI_V6_PC_FAST")!="1" or os.environ.get(ENV)!=DEPLOYMENT:
        return False
    from v6_read import _READ_CONNECTION
    return (stage=="preview" and store.lower()==STORE and _READ_CONNECTION.get() is db
            and db.info.dbname==DATABASE and db.info.user=="ruiyi_pc_app")


def ownership(db,ctx,earliest,first,last,load):
    """Serve only source intervals, never the user's selected scope or rendered cards."""
    if not _eligible(db,ctx["store_id"],ctx["stage"]):
        return load()
    from v6_metrics import InvalidEvidence
    selected=tuple(sorted((day,bid) for day,bid in ctx["batches"].items() if earliest<=day<=last))
    ids=[bid for _,bid in selected]
    if len(ids)!=(last-earliest).days+1 or len(set(ids))!=len(ids):
        raise InvalidEvidence("release_day_gap")
    # Every lookup reads the current MVCC version of the complete category
    # mapping, including deleted and newly assigned parents. The day list
    # includes prior-only parents required by the comparison window.
    source=db.execute("""
        SELECT 0,b.batch_id,b.xmin::text,b.received_rows::text,b.expected_rows::text
        FROM v6.sys_batch b WHERE b.store_id=%s AND b.scope_id=%s AND b.batch_id=ANY(%s::text[])
          AND b.state='checked' AND b.verified_at IS NOT NULL AND b.received_rows=b.expected_rows
        UNION ALL
        SELECT 1,parent_asin,xmin::text,revision::text,category::text
        FROM v6.dim_parent_categories WHERE store_id=%s
        ORDER BY 1,2""",(ctx["store_id"],ctx["scope_id"],ids,ctx["store_id"])).fetchall()
    if sorted(row[1] for row in source if row[0]==0)!=sorted(ids):
        raise InvalidEvidence("invalid_release_batch")
    key=("ownership/1",db.info.host,db.info.port,db.info.dbname,db.info.user,ctx["store_id"],
         ctx["sid"],ctx["scope_id"],ctx["stage"],ctx["release_id"],earliest,first,last,selected,tuple(source))
    return reports.read(key,load)[0]


def aggregate_rows(db,release,filters,grain,load):
    """Memoize immutable SQL aggregates only, not references, controls or ratios."""
    if (not _eligible(db,release.store,release.meta["stage"]) or filters.skus or
            filters.category not in (None,"ALL") or filters.children or filters.parents or
            filters.unassigned or filters.include_unassigned):
        return load()
    from v6_acceleration import Binding
    binding=Binding.from_release(release,"parent",None)
    revision=binding.revision(db)
    key=("aggregation/1",db.info.host,db.info.port,db.info.dbname,db.info.user,
         binding.key,revision,filters,grain)
    return reports.read(key,load)[0]


def cached_page(db, release, filters, level, page, size, search, sort, descending, reference, limits, load):
    # The caller has already pinned and checked each day in a read-only snapshot.
    # Category-filtered queries depend on current bindings. Other queries rejoin
    # the latest categories, rules, profiles and ownership spans after this step.
    narrow = len(filters.parents) + len(filters.children) == 1
    if (os.environ.get(ENV)!=DEPLOYMENT or release.meta["stage"]!='preview'
            or release.store.lower()!=STORE or db.info.dbname!=DATABASE or db.info.user!='ruiyi_pc_app'
            or filters.category not in (None,"ALL") or filters.skus or (size>100 and not narrow)
            or not isinstance(search,str) or len(search)>160 or not isinstance(sort,str)):
        return load(), False
    from v6_acceleration import Binding
    binding = Binding.from_release(release,level,reference)
    # An old release_id alone is not a cache identity. Check the source state,
    # transaction versions and all batch IDs on every reuse, including controls.
    revision = binding.revision(db)
    key = (db.info.host, db.info.port, db.info.dbname, db.info.user, binding.key, revision,
           filters, page, size, sha256(search.encode()).digest(), sort, descending,
           tuple(sorted((limits or {}).items())))
    return pages.read(key,load)
