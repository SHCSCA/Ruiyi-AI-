"""Transactional SP projections from immutable V6 receipts.

Each stored batch is independent. Never borrow dimensions or negative match
types from a different snapshot. A projection does not publish a release or
modify the capture state. Use RUIYI_V6_DSN and run from the pilot directory.
"""
from __future__ import annotations

import argparse
import json
import re
from collections import Counter, defaultdict, deque
from datetime import date, datetime, timezone
from decimal import Decimal
from itertools import islice

from lx_contract import strict_loads
from v6_sp_log_kinds import effective
from v6_metrics import PT, InvalidEvidence, decimal
from v6_store import canonical, check_store, connect, digest

PREFIX = "/pb/openapi/newad/"
QUERY = PREFIX + "queryWordReports"
PRODUCT = PREFIX + "spProductAdReports"
PLACEMENT = PREFIX + "campaignPlacementReports"
LOG = PREFIX + "apiLogStandard"
TABLE = {
    QUERY: "dwd_ad_search_term_daily", PRODUCT: "dwd_ad_product_daily",
    PLACEMENT: "dwd_ad_placement_daily", LOG: "dwd_ad_operation_timeline",
}
KEY = {
    QUERY: ("report_date", "source_report", "target_type", "ad_group_id",
            "target_id", "match_type", "query_term"),
    PRODUCT: ("report_date", "source_report", "ad_group_id", "ad_id", "child_asin", "seller_sku"),
    PLACEMENT: ("report_date", "placement_code"),
    LOG: ("event_date_pst", "event_id"),
}
METRICS = ("impressions", "clicks", "cost") + tuple(
    stem + window
    for stem in ("orders", "units", "sales", "same_orders", "same_units", "same_sales")
    for window in ("", "_1d", "_7d", "_14d", "_30d")
)
# The placement receipt has units_1d but no orders_1d or sales_1d.
MISSING_PLACEMENT = {"orders_1d", "sales_1d", "same_orders_1d", "same_sales_1d"}
LEVELS = {
    "campaigns": "CAMPAIGN", "adGroups": "AD_GROUP", "keywords": "KEYWORD",
    "productAds": "PRODUCT_AD", "targets": "TARGET", "negativeKeywords": "NEGATIVE_KEYWORD",
    "negativeTargets": "NEGATIVE_TARGET", "portfolios": "PORTFOLIO",
}
CHUNK = 500
_BATCH = re.compile(r"[a-f0-9]{64}")
_NUMBER = re.compile(r"[-+]?\d+(?:\.\d+)?")


class Conflict(InvalidEvidence):
    def __init__(self, code, **details):
        super().__init__(code)
        self.issue = {"code": code, **details}


def _id(row, key, *, optional=False):
    value = row.get(key)
    if value is None and optional:
        return ""
    if isinstance(value, bool) or not isinstance(value, (int, str)) or not str(value).strip():
        raise Conflict("invalid_identifier", field=key)
    return str(value)


def _text(row, key, *, allow_empty=False):
    value = row.get(key)
    if not isinstance(value, str) or (not allow_empty and not value.strip()):
        raise Conflict("invalid_text", field=key)
    return value


def _report(row, endpoint, filters):
    try:
        day = date.fromisoformat(_text(row, "report_date"))
    except ValueError:
        raise Conflict("invalid_report_date") from None
    fact = {"report_date": day.isoformat()}
    for key in METRICS:
        if endpoint == PLACEMENT and key in MISSING_PLACEMENT and key not in row:
            fact[key] = None
            continue
        value = decimal(row.get(key), key)
        if "sales" not in key and key != "cost":
            if value != value.to_integral_value() or not -(2**63) <= value < 2**63:
                raise Conflict("invalid_count", field=key)
            value = int(value)
        fact[key] = value
    if endpoint == PLACEMENT:
        # Preserve the provider's exact enum, including OFF AMAZON and new values.
        placement = _text(row, "placement_type")
        fact.update(placement_code=placement, placement_raw=placement)
    elif endpoint == PRODUCT:
        fact.update(source_report="SP_PRODUCT_AD", ad_group_id=_id(row, "ad_group_id"),
                    ad_id=_id(row, "ad_id"), child_asin=_text(row, "asin"),
                    seller_sku=_text(row, "sku"))
    elif endpoint == QUERY:
        kind = filters.get("target_type")
        if kind not in ("keyword", "target") or row.get("target_type", kind) != kind:
            raise Conflict("unproven_target_type")
        query = _text(row, "query")
        # query_term participates in the SQL key. Search normalization belongs
        # in the read model; case, whitespace and Unicode are evidence here.
        fact.update(source_report="SP_QUERY_WORD", target_type=kind,
                    ad_group_id=_id(row, "ad_group_id"), target_id=_id(row, "target_id"),
                    query_term=query, query_raw=query, term_hash=digest(query),
                    target_text=_text(row, "target_text"), match_type=_text(row, "match_type", allow_empty=True))
    else:
        raise Conflict("unsupported_report")
    return day, fact


def _pacific(text):
    """Reject an ambiguous Pacific wall clock unless the source supplied an offset."""
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}[ T]\d\d:\d\d:\d\d(?:\.\d{1,6})?(?:Z|[+-]\d\d:\d\d)?", text):
        raise Conflict("invalid_operation_time")
    try:
        when = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        raise Conflict("invalid_operation_time") from None
    if when.tzinfo is not None:
        return when.astimezone(PT)
    options = {when.replace(tzinfo=PT, fold=fold).astimezone(timezone.utc) for fold in (0, 1)}
    valid = [v.astimezone(PT) for v in options if v.astimezone(PT).replace(tzinfo=None) == when]
    if len(valid) != 1:
        raise Conflict("ambiguous_pacific_time" if valid else "nonexistent_pacific_time")
    return valid[0]


_WALL_WINDOW = (date(2026, 10, 26), date(2026, 11, 1))


def clock_rows(db, batch):
    """Return the six reviewed original coordinates or no exception to strict time parsing."""
    if db.execute("SELECT to_regclass('v6.sp_log_wall_clock') IS NOT NULL").fetchone() != (True,):
        return {}
    records = db.execute("""SELECT w.page_no,w.row_no,w.report_date,w.campaign_id,w.wall_time,
                                   w.row_sha256,w.proof_sha256,
                                   b.scope->>'profile_id'=r.raw_payload->>'profile_id'
                              FROM v6.sp_log_wall_clock w
                              LEFT JOIN v6.sys_batch b ON b.batch_id=w.batch_id
                              LEFT JOIN v6.ods_record r ON (r.batch_id,r.page_no,r.row_no)=
                                                          (w.batch_id,w.page_no,w.row_no)
                             WHERE w.batch_id=%s ORDER BY w.page_no,w.row_no""", (batch,)).fetchall()
    index = {}
    proofs = set()
    for page, ordinal, day, campaign, wall, sha, proof, account_ok in records:
        if not (account_ok is True and type(page) is int and 1 <= page <= 8 and type(ordinal) is int
                and 1 <= ordinal <= (719 if page == 8 else 1000) and (page, ordinal) not in index
                and day == _WALL_WINDOW[1] and type(wall) is datetime and wall.tzinfo is None
                and wall.date() == day and wall.hour == 1 and isinstance(campaign, str)
                and re.fullmatch("[1-9][0-9]{0,30}", campaign)
                and all(isinstance(v, str) and _BATCH.fullmatch(v) for v in (sha, proof))):
            raise Conflict("invalid_wall_clock_index")
        index[page, ordinal] = day, campaign, wall, sha
        proofs.add(proof)
    if records and (len(index) != 6 or len(proofs) != 1):
        raise Conflict("invalid_wall_clock_index")
    return index


def _clock_index(db, batch, endpoint, filters, first, last):
    # The approval is confined to one campaign receipt window, never to
    # another role, another year's fallback or an unreviewed daily import.
    if (db is None or endpoint != LOG or (first, last) != _WALL_WINDOW
            or filters.get("operate_type") != "campaigns"):
        return {}
    return clock_rows(db, batch)


def _wall_day(row, captured, sid, evidence):
    """Verify the original wall time without choosing either possible UTC instant."""
    day, campaign, wall, sha = evidence
    stamp = _text(row, "operate_time")
    try:
        _pacific(stamp)
    except Conflict as exc:
        if str(exc) != "ambiguous_pacific_time":
            raise
    else:
        raise Conflict("invalid_wall_clock_link")
    if not (datetime.fromisoformat(stamp) == wall and digest(canonical(row)) == sha
            and row.get("report_date") in (None, str(day)) and row.get("currency_code") in (None, "USD")
            and str(row.get("sid", sid)) == str(sid) and row.get("sponsored_type") == "sp"
            and row.get("operate_type") == "campaigns" and _id(row, "campaign_id") == campaign
            and _id(row, "object_id") == campaign and "ad_group_id" in row and row["ad_group_id"] is None
            and "ad_group_name" in row and row["ad_group_name"] is None
            and str(row.get("profileId", row["profile_id"])) == _id(row, "profile_id")
            and captured.utcoffset() is not None and captured.astimezone(PT).date() > day
            and _text(row, "function_name") and list(_changes(row))):
        raise Conflict("invalid_wall_clock_link")
    return day


def _numeric(value):
    return Decimal(value) if isinstance(value, str) and _NUMBER.fullmatch(value) else None


def _changes(row):
    """Pair each after value with the same code's next before occurrence.

    Creation supplies an initial configuration, not a series of later edits.
    A missing after field never means zero, removal, or a paused object.
    """
    if row.get("change_type") is None:
        from v6_sp_history_note import FLAG,is_note
        if is_note(row):
            yield FLAG, None, None, None
            return
    change = _text(row, "change_type")
    before, after = row["operate_before"], row["operate_after"]
    if change != "update":
        yield change, None, None, None
        return
    old = defaultdict(deque)
    for item in before:
        old[_text(item, "code")].append(item["value"])
    changed = False
    for item in after:
        code = _text(item, "code")
        later = item["value"]
        present = bool(old[code])
        earlier = old[code].popleft() if present else None
        if present and earlier == later:
            continue
        changed = True
        if code=="STATUS" and later=="" and row.get("operate_type")=="adGroups":
            from v6_sp_history_note import partial_group_bid
            if partial_group_bid(row):
                yield "status_not_returned",code,earlier,later
                continue
        yield "changed" if present else "after_only", code, earlier, later
    if not changed:
        note = "before_only" if any(old.values()) else "unchanged"
        yield note, None, None, None


def _action(change, code, after, negative, daypart):
    if change=="status_not_returned":
        return "OTHER"
    if change == "create":
        return "NEGATIVE_ADD" if negative else "OTHER"
    if negative and (change in ("delete", "archive") or
                     (code == "STATUS" and (after or "").upper() in {"ARCHIVED", "DELETED"})):
        return "NEGATIVE_REMOVE"
    if code == "STATUS":
        return "STATE_TOGGLE"
    if code == "STRATEGY":
        return "STRATEGY_CHANGE"
    if code == "BUDGET_AMOUNT":
        return "DAYPART_BUDGET" if daypart else "BUDGET_CHANGE"
    if code in ("BID_AMOUNT", "DEFAULT_BID_AMOUNT"):
        return "DAYPART_BID" if daypart else "BID_CHANGE"
    if code and code.startswith("PLACEMENT_"):
        return "PLACEMENT_ADJUST"
    return "OTHER"


def _events(row, filters, batch, page, ordinal):
    _text(row,"operate_type")
    level = effective(row)
    if level not in LEVELS:
        raise Conflict("unmapped_operation_level")
    if filters.get("operate_type") not in (None, "all", level):
        raise Conflict("operation_scope_mismatch")
    if _text(row, "sponsored_type").upper() != "SP":
        raise Conflict("not_sp")
    when = _pacific(_text(row, "operate_time"))
    source = _text(row, "function_name")
    # Keep the provider's source in raw_payload. A history entry does not prove
    # who operated an object, or whether it duplicates a WebPage entry.
    origin = {"TimingTactics": "DAYPARTING", "WebPage": "MANUAL"}.get(source, "API_LOG")
    negative = level in {"negativeKeywords", "negativeTargets"}
    name = row.get("object_name")
    neg = None
    match = None
    if negative:
        # No present-day negative keyword snapshot may backfill a historical match.
        values = [x["value"] for x in row["operate_after"]
                  if x["code"] in {"NEGATIVE_MATCH_TYPE", "MATCH_TYPE"} and x["value"]]
        if values and len(set(values)) == 1:
            match = values[0]
        neg = {"text": name, "match_type": match, "match_source": "operate_after" if match else None}
    for seq, (change, code, before, after) in enumerate(_changes(row), 1):
        action = _action(change, code, after, negative, origin == "DAYPARTING")
        number = action in {"DAYPART_BUDGET", "BUDGET_CHANGE", "DAYPART_BID", "BID_CHANGE", "PLACEMENT_ADJUST"}
        yield when.date(), {
            "event_date_pst": when.date().isoformat(),
            "event_id": f"{batch}:{page}:{ordinal}:{seq}",
            "occurred_at": when.isoformat(), "occurred_at_pst": when.isoformat(sep=" "),
            "campaign_name": row.get("campaign_name"), "ad_group_id": _id(row, "ad_group_id", optional=True),
            "ad_group_name": row.get("ad_group_name"), "object_type": LEVELS[level],
            "object_id": _id(row, "object_id"), "object_name": name,
            "action_type": action, "execution_source": origin, "operator_name": row.get("user_name"),
            "field_changed": code, "before_value": before, "after_value": after,
            "before_numeric": _numeric(before) if number else None,
            "after_numeric": _numeric(after) if number else None,
            "negative_match_type": match, "negative_details": neg, "context_note": change,
        }


def _facts(cursor, batch, endpoint, filters, base, first, last, stats, *, db=None):
    wall = _clock_index(db, batch, endpoint, filters, first, last)
    stats["wall_clock_rows"] = 0
    for page_no, row_no, payload, captured in cursor:
        stats["source_rows"] += 1
        try:
            row = strict_loads(payload)
            shared = {**base, "profile_id": _id(row, "profile_id"), "campaign_id": _id(row, "campaign_id"),
                      "captured_at": captured.isoformat()}
            profile = filters.get("profile_id")
            if profile is not None and str(profile) != shared["profile_id"]:
                raise Conflict("profile_mismatch")
            if endpoint == LOG:
                if (page_no, row_no) in wall:
                    _wall_day(row, captured, base["sid"], wall.pop((page_no, row_no)))
                    stats["wall_clock_rows"] += 1
                    continue
                derived = _events(row, filters, batch, page_no, row_no)
            else:
                derived = [_report(row, endpoint, filters)]
            for day, fact in derived:
                if not first <= day <= last:
                    raise Conflict("outside_batch_date")
                if endpoint == LOG:
                    stats["actions"][fact["action_type"]] += 1
                    if fact["context_note"] in {"unchanged", "before_only", "after_only","sp_history_no_action"}:
                        stats["notes"][fact["context_note"]] += 1
                yield {"page_no": page_no, "row_no": row_no, "fact": {**shared, **fact}}
        except Conflict as exc:
            exc.issue.update(page_no=page_no, row_no=row_no)
            raise
        except InvalidEvidence as exc:
            raise Conflict(str(exc), page_no=page_no, row_no=row_no) from None
        except (ValueError, KeyError, TypeError, ArithmeticError, AttributeError):
            raise Conflict("invalid_source_row", page_no=page_no, row_no=row_no) from None
    if wall:
        raise Conflict("unmatched_wall_clock_index")


def _chunk(db, batch, endpoint, rows, replay):
    """Only static table/column names enter SQL. Source data is parameterized."""
    table = TABLE[endpoint]
    key = ("batch_id", "scope_id", "store_id", "ad_type", "profile_id", "campaign_id") + KEY[endpoint]
    seen = {}
    for item in rows:
        signature = tuple(item["fact"][k] for k in key)
        if signature in seen:
            raise Conflict("duplicate_business_key", page_no=item["page_no"], row_no=item["row_no"],
                           first_page=seen[signature][0], first_row=seen[signature][1])
        seen[signature] = (item["page_no"], item["row_no"])
    cols = (*rows[0]["fact"], "raw_payload")
    names = ",".join(cols)
    # Source JSON stays inside PG to avoid double-encoding unknown nested data.
    expected = f"""WITH expected AS (
        SELECT s.page_no AS src_page,s.row_no AS src_row,f.*
          FROM jsonb_to_recordset(%s::jsonb) AS s(page_no int,row_no int,fact jsonb)
          JOIN v6.ods_record o ON o.batch_id=%s AND (o.page_no,o.row_no)=(s.page_no,s.row_no)
          CROSS JOIN LATERAL jsonb_populate_record(NULL::v6.{table},
              s.fact || jsonb_build_object('raw_payload',o.raw_payload)) AS f
    ) """
    join = " AND ".join(f"d.{name}=e.{name}" for name in key)
    params = canonical(rows), batch
    if not replay:
        # Do not suppress a conflict, including a duplicate split across pages.
        prior = db.execute(expected + f"""SELECT src_page,src_row FROM expected e
                              JOIN v6.{table} d ON {join} LIMIT 1""", params).fetchone()
        if prior:
            raise Conflict("duplicate_business_key", page_no=prior[0], row_no=prior[1])
        inserted = db.execute(expected + f"""INSERT INTO v6.{table}({names})
                                 SELECT {names} FROM expected""", params)
        if inserted.rowcount != len(rows):
            raise Conflict("projection_row_count_mismatch")
    different = " OR ".join(f"d.{name} IS DISTINCT FROM e.{name}" for name in cols)
    mismatch = db.execute(expected + f"""SELECT src_page,src_row FROM expected e
              LEFT JOIN v6.{table} d ON {join} WHERE {different} LIMIT 1""", params).fetchone()
    if mismatch:
        raise Conflict("projection_readback_mismatch", page_no=mismatch[0], row_no=mismatch[1])


def _project(db, batch, info):
    db.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", (batch,))
    meta = db.execute("""SELECT state,endpoint,scope_id,scope::text,store_id,sid,first_day,last_day,
                                expected_rows,received_rows,page_count,currency
                         FROM v6.sys_batch WHERE batch_id=%s FOR SHARE""", (batch,)).fetchone()
    if not meta:
        raise Conflict("unknown_batch")
    state, endpoint, scope_id, raw_scope, store, sid, first, last, expected, received, pages, currency = meta
    info.update(endpoint=endpoint, table=TABLE.get(endpoint), source_rows=received)
    if state != "captured" or endpoint not in TABLE:
        reason = "not_captured" if state != "captured" else "outside_sp_projection"
        return {**info, "status": "skipped", "issues": [{"code": reason}]}
    check_store(db, store, sid)
    scope = strict_loads(raw_scope)
    filters = scope["filters"]
    if (currency != "USD" or scope["endpoint"] != endpoint or scope["zone"] != PT.key
            or str(filters.get("sid", sid)) != str(sid)
            or str(filters.get("sponsored_type", "sp")).upper() != "SP"):
        raise Conflict("invalid_sp_scope")
    if expected != received or received < 1 or last < first:
        raise Conflict("incomplete_batch")
    counts = db.execute("""SELECT p.page_no,p.row_count,count(o.row_no),
                                   coalesce(max(o.row_no),0)
                            FROM v6.ods_response p LEFT JOIN v6.ods_record o USING(batch_id,page_no)
                            WHERE p.batch_id=%s GROUP BY p.page_no,p.row_count ORDER BY p.page_no""",
                        (batch,)).fetchall()
    if (len(counts) != pages or sum(x[1] for x in counts) != received or
            any(i != no or not (declared == actual == maximum)
                for i, (no, declared, actual, maximum) in enumerate(counts, 1))):
        raise Conflict("incomplete_ods")
    table = TABLE[endpoint]
    day_col = KEY[endpoint][0]
    # Restrict by the leading key columns in each partition. A replay must
    # detect even unexpected rows outside the original business-date range.
    existing = db.execute(f"""SELECT count(*) FROM v6.{table}
                          WHERE store_id=%s AND scope_id=%s AND batch_id=%s""",
                          (store, scope_id, batch)).fetchone()[0]
    shared = {"batch_id": batch, "store_id": store, "scope_id": scope_id, "sid": sid, "ad_type": "SP"}
    stats = {"source_rows": 0, "actions": Counter(), "notes": Counter()}
    projected = 0
    months = set()
    # A named cursor bounds memory even for large advertising reports.
    with db.cursor(name="sp_" + batch[:24]) as cursor:
        cursor.itersize = CHUNK
        cursor.execute("""SELECT o.page_no,o.row_no,o.raw_payload::text,p.observed_at
                          FROM v6.ods_record o JOIN v6.ods_response p USING(batch_id,page_no)
                          WHERE o.batch_id=%s ORDER BY o.page_no,o.row_no""", (batch,))
        facts = _facts(cursor, batch, endpoint, filters, shared, first, last, stats, db=db)
        while rows := list(islice(facts, CHUNK)):
            if not existing:
                for month in sorted({item["fact"][day_col][:7] for item in rows} - months):
                    db.execute("SELECT v6.ensure_month(%s,%s)", (table, date.fromisoformat(month + "-01")))
                    months.add(month)
            _chunk(db, batch, endpoint, rows, bool(existing))
            projected += len(rows)
    # A timed source can yield several fields. A day-only source yields none.
    if (stats["source_rows"] != received or not projected or (existing and existing != projected)
            or stats["wall_clock_rows"] and (received != 7719 or projected < received - stats["wall_clock_rows"])):
        raise Conflict("projection_batch_count_mismatch")
    return {**info, "status": "replayed" if existing else "projected",
            "projected_rows": projected, **stats}


def project(db, batch_id):
    """Project one captured batch, or roll it back with a value-free discrepancy report."""
    info = {"batch_id": batch_id, "status": "conflict", "source_rows": 0, "projected_rows": 0,
            "endpoint": None, "table": None, "issues": []}
    if not isinstance(batch_id, str) or not _BATCH.fullmatch(batch_id):
        return {**info, "batch_id": None, "issues": [{"code": "invalid_batch_id"}]}
    try:
        with db.transaction():
            return _project(db, batch_id, info)
    except Conflict as exc:
        info["issues"].append(exc.issue)
    except InvalidEvidence as exc:
        info["issues"].append({"code": str(exc)})
    except Exception as exc:
        # Surface DB integrity/type errors without logging private constraint detail.
        # Operational faults (permissions, timeout, disconnect) must propagate.
        code = getattr(exc, "sqlstate", None)
        # 54000 includes an oversized btree key; never shorten original terms.
        if not code or not (code.startswith(("22", "23")) or code == "54000"):
            raise
        info["issues"].append({"code": "projection_sql_conflict", "sqlstate": code})
    return info


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("batches", nargs="*")
    parser.add_argument("--store")
    parser.add_argument("--all-captured", action="store_true")
    args = parser.parse_args()
    if (args.all_captured and (not args.store or args.batches)) or (
            not args.all_captured and (not args.batches or args.store)):
        parser.error("provide batch IDs or --all-captured --store STORE")
    failed = False
    with connect() as db:
        ids = args.batches
        if args.all_captured:
            ids = [r[0] for r in db.execute(
                """SELECT batch_id FROM v6.sys_batch WHERE state='captured' AND store_id=%s
                   AND endpoint=ANY(%s::text[])
                   AND upper(coalesce(scope->'filters'->>'sponsored_type','SP'))='SP'
                   ORDER BY first_day,endpoint,batch_id""",
                (args.store, list(TABLE))).fetchall()]
            if not ids:
                print(json.dumps({"status": "skipped", "issues": [{"code": "no_captured_sp_batches"}]}))
                return 1
        for batch in ids:
            result = project(db, batch)
            print(json.dumps(result, sort_keys=True), flush=True)
            failed |= result["status"] not in {"projected", "replayed"}
    return int(failed)


if __name__ == "__main__":
    raise SystemExit(main())
