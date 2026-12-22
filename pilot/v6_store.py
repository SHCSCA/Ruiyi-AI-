"""Stage immutable Lingxing responses and project same-grain product facts.

Use RUIYI_V6_DSN, explicitly initialized in a test database. Nothing in this
module updates the live V5 read path. One response set is one transaction.
"""
from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import os
import re
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path

import lx_contract as contract
from v6_metrics import (ADDITIVE, EXTRAS, PERFORMANCE, PT, RATIOS, VERSION,
                        InvalidEvidence, instant, validate_product)

HERE = Path(__file__).resolve().parent
CONTRACT = VERSION + "+" + contract.VERSION
SCRIPTS = ("v6_pg_schema.sql", "v6_evidence.sql", "v6_legacy.sql")
PAGING = {"limit", "offset", "length", "page", "page_size", "pageSize", "pageNo", "pageIndex",
          "cursor_sha256", "next_token", "nextToken"}


def digest(value):
    return hashlib.sha256(value if isinstance(value, bytes) else value.encode()).hexdigest()


def canonical(value):
    # JSON decimals must remain numbers with their original precision.
    if isinstance(value, Decimal):
        if not value.is_finite():
            raise InvalidEvidence("non_finite_decimal")
        return str(value)
    if isinstance(value, dict):
        return "{" + ",".join(canonical(k) + ":" + canonical(value[k]) for k in sorted(value)) + "}"
    if isinstance(value, (list, tuple)):
        return "[" + ",".join(map(canonical, value)) + "]"
    return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":"))


def connect(dsn=None):
    import psycopg
    from psycopg.types.json import set_json_loads
    dsn = os.environ.get("RUIYI_V6_DSN") if dsn is None else dsn
    if not isinstance(dsn,str) or not dsn.strip():
        raise InvalidEvidence("missing_warehouse_dsn")
    conn = psycopg.connect(dsn, autocommit=True,
                           options="-c search_path=pg_catalog -c timezone=UTC -c lock_timeout=10000 -c jit=off")
    set_json_loads(contract.strict_loads, conn)
    return conn


def install(db, store, sid):
    """Only bootstrap the independent schema. Never overwrite an unknown deployment."""
    if not re.fullmatch(r"(?:test_[a-z0-9_]+|[a-z][a-z0-9_]*_test)", db.info.dbname):
        raise InvalidEvidence("bootstrap_requires_test_database")
    scripts = [(HERE / f).read_text("utf-8") for f in SCRIPTS]
    revision = digest("\n".join(scripts))
    with db.transaction():
        db.execute("SELECT pg_advisory_xact_lock(hashtextextended('ruiyi:v6:bootstrap',0))")
        schema, registry = db.execute(
            "SELECT to_regnamespace('v6'),to_regclass('v6.sys_schema_version')").fetchone()
        if schema and not registry:
            raise InvalidEvidence("unmanaged_schema")
        if registry:
            previous = db.execute("SELECT sha256 FROM v6.sys_schema_version WHERE version=1").fetchone()
            if previous != (revision,):
                raise InvalidEvidence("migration_required")
        else:
            for script in scripts:
                db.execute(script)
            db.execute("""CREATE TABLE v6.sys_schema_version(
                         version int PRIMARY KEY,sha256 text NOT NULL,installed_at timestamptz DEFAULT now())""")
            db.execute("INSERT INTO v6.sys_schema_version(version,sha256) VALUES (1,%s)", (revision,))
        db.execute("""INSERT INTO v6.dim_stores(store_id,sid,store_name) VALUES (%s,%s,%s)
                      ON CONFLICT(store_id) DO NOTHING""", (store, sid, store))
        check_store(db, store, sid)
        count = register_dictionary(db, contract.VERSION)
    return {"schema_sha256": revision, "endpoint_count": count, "created": not bool(schema)}


def register_dictionary(db, version):
    """A new dictionary is append-only and must read back exactly before use."""
    entries = contract.load_contract() if version == contract.VERSION else contract.load_contract(version)
    if entries["version"] != version:
        raise InvalidEvidence("contract_version_mismatch")
    with db.transaction():
        db.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", ("dictionary:" + version,))
        for ep in entries["endpoints"]:
            doc = canonical(ep)
            db.execute("""INSERT INTO v6.sys_contract VALUES (%s,%s,%s,%s::jsonb,%s)
                        ON CONFLICT(version,endpoint_id) DO NOTHING""",
                       (version, ep["id"], ep["path"], doc, digest(doc)))
        readback = db.execute("""SELECT endpoint_id,endpoint,definition,definition_hash
                               FROM v6.sys_contract WHERE version=%s""", (version,)).fetchall()
        expected = {x["id"]: (x["path"],canonical(x),digest(canonical(x))) for x in entries["endpoints"]}
        if {i:(path,canonical(doc),sha) for i,path,doc,sha in readback} != expected:
            raise InvalidEvidence("contract_readback_mismatch")
    return len(readback)


def check_store(db, store, sid):
    if db.execute("""SELECT sid,currency_code,timezone FROM v6.dim_stores WHERE store_id=%s""",
                  (store,)).fetchone() != (sid, "USD", PT.key):
        raise InvalidEvidence("unregistered_scope")


def safe_file(root, name):
    path = (root / name).resolve()
    if not path.is_relative_to(root.resolve()) or not path.is_file():
        raise InvalidEvidence("archive_file_missing_or_untrusted")
    return path


def query_filters(request):
    return {k: v for k, v in request.items() if k not in PAGING}


def scope_of(endpoint, request):
    # Do not coalesce trial/full, parent/child, or distinct attribution settings.
    filters = {k: v for k, v in query_filters(request).items()
               if k not in {"report_date", "start_date", "end_date", "startDate", "endDate", "sort_field", "sort_type"}}
    if "sid" in filters:
        filters["sid"] = str(filters["sid"])
    if isinstance(filters.get("search_value"), list):
        filters["search_value"] = sorted(filters["search_value"])
    return {"endpoint": endpoint, "filters": filters, "zone": PT.key}


@dataclass
class Page:
    meta: dict
    body: bytes
    data: list
    observed: datetime
    envelope: dict
    path: tuple
    extracted: bool

    @classmethod
    def parse(cls, meta, body):
        if digest(body) != meta["sha256"]:
            raise InvalidEvidence("body_digest_mismatch")
        doc = contract.strict_loads(body)
        if contract.redact_sensitive(meta["request"]) != meta["request"]:
            raise InvalidEvidence("credential_in_request")
        # next_token is the response's opaque pagination cursor, never an auth token.
        checked = {k: v for k, v in doc.items() if k != "next_token"} if isinstance(doc, dict) else doc
        if contract.redact_sensitive(checked) != checked:
            raise InvalidEvidence("sensitive_response_requires_private_review")
        if not isinstance(doc, (list, dict)) or isinstance(doc, dict) and doc.get("code", 0) not in (0, "0"):
            raise InvalidEvidence("not_success_response")
        data, path = doc, []
        for _ in range(3):
            if not isinstance(data, dict):
                break
            key = next((k for k in ("data","list","records","rows","items")
                        if isinstance(data.get(k), (dict, list))), None)
            if key is None:
                break
            path.append(key)
            data = data[key]
        if isinstance(data, dict):
            data = [data] if data else []
        if not isinstance(data, list) or any(not isinstance(r, dict) for r in data):
            raise InvalidEvidence("unrecognized_rows")
        if meta.get("records", meta.get("sample", len(data))) != len(data):
            raise InvalidEvidence("row_count_mismatch")
        return cls(meta, body, data, instant(meta["observed"]),
                   doc if isinstance(doc, dict) else {}, tuple(path),
                   isinstance(doc,list) or "code" not in doc)


def period(page):
    q = page.meta["request"]
    as_of = page.observed.astimezone(PT).date().isoformat()
    start = q.get("start_date") or q.get("startDate") or q.get("report_date") or page.meta.get("report_date") or as_of
    end = q.get("end_date") or q.get("endDate") or start
    return date.fromisoformat(str(start)), date.fromisoformat(str(end))


def inspect_batch(pages, sid, *, version=contract.VERSION):
    if not pages:
        raise InvalidEvidence("no_pages")
    first = pages[0]
    endpoint = first.meta["endpoint"]
    q = first.meta["request"]
    scope = scope_of(endpoint, q)
    if first.meta.get("profile_id") is not None:
        scope["profile_id"] = str(first.meta["profile_id"])
    start, end = period(first)
    spec = query_filters(q)
    if end < start or str(q.get("sid",first.meta.get("sid"))) != str(sid):
        raise InvalidEvidence("invalid_scope")
    if q.get("currency_code", "USD") != "USD":
        raise InvalidEvidence("currency_mismatch")
    n = 0
    blockers, warnings, keys = set(), set(), set()
    total = pages[-1].meta.get("total")
    business = endpoint == PERFORMANCE and q.get("summary_field") == "asin"
    for i, page in enumerate(pages, 1):
        m = page.meta
        if (m["endpoint"] != endpoint or query_filters(m["request"]) != spec
                or period(page) != (start, end) or page.extracted != first.extracted
                or any(first.meta.get(k) != m.get(k) for k in ("sid","profile_id","scope_key","endpoint_id"))):
            raise InvalidEvidence("mixed_pages")
        if m.get("page", i) != i or ("offset" in m["request"] and m["request"]["offset"] != (i-1 if m.get("endpoint_id")==38 else n)):
            blockers.add("pagination_gap")
        if m.get("endpoint_id") and m.get("records_through_page", n + len(page.data)) != n + len(page.data):
            blockers.add("cumulative_count_mismatch")
        if m.get("total_scope") != "page" and m.get("total") != total:
            blockers.add("unstable_total")
        if endpoint==PERFORMANCE and not page.extracted and page.envelope.get("data",{}).get("total")!=total:
            blockers.add("response_total_mismatch")
        if endpoint!=PERFORMANCE and not page.extracted and m.get("total_scope") not in ("page","summary","single") and (
                "total" in page.envelope and str(page.envelope["total"]) != str(total)):
            blockers.add("response_total_mismatch")
        if endpoint != PERFORMANCE and page.data:
            review = (contract.inspect_rows(endpoint, page.data) if version == contract.VERSION
                      else contract.inspect_rows(endpoint, page.data, version=version))
            for issue in review["issues"]:
                if issue["code"] != "empty_sample":
                    (blockers if issue["blocking"] else warnings).add(issue["code"] + ":" + issue["path"])
        for row in page.data:
            if business:
                try:
                    key = validate_product(row, sid, "USD").child
                except InvalidEvidence as exc:
                    blockers.add(str(exc))
                    continue
            else:
                key = digest(canonical(row))
            if key in keys:
                blockers.add("duplicate_record")
            keys.add(key)
        n += len(page.data)
    if pages[-1].meta.get("status") not in (None, "complete", "empty") or first.meta.get("capture_state") not in (None, "complete", "empty"):
        blockers.add("unfinished_collection")
    if total is None or total != n:
        blockers.add("partial_rows")
    notes={}
    if endpoint=="/pb/openapi/newad/apiLogStandard" and version==contract.V3_VERSION:
        from v6_sp_history_note import review as review_history
        notes=review_history(pages,scope,sid,start,end,blockers)
        if notes:
            blockers.difference_update({"required_null:change_type","invalid_value:operate_after[].value"})
            warnings.update(notes)
    sd_schema=None
    if endpoint=="/pb/openapi/newad/sdProductAdReports" and n and version==contract.V3_VERSION:
        from v6_sd_original import MARK,valid
        if blockers=={"no_observed_contract:"} and valid(pages,scope,sid,start,end):
            # The V3 dictionary is based on an empty sample. The independently
            # reviewed 40-field schema supersedes only this exact blocker.
            blockers.remove("no_observed_contract:")
            sd_schema=MARK
        else:
            blockers.add("sd_schema_unverified")
    if pages[-1].meta.get("total_scope")=="page" and pages[-1].envelope.get("next_token"):
        blockers.add("remaining_cursor")
    if blockers:
        state = "partial" if blockers <= {"partial_rows","remaining_cursor","unfinished_collection"} else "quarantine"
    else:
        state = "captured" if n else "empty"
    reasons = {"blocking": sorted(blockers), "warnings": sorted(warnings)}
    if notes and state=="captured":
        reasons.update(notes)
    if sd_schema and state=="captured":
        reasons.update(sd_schema=sd_schema)
    return scope, start, end, n, state, reasons


def nested(row):
    out = {}
    for key in contract.ENCODED | {"budget"}:
        value = row.get(key)
        if isinstance(value, str) and value.lstrip().startswith(("[", "{")):
            try:
                out[key] = contract.strict_loads(value)
            except ValueError:
                continue
    return out


def stage_page(db, batch, no, page, *, reference=None):
    m = page.meta
    request = canonical(m["request"])
    zipped = gzip.compress(page.body, compresslevel=2, mtime=0)
    db.execute("""INSERT INTO v6.ods_response
        (batch_id,page_no,request,request_sha256,request_id,source_time_text,observed_at,row_count,total,
         body_sha256,body_gzip,gzip_sha256)
        VALUES (%s,%s,%s::jsonb,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
        (batch, no, request, digest(request), page.envelope.get("request_id") or page.envelope.get("trace_id"),
         str(page.envelope["response_time"]) if "response_time" in page.envelope else None,
         page.observed, len(page.data), m.get("total"), m["sha256"], zipped, hashlib.sha256(zipped).digest()))
    if reference is not None and reference.reused:
        if reference.batch != batch or not page.data:
            raise InvalidEvidence("invalid_settings_reference")
        return
    if not page.data:
        return
    with db.cursor().copy("COPY v6.ods_record(batch_id,page_no,row_no,raw_payload,nested_json) FROM STDIN") as stream:
        for idx,row in enumerate(page.data,1):
            stream.write_row((batch,no,idx,canonical(row),canonical(nested(row))))


def verify_pages(db, batch, pages):
    receipts = db.execute("""SELECT page_no,request,body_sha256,body_gzip,row_count
                            FROM v6.ods_response WHERE batch_id=%s ORDER BY page_no""", (batch,)).fetchall()
    if len(receipts) != len(pages):
        raise InvalidEvidence("missing_stored_page")
    for i, (no, request, sha, zipped, count) in enumerate(receipts, 1):
        page = pages[i-1]
        if (no != i or request != page.meta["request"] or sha != digest(page.body)
                or gzip.decompress(zipped) != page.body or count != len(page.data)):
            raise InvalidEvidence("page_readback_mismatch")
        verify_page_rows(db,batch,no,page,count)


def verify_page_rows(db,batch,no,page,count):
    # Derive expected decoded values from the source, including missing and extra keys.
    # Checking only keys present on disk would accept an empty projection after a failed decode.
    decoded={str(j):values for j,row in enumerate(page.data,1) if (values:=nested(row))}
    # jsonb equality alone treats true and 1 differently; Python equality does not.
    # Compare in Postgres against the complete response, with ordinality intact.
    sql = """WITH source AS (
            SELECT %s::jsonb #> %s::text[] AS rows
        ), expected AS (
            SELECT ord, value FROM source,
            LATERAL jsonb_array_elements(CASE WHEN jsonb_typeof(rows)='object'
                THEN jsonb_build_array(rows) ELSE rows END) WITH ORDINALITY AS items(value,ord)
        ), actual AS (SELECT row_no,raw_payload,nested_json FROM v6.ods_record
                      WHERE batch_id=%s AND page_no=%s)
        SELECT count(*),count(*) FILTER (WHERE value IS DISTINCT FROM raw_payload
            OR nested_json IS DISTINCT FROM coalesce(%s::jsonb -> ord::text,'{}'::jsonb))
        FROM expected FULL JOIN actual ON ord=row_no"""
    meta=getattr(page,"meta",{})
    if (not meta.get("endpoint") and not meta.get("endpoint_id")) or meta.get("endpoint_id") in (48,49,50,51,52) or meta.get("endpoint","").rsplit("/",1)[-1] in (
            "spCampaigns","spAdGroups","spProductAds","spKeywords","spTargets"):
        from v6_settings_reuse import sql as settings_read
        sql=settings_read(db,sql)
    result=db.execute(sql,
        (page.body.decode("utf8"),list(page.path),batch,no,canonical(decoded))).fetchone()
    if result != (count,0):
        raise InvalidEvidence("row_readback_mismatch")

PRODUCT_FIELDS = {k:k for k in (*ADDITIVE, *RATIOS, *EXTRAS, "b2b_amount","b2b_volume",
                  "b2b_order_items","promotion_amount","promotion_volume","promotion_order_items",
                  "sessions_total","sessions_browser","sessions_mobile","page_views_total",
                  "page_views_browser","page_views_mobile","unit_session_percentage","volume_cvr",
                  "ads_sp_sales","ads_sd_sales","shared_ads_sb_sales","shared_ads_sbv_sales","ad_cvr")}
PRODUCT_FIELDS.update(nature_order_items="natural_orders",ad_direct_sales_amount="direct_ad_sales",
                      cpc="ad_cpc",ctr="ad_ctr",avg_custom_price="avg_customer_price")


def _product_reference(raw):
    """The ODS row at (batch_id,page_no,row_no) is the one complete JSON payload.

    Keep only the content digest and the three display fields needed for title
    search and labels. SQL arguments are internal column names, never input.
    """
    return f"""jsonb_build_object('_lx_ref_v1',encode(sha256(convert_to(({raw})::text,'UTF8')),'hex'),
            'item_name',({raw})->'item_name','local_name',({raw})->'local_name',
            'small_image_url',({raw})->'small_image_url')"""


def product_payload_matches(d='d', o='o'):
    """Accept old full copies or an exact reference rebuilt from the corresponding ODS row."""
    raw = f"{o}.raw_payload"
    return f"""({d}.raw_payload IS NOT NULL AND {raw} IS NOT NULL AND
        CASE WHEN {d}.raw_payload ? '_lx_ref_v1' AND NOT ({d}.raw_payload ? 'asins')
             THEN {d}.raw_payload = {_product_reference(raw)}
             ELSE {d}.raw_payload IS NOT DISTINCT FROM {raw} END)"""


def products(db, batch, store, sid, start, scope_id, observed):
    """Use raw receipt values for directly mapped fields. Keep unresolved ASINs in ODS."""
    db.execute("SELECT v6.ensure_month('dwd_product_performance_daily',%s)", (start,))
    status = "realtime" if observed.astimezone(PT).date() == start else "provisional"
    names = ",".join(PRODUCT_FIELDS.values())
    fields = ",".join(f"nullif(vals.{field},'')::numeric" for field in PRODUCT_FIELDS)
    spec = ",".join(f"{field} text" for field in PRODUCT_FIELDS)
    payload = _product_reference("r") if os.environ.get("RUIYI_V6_RECENT_DAYS")=="3" else "r"
    # All interpolated identifiers are module constants. No source field becomes SQL.
    result = db.execute(f"""
        INSERT INTO v6.dwd_product_performance_daily
          (batch_id,scope_id,store_id,sid,report_date,page_no,row_no,child_asin,parent_asin,
           seller_skus,source_scope,currency_code,attribution_status,raw_payload,captured_at,{names})
        SELECT batch_id,%s,%s,%s,%s,page_no,row_no,r#>>'{{asins,0,asin}}',
          (SELECT CASE WHEN count(DISTINCT p->>'parent_asin')=1 THEN min(p->>'parent_asin') END
           FROM jsonb_array_elements(r->'parent_asins') p WHERE p->>'parent_asin' NOT IN ('','-')),
          ARRAY(SELECT DISTINCT p->>'seller_sku' FROM jsonb_array_elements(r->'price_list') p
                WHERE coalesce(p->>'seller_sku','') <> '' ORDER BY 1),
          'asin',r->>'currency_code',%s,{payload},%s,{fields}
        FROM (SELECT batch_id,page_no,row_no,raw_payload AS r FROM v6.ods_record WHERE batch_id=%s) a
        CROSS JOIN LATERAL jsonb_to_record(r) AS vals({spec})
        WHERE r#>>'{{asins,0,asin}}' <> '-'
        """, (scope_id,store,sid,start,status,observed,batch))
    errors = " OR ".join(f"d.{key} IS DISTINCT FROM nullif(vals.{source},'')::numeric"
                         for source,key in PRODUCT_FIELDS.items())
    counts = db.execute(f"""SELECT count(*),count(*) FILTER(WHERE d.batch_id IS NULL OR
        NOT {product_payload_matches()} OR {errors}
        OR d.child_asin IS DISTINCT FROM o.raw_payload#>>'{{asins,0,asin}}'
        OR d.currency_code IS DISTINCT FROM o.raw_payload->>'currency_code'
        OR d.parent_asin IS DISTINCT FROM (
            SELECT CASE WHEN count(DISTINCT p->>'parent_asin')=1 THEN min(p->>'parent_asin') END
            FROM jsonb_array_elements(o.raw_payload->'parent_asins') p WHERE p->>'parent_asin' NOT IN ('','-'))
        OR d.seller_skus IS DISTINCT FROM ARRAY(
            SELECT DISTINCT p->>'seller_sku' FROM jsonb_array_elements(o.raw_payload->'price_list') p
            WHERE coalesce(p->>'seller_sku','') <> '' ORDER BY 1))
        FROM v6.ods_record o
        CROSS JOIN LATERAL jsonb_to_record(o.raw_payload) AS vals({spec})
        LEFT JOIN v6.dwd_product_performance_daily d
        ON d.batch_id=o.batch_id AND d.report_date=%s AND d.page_no=o.page_no AND d.row_no=o.row_no
        WHERE o.batch_id=%s AND o.raw_payload#>>'{{asins,0,asin}}'<>'-'""", (start,batch)).fetchone()
    if counts != (result.rowcount,0) or not result.rowcount:
        raise InvalidEvidence("typed_identity_or_value_mismatch")
    return result.rowcount


def ingest(db, store, sid, pages, *, version=contract.VERSION, reuse_settings=False):
    check_store(db,store,sid)
    scope, first, last, count, state, reasons = inspect_batch(pages,sid,version=version)
    if version != contract.VERSION:
        if scope["endpoint"] == PERFORMANCE or not db.execute(
                "SELECT 1 FROM v6.sys_contract WHERE version=%s AND endpoint=%s",
                (version,scope["endpoint"])).fetchone():
            raise InvalidEvidence("unregistered_contract")
    scope_id = digest(canonical(scope))
    endpoint = scope["endpoint"]
    observed = max(p.observed for p in pages)
    batch_version = VERSION + "+" + version
    batch = digest(canonical([store,endpoint,scope_id,batch_version,
        [[p.meta["request"], p.observed.isoformat(),p.meta["sha256"],p.meta.get("total"),
          p.meta.get("capture_state")] for p in pages]]))
    info = {"batch": batch, "endpoint": endpoint, "first": first.isoformat(), "last": last.isoformat(),
            "rows": count,"scope": scope_id}
    with db.transaction():
        db.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))",(batch,))
        existing = db.execute("SELECT state,issues FROM v6.sys_batch WHERE batch_id=%s", (batch,)).fetchone()
        if existing:
            verify_pages(db,batch,pages)
            # Replaying a receipt must not rewrite an earlier release's verdict.
            # A corrected empty response needs a new observation or contract version.
            return {**info,"state":existing[0],"issues":existing[1],"replayed":True}
        db.execute("""INSERT INTO v6.sys_batch(batch_id,store_id,sid,endpoint,scope_id,scope,
            source_kind,first_day,last_day,currency,received_at,contract_version,expected_rows,
            received_rows,page_count,state,issues)
            VALUES (%s,%s,%s,%s,%s,%s::jsonb,%s,%s,%s,'USD',%s,%s,%s,%s,%s,%s,%s::jsonb)""",
            (batch,store,sid,endpoint,scope_id,canonical(scope),
             "extracted" if pages[0].extracted else "response", first,last,observed,
             batch_version,pages[-1].meta.get("total"),count,len(pages),state,canonical(reasons)))
        reference=None
        if reuse_settings and version==contract.V3_VERSION and state=="captured" and not pages[0].extracted:
            from v6_settings_reuse import plan,record
            reference=plan(db,batch,pages,verify_page_rows=verify_page_rows)
        for i,p in enumerate(pages,1):
            stage_page(db,batch,i,p,reference=reference)
        if reference is not None:
            record(db,reference)
        verify_pages(db,batch,pages)
        if state=="captured" and endpoint!=PERFORMANCE and not pages[0].extracted:
            from v6_ad_field_census import capture
            capture(db,store,sid,endpoint,batch,pages,count)
        q = pages[0].meta["request"]
        if state=="captured" and endpoint==PERFORMANCE and q["summary_field"]=="asin":
            if first==last:
                info["effective"] = products(db,batch,store,sid,first,scope_id,observed)
            state = "checked"
        db.execute("UPDATE v6.sys_batch SET state=%s,verified_at=clock_timestamp() WHERE batch_id=%s",
                   (state,batch))
    return {**info,"state":state,"issues":reasons,"replayed":False}


def manifest_groups(path):
    """Support historical full envelopes, extracted row lists and multi-page controls.

    Historical captures that omitted headers/offsets are marked 'extracted'. Do
    not fabricate request ids, timestamps, cursors or full-envelope attestations.
    """
    manifest = contract.strict_loads(path.read_bytes())
    if isinstance(manifest,dict):
        if "pages" not in manifest or "request" not in manifest:
            raise InvalidEvidence("unknown_manifest")
        records = [{**p,"endpoint":PERFORMANCE,"request":manifest["request"],
                    "total":manifest["totals"][0]} for p in manifest["pages"]]
    else:
        records = manifest
    groups = defaultdict(list)
    for item in records:
        key = canonical([item["endpoint"],query_filters(item["request"])])
        groups[key].append(item)
    for group in groups.values():
        yield [Page.parse(m, gzip.decompress(safe_file(path.parent,m["file"]).read_bytes()))
               for m in sorted(group,key=lambda v:v["request"].get("offset",0))]


def archived_groups(root):
    files = sorted((root/"samples").glob("*/*.json"))
    files += sorted((root/"week").glob("*.json")) + sorted((root/"month").glob("*.json"))
    if not files:
        raise InvalidEvidence("missing_receipts")
    for path in files:
        yield from manifest_groups(path)


def import_annual(db, root, store, sid):
    """Carry forward the lossless original package, including all restricted-scope evidence."""
    base = root.parent.parent
    check_store(db,store,sid)
    manifest = contract.strict_loads((root/"manifest.json").read_bytes())
    scope = contract.strict_loads((root/"scope.json").read_bytes())
    if scope["store_id"]!=store or str(scope["sid"])!=str(sid) or scope["timezone"]!=PT.key:
        raise InvalidEvidence("annual_scope_mismatch")
    archive_key = root.name
    counts = Counter()
    paths = sorted(set(manifest) | {"manifest.json","scope.json"} |
                   {str(p.relative_to(root)) for p in root.rglob("*.json.gz")})
    with db.transaction():
        db.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", (store+"/"+archive_key,))
        for rel in paths:
            path = safe_file(root, rel)
            original = path.read_bytes()
            if rel in manifest and digest(original)!=manifest[rel]:
                raise InvalidEvidence("annual_checksum_mismatch")
            if path.suffix==".gz":
                zipped, raw = original, gzip.decompress(original)
            elif path.suffix==".json" or (rel.startswith("audit/") and path.suffix==".csv"):
                zipped, raw = gzip.compress(original,mtime=0), original
            else:
                raise InvalidEvidence("archive_extension")
            doc = contract.strict_loads(raw) if path.suffix != ".csv" else None
            name = path.relative_to(base).as_posix()
            category = rel.split("/")[0]
            stamp = None
            day = None
            count = None
            if category in ("sales","daily","ad-sources","brand-sources"):
                day = date.fromisoformat(path.name[:10])
                if str(doc.get("sid", sid)) != str(sid):
                    raise InvalidEvidence("mixed_annual_stores")
                for field in ("report_date","day","date","start_date","end_date"):
                    if doc.get(field) and doc[field]!=str(day):
                        raise InvalidEvidence("annual_date_mismatch")
                if doc.get("queried_at"):
                    stamp = instant(doc["queried_at"])
                if "records" in doc:
                    count = len(doc["records"])
                elif isinstance(doc.get("sources"),dict):
                    count = sum(len(x["records"]) for x in doc["sources"].values()
                                if isinstance(x,dict) and isinstance(x.get("records"),list))
            sha = digest(zipped)
            db.execute("""INSERT INTO v6.ods_archive
                (store_id,archive_key,relative_path,sha256_hex,content_gzip,report_date,source_kind,
                record_count,granularity,captured_at)
                VALUES (%s,%s,%s,%s,%s,%s,%s,%s,'legacy_evidence',%s)
                ON CONFLICT DO NOTHING""",(store,archive_key,name,sha,zipped,day,category,count,stamp))
            stored = db.execute("""SELECT content_gzip FROM v6.ods_archive WHERE
                    store_id=%s AND archive_key=%s AND relative_path=%s AND sha256_hex=%s""",
                    (store,archive_key,name,sha)).fetchone()
            if not stored or gzip.decompress(stored[0])!=raw:
                raise InvalidEvidence("archive_readback_mismatch")
            counts[category]+=1
        span = (date.fromisoformat(scope["closed_through"])-date.fromisoformat(scope["range_start"])).days+1
        for group in ("daily","sales","ad-sources","brand-sources"):
            actual = db.execute("""SELECT count(DISTINCT report_date) FROM v6.ods_archive
                     WHERE store_id=%s AND archive_key=%s AND source_kind=%s AND report_date BETWEEN %s AND %s""",
                     (store,archive_key,group,scope["range_start"],scope["closed_through"])).fetchone()[0]
            if actual != span or counts[group] != span:
                raise InvalidEvidence("incomplete_archive")
    return {"first":scope["range_start"],"last":scope["closed_through"],
            "archive_key":archive_key,"counts":dict(counts),"files":sum(counts.values())}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=["install","replay","annual"])
    parser.add_argument("--root",type=Path)
    parser.add_argument("--store", required=True)
    parser.add_argument("--sid",type=int,required=True)
    args = parser.parse_args()
    if args.action!="install" and not args.root:
        parser.error("--root required")
    with connect() as db:
        if args.action=="install":
            print(canonical(install(db,args.store,args.sid)))
        elif args.action=="annual":
            print(canonical(import_annual(db,args.root,args.store,args.sid)))
        else:
            for pages in archived_groups(args.root):
                print(canonical(ingest(db,args.store,args.sid,pages)),flush=True)


if __name__=="__main__":
    main()
