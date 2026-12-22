"""Record exact reconciliation evidence without altering or promoting any source batch."""
from __future__ import annotations

import argparse
from collections import Counter
from datetime import timedelta
from decimal import Decimal, localcontext

from v6_metrics import ADDITIVE, EXTRAS, PERFORMANCE, PT, RATIOS, InvalidEvidence, decimal, display
from v6_store import PRODUCT_FIELDS, canonical, connect, digest


# Keep the input pair and kind stable for control leases and already pinned releases.
# An expanded comparison of the same two receipts is separate, immutable evidence.
LEGACY_DAILY_FIELDS = (*ADDITIVE, *RATIOS)
DAILY_FIELDS = (*LEGACY_DAILY_FIELDS, *EXTRAS)
DAILY_COMPARISON = "daily_product_18_v1"
_NULLABLE = frozenset((*RATIOS, *EXTRAS, "parent_asin"))


def daily_result_fields_valid(results, *, allow_legacy=False, require_original=False):
    """Validate the comparison contract. Pinned 12-field checks predate the receipt metadata."""
    if not isinstance(results, dict):
        return False
    fields = results.get("fields")
    if results.get("comparison_version") == DAILY_COMPARISON:
        expected = DAILY_FIELDS
        placeholders = results.get("placeholder_rows")
        originals = results.get("independent_responses")
        if (not isinstance(placeholders, dict) or set(placeholders) != {"left", "right"}
                or any(type(v) is not int or v not in (0, 1) for v in placeholders.values())
                or (results.get("difference_count") == 0 and placeholders["left"] != placeholders["right"])
                or type(originals) is not bool or (require_original and not originals)):
            return False
    elif allow_legacy and "comparison_version" not in results:
        expected = LEGACY_DAILY_FIELDS
    else:
        return False
    return (isinstance(fields, list) and len(fields) == len(expected)
            and all(field in fields for field in expected))


def daily_rows(db, store, scope, day, batch, *, with_identity=False):
    """Read one typed batch under provider field names, with optional revision-only identity."""
    names = DAILY_FIELDS
    columns = tuple(PRODUCT_FIELDS[name] for name in names)
    if with_identity:
        names += ("parent_asin", "seller_skus")
        columns += ("parent_asin", "seller_skus")
    query = f"""SELECT child_asin,{','.join(columns)} FROM v6.dwd_product_performance_daily
             WHERE store_id=%s AND scope_id=%s AND report_date=%s AND batch_id=%s"""
    rows = {}
    for asin, *values in db.execute(query, (store, scope, day, batch)):
        if not asin or asin == "-" or asin in rows or len(values) != len(names):
            raise InvalidEvidence("invalid_typed_day")
        row = dict(zip(names, values))
        if any(row[k] is None for k in ADDITIVE):
            raise InvalidEvidence("missing_required_metric")
        rows[asin] = row
    if not rows:
        raise InvalidEvidence("missing_typed_day")
    return rows


def differences(left, right):
    for key in sorted(left.keys() | right.keys()):
        if key not in left or key not in right:
            yield {"asin": key, "field": "presence", "left": key in left, "right": key in right}
        else:
            for field in sorted(left[key].keys() | right[key].keys()):
                a, b = left[key].get(field), right[key].get(field)
                if (field not in left[key] or field not in right[key] or a != b
                        or (a is None and field not in _NULLABLE)):
                    yield {"asin": key, "field": field, "left": a, "right": b}


def totals(rows, *, include_extras=False):
    with localcontext() as ctx:
        ctx.prec = 60
        result = {k:sum((x[k] for x in rows.values()),Decimal(0)) for k in ADDITIVE}
        if include_extras:
            # A partial store-day sum would hide missing observations.
            for k in EXTRAS:
                result[k] = (sum((x[k] for x in rows.values()), Decimal(0))
                             if rows and all(x.get(k) is not None for x in rows.values()) else None)
        for key,(num,den) in RATIOS.items():
            result[key] = display(key, result[num] / result[den] if result[den] > 0 else None)
    return result


def record(db, store, scope, kind, start, end, inputs, outcome, results):
    identity = [store,scope,kind,str(start),str(end),inputs]
    if kind == "daily_recheck_v1" and "comparison_version" in results:
        if not daily_result_fields_valid(results):
            raise InvalidEvidence("invalid_daily_comparison")
        identity.append(DAILY_COMPARISON)
    key = digest(canonical(identity))
    db.execute("""INSERT INTO v6.sys_reconciliation
               (check_id,store_id,scope_id,kind,first_day,last_day,inputs,outcome,results)
               VALUES (%s,%s,%s,%s,%s,%s,%s::jsonb,%s,%s::jsonb) ON CONFLICT(check_id) DO NOTHING""",
               (key,store,scope,kind,start,end,canonical(inputs),outcome,canonical(results)))
    stored = db.execute("SELECT outcome,results FROM v6.sys_reconciliation WHERE check_id=%s",(key,)).fetchone()
    if stored != (outcome,results):
        raise InvalidEvidence("non_reproducible_reconciliation")
    return {"check_id":key, "kind":kind,"first":str(start),"last":str(end),
            "outcome":outcome,**{k:v for k,v in results.items() if k != "differences"}}


def control_rows(db, batch):
    query = """SELECT raw_payload#>>'{asins,0,asin}',raw_payload FROM v6.ods_record
               WHERE batch_id=%s ORDER BY page_no,row_no"""
    controls = {}
    with db.cursor(name="period_read") as cur:
        cur.execute(query, (batch,))
        for child,raw in cur:
            if not child or child in controls:
                raise InvalidEvidence("overlapping_control")
            controls[child] = {k:decimal(raw[k],k) for k in ADDITIVE}
    return controls


def _manifest_days(db, store, scope, reference, start, end, at, release_id, stage):
    """Bind a fresh period observation to the exact, already closed release inputs."""
    # v6_release imports differences/totals above, so defer this import.
    from v6_release import days, head, product_scope

    release = head(db, store, scope, stage=stage, release_id=release_id)
    closed, published = release["closed_through"], release["published"]
    if (closed is None or closed != release["last"] - timedelta(days=int(release["intraday"]))
            or not release["first"] <= start < end <= closed < published.astimezone(PT).date()):
        raise InvalidEvidence("period_not_closed_in_release")
    if at <= published:
        raise InvalidEvidence("period_control_predates_release")
    selected = {str(d): release["batches"][d] for d in days(start, end)}
    if len(set(selected.values())) != len(selected) or reference in selected.values():
        raise InvalidEvidence("invalid_release_batch")

    # Reject a multi-page control begun before the pinned release, even if its last page is later.
    # Match both sets to the registered store. Never substitute a newer same-day control batch.
    rows = db.execute("""
        SELECT b.batch_id,b.first_day,b.last_day,b.sid,b.scope,p.first_seen,b.received_at,
               b.verified_at,b.received_rows
        FROM v6.sys_batch b
        JOIN v6.dim_stores s ON s.store_id=b.store_id AND s.sid=b.sid
        CROSS JOIN LATERAL (
            SELECT min(observed_at) AS first_seen,max(observed_at) AS last_seen,
                   count(*) AS pages,max(page_no) AS last_page,sum(row_count) AS records,
                   bool_and(total IS NOT DISTINCT FROM b.received_rows) AS totals_ok
            FROM v6.ods_response p WHERE p.batch_id=b.batch_id
        ) p
        WHERE b.store_id=%s AND b.scope_id=%s AND b.endpoint=%s AND b.batch_id=ANY(%s::text[])
          AND s.timezone='America/Los_Angeles' AND b.currency='USD' AND s.currency_code=b.currency
          AND b.state='checked' AND b.source_kind='response' AND b.issues->'blocking'='[]'::jsonb
          AND b.expected_rows=b.received_rows AND b.received_rows>0 AND b.received_at<=b.verified_at
          AND b.verified_at<=statement_timestamp() AND p.pages=b.page_count AND p.last_page=b.page_count
          AND p.records=b.received_rows AND p.totals_ok AND p.last_seen=b.received_at""",
        (store, scope, PERFORMANCE, [reference, *selected.values()])).fetchall()
    if {r[0] for r in rows} != {reference, *selected.values()}:
        raise InvalidEvidence("incomplete_period_evidence")
    daily_count = reference_count = 0
    for bid, first, last, sid, document, earliest, received, verified, count in rows:
        if product_scope(sid) != scope or digest(canonical(document)) != scope:
            raise InvalidEvidence("period_scope_mismatch")
        if bid == reference:
            if (first, last, received) != (start, end, at) or earliest <= published:
                raise InvalidEvidence("period_control_predates_release")
            reference_count = count
        else:
            if (first != last or selected.get(str(first)) != bid
                    or earliest.astimezone(PT).date() <= first or verified > published):
                raise InvalidEvidence("invalid_release_batch")
            daily_count += count
    return selected, daily_count, reference_count


def compare_period(db, store, reference, *, release_id=None, stage="preview"):
    """Compare ASINs with an optional pinned release. No publication occurs here.

    Use a dedicated connection. For a pinned check, acquire the period control after
    publication. A later release may use this proof only for the same daily inputs.
    """
    if (stage not in ("preview", "verified") or release_id is None and stage != "preview"
            or release_id is not None and (type(release_id) is not int or release_id <= 0)):
        raise InvalidEvidence("invalid_release_request")
    # An integration harness may already own a repeatable snapshot. Do not
    # silently accept a nested READ COMMITTED transaction.
    from psycopg.pq import TransactionStatus
    nested = db.info.transaction_status == TransactionStatus.INTRANS
    with db.transaction():
        if nested:
            if db.execute("SHOW transaction_isolation").fetchone()[0] not in ("repeatable read", "serializable"):
                raise InvalidEvidence("repeatable_snapshot_required")
        else:
            db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
        row = db.execute("""SELECT scope_id,first_day,last_day,received_at FROM v6.sys_batch
                         WHERE store_id=%s AND endpoint=%s AND batch_id=%s AND state='checked'
                         AND first_day<last_day AND scope->'filters'->>'summary_field'='asin'""",
                         (store, PERFORMANCE, reference)).fetchone()
        if not row:
            raise InvalidEvidence("invalid_period_control")
        scope,start,end,at = row
        days = (end-start).days+1
        if release_id is None:
            # Preserve the original pre-publication capture comparison for offline imports.
            selected = db.execute("""SELECT DISTINCT ON(first_day) first_day,batch_id,received_at
                 FROM v6.sys_batch WHERE store_id=%s AND scope_id=%s AND state='checked'
                   AND endpoint=%s AND first_day=last_day AND first_day BETWEEN %s AND %s
                   AND received_at<=%s AND (received_at AT TIME ZONE 'America/Los_Angeles')::date>first_day
                 ORDER BY first_day,received_at DESC,batch_id DESC""",
                 (store,scope,PERFORMANCE,start,end,at)).fetchall()
            source = {str(day):bid for day,bid,_ in selected}
            inputs = {"reference":reference,"daily":source}
        else:
            source, daily_count, reference_count = _manifest_days(
                db, store, scope, reference, start, end, at, release_id, stage)
            inputs = {"reference":reference,"daily":source,"release_id":release_id,"stage":stage}
        missing = [str(start+timedelta(days=n)) for n in range(days)
                   if str(start+timedelta(days=n)) not in source]
        if missing:
            return record(db,store,scope,"period_v1",start,end,inputs,"insufficient",{"missing_days":missing})
        reference_rows = control_rows(db, reference)
        expressions = ",".join("sum("+name+")" for name in ADDITIVE)
        params = (store,scope,start,end,list(source.values()))
        binding = ""
        if release_id is not None:
            binding = """AND (report_date,batch_id) IN
                         (SELECT key::date,value FROM jsonb_each_text(%s::jsonb))
                         AND currency_code='USD' AND source_scope='asin'
                         AND sid=(SELECT sid FROM v6.dim_stores WHERE store_id=%s)"""
            params += (canonical(source),store)
        facts = db.execute(f"""SELECT child_asin,count(*),{expressions}
                   FROM v6.dwd_product_performance_daily
                   WHERE store_id=%s AND scope_id=%s AND report_date BETWEEN %s AND %s
                   AND batch_id=ANY(%s::text[]) {binding} GROUP BY child_asin""", params).fetchall()
        aggregated = {asin:dict(zip(ADDITIVE,values)) for asin,n,*values in facts}
        gaps = [{"asin":asin,"field":"observed_days","left":n,"right":days}
                for asin,n,*_ in facts if n!=days]
        # A placeholder is only excludable after proving it contributes zero.
        placeholder_days = db.execute("""SELECT count(DISTINCT batch_id)
            FROM v6.ods_record WHERE batch_id=ANY(%s::text[]) AND raw_payload#>>'{asins,0,asin}'='-'""",
            (list(source.values()),)).fetchone()[0]
        if release_id is not None and (not facts or len(reference_rows) != reference_count
                                       or sum(row[1] for row in facts) + placeholder_days != daily_count):
            raise InvalidEvidence("incomplete_period_projection")
        if "-" in reference_rows or placeholder_days:
            if placeholder_days != days:
                gaps.append({"asin":"-","field":"placeholder_days","left":placeholder_days,"right":days})
            if placeholder_days:
                aggregated["-"] = dict.fromkeys(ADDITIVE,Decimal(0))
        diff = gaps + list(differences(aggregated,reference_rows))
        results = {"days":days,"rows":len(reference_rows),"effective_asins":len(aggregated.keys()-{"-"}),
                   "fields":list(ADDITIVE),"daily_totals":totals(aggregated),
                   "control_totals":totals(reference_rows),"difference_count":len(diff),"differences":diff,
                   "reference_at":at.astimezone(PT).isoformat()}
        return record(db,store,scope,"period_v1",start,end,inputs,"different" if diff else "matched",results)


def _placeholder_count(values, received, children):
    """The one excluded ASIN must contribute nothing, even in optional traffic fields."""
    if not isinstance(values, list) or len(values) > 1 or children + len(values) != received:
        raise InvalidEvidence("incomplete_daily_projection")
    if values:
        row = values[0]
        asins = row.get("asins") if isinstance(row,dict) else None
        if (not isinstance(asins,list) or len(asins) != 1 or not isinstance(asins[0],dict)
                or asins[0].get("asin") != "-"):
            raise InvalidEvidence("invalid_daily_placeholder")
        if (any(decimal(row.get(k), k) != 0 for k in ADDITIVE)
                or any(decimal(row.get(k), k, optional=True) not in (None, 0) for k in EXTRAS)):
            raise InvalidEvidence("nonzero_placeholder")
    return len(values)


def _daily_sources(db, store, left, right):
    """Check complete pages and non-overlapping observation windows in either input order."""
    pairs = db.execute("""
        SELECT b.batch_id,b.scope_id,b.first_day,b.received_rows,b.source_kind,
               p.first_seen,b.received_at,o.placeholders
        FROM v6.sys_batch b
        JOIN v6.dim_stores s ON s.store_id=b.store_id AND s.sid=b.sid
        CROSS JOIN LATERAL (
            SELECT min(observed_at) AS first_seen,max(observed_at) AS last_seen,
                   count(*) AS pages,max(page_no) AS last_page,sum(row_count) AS records,
                   bool_and(total IS NOT DISTINCT FROM b.received_rows) AS totals_ok
            FROM v6.ods_response p WHERE p.batch_id=b.batch_id
        ) p
        CROSS JOIN LATERAL (
            SELECT count(*) AS records,coalesce(jsonb_agg(raw_payload)
                FILTER (WHERE raw_payload#>>'{asins,0,asin}'='-'),'[]'::jsonb) AS placeholders
            FROM v6.ods_record o WHERE o.batch_id=b.batch_id
        ) o
        WHERE b.batch_id=ANY(%s) AND b.store_id=%s AND b.first_day=b.last_day
          AND b.state='checked' AND b.endpoint=%s AND b.scope->'filters'->>'summary_field'='asin'
          AND b.currency='USD' AND s.currency_code=b.currency AND s.timezone='America/Los_Angeles'
          AND b.issues->'blocking'='[]'::jsonb AND b.expected_rows=b.received_rows
          AND b.received_rows>0 AND o.records=b.received_rows
          AND (b.source_kind<>'response' OR (
               p.pages=b.page_count AND p.last_page=b.page_count AND p.records=b.received_rows
               AND p.totals_ok AND p.last_seen=b.received_at AND b.received_at<=b.verified_at
               AND b.verified_at<=statement_timestamp()))""", ([left,right],store,PERFORMANCE)).fetchall()
    if (left == right or len(pairs) != 2 or {p[0] for p in pairs} != {left,right}
            or len({p[1:3] for p in pairs}) != 1):
        raise InvalidEvidence("daily_scope_mismatch")
    scope, day = pairs[0][1:3]
    originals = all(p[4] == "response" for p in pairs)
    if originals:
        (a0,a1),(b0,b1) = (p[5:7] for p in pairs)
        if not (a0 <= a1 < b0 <= b1 or b0 <= b1 < a0 <= a1):
            raise InvalidEvidence("overlapping_daily_receipts")
        # Two observations taken before close may be compared, but cannot prove a closed day.
        originals = min(a0, b0).astimezone(PT).date() > day
    return scope, day, originals, {p[0]: (p[7],p[3]) for p in pairs}


def compare_repeated_day(db, store, left, right):
    """Same business day on two independently fetched batches, including exact original ratios."""
    with db.transaction():
        scope,day,originals,sources = _daily_sources(db,store,left,right)
        a = daily_rows(db,store,scope,day,left)
        b = daily_rows(db,store,scope,day,right)
        placeholders = {"left":_placeholder_count(*sources[left],len(a)),
                        "right":_placeholder_count(*sources[right],len(b))}
        diff = list(differences(a,b))
        if placeholders["left"] != placeholders["right"]:
            diff.insert(0, {"asin":"-", "field":"presence", "left":bool(placeholders["left"]),
                            "right":bool(placeholders["right"])})
        summary = {"rows":len(a),"fields":list(DAILY_FIELDS),"comparison_version":DAILY_COMPARISON,
                   "placeholder_rows":placeholders,"independent_responses":originals,
                   "difference_count":len(diff),"differences":diff,
                   "control_totals":totals(b,include_extras=True)}
        return record(db,store,scope,"daily_recheck_v1",day,day,{"left":left,"right":right},
                      "different" if diff else "matched", summary)


def main():
    p=argparse.ArgumentParser()
    p.add_argument("--store",required=True)
    args=p.parse_args()
    with connect() as db:
        groups = db.execute("""SELECT first_day,last_day,array_agg(batch_id ORDER BY received_at,batch_id)
                FROM v6.sys_batch WHERE endpoint=%s AND store_id=%s AND state='checked'
                AND scope->'filters'->>'summary_field'='asin'
                GROUP BY scope_id,first_day,last_day ORDER BY first_day,last_day""",
                (PERFORMANCE,args.store)).fetchall()
        counts = Counter()
        for a,b,ids in groups:
            if a<b:
                checks = [compare_period(db,args.store,key) for key in ids]
            else:
                checks = [compare_repeated_day(db,args.store,x,y) for x,y in zip(ids,ids[1:])]
            for check in checks:
                counts[check["outcome"]]+=1
                print(canonical(check),flush=True)
        return 0 if counts and set(counts)=={"matched"} else 2


if __name__=="__main__":
    raise SystemExit(main())
