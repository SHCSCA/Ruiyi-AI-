"""Per-receipt ad field observations. Published business facts are never rewritten."""
from __future__ import annotations

from collections import Counter, defaultdict
import json
from functools import lru_cache
import gzip
import hashlib
from pathlib import Path

import lx_contract as contract
from v6_metrics import InvalidEvidence
from v6_store import Page, canonical, digest, verify_page_rows

VERSION=contract.V3_VERSION
REVISION="ad-fields/1+"+contract.V3_SHA256
CHANNELS=("ods","sealed")
COUNTS=("value_rows","empty_rows","null_rows","zero_rows","occurrences","decoded")
TYPES={"boolean","integer","number","null","array","object","string"}


def require(ok,reason):
    if not ok:
        raise InvalidEvidence(reason)


def install(db):
    with db.transaction():
        db.execute("SELECT pg_advisory_xact_lock(hashtextextended('v6.ad_field_census',0))")
        from v6_store import register_dictionary
        register_dictionary(db,VERSION)
        db.execute(Path(__file__).with_suffix(".sql").read_text("utf8"))


def installed(db):
    return db.execute("SELECT to_regclass('v6.ad_field_census') IS NOT NULL").fetchone()==(True,)


@lru_cache(maxsize=66)
def specs(endpoint_id):
    return {f["path"]:f for f in contract.endpoint_contract(endpoint_id,VERSION)["fields"]}


class Profile:
    """A row with several elements in an array still counts as one row per path."""
    def __init__(self,endpoint_id):
        self.endpoint_id=endpoint_id
        self.known=specs(endpoint_id)
        self.encoded=contract.encoded_fields(endpoint_id,VERSION)
        self.types=defaultdict(set)
        self.numbers=defaultdict(Counter)
        self.rows=0
        self._seen={}
        self._zero=set()

    def _emit(self,path,value,decoded):
        # Unexpected keys may themselves be identifiers. Retain the complete source
        # in the private ODS and expose only a non-reversible reference for review.
        if path not in self.known:
            path="unknown_"+digest(path)
        typ=contract._type(value)
        require(typ in TYPES,"invalid_field_type")
        self.types[path].add(typ)
        count=self.numbers[path]
        count["occurrences"]+=1
        if decoded:
            count["decoded"]+=1
        if value is None:
            level=1
        elif isinstance(value,(str,list,dict)) and len(value)==0:
            level=2
        else:
            level=3
            if typ in {"integer","number"} and value==0:
                self._zero.add(path)
        if self._seen.get(path,0)<level:
            self._seen[path]=level

    @staticmethod
    def _flag(code,path,blocking,*args):
        if blocking:
            raise InvalidEvidence("non_auditable_field")

    def add(self,row):
        require(isinstance(row,dict),"invalid_ad_row")
        self._seen.clear()
        self._zero.clear()
        # Sealed negatives are flat and were checked during the authenticated
        # projection. Never emit values or use an unregistered key as a label.
        if self.endpoint_id==53 and row.keys()<=self.known.keys() and all(
                not isinstance(v,(dict,list)) for v in row.values()):
            for k,v in row.items():
                self._emit(k,v,False)
        else:
            contract.walk_row(row,self._emit,self._flag,encoded_keys=self.encoded)
        for path,level in self._seen.items():
            self.numbers[path][("", "null_rows","empty_rows","value_rows")[level]]+=1
        for path in self._zero:
            self.numbers[path]["zero_rows"]+=1
        self.rows+=1

    def result(self):
        return {path:{**{k:counter[k] for k in COUNTS},"types":sorted(self.types[path])}
                for path,counter in self.numbers.items()}


def _check_stats(endpoint_id,stats,rows):
    allowed=specs(endpoint_id)
    require(isinstance(stats,dict) and type(rows) is int and rows>0,"invalid_field_count")
    for path,stat in stats.items():
        require(path in allowed or (path.startswith("unknown_") and len(path)==72
                and all(c in "abcdef0123456789" for c in path[8:])),"unknown_field_label")
        require(isinstance(stat,dict) and set(stat)==set(COUNTS)|{"types"}
                and isinstance(stat["types"],list) and stat["types"] and set(stat["types"])<=TYPES
                and all(type(stat[k]) is int and stat[k]>=0 for k in COUNTS),"invalid_field_stats")
        seen=stat["value_rows"]+stat["null_rows"]+stat["empty_rows"]
        require(0<seen<=min(rows,stat["occurrences"]) and stat["zero_rows"]<=stat["value_rows"]
                and stat["decoded"]<=stat["occurrences"],"impossible_field_totals")


def _hash(store,sid,i,origin,batch,rows,stats):
    # Statistics contain integers and labels only. This is the same stable
    # serialization as canonical(), without encoding every leaf separately.
    return digest(json.dumps([store,sid,i,origin,batch,REVISION,VERSION,rows,stats],
                             sort_keys=True,separators=(",",":"),ensure_ascii=False,allow_nan=False))


def save(db,store,sid,origin,batch,profile,expected):
    i=profile.endpoint_id
    require(profile.rows==expected and expected>0 and origin in CHANNELS,"field_record_count_mismatch")
    stats=profile.result()
    _check_stats(i,stats,expected)
    key=(store,sid,i,origin,batch,REVISION)
    proof=_hash(store,sid,i,origin,batch,expected,stats)
    db.execute("""INSERT INTO v6.ad_field_census
               (store_id,sid,endpoint_id,origin,batch_id,revision,contract_version,row_count,stats,evidence_sha256)
               VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s::jsonb,%s)
               ON CONFLICT DO NOTHING""",(*key,VERSION,expected,canonical(stats),proof))
    record=db.execute("""SELECT row_count,contract_version,stats,evidence_sha256 FROM v6.ad_field_census
            WHERE store_id=%s AND sid=%s AND endpoint_id=%s AND origin=%s AND batch_id=%s AND revision=%s""",key).fetchone()
    require(record==(expected,VERSION,stats,proof) and canonical(record[2])==canonical(stats),
            "ad_field_readback_mismatch")


def capture(db,store,sid,endpoint,batch,pages,expected):
    """Called inside ingestion after original byte and nested-column readback."""
    if not installed(db):
        return
    spec=contract.endpoint_contract(endpoint,VERSION)
    profile=Profile(spec["id"])
    for page in pages:
        for row in page.data:
            profile.add(row)
    save(db,store,sid,"ods",batch,profile,expected)


def sealed_batches(db,ctx):
    # Only the immutable negative index seal is eligible. Do not combine an
    # incompletely retrieved campaign roster with the complete-response ledger.
    return db.execute("""SELECT batch_id,received_rows FROM v6.negative_coverage
        WHERE store_id=%s AND sid=%s AND state='checked' AND received_rows>0
          AND verified_at<=%s AND first_received_at<=received_at AND received_at<=verified_at
        ORDER BY received_at DESC,batch_id""",(ctx["store_id"],ctx["sid"],ctx["published"])).fetchall()


def _native_rows(db,batch,expected_pages):
    stream=db.execute("""SELECT page_no,request,row_count,body_sha256,body_gzip,gzip_sha256,observed_at
        FROM v6.ods_response WHERE batch_id=%s ORDER BY page_no""",(batch,))
    seen=0
    for no,q,n,sha,zipped,sha_zipped,stamp in stream:
        require(no==seen+1 and hashlib.sha256(zipped).digest()==sha_zipped,"invalid_census_page")
        page=Page.parse(dict(sha256=sha,request=q,records=n,observed=stamp),gzip.decompress(zipped))
        require(not page.extracted,"original_ad_page_required")
        verify_page_rows(db,batch,no,page,n)
        yield from page.data
        seen+=1
    require(seen==expected_pages,"missing_census_pages")


def rebuild(db,ctx,*,sealed=True,only=None,verify_existing=False,progress=None):
    """One transaction per immutable receipt. An interrupted job resumes at the next unverified batch."""
    from v6_interface_coverage import all_eligible
    if sealed:
        from v6_bulk_fields import iter_sealed_rows
    store,sid=ctx["store_id"],ctx["sid"]
    require(installed(db),"missing_field_inventory")
    plan=[(i,"ods",bid,n,pages) for i,bid,n,pages in all_eligible(db,ctx)]
    if sealed:
        plan.extend((53,"sealed",bid,n,None) for bid,n in sealed_batches(db,ctx))
    done=Counter()
    for i,origin,bid,n,pages in plan:
        if only and i not in only:
            continue
        with db.transaction():
            db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
            db.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))",("ad-fields:"+bid,))
            old=db.execute("""SELECT row_count,stats,evidence_sha256 FROM v6.ad_field_census
                WHERE store_id=%s AND sid=%s AND endpoint_id=%s AND origin=%s AND batch_id=%s
                AND revision=%s AND contract_version=%s""",(store,sid,i,origin,bid,REVISION,VERSION)).fetchone()
            if old:
                _check_stats(i,old[1],old[0])
                require(old[0]==n and old[2]==_hash(store,sid,i,origin,bid,n,old[1]),"ad_field_readback_mismatch")
            if not old or verify_existing:
                profile=Profile(i)
                source=(_native_rows(db,bid,pages) if origin=="ods" else iter_sealed_rows(db,store,sid,bid,n))
                for row in source:
                    profile.add(row)
                save(db,store,sid,origin,bid,profile,n)
                done["reviewed"]+=1
            else:
                done["reused"]+=1
            done[origin+"_rows"]+=n
            done[origin+"_batches"]+=1
        if progress:
            progress(dict(done))
    return dict(done)


def aggregate(endpoint_id, expected, saved, *, details=False):
    """Aggregate per field, never add ordinary receipts to separately sealed shards."""
    totals=defaultdict(Counter)
    formats=defaultdict(set)
    latest=None
    samples=0
    unexpected=set()
    for bid,n in expected.items():
        if bid not in saved:
            continue
        rows,stats,stamp=saved[bid]
        require(rows==n,"field_inventory_scope_mismatch")
        _check_stats(endpoint_id,stats,rows)
        samples+=rows
        latest=max(stamp,latest) if latest is not None else stamp
        for path,z in stats.items():
            if path.startswith("unknown_"):
                unexpected.add(path)
                continue
            formats[path].update(z["types"])
            for k in COUNTS:
                totals[path][k]+=z[k]
    labels=Counter()
    fields=[]
    for path,f in specs(endpoint_id).items():
        z=totals[path]
        seen=z["value_rows"]+z["empty_rows"]+z["null_rows"]
        types=sorted(formats[path])
        # Optional fields may have no nullability declaration. A null already
        # present in the signed type list is then an observed type, not drift.
        drift=bool(set(types)-set(f["types"])) or ("null" in types and f["nullable"] is False)
        state=("pending" if not samples else "unseen" if not seen else "valued" if z["value_rows"]
               else "empty" if z["empty_rows"] else "null")
        labels[state]+=1
        if drift:
            labels["type_review"]+=1
        if details:
            fields.append(dict(path=path,status=state,types=types,type_review=drift,
                               present=seen,absent=samples-seen,**{k:z[k] for k in COUNTS}))
    n=sum(expected.values())
    return dict(batches=len(expected),reviewed_batches=sum(b in saved for b in expected),
                expected_rows=n,reviewed_rows=samples,reviewed_at=latest,
                state="no_receipts" if not n else "pending" if not samples else "partial" if samples<n else "checked",
                counts={k:labels[k] for k in ("valued","empty","null","unseen","pending","type_review")},
                extra_paths=len(unexpected),fields=fields if details else None)


def attach(db,ctx,result,endpoint_id=None):
    """The review may be newer than the selected release. Its input receipts may not be."""
    from v6_interface_coverage import all_eligible,eligible_batches
    ready,bulk,indexed=db.execute("""SELECT to_regclass('v6.ad_field_census') IS NOT NULL,
            to_regclass('v6.bulk_batch') IS NOT NULL,to_regclass('v6.negative_coverage') IS NOT NULL""").fetchone()
    result.update(field_inventory_available=ready,progress_available=bulk,field_revision=REVISION)
    if not ready:
        return
    plans=defaultdict(dict)
    if endpoint_id is None:
        native=all_eligible(db,ctx)
    else:
        native=((endpoint_id,*row) for row in eligible_batches(db,ctx,endpoint_id))
    for i,bid,rows,pages in native:
        plans[i,"ods"][bid]=rows
    if indexed and any(item["id"]==53 and item["contract_verified"] for item in result["items"]):
        plans[53,"sealed"]=dict(sealed_batches(db,ctx))
    saved=defaultdict(dict)
    keys=[bid for group in plans.values() for bid in group]
    if keys:
        records=db.execute("""SELECT endpoint_id,origin,batch_id,row_count,stats,evidence_sha256,reviewed_at
             FROM v6.ad_field_census WHERE store_id=%s AND sid=%s AND revision=%s
               AND contract_version=%s AND batch_id=ANY(%s)""",
             (ctx["store_id"],ctx["sid"],REVISION,VERSION,keys))
        for i,origin,bid,n,stats,proof,stamp in records:
            if bid not in plans[i,origin]:
                continue
            require(_hash(ctx["store_id"],ctx["sid"],i,origin,bid,n,stats)==proof,"ad_field_digest_mismatch")
            saved[i,origin][bid]=(n,stats,stamp)
    for item in result["items"]:
        i=item["id"]
        require(len(plans[i,"ods"])==item["observed"],"field_inventory_count_mismatch")
        item["field_evidence"]=aggregate(i,plans[i,"ods"],saved[i,"ods"],details=i==endpoint_id)
        if i==53 and indexed:
            item["shard_evidence"]=aggregate(i,plans[i,"sealed"],saved[i,"sealed"],details=i==endpoint_id)


def main(argv=None):
    import argparse
    from v6_context import current
    from v6_store import connect
    parser=argparse.ArgumentParser(description=__doc__,allow_abbrev=False)
    parser.add_argument("action",choices=("install","review"))
    parser.add_argument("--release-id",type=int)
    parser.add_argument("--only",type=int,choices=range(1,67))
    parser.add_argument("--verify-existing",action="store_true")
    args=parser.parse_args(argv)
    with connect() as db:
        require(db.info.dbname.startswith("test_") or db.info.dbname.endswith("_test"),"isolated_pg_required")
        if args.action=="install":
            install(db)
            return 0
        require(args.release_id and args.release_id>0,"pinned_release_required")
        ctx=current(db,release_id=args.release_id)
        require(ctx["stage"]=="preview","preview_only")
        summary=rebuild(db,ctx,only={args.only} if args.only else None,verify_existing=args.verify_existing)
        print(canonical(dict(release_id=args.release_id,**summary)))
        return 0


if __name__=="__main__":
    try:
        raise SystemExit(main())
    except Exception as exc:
        print(canonical({"state":"unavailable","error_class":type(exc).__name__}))
        raise SystemExit(2)
