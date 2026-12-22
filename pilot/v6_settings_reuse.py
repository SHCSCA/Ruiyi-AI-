"""Optional one-hop row reuse for complete SP settings observations.

Run v6_settings_reuse.sql separately, as owner. Readers switch independently
of the writer flag so disabling new references never hides existing receipts.
ingest calls plan after sys_batch INSERT, stages every response, calls record,
then verifies every observation page. Keep all four steps in one transaction.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date,datetime
import re

from lx_collect_routes import PATHS
from lx_contract import V3_VERSION
from v6_metrics import InvalidEvidence,PT,VERSION


_PATHS={PATHS[i]:i for i in range(48,53)}
_CONTRACT=VERSION+"+"+V3_VERSION
_HASH=re.compile("[a-f0-9]{64}")
_SOURCE=re.compile(r"\b(FROM|JOIN)(\s+)v6\.ods_record\b",re.I)
_SCHEMA="""
    SELECT (SELECT relkind::text FROM pg_catalog.pg_class
            WHERE oid=pg_catalog.to_regclass('v6.ods_setting_reference')),
           (SELECT relkind::text FROM pg_catalog.pg_class
            WHERE oid=pg_catalog.to_regclass('v6.ods_record_resolved'))
"""


def _check(ok):
    if not ok:
        raise InvalidEvidence("invalid_settings_reference")


def installed(db):
    """An old database needs no migration. Half-installed objects fail closed."""
    from psycopg import Connection
    if not issubclass(type(db),Connection):
        return False
    kinds=db.execute(_SCHEMA).fetchone()
    if kinds==(None,None):
        return False
    _check(kinds==("r","v"))
    return True


def rows_relation(db):
    return "v6.ods_record_resolved" if installed(db) else "v6.ods_record"


def sql(db,query):
    """Only for trusted, parameterized SELECT templates owned by the application."""
    if not isinstance(query,str) or not _SOURCE.search(query):
        return query
    _check(re.match(r"\s*(SELECT|WITH)\b",query,re.I) and
           not re.search(r"\b(COPY|INSERT|UPDATE|DELETE|MERGE|TRUNCATE|ALTER|DROP|CREATE)\b",query,re.I)
           and ";" not in query.rstrip().rstrip(";"))
    if not installed(db):
        return query
    return _SOURCE.sub(r"\1\2v6.ods_record_resolved",query)


@dataclass(frozen=True)
class Plan:
    batch: str
    owner: str
    identity: tuple
    pages: tuple
    transaction: str

    @property
    def reused(self):
        return self.owner!=self.batch


def _signature(pages,endpoint,sid,profile,day):
    """Sign page boundaries, ordinals, raw rows and decoded fields, never the response clock."""
    from v6_store import canonical,digest,nested
    import lx_collect as collect

    job=collect.Job(endpoint,sid,str(day),profile)
    progress=collect._Progress()
    stamps=[]
    shapes=[]
    for no,page in enumerate(pages,1):
        meta=page.meta
        stamp=page.observed
        _check(not page.extracted and page.data and page.path==("data",)
               and meta["endpoint"]==job.path and meta.get("endpoint_id",endpoint)==endpoint
               and meta.get("sid",sid)==sid and str(meta["profile_id"])==profile
               and meta.get("page",no)==no and meta.get("capture_state","complete")=="complete"
               and isinstance(stamp,datetime) and stamp.utcoffset() is not None
               and stamp.astimezone(PT).date()==day and (not stamps or stamps[-1][2]<=stamp)
               and meta["sha256"]==digest(page.body) and progress.status=="partial")
        # Different transport cursors may yield the same roster. Reconstruct
        # this observation's own chain before comparing it to any other one.
        request=meta["request"]
        size=request.get("length",1000)
        _check(type(size) is int and 1<=size<=1000)
        expected=collect._request_meta(job.request(size,no,progress.count,progress.cursor))
        if "length" not in request and len(pages)==1:
            expected.pop("length")
        _check(canonical(request)==canonical(expected))
        body=collect._safe_body(page.body)
        _check(body.get("success",True) is True and body.get("total")==meta["total"]
               and str(body.get("profile_id",profile))==profile and str(body.get("profileId",profile))==profile
               and str(body.get("sid",sid))==str(sid) and body.get("currency_code") in (None,"USD")
               and isinstance(body.get("data"),list))
        progress.advance(job,body,body["data"],size)
        _check(all(str(r.get("profile_id"))==profile and str(r.get("profileId",profile))==profile
                   and str(r.get("sid",sid))==str(sid) and r.get("currency_code") in (None,"USD")
                   and r.get("sponsored_type") in (None,"sp","SP") for r in page.data))
        raw=canonical(page.data)
        _check(raw==canonical(body["data"]))
        shapes.append([no,len(page.data),digest(raw),digest(canonical([nested(r) for r in page.data]))])
        stamps.append((no,len(page.data),stamp,meta["sha256"],digest(canonical(request))))
    _check(progress.status=="complete" and progress.expected==progress.count)
    return digest(canonical(["sp-setting-rows/1",shapes])),tuple(stamps)


# A root must be a verified physical receipt. The fresh batch is not marked
# verified until its page and logical-row readbacks pass inside the caller.
_HEADER="""
    SELECT store_id,sid,scope_id,scope,first_day,received_at,verified_at,page_count,received_rows,
           pg_current_xact_id_if_assigned()::text
    FROM v6.sys_batch
    WHERE batch_id=%s AND endpoint=%s AND contract_version=%s
      AND source_kind='response' AND currency='USD' AND state='captured'
      AND first_day=last_day AND received_rows=expected_rows AND received_rows>0
      AND issues->'blocking'='[]'::jsonb
"""
_OWNER="""
    SELECT batch_id,page_count,row_count FROM v6.ods_setting_reference
    WHERE batch_id=owner_id AND store_id=%s AND sid=%s AND scope_id=%s
      AND report_date=%s AND contract_version=%s AND endpoint_id=%s AND content_sha256=%s
"""


def plan(db,batch,pages,*,verify_page_rows):
    """Return None to use ordinary physical storage, including on an unmigrated database."""
    from v6_store import canonical,digest,scope_of

    path=pages[0].meta["endpoint"]
    endpoint=_PATHS.get(path)
    if not endpoint or not installed(db):
        return None
    from lx_collect import CaptureError
    row=db.execute(_HEADER,(batch,path,_CONTRACT)).fetchone()
    if not row:
        return None
    shop,sid,scope_id,scope,day,received,verified,page_count,count,transaction=row
    profile=scope.get("profile_id")
    if not isinstance(profile,str) or not re.fullmatch("[1-9][0-9]{0,30}",profile):
        return None
    expected=dict(scope_of(path,{"sid":sid}),profile_id=profile)
    if scope!=expected:
        return None
    _check(transaction and verified is None and scope_id==digest(canonical(expected))
           and len(pages)==page_count and sum(len(p.data) for p in pages)==count
           and isinstance(day,date) and pages[-1].observed==received)
    try:
        signature,stamps=_signature(pages,endpoint,sid,profile,day)
    except (KeyError,TypeError,ValueError,ArithmeticError,RecursionError,CaptureError):
        raise InvalidEvidence("invalid_settings_reference") from None
    identity=(shop,sid,scope_id,day,_CONTRACT,endpoint,signature,page_count,count)
    # Concurrent batches carry different HTTP digests. Lock by roster, then
    # rely on the partial unique index as the final guard against two roots.
    db.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))",
               ("v6:setting:"+scope_id+":"+str(day)+":"+signature,))
    hit=db.execute(_OWNER,identity[:7]).fetchone()
    if not hit:
        return Plan(batch,batch,identity,stamps,transaction)
    owner,n,rows=hit
    _check((n,rows)==(page_count,count) and owner!=batch and _HASH.fullmatch(owner))
    source=db.execute(_HEADER,(owner,path,_CONTRACT)).fetchone()
    _check(source and source[:5]==row[:5] and source[7:]==row[7:]
           and source[6] is not None and source[5]<=source[6])
    if source[5]>received:
        # An out-of-order replay may not acquire a pointer to a later receipt.
        return None
    earlier=db.execute("""SELECT page_no,row_count,total,observed_at FROM v6.ods_response
                          WHERE batch_id=%s ORDER BY page_no""",(owner,)).fetchall()
    _check(len(earlier)==n and earlier[-1][3]==source[5])
    for i,((no,size,total,at),page) in enumerate(zip(earlier,pages,strict=True),1):
        _check(no==i and size==len(page.data) and total==count
               and at.astimezone(PT).date()==day and at<=source[5])
        verify_page_rows(db,owner,no,page,size)
    return Plan(batch,owner,identity,stamps,transaction)


def record(db,selection):
    """Publish a direct reference only after the observation's own pages are present."""
    if selection is None:
        return
    _check(isinstance(selection,Plan))
    bid=selection.batch
    actual=db.execute("""SELECT page_no,row_count,observed_at,body_sha256,request_sha256
                         FROM v6.ods_response WHERE batch_id=%s ORDER BY page_no""",(bid,)).fetchall()
    _check(tuple(actual)==selection.pages)
    row=db.execute("""
        INSERT INTO v6.ods_setting_reference
            (batch_id,owner_id,store_id,sid,scope_id,report_date,contract_version,endpoint_id,
             content_sha256,page_count,row_count)
        SELECT %s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s
        WHERE pg_current_xact_id_if_assigned()::text=%s
          AND EXISTS(SELECT FROM v6.ods_record WHERE batch_id=%s AND page_no=1 AND row_no=1)
          AND NOT EXISTS(SELECT FROM v6.ods_record WHERE batch_id=%s AND batch_id<>%s)
        RETURNING batch_id,owner_id""",
        (bid,selection.owner,*selection.identity,selection.transaction,selection.owner,bid,selection.owner)).fetchone()
    _check(row==(bid,selection.owner))
