"""Advertising receipts at a pinned publication, separate from the current contract and intake ledger."""
from copy import deepcopy
from functools import lru_cache
import json

import lx_contract
from v6_metrics import InvalidEvidence, VERSION as PRODUCT_VERSION
from v6_store import digest


CURRENT = lx_contract.V3_VERSION
SUPPORTED = (lx_contract.VERSION, lx_contract.V2_VERSION, CURRENT)
COUNTS = ("observed", "empty", "extracted", "partial", "quarantined", "invalid")


def _jsonb_fingerprint(document):
    """Pin the DB-side jsonb text as well as the declared sorted-JSON fingerprint.

    All three immutable catalogues contain only text keys, strings, integers, nulls
    and booleans. PostgreSQL emits jsonb keys by byte length, then binary order.
    A different rendering fails closed. The PG integration test checks every entry.
    """
    def ordered(x):
        if isinstance(x, dict):
            return {k:ordered(x[k]) for k in sorted(x,key=lambda s:(len(s.encode()),s.encode()))}
        if isinstance(x, list):
            return [ordered(v) for v in x]
        if x is None or type(x) in (str, int, bool):
            return x
        raise InvalidEvidence("invalid_interface_contract_scalar")

    return digest(json.dumps(ordered(document),ensure_ascii=False,separators=(", ",": ")))


@lru_cache(maxsize=1)
def _catalogue():
    # load_contract verifies the three pinned file fingerprints and the parent chain.
    # Keep the trusted definitions in process. Never send an unverified DB document to a client.
    entries = []
    current = {}
    for version in SUPPORTED:
        for entry in lx_contract.load_contract(version)["endpoints"]:
            # No Decimal or float in the pinned catalogues. This serialization
            # is identical to v6_store.canonical, verified in the offline tests.
            item = dict(version=version, endpoint_id=entry["id"], path=entry["path"],
                        fingerprint=digest(json.dumps(entry,sort_keys=True,ensure_ascii=False,separators=(",",":"))),
                        document_sha256=_jsonb_fingerprint(entry))
            entries.append(item)
            if version == CURRENT:
                current[entry["id"]] = entry
    if set(current) != set(range(1, 67)):
        raise InvalidEvidence("incomplete_interface_catalogue")
    # The summary checks all declarations. The streaming drill-down needs only its own three.
    return current, json.dumps(entries), {
        i: json.dumps([row for row in entries if row["endpoint_id"] == i]) for i in current
    }


# Header-level inventory, independent of the number of records inside an advertising report.
# Body, digest and record ordinality were verified on ingestion. Never scan raw business rows
# or compressed response bytes when only listing 66 endpoints.
_EVIDENCE = """
    WITH requested AS (SELECT %s::int AS wanted),
    pinned AS (
        SELECT b.* FROM v6.sys_batch b
        WHERE b.store_id=%s AND b.sid=%s
          AND b.received_at<=%s AND b.verified_at<=%s
    ), expected AS (
        SELECT * FROM jsonb_to_recordset(%s::jsonb)
          x(version text,endpoint_id int,path text,fingerprint text,document_sha256 text)
    ), registry AS MATERIALIZED (
        SELECT x.endpoint_id,x.path,x.version,
               coalesce(c.endpoint IS NOT DISTINCT FROM x.path
                        AND c.definition_hash=x.fingerprint
                        AND encode(sha256(convert_to(c.definition::text,'UTF8')),'hex')=x.document_sha256,
                        false) AS valid
        FROM expected x LEFT JOIN v6.sys_contract c
          ON (c.version,c.endpoint_id)=(x.version,x.endpoint_id)
    ), catalogue AS (
        SELECT x.endpoint_id,x.path,x.valid FROM registry x CROSS JOIN requested r
        WHERE x.version=%s AND (r.wanted IS NULL OR x.endpoint_id=r.wanted)
    ), evidence AS MATERIALIZED (
        SELECT c.endpoint_id,b.batch_id,b.first_day,b.last_day,b.received_at,b.received_rows,b.page_count,
            CASE WHEN b.state='partial' THEN 'partial'
                 WHEN b.state='quarantine' THEN 'quarantined'
                 WHEN (c.valid AND d.valid AND b.verified_at>=b.received_at
                       AND b.source_kind IN ('response','extracted') AND b.currency='USD'
                       AND b.state IN ('captured','empty') AND (b.state='empty')=(b.received_rows=0)
                       AND b.expected_rows=b.received_rows AND b.received_rows>=0 AND b.page_count>0
                       AND b.issues->'blocking'='[]'::jsonb
                       AND b.scope->>'endpoint'=b.endpoint AND b.scope->>'zone'='America/Los_Angeles'
                       AND jsonb_typeof(b.scope->'filters')='object'
                       AND (NOT (b.scope->'filters' ? 'sid') OR b.scope#>>'{filters,sid}'=b.sid::text)
                       AND h.pages=b.page_count AND h.last_page=b.page_count
                       AND h.rows=b.received_rows AND h.received=b.received_at) IS NOT TRUE THEN 'invalid'
                 WHEN b.source_kind='extracted' THEN 'extracted'
                 WHEN b.state='empty' THEN 'empty' ELSE 'observed' END AS category
        FROM catalogue c JOIN pinned b ON b.endpoint=c.path
        LEFT JOIN registry d ON d.endpoint_id=c.endpoint_id AND d.path=b.endpoint
                            AND b.contract_version=(%s::text||'+'||d.version)
        LEFT JOIN LATERAL (
            SELECT count(*) AS pages,max(p.page_no) AS last_page,sum(p.row_count) AS rows,
                   max(p.observed_at) AS received
            FROM v6.ods_response p WHERE p.batch_id=b.batch_id
        ) h ON true
    )
"""


def _args(ctx, endpoint_id, *, narrow):
    _, everything, by_endpoint = _catalogue()
    if endpoint_id is not None and (type(endpoint_id) is not int or endpoint_id not in by_endpoint):
        raise InvalidEvidence("invalid_ad_endpoint")
    if narrow and endpoint_id is None:
        raise InvalidEvidence("invalid_ad_endpoint")
    return (endpoint_id,ctx["store_id"],ctx["sid"],ctx["published"],ctx["published"],
            by_endpoint[endpoint_id] if narrow else everything,CURRENT,PRODUCT_VERSION)


def eligible_batches(db, ctx, endpoint_id):
    """Iterate the very same native, non-empty response inventory used by the summary.

    The caller owns the repeatable-read transaction and may stream the associated ODS records.
    """
    args = _args(ctx,endpoint_id,narrow=True)
    return iter(db.execute(_EVIDENCE+"""
        SELECT batch_id,received_rows,page_count FROM evidence WHERE category='observed'
        ORDER BY received_at DESC,batch_id""",args))


def all_eligible(db, ctx):
    """One ordered metadata query across all 66 endpoints, never one registry scan per endpoint."""
    args = _args(ctx,None,narrow=False)
    return iter(db.execute(_EVIDENCE+"""
        SELECT endpoint_id,batch_id,received_rows,page_count FROM evidence WHERE category='observed'
        ORDER BY endpoint_id,received_at DESC,batch_id""",args))


def _item(spec, verified, first, last, counts, details):
    counts = {key:counts.get(key,0) for key in COUNTS}
    if not verified and any(counts[k] for k in ("observed","empty","extracted")):
        raise InvalidEvidence("unverified_interface_evidence")
    state = next((k for k in COUNTS if counts[k]), "unverified")
    if state in {"quarantined","invalid"}:
        state = "quarantine"
    return dict(id=spec["id"],name=spec["name"],group=spec["group"],status=state,
                contract_status=spec["status"],contract_verified=verified,catalog_only=not spec["path"],
                contract_permission=spec["permission_evidence"],permission=spec["permission_evidence"],
                field_basis="contract",field_count=len(spec["fields"]),
                fields=deepcopy(spec["fields"]) if details else None,acceptance=spec["acceptance"],
                next=spec["next_action"],first=first,last=last,batches=sum(counts.values()),**counts)


def inventory(db, ctx, endpoint_id=None):
    # PG estimates one row for the version-filtered JSON catalogue. Fence
    # page proofs above so the outer catalogue cannot run them 66 times.
    # Count each evidence row once before retaining the empty interfaces.
    args = _args(ctx,endpoint_id,narrow=False)
    rows = db.execute(_EVIDENCE+"""
        , validation AS (
            SELECT count(*) FILTER(WHERE valid) AS verified,
                   (SELECT count(*) FROM v6.sys_contract WHERE version=%s) AS registered
            FROM registry WHERE version=%s
        ), totals AS MATERIALIZED (
        SELECT e.endpoint_id,
               min(e.first_day) FILTER(WHERE category IN ('observed','empty')),
               max(e.last_day) FILTER(WHERE category IN ('observed','empty')),
               count(*) FILTER(WHERE category='observed'),count(*) FILTER(WHERE category='empty'),
               count(*) FILTER(WHERE category='extracted'),count(*) FILTER(WHERE category='partial'),
               count(*) FILTER(WHERE category='quarantined'),count(*) FILTER(WHERE category='invalid')
        FROM evidence e GROUP BY e.endpoint_id
        )
        SELECT c.endpoint_id,c.valid,v.verified,v.registered,t.first_day,t.last_day,
               coalesce(t.observed,0),coalesce(t.empty_count,0),coalesce(t.extracted,0),
               coalesce(t.partial_count,0),coalesce(t.quarantined,0),coalesce(t.invalid_count,0)
        FROM catalogue c CROSS JOIN validation v
        LEFT JOIN totals AS t(endpoint_id,first_day,last_day,observed,empty_count,extracted,
                              partial_count,quarantined,invalid_count) USING(endpoint_id)
        ORDER BY c.endpoint_id""",
        (*args,CURRENT,CURRENT)).fetchall()
    specs,_,_ = _catalogue()
    verified = registered = 0
    items = []
    for i,ok,verified,registered,first,last,*counts in rows:
        items.append(_item(specs[i],ok,first,last,dict(zip(COUNTS,counts,strict=True)),endpoint_id==i))
    return dict(items=items,contract_complete=verified==registered==len(specs),
                contract_verified_count=verified,contract=CURRENT,as_of=ctx["published"],
                release_id=ctx["release_id"])
