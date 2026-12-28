"""Append only verified SP #53 archives and intraday originals to the bound US deployment.

Both callers supply idle local PG connections. There is no connection discovery,
publication, credential, acquisition, or job management in this module.
"""
from __future__ import annotations

from collections import Counter
from contextlib import contextmanager
from dataclasses import dataclass
from decimal import Decimal
import gzip
import hashlib
import re
from types import SimpleNamespace

from lx_collect_routes import PATHS
import v6_ad_field_census as fields
import v6_bulk as bulk
from v6_bulk_fields import iter_sealed_rows, _same
from v6_context import binding
from v6_deployment import DATABASE, STORE
from v6_metrics import EXTRAS, PT, PERFORMANCE, InvalidEvidence, instant, validate_product
from v6_negative_search import read_engine
import v6_pg_history_copy as history
from v6_preview_replay import _pages
from v6_release import require
from v6_restore import check_negative_guard, check_search_guard
from v6_store import CONTRACT, PRODUCT_FIELDS, canonical, digest, product_payload_matches

SOURCE=("ruiyi_warehouse_test",55471,"/run/ruiyi-xiyou-postgres")
TARGET=(DATABASE,5432,"/tmp")
_ORDER={
    "bulk_batch":"batch_id",
    "bulk_page":"batch_id,page_no",
    "negative_index":'batch_id,page_no,profile_id COLLATE "C",campaign_id COLLATE "C",ad_group_id COLLATE "C" NULLS FIRST',
    "negative_seal":"batch_id",
}
_HEX=re.compile("[0-9a-f]{64}")


def _connections(src,dst):
    for conn,expected in ((src,SOURCE),(dst,TARGET)):
        info=conn.info
        require((info.dbname,info.port,info.host)==expected and info.transaction_status==0
                and info.server_version//10000==18
                and info.encoding.upper().replace("-","")=="UTF8","invalid_delta_connection")


@contextmanager
def _read(db):
    with db.transaction():
        db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        db.execute("SET LOCAL TIME ZONE 'UTC'")
        yield


def _identity(db,expected):
    name,port,_=expected
    row=db.execute("""SELECT current_database(),current_setting('port')::int,
                  inet_server_addr() IS NULL AND inet_server_port() IS NULL AND inet_client_addr() IS NULL,
                  current_user, current_setting('transaction_read_only')='on',
                  (SELECT count(*)=1 FROM v6.dim_stores),
                  NOT EXISTS (SELECT FROM v6.sys_release_proof WHERE stage IS DISTINCT FROM 'preview'),
                  current_setting('session_replication_role')='origin',
                  d.store_id,d.sid,v.sha256
             FROM v6.dim_stores d CROSS JOIN v6.sys_schema_version v
             WHERE d.status=1 AND d.country_code='US' AND d.marketplace='US'
              AND d.timezone='America/Los_Angeles' AND d.currency_code='USD'
              AND lower(d.store_id)='gotonovo-us' AND d.sid>0 AND v.version=1""").fetchone()
    require(row and row[:3]==(name,port,True) and row[5:8]==(True,True,True)
            and row[8].lower()==STORE and _HEX.fullmatch(row[10]),"invalid_delta_database")
    if expected==SOURCE:
        require(row[4] is True,"delta_source_not_readonly")
    else:
        require(row[3]==DATABASE,"wrong_delta_role")
        ctx=binding(db)
        require(ctx["stage"]=="preview" and (ctx["store_id"],ctx["sid"])==row[8:10],
                "delta_deployment_changed")
    return row[8:]


def _layout(db):
    columns=history._schema(db)
    rows=db.execute("""SELECT c.relname,a.attname,a.atttypid,a.atttypmod,a.attnotnull,
            t.typnamespace='pg_catalog'::regnamespace AND a.attgenerated=''
            AND a.attidentity='' AND NOT c.relrowsecurity
        FROM pg_class c JOIN pg_attribute a ON c.oid=a.attrelid
        JOIN pg_type t ON t.oid=a.atttypid
        WHERE c.relnamespace='v6'::regnamespace AND c.relname=ANY(%s::text[])
           AND c.relkind='r' AND a.attnum>0 AND NOT a.attisdropped
        ORDER BY c.relname COLLATE "C",a.attnum""",(list(_ORDER),)).fetchall()
    require(set(r[0] for r in rows)==set(_ORDER) and
            all(r[-1] and history._IDENT.fullmatch(r[1]) for r in rows),"invalid_delta_layout")
    return columns+rows


def _target_guards(dst):
    check_negative_guard(dst)
    check_search_guard(dst)
    require(read_engine(dst),"missing_delta_search_trigger")


@dataclass(frozen=True)
class Entry:
    meta: dict
    verified: object
    seal: dict | None
    sealed: object


def _bulk(db,ctx,*,source=False):
    rows=db.execute("""SELECT b.batch_id,to_jsonb(b)-'verified_at',b.verified_at,
                CASE WHEN s.batch_id IS NOT NULL THEN to_jsonb(s)-'verified_at' END,s.verified_at,
                p.n,p.last,p.total,p.through,p.lo,p.hi,
                b.verified_at<=statement_timestamp(),s.verified_at<=statement_timestamp(),
                EXISTS(SELECT FROM v6.negative_index i WHERE i.batch_id=b.batch_id)
        FROM v6.bulk_batch b LEFT JOIN v6.negative_seal s USING(batch_id)
        CROSS JOIN LATERAL (
            SELECT count(*) n,max(page_no) AS last,sum(row_count) AS total,max(through_count) AS through,
                   min(observed_at) lo,max(observed_at) hi FROM v6.bulk_page p WHERE p.batch_id=b.batch_id
        ) p ORDER BY b.batch_id""")
    out={}
    for bid,meta,verified,seal,sealed,n,last,total,through,lo,hi,valid_at,valid_seal,indexed in rows:
        require(bid not in out and _HEX.fullmatch(bid) and meta['store_id']==ctx['store_id']
                and meta['sid']==ctx['sid'] and meta["endpoint_id"]==53,"foreign_delta_batch")
        kind=meta["state"]
        if kind in ("checked","empty"):
            require(valid_at and verified and n==last==meta["page_count"]>0
                    and total==through==meta["received_rows"]==meta["expected_rows"]
                    and lo<=hi<=verified and not meta["issue"] and _HEX.fullmatch(meta["manifest_sha256"])
                    and _HEX.fullmatch(meta["receipts_sha256"]),"invalid_delta_page_inventory")
            if kind=="empty":
                require(total==0 and n==1 and not seal and not indexed,"invalid_delta_empty")
            elif seal:
                require(valid_seal and sealed>=verified and indexed and total>0 and
                        (seal["row_count"],seal["page_count"],seal["manifest_sha256"],seal["receipts_sha256"],
                         instant(seal["first_received_at"]),instant(seal["received_at"]))==
                        (total,n,meta["manifest_sha256"],meta["receipts_sha256"],lo,hi),
                        "delta_seal_mismatch")
            else:
                require(not source and not indexed,"unsealed_delta_origin")
        else:
            require(not seal and not indexed,"unusable_delta_seal")
        out[bid]=Entry(meta,verified,seal,sealed)
    return out


def _classify(left,right):
    new=[]
    complete=[]
    shared=[]
    sealed=[]
    for key,src in left.items():
        dst=right.get(key)
        if dst is None:
            require(src.meta["state"] in ("checked","empty"),"incomplete_new_delta_batch")
            new.append(key)
            if src.seal:
                complete.append(key)
        else:
            require(_same(src.meta,dst.meta),"delta_batch_conflict")
            shared.append(key)
            if dst.seal:
                require(src.seal and _same(src.seal,dst.seal),"delta_seal_conflict")
                sealed.append(key)
            elif src.seal:
                complete.append(key)
    return new,complete,shared,sealed


def _binary(table,cols):
    require(table in _ORDER and cols and all(history._IDENT.fullmatch(k) for k in cols),"invalid_delta_relation")
    columns=",".join('"'+col+'"' for col in cols)
    order=_ORDER[table].replace("batch_id",'batch_id COLLATE "C"')
    return f"COPY (SELECT {columns} FROM v6.{table} WHERE batch_id=ANY(%s::text[]) ORDER BY {order}) TO STDOUT (FORMAT BINARY)"


def _shared(src,dst,table,columns,keys):
    # The digest covers all page bytes including their identity arrays, or all
    # grouped originals in a deterministic NULL-safe C order. No arrays leave PG in logs.
    query=_binary(table,columns)
    for n in range(0,len(keys),32):
        keylist=keys[n:n+32]
        require(history._stream(src,query,(keylist,))==history._stream(dst,query,(keylist,)),
                "shared_delta_payload_conflict")


def _send(src,dst,table,columns,bid,stamp=None):
    query=_binary(table,columns)
    names=",".join('"'+c+'"' for c in columns)
    timed=table in ("bulk_batch","negative_seal")
    require(timed==(stamp is not None) and (not timed or "verified_at" in columns),
            "invalid_delta_stamp")
    origin=query.replace('"verified_at"',"%s::timestamptz") if timed else query
    args=(stamp,[bid]) if timed else ([bid],)
    with dst.cursor() as cursor:
        with cursor.copy(f"COPY v6.{table} ({names}) FROM STDIN (FORMAT BINARY)") as writer:
            expected=history._stream(src,origin,args,writer)
    require(history._stream(dst,query,([bid],))==expected,"delta_payload_mismatch")


def _products(db):
    return {bid:(day,received,verified,total,valid) for bid,day,received,verified,total,valid in db.execute("""
        SELECT batch_id,first_day,received_at,verified_at,received_rows,
           first_day=last_day AND first_day=(received_at AT TIME ZONE 'America/Los_Angeles')::date
           AND verified_at>=received_at AND verified_at<=statement_timestamp()
           AND state='checked' AND source_kind='response' AND contract_version=%s AND page_count>0
           AND expected_rows=received_rows AND received_rows>0 AND currency='USD'
           AND issues->'blocking'='[]'::jsonb AND endpoint=%s
        FROM v6.sys_batch ORDER BY received_at,batch_id""",(CONTRACT,PERFORMANCE))}


def _validate_product(src,ctx,bid,meta):
    day,observed,verified,count,valid=meta
    require(valid,"unverified_delta_product")
    pages=_pages(src,ctx,day,bid,verified)
    require(all(p.observed.astimezone(PT).date()==day for p in pages)
            and max(p.observed for p in pages)==observed and sum(len(p.data) for p in pages)==count,
            "invalid_intraday_clock")
    sig=src.execute("""SELECT request_sha256 FROM v6.ods_response WHERE batch_id=%s
                       ORDER BY page_no""",(bid,)).fetchall()
    require(sig==[(digest(canonical(p.meta["request"])),) for p in pages],"delta_request_changed")
    facts=src.execute(f"""SELECT d.page_no,d.row_no,d.child_asin,d.parent_asin,d.seller_skus,
            d.store_id=%s AND d.scope_id=%s AND d.sid=%s AND d.report_date=%s AND d.captured_at=%s
            AND d.source_scope='asin' AND d.currency_code='USD'
            AND {product_payload_matches()},{history._COLUMNS}
        FROM v6.dwd_product_performance_daily d JOIN v6.ods_record o USING(batch_id,page_no,row_no)
        WHERE d.batch_id=%s""",(ctx['store_id'],ctx['scope_id'],ctx['sid'],day,observed,bid)).fetchall()
    seen={(r[0],r[1]):r for r in facts}
    require(facts and len(seen)==len(facts),"invalid_delta_projection")
    placeholder=False
    for page in pages:
        for index,row in enumerate(page.data,1):
            identity=validate_product(row,ctx['sid'],'USD')
            fact=seen.pop((page.meta['page'],index),None)
            if identity.child=='-':
                require(not placeholder and not fact and all(
                    row.get(k) is None or Decimal(row[k])==0 for k in EXTRAS),"invalid_delta_placeholder")
                placeholder=True
            else:
                require(fact and fact[5] is True and fact[2]==identity.child and fact[3]==identity.parent
                        and tuple(sorted(fact[4]))==identity.skus and all(
                        item==(None if row.get(k) in (None,"") else Decimal(row[k]))
                        for k,item in zip(PRODUCT_FIELDS,fact[6:],strict=True)),"invalid_intraday_projection")
    require(not seen,"orphan_intraday_projection")


def _empty(src,ctx,bid,entry):
    b=entry.meta
    observed,m,sha,n,cumulative,body_sha,zsha,zipped,token,ids,issues=src.execute(
        """SELECT observed_at,receipt,receipt_sha256,row_count,through_count,body_sha256,
                gzip_sha256,body_gzip,next_cursor_sha256,identities,field_issues
           FROM v6.bulk_page WHERE batch_id=%s AND page_no=1""",(bid,)).fetchone()
    require(n==cumulative==b["received_rows"]==b["expected_rows"]==0 and b["page_count"]==1
            and token is None and not ids and issues==[] and hashlib.sha256(zipped).digest()==zsha
            and b["first_receipt_sha256"]==sha==digest(bulk.collector._encode(m))
            and b["collector_version"]==bulk.contract.VERSION and m["page_size"]==b["page_size"]
            and instant(m["observed"])==observed<=entry.verified,"invalid_empty_receipt")
    job=bulk.restore_job(m,ctx['sid'])
    require(job.endpoint_id==53 and _same(job.scope,b["scope"]) and job.key==b["scope_id"]
            and digest(canonical(["sp53/1",ctx["store_id"],ctx["sid"],job.key,sha,b["contract_version"]]))==bid,
            "invalid_empty_scope")
    raw=gzip.decompress(zipped)
    require(digest(raw)==body_sha,"invalid_empty_page_digest")
    doc=bulk.collector._safe_body(raw)
    require(doc.get("total")==0 and doc.get("data")==[] and not doc.get("next_token")
            and "nextToken" not in doc,"nonempty_bulk_page")
    size=b["page_size"]
    notice=bulk.collector._receipt(job,job.request(size,1,0,None),
              bulk.collector._validate_observed(m["observed"]),bulk.collector._Progress(),doc,raw,size)
    manifest=dict(scope_key=job.key,scope=job.scope,pages=1,records=0,total=0,status="empty",
                  failure=None,pagination_complete=True,publishable=False)
    require(_same(m,notice) and digest(bulk.collector._encode(manifest))==b["manifest_sha256"]
            and digest(bulk.collector._encode([{**m,"capture_state":"empty"}]))==b["receipts_sha256"],
            "invalid_empty_manifest")


def _scope_checks(src,dst,ctx,entries):
    # Historical roster membership is evidence of provenance, never permission
    # for a new upstream call. No profile is registered or inferred here.
    from v6_settings_reuse import sql as settings_read
    roster=set(src.execute(settings_read(src,"""SELECT DISTINCT o.raw_payload->>'profile_id',o.raw_payload->>'campaign_id'
        FROM v6.sys_batch b JOIN v6.ods_record o USING(batch_id)
        WHERE b.store_id=%s AND b.sid=%s AND b.endpoint=%s AND b.source_kind='response'
          AND b.state='captured' AND b.expected_rows=b.received_rows AND b.received_rows>0
          AND b.issues->'blocking'='[]'::jsonb AND b.received_at<=b.verified_at
          AND b.verified_at<=statement_timestamp()"""),(ctx["store_id"],ctx["sid"],PATHS[48])).fetchall())
    profiles={a for a,b in roster if a and b}
    require(len(profiles)==1,"invalid_delta_roster")
    versions=set()
    for bid,e in entries.items():
        b=e.meta
        if b["state"] not in ("checked","empty"):
            continue
        scope=b["scope"]
        account=scope.get("profile_id")
        campaign=scope.get("filters",{}).get("campaign_id")
        require(account in profiles and (campaign is None or (account,str(campaign)) in roster)
                and b["collector_version"]==bulk.contract.VERSION
                and digest(canonical(["sp53/1",ctx["store_id"],ctx["sid"],b["scope_id"],
                                      b["first_receipt_sha256"],b["contract_version"]]))==bid,
                "unproven_delta_profile")
        if b["contract_version"] not in versions:
            job=SimpleNamespace(sid=ctx["sid"],path=PATHS[53])
            spec=SimpleNamespace(store=ctx["store_id"],job=job,version=b["contract_version"])
            for db in (src,dst):
                bulk._verify_registry(db,spec)
            versions.add(b["contract_version"])


def _prepare(src,dst):
    identity=_identity(src,SOURCE)
    require(identity==_identity(dst,TARGET),"delta_store_or_revision_mismatch")
    ctx=binding(dst)
    layout=_layout(src)
    require(_layout(dst)==layout,"delta_schema_mismatch")
    cols={k:[r[1] for r in layout if r[0]==k] for k in (*_ORDER,*history._TABLES)}
    _target_guards(dst)
    left=_bulk(src,ctx,source=True)
    right=_bulk(dst,ctx)
    new,seals,shared,both=_classify(left,right)
    _scope_checks(src,dst,ctx,left)
    _shared(src,dst,"bulk_page",cols["bulk_page"],shared)
    _shared(src,dst,"negative_index",cols["negative_index"],both)
    products=_products(src)
    existing=_products(dst)
    live={bid:values for bid,values in products.items() if bid not in existing}
    require(all(record[-1] for record in live.values()),"unexpected_non_intraday_delta")
    summary=dict(shared_batches=len(shared),shared_seals=len(both),new_batches=len(new),
                 new_checked=sum(left[k].meta["state"]=="checked" for k in new),
                 new_empty=sum(left[k].meta["state"]=="empty" for k in new),
                 new_seals=len(seals),new_sealed_rows=sum(left[k].meta["received_rows"] for k in seals),
                 intraday_batches=len(live),intraday_rows=sum(v[3] for v in live.values()))
    return ctx,identity,cols,left,set(new),sorted(set(new)|set(seals)),live,summary


def _target_start(dst,ctx,identity,lock):
    dst.execute("SET LOCAL TIME ZONE 'UTC'")
    for label in (canonical(["v6-release",ctx["store_id"],ctx["scope_id"],"preview"]),lock):
        require(dst.execute("SELECT pg_try_advisory_xact_lock(hashtextextended(%s,0))",
                            (label,)).fetchone()==(True,),"delta_busy")
    require(_identity(dst,TARGET)==identity,"delta_destination_changed")
    now,fresh=dst.execute("""SELECT clock_timestamp(),coalesce(max(published_at)<clock_timestamp(),true)
                            FROM v6.sys_release""").fetchone()
    require(fresh,"stale_target_clock")
    return now


def _derive(dst,bid,n):
    # The destination's own BEFORE INSERT trigger must derive its local
    # collation-dependent text. Never copy or overwrite search caches.
    engine=read_engine(dst)
    require(engine,"missing_delta_search_trigger")
    written=dst.execute("""WITH generated AS (
          INSERT INTO v6.negative_terms_v1(batch_id,page_no,profile_id,campaign_id,ad_group_id)
          SELECT batch_id,page_no,profile_id,campaign_id,ad_group_id FROM v6.negative_index
          WHERE batch_id=%s RETURNING entry_count,engine
        ) SELECT sum(entry_count),bool_and(engine=%s) FROM generated""",(bid,engine)).fetchone()
    require(written==(n,True),"delta_search_readback_mismatch")


def _append_bulk(src,dst,ctx,identity,cols,bid,e,new):
    n=e.meta["received_rows"]
    profile=None
    if e.seal:
        if fields.installed(dst):
            profile=fields.Profile(53)
        checked=0
        for row in iter_sealed_rows(src,ctx["store_id"],ctx["sid"],bid,n):
            if profile is not None:
                profile.add(row)
            checked+=1
        require(checked==n,"delta_source_count_mismatch")
    else:
        _empty(src,ctx,bid,e)
    with dst.transaction():
        now=_target_start(dst,ctx,identity,"v6.bulk:"+bid)
        require(now>=e.verified and (not e.seal or now>=e.sealed),"delta_clock_behind")
        existing=dst.execute("""SELECT to_jsonb(b)-'verified_at',verified_at FROM v6.bulk_batch b
                            WHERE b.batch_id=%s FOR SHARE""",(bid,)).fetchone()
        if new:
            require(not existing,"delta_batch_appeared")
            _send(src,dst,"bulk_batch",cols["bulk_batch"],bid,now)
            _send(src,dst,"bulk_page",cols["bulk_page"],bid)
        else:
            require(existing and _same(existing[0],e.meta) and existing[1]<=now,"delta_batch_changed")
            _shared(src,dst,"bulk_page",cols["bulk_page"],[bid])
        if e.seal:
            _send(src,dst,"negative_index",cols["negative_index"],bid)
            sealed=dst.execute("SELECT clock_timestamp()").fetchone()[0]
            require(sealed>=now,"invalid_delta_seal_time")
            _send(src,dst,"negative_seal",cols["negative_seal"],bid,sealed)
            _derive(dst,bid,n)
            if profile is not None:
                fields.save(dst,ctx["store_id"],ctx["sid"],"sealed",bid,profile,n)
        visible=dst.execute("""SELECT state,received_rows,verified_at FROM v6.negative_coverage
            WHERE store_id=%s AND sid=%s AND batch_id=%s""",(ctx["store_id"],ctx["sid"],bid)).fetchall()
        require(visible==[(e.meta["state"],n,sealed if e.seal else now)],"delta_projection_mismatch")


def _append_product(src,dst,ctx,identity,cols,bid,meta):
    _validate_product(src,ctx,bid,meta)
    with dst.transaction():
        now=_target_start(dst,ctx,identity,bid)
        require(now>=meta[2],"delta_clock_behind")
        dst.execute("SELECT v6.ensure_month('dwd_product_performance_daily',%s)",(meta[0],))
        for relation in (history._BATCH,history._PAGE,history._RECORD,history._FACT):
            history._transfer(src,dst,relation,cols[relation],bid,True,
                              timestamp=now if relation==history._BATCH else None)


def _run(src,dst,*,apply,progress=None,limit=None):
    try:
        _connections(src,dst)
        require(limit is None or type(limit) is int and limit>0,"invalid_delta_limit")
        require(dst.autocommit,"destination_autocommit_required")
        with _read(src):
            with _read(dst):
                ctx,identity,cols,left,new,todo,live,summary=_prepare(src,dst)
            if not apply:
                return summary
            completed=Counter()
            jobs=[("intraday",key) for key in live]+[("bulk",key) for key in todo]
            def emit(kind):
                if progress is not None:
                    progress(dict(kind=kind,completed=sum(completed[k] for k in ("intraday","bulk")),
                                  planned=len(jobs),**completed))
            emit("plan")
            for kind,bid in jobs[:limit]:
                if kind=="intraday":
                    _append_product(src,dst,ctx,identity,cols,bid,live[bid])
                    completed["copied_intraday_rows"]+=live[bid][3]
                else:
                    item=left[bid]
                    _append_bulk(src,dst,ctx,identity,cols,bid,item,bid in new)
                    completed["copied_batches"]+=int(bid in new)
                    completed["copied_seals"]+=int(bool(item.seal))
                    completed["copied_sealed_rows"]+=item.meta["received_rows"]
                completed[kind]+=1
                emit(kind)
            return dict(summary,**completed,done=len(jobs)==completed["intraday"]+completed["bulk"])
    except InvalidEvidence:
        raise
    except Exception as exc:
        state=getattr(exc,"sqlstate",None)
        detail="_"+state if isinstance(state,str) and re.fullmatch("[A-Z0-9]{5}",state) else ""
        raise InvalidEvidence("delta_failed"+detail) from None


def verify_intraday(src,dst):
    """Read-only repeat check against all published or retained native intraday originals.

    Repeat this after merge: a still-running observer may have committed another
    original since the previous snapshot. A conflict is fatal. A date not copied
    yet remains explicit and never receives a passing verdict.
    """
    try:
        _connections(src,dst)
        with _read(src),_read(dst):
            require(_identity(src,SOURCE)==_identity(dst,TARGET),"delta_store_or_revision_mismatch")
            layout=history._schema(src)
            require(layout==history._schema(dst),"delta_schema_mismatch")
            tables=(history._BATCH,history._PAGE,history._RECORD,history._FACT)
            names={k:[r[1] for r in layout if r[0]==k] for k in tables}
            expected=_products(src)
            current=_products(dst)
            verified=missing=rows=0
            for bid,origin in expected.items():
                if not origin[-1]:
                    continue
                other=current.get(bid)
                if other is None:
                    missing+=1
                    continue
                require(origin[:2]==other[:2] and origin[3:]==other[3:],"changed_intraday_batch")
                for relation in tables:
                    history._transfer(src,dst,relation,names[relation],bid,False,
                                      timestamp=other[2] if relation==history._BATCH else None)
                verified+=1
                rows+=origin[3]
            return dict(verified_batches=verified,verified_rows=rows,missing_batches=missing,
                        done=verified>0 and missing==0)
    except InvalidEvidence:
        raise
    except Exception:
        raise InvalidEvidence("delta_verification_failed") from None


def plan(src,dst):
    """A read-only, point-in-time inventory, including overlap conflict checks."""
    return _run(src,dst,apply=False)


def merge(src,dst,*,progress=None,limit=None):
    """Append only missing evidence. done applies to this source snapshot only."""
    return _run(src,dst,apply=True,progress=progress,limit=limit)
