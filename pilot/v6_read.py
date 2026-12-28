"""One read path for released product metrics. No latest-batch or live listing fallback."""
from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from decimal import localcontext
import os
import v6_focus as focus
from urllib.parse import urlsplit

from v6_metrics import (ADDITIVE, COUNT_FIELDS, EXTRAS, PERFORMANCE, PT, RATIOS, VERSION,
                        InvalidEvidence, aggregate, decimal)
from v6_store import PRODUCT_FIELDS, canonical
from v6_release import head, manifest_hash

FIELDS = ADDITIVE + EXTRAS
GRAINS = {"day", "week", "month", "period"}
DAY = timedelta(days=1)
_PROJECTION_HIT = ContextVar("v6_product_projection_hit", default=False)
_READ_CONNECTION = ContextVar("v6_read_connection", default=None)


@contextmanager
def snapshot(db):
    """Share one PG snapshot across nested reads on this exact connection."""
    if _READ_CONNECTION.get() is db:
        yield
        return
    with db.transaction():
        db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        token = _READ_CONNECTION.set(db)
        try:
            yield
        finally:
            _READ_CONNECTION.reset(token)


def product_projection_hit():
    """Request-local instrumentation, deliberately excluded from the API payload."""
    return _PROJECTION_HIT.get()


def _date(value):
    if type(value) is date:
        return value
    try:
        parsed = date.fromisoformat(value)
    except (ValueError, TypeError):
        raise InvalidEvidence("invalid_date") from None
    if parsed.isoformat() != value:
        raise InvalidEvidence("invalid_date")
    return parsed


def _list(value):
    if value is None:
        return ()
    if isinstance(value, str):
        value = (value,)
    if not isinstance(value, (list, tuple)) or not value or any(
            not isinstance(v, str) or not v.strip() or "\0" in v for v in value):
        raise InvalidEvidence("invalid_scope_filter")
    return tuple(sorted(set(value)))


@dataclass(frozen=True)
class Filters:
    parents: tuple
    children: tuple
    skus: tuple
    unassigned: bool
    include_unassigned: bool = False
    category: str | None = None

    @classmethod
    def parse(cls, parent_asin, child_asin, sku, unassigned, include_unassigned=False, category=None):
        if category not in (None,"ALL","shower","faucet","tub","unclassified"):
            raise InvalidEvidence("invalid_scope_category")
        if (type(unassigned) is not bool or type(include_unassigned) is not bool
                or unassigned and parent_asin is not None
                or include_unassigned and (unassigned or parent_asin is None)):
            raise InvalidEvidence("conflicting_parent_filter")
        return cls(_list(parent_asin), _list(child_asin), _list(sku), unassigned, include_unassigned, category)


def _time(t):
    return t.astimezone(PT).isoformat(timespec="seconds") if t else None


@dataclass(frozen=True)
class Release:
    store: str
    scope: str
    release_id: int
    start: date
    end: date
    sid: int
    batches: dict
    meta: dict
    updates: dict = field(default_factory=dict)
    published: datetime | None = field(default=None,repr=False)


def _release(db, store, scope_id, release_id, start, end, stage):
    start, end = _date(start), _date(end)
    if (not isinstance(store, str) or not store.strip() or not isinstance(scope_id, str)
            or not scope_id.strip() or type(release_id) is not int or release_id < 1 or end < start):
        raise InvalidEvidence("invalid_release_request")
    if focus.independent():
        from v6_context import current
        release=current(db,store,release_id=release_id)
        if (release.get("release_kind")!="focus" or release["stage"]!=stage or
                release["scope_id"]!=scope_id or release["store_id"]!=store):
            raise InvalidEvidence("invalid_focus_read")
    else:
        release = head(db, store, scope_id, stage=stage, release_id=release_id)
    first, last = release["first"], release["last"]
    meta_row = db.execute("""SELECT sid,currency_code,timezone FROM v6.dim_stores WHERE store_id=%s
                           AND status=1 AND marketplace='US' AND country_code='US'""",
                          (store,)).fetchone()
    if not meta_row:
        raise InvalidEvidence("release_not_available")
    sid, currency, zone = meta_row
    manifest = manifest_hash(stage, store, scope_id, release["batches"])
    if not first <= start <= end <= last or zone != PT.key or currency != "USD":
        raise InvalidEvidence("outside_release_scope")
    if release.get("release_kind")=="focus":
        from v6_focus_release import _verify_dates
        if sid!=release["sid"] or manifest!=release["manifest_sha256"]:
            raise InvalidEvidence("invalid_focus_identity")
        dates=_verify_dates(db,release,start,end)
        updated=[r[3] for r in dates]
        meta=dict(store=store,scope_id=scope_id,release_id=release_id,manifest_sha256=manifest,
                  start=str(start),end=str(end),days=len(dates),currency=currency,timezone=zone,
                  is_intraday=end==last,published_at=_time(release["published"]),stage=stage,
                  dictionary=VERSION,last_closed=str(release["closed_through"]),
                  captured_at=_time(max(r[2] for r in dates)),oldest_capture=_time(min(r[2] for r in dates)),
                  source_updated_at=_time(max(updated)) if all(updated) else None,
                  release_kind="focus",effective_day=str(release["effective_day"]),
                  legacy_release_id=release["legacy_release_id"],focus_active=True)
        return Release(store,scope_id,release_id,start,end,sid,{r[0]:r[1] for r in dates},meta,
                       {r[1]:r[3] for r in dates},release["published"])
    dates = db.execute("""
        SELECT r.report_date,r.batch_id,b.received_at,b.source_updated_at,
               b.state='checked' AND b.verified_at IS NOT NULL AND b.issues->'blocking'='[]'::jsonb
               AND b.expected_rows=b.received_rows AND b.received_rows>0
               AND b.endpoint=%s AND b.sid=%s AND b.currency=%s
               AND b.first_day=r.report_date AND b.last_day=r.report_date
               AND b.scope->>'zone'=%s AND b.scope->'filters'->>'summary_field'='asin'
               AND b.scope->'filters'->>'sid'=%s
               AND EXISTS (SELECT 1 FROM v6.dwd_product_performance_daily d
                           WHERE d.store_id=r.store_id AND d.scope_id=r.scope_id
                             AND d.report_date=r.report_date AND d.batch_id=r.batch_id
                             AND d.sid=b.sid AND d.currency_code=b.currency AND d.source_scope='asin')
        FROM v6.sys_release_day r
        JOIN v6.sys_batch b ON b.batch_id=r.batch_id AND b.store_id=r.store_id AND b.scope_id=r.scope_id
        WHERE r.release_id=%s AND r.store_id=%s AND r.scope_id=%s AND r.report_date BETWEEN %s AND %s
        ORDER BY r.report_date""",
        (PERFORMANCE, sid, currency, zone, str(sid), release_id, store, scope_id, start, end)).fetchall()
    if len(dates) != (end - start).days + 1 or any(
            row[0] != start + n * DAY for n, row in enumerate(dates)):
        raise InvalidEvidence("release_day_gap")
    if (any(row[4] is not True or release["batches"].get(row[0]) != row[1] for row in dates)
            or len({row[1] for row in dates}) != len(dates)):
        raise InvalidEvidence("invalid_release_batch")
    updated = [r[3] for r in dates]
    meta = {"store": store, "scope_id": scope_id, "release_id": release_id, "manifest_sha256": manifest,
            "start": str(start), "end": str(end), "days": len(dates), "currency": currency, "timezone": zone,
            "is_intraday": release["intraday"] and end==last, "published_at": _time(release["published"]),
            "stage": stage, "dictionary": VERSION,
            "last_closed": str(release["closed_through"]) if release["closed_through"] else None,
            "captured_at": _time(max(r[2] for r in dates)),
            "oldest_capture": _time(min(r[2] for r in dates)),
            "source_updated_at": _time(max(updated)) if all(updated) else None}
    return Release(store, scope_id, release_id, start, end, sid, {r[0]: r[1] for r in dates}, meta)


def _spans(start, end, grain):
    if grain not in GRAINS:
        raise InvalidEvidence("invalid_grain")
    d = start
    while True:
        if grain == "day":
            through = d
        elif grain == "week":
            through = d + (6 - d.weekday()) * DAY
        elif grain == "month":
            through = (d.replace(day=28) + 4 * DAY).replace(day=1) - DAY
        else:
            through = end
        yield d, min(end, through)
        if through >= end:
            break
        d = through + DAY


def _references(db, release, spans):
    """Match every selected day -> batch ID, not just the dates or the grand totals."""
    if focus.active():
        # A store-wide period receipt cannot authenticate a subset's ownership.
        return {}
    requested = [{"lo": str(a), "hi": str(b),
                  "daily": {str(d): bid for d, bid in release.batches.items() if a <= d <= b}}
                 for a, b in sorted(set(spans)) if a < b]
    if not requested:
        return {}
    result = db.execute("""
        WITH request AS (SELECT * FROM jsonb_to_recordset(%s::jsonb) AS x(lo date,hi date,daily jsonb))
        SELECT DISTINCT ON (x.lo,x.hi) x.lo,x.hi,b.batch_id
        FROM request x JOIN v6.sys_reconciliation c
          ON c.first_day=x.lo AND c.last_day=x.hi AND c.inputs->'daily'=x.daily
        JOIN v6.sys_batch b ON b.batch_id=c.inputs->>'reference'
          AND b.store_id=c.store_id AND b.scope_id=c.scope_id
          AND b.first_day=x.lo AND b.last_day=x.hi
        JOIN v6.sys_release r ON r.release_id=%s AND r.store_id=c.store_id AND r.scope_id=c.scope_id
        WHERE c.store_id=%s AND c.scope_id=%s AND c.kind='period_v1' AND c.outcome='matched'
          AND c.checked_at<=r.published_at AND b.verified_at<=r.published_at
          AND (c.inputs->>'stage' IS NULL OR c.inputs->>'stage'=%s)
          AND NOT EXISTS (
              SELECT FROM v6.sys_reconciliation n
              WHERE n.store_id=c.store_id AND n.scope_id=c.scope_id AND n.kind=c.kind
                AND n.first_day=x.lo AND n.last_day=x.hi AND n.inputs->'daily'=x.daily
                AND n.checked_at<=r.published_at
                AND (n.inputs->>'stage' IS NULL OR n.inputs->>'stage'=%s)
                AND (n.checked_at,n.check_id)>(c.checked_at,c.check_id))
          AND c.results->>'difference_count'='0' AND c.results->'fields' @> %s::jsonb
          AND (%s='preview' OR b.source_kind='response')
          AND b.state='checked' AND b.verified_at IS NOT NULL AND b.endpoint=%s AND b.sid=%s
          AND b.issues->'blocking'='[]'::jsonb
          AND b.currency=%s AND b.scope->'filters'->>'summary_field'='asin'
          AND b.scope->'filters'->>'sid'=%s
          AND b.scope->>'zone'=%s AND b.received_rows=b.expected_rows AND b.received_rows>0
        ORDER BY x.lo,x.hi,b.received_at DESC,b.batch_id DESC""",
        (canonical(requested), release.release_id, release.store, release.scope,
         release.meta["stage"], release.meta["stage"], canonical(ADDITIVE), release.meta["stage"],
         PERFORMANCE, release.sid,
         release.meta["currency"], str(release.sid), PT.key)).fetchall()
    return {(a, b): batch for a, b, batch in result}


def _facts(release, filters, *, constrain_release=False):
    # Constrain both the partition key and the entire release binding. Never
    # expand SKU arrays into the metric relation.
    tables=focus.tables(release.meta)
    sql = f"""
        FROM {tables.days} r
        JOIN {tables.day_facts} d
          ON d.store_id=r.store_id AND d.scope_id=r.scope_id
          AND d.batch_id=r.batch_id AND d.report_date=r.report_date
        WHERE r.release_id=%s AND d.store_id=%s AND d.scope_id=%s
          AND d.report_date BETWEEN %s AND %s AND d.sid=%s
          AND d.currency_code=%s AND d.source_scope='asin'"""
    args = [release.release_id, release.store, release.scope, release.start,
            release.end, release.sid, release.meta["currency"]]
    if focus.active():
        if (not set(filters.parents) <= focus.PARENTS or not set(filters.children) <= focus.CHILDREN
                or filters.parents and filters.children and
                any(not any(child in focus.members(parent) for parent in filters.parents)
                    for child in filters.children)):
            raise InvalidEvidence("outside_pilot_products")
        sql += " AND "+focus.SQL_FOCUS("d")
    if constrain_release:
        # Partition pruning on d alone does not bound the index scan on r.
        sql += " AND r.report_date BETWEEN %s AND %s"
        args.extend((release.start,release.end))
    parent_sql = ("(d.parent_asin=ANY(%s::text[]) OR d.parent_asin IS NULL)"
                  if filters.include_unassigned else "d.parent_asin=ANY(%s::text[])")
    for clause, values in ((parent_sql, filters.parents),
                           ("d.child_asin=ANY(%s::text[])", filters.children),
                           ("d.seller_skus && %s::text[]", filters.skus)):
        if values:
            sql += " AND " + clause
            args.append(list(values))
    if filters.unassigned:
        sql += " AND d.parent_asin IS NULL"
    if filters.category not in (None,"ALL"):
        sql += """ AND coalesce((SELECT category FROM v6.dim_parent_categories c
                   WHERE c.store_id=d.store_id AND c.parent_asin=d.parent_asin),'unclassified')=%s"""
        args.append(filters.category)
    return sql, args


# Preserve unknown extras instead of letting SQL SUM silently ignore them.
_SUMS = ", ".join(
    f"CASE WHEN count(d.{PRODUCT_FIELDS[k]})=count(*) THEN sum(d.{PRODUCT_FIELDS[k]}) END AS {k}"
    for k in FIELDS)
_DIRECT = ", ".join(f"min(d.{k}) AS {k}" for k in RATIOS)
_STATS = f"count(*) AS n,count(DISTINCT d.report_date) AS days,{_SUMS},{_DIRECT}"
_KEYS = ("n", "days", *FIELDS, *RATIOS)


def _metrics(row, start, end, single_child, *, reference=None, control=None):
    expected = (end - start).days + 1
    if row is None:
        return {"values": dict.fromkeys((*FIELDS, *RATIOS)), "sources": dict.fromkeys(RATIOS, "not_returned"),
                "display": dict.fromkeys(RATIOS), "row_count": 0, "dictionary": VERSION,
                "basis": "not_returned", "observed_days": 0, "expected_days": expected, "reference_batch": None}
    if not row["n"] or not 1 <= row["days"] <= expected or single_child and row["n"] != row["days"]:
        raise InvalidEvidence("invalid_product_grain")
    original = single_child and start == end
    basis = "lingxing_day" if original else "ratio_of_sums"
    values = dict(row)
    if (single_child and not original and expected == row["days"] and reference and control
            and all(decimal(control[k], k) == row[k] for k in ADDITIVE)):
        values.update({k: control[k] for k in RATIOS})
        basis, original = "lingxing_period", True
    with localcontext() as ctx:
        ctx.prec = 60
        result = aggregate([values], original=original, period_fallback=basis=="lingxing_period")
    if basis=="lingxing_period" and "lingxing" not in result["sources"].values():
        basis = "ratio_of_sums"
    for field in COUNT_FIELDS & result["values"].keys():
        if result["values"][field] is not None:
            result["values"][field] = int(result["values"][field])
    result.update(basis=basis, row_count=row["n"], observed_days=row["days"], expected_days=expected,
                  reference_batch=reference if basis == "lingxing_period" else None)
    return result


def _controls(db, references, child):
    if not references:
        return {}
    rows = db.execute("""SELECT batch_id,raw_payload FROM v6.ods_record
                        WHERE batch_id=ANY(%s::text[]) AND raw_payload#>>'{asins,0,asin}'=%s""",
                      (list(references.values()), child)).fetchall()
    if len(rows) != len(references) or len(dict(rows)) != len(rows):
        raise InvalidEvidence("period_child_not_unique")
    return dict(rows)


def overview(db, store, scope_id, release_id, start, end, *, grain="day",
             parent_asin=None, child_asin=None, sku=None, unassigned=False, include_unassigned=False,
             stage="verified", category=None):
    """Total and series for dashboards, reports, exports and question answering."""
    filters = Filters.parse(parent_asin, child_asin, sku, unassigned, include_unassigned, category)
    with snapshot(db):
        release = _release(db, store, scope_id, release_id, start, end, stage)
        if category is not None:
            release.meta.update(category=category, category_basis="current_parent_configuration")
        full = release.start, release.end
        spans = list(_spans(*full, grain))
        source, args = _facts(release, filters, constrain_release=True)
        bucket = {
            "day": "d.report_date",
            "week": "date_trunc('week',d.report_date::timestamp)::date",
            "month": "date_trunc('month',d.report_date::timestamp)::date",
            "period": "NULL::date",
        }[grain]
        grouping = "" if grain == "period" else f"GROUP BY GROUPING SETS (({bucket}),())"
        from v6_pc_pages import aggregate_rows
        def load():
            return db.execute(f"SELECT {bucket},{_STATS} {source} {grouping}", tuple(args)).fetchall()
        rows = load() if focus.active() else aggregate_rows(db,release,filters,grain,load)
        grouped = {max(when, release.start) if when else None: dict(zip(_KEYS, data))
                   for when, *data in rows}
        if not grouped.get(None, {}).get("n"):
            raise InvalidEvidence("no_matching_rows")
        single = len(filters.children) == 1
        eligible = [(a, b) for a, b in spans
                    if grouped.get(a, {}).get("days") == (b - a).days + 1]
        if grouped[None]["days"] == release.meta["days"]:
            eligible.append(full)
        refs = _references(db, release, eligible) if single else {}
        controls = _controls(db, refs, filters.children[0]) if refs else {}

        def measure(key, span):
            ref = refs.get(span)
            return _metrics(grouped.get(key), *span, single, reference=ref, control=controls.get(ref))

        total = measure(None, full)
        series = [{"start": str(a), "end": str(b), **(total if grain == "period" else measure(a, (a, b)))}
                  for a, b in spans]
        return {"meta": release.meta, "grain": grain, "total": total, "series": series}


_GROUP = {"parent": "coalesce('parent:'||d.parent_asin,'unassigned:'||d.child_asin)",
          "child": "'child:'||d.child_asin"}
_TITLE = """coalesce(
    CASE WHEN jsonb_typeof(d.raw_payload->'item_name')='string'
         THEN nullif(btrim(d.raw_payload->>'item_name'),'') END,
    CASE WHEN jsonb_typeof(d.raw_payload->'local_name')='string'
         THEN nullif(btrim(d.raw_payload->>'local_name'),'') END)"""


def _search(text):
    if not isinstance(text, str) or "\0" in text:
        raise InvalidEvidence("invalid_search")
    text = text.strip()
    if not text:
        return "", []
    # Search selects products, not isolated days. Wildcards are literal text.
    fields = ["d.child_asin", "d.parent_asin", "array_to_string(d.seller_skus,chr(31))", _TITLE]
    return " HAVING bool_or(" + " OR ".join(
        f"strpos(lower({field}),lower(%s))>0" for field in fields) + ")", [text] * len(fields)


def _sort(sort, direct):
    if sort in FIELDS or sort == "child_count":
        return "g." + sort
    if sort in RATIOS:
        numerator, denominator = RATIOS[sort]
        ratio = f"CASE WHEN g.{denominator}>0 THEN g.{numerator}/g.{denominator} END"
        if direct:
            # An exact daily child receipt sorts by its actual source value, including NULL.
            return f"g.{sort}"
        return f"coalesce((g.control->>'{sort}')::numeric,{ratio})"
    if sort == "parent_asin":
        return 'g.parents[1] COLLATE "C"'
    if sort == "child_asin":
        return 'g.representative COLLATE "C"'
    raise InvalidEvidence("invalid_product_sort")


def _period_join(reference, expected_days):
    if not reference:
        return "NULL::jsonb AS control", "", []
    match = " AND ".join(f"(c.raw_payload->>'{k}')::numeric=g.{k}" for k in ADDITIVE)
    select = ",".join(f"'{k}',c.raw_payload->'{k}'" for k in (*ADDITIVE, *RATIOS))
    value = f"CASE WHEN c.batch_id IS NOT NULL THEN jsonb_build_object({select}) END AS control"
    join = f"""LEFT JOIN v6.ods_record c ON c.batch_id=%s
        AND c.raw_payload#>>'{{asins,0,asin}}'=g.representative
        AND g.days=%s AND {match}"""
    return value, join, [reference, expected_days]


def _metric_limits(limits, direct):
    """Filter the selected grain before ranking. Compare against the displayed percent scale."""
    conditions, params = [], []
    for key, value in (limits or {}).items():
        if value is None or (key == "has_spend" and not value):
            continue
        if key == "has_spend":
            conditions.append("g.spend > 0")
            continue
        name, _, bound = key.rpartition("_")
        column = {"sales": "amount", "ad_orders": "ad_order_quantity"}.get(name, name)
        if column not in ("amount", "spend", "ad_order_quantity", *RATIOS) or bound not in ("min","max"):
            raise InvalidEvidence("invalid_product_limit")
        expr = _sort(column, direct)
        if column in RATIOS:
            scale = 100 if column in ("acos", "tacos") else 1
            expr = f"round(({expr}) * {scale}, 2)"
        op = ">=" if bound == "min" else "<="
        conditions.append(f"{expr} {op} %s")
        params.append(decimal(value, column))
    return (" WHERE " + " AND ".join(conditions) if conditions else ""), params


def _page(db, release, filters, level, page, page_size, search, sort, descending, reference, limits=None):
    # Large unfiltered parent windows do not need 15 measures and three
    # DISTINCT aggregates for every family just to rank a small first page.
    if (level == "parent" and sort in ("amount", "spend") and search == "" and not limits
            and reference is None and page_size <= 100 and release.meta["days"] >= 30
            and not (filters.parents or filters.children or filters.skus or filters.unassigned)
            and filters.category in (None, "ALL")):
        return _parent_page(db, release, filters, page, page_size, sort, descending)
    return _general_page(db, release, filters, level, page, page_size, search, sort, descending, reference, limits)


def _restrict_keys(level, keys):
    """Translate generated group keys to predicates on the indexed physical columns."""
    parents, children = [], []
    for key in keys:
        prefix, _, asin = key.partition(":")
        if not asin or prefix not in (("parent", "unassigned") if level == "parent" else ("child",)):
            raise InvalidEvidence("invalid_product_group_key")
        (parents if prefix == "parent" else children).append(asin)
    clauses, args = [], []
    if parents:
        clauses.append("d.parent_asin=ANY(%s::text[])")
        args.append(parents)
    if children:
        # An orphan ASIN may also have days under a parent in this window.
        unassigned = "d.parent_asin IS NULL AND " if level == "parent" else ""
        clauses.append("(" + unassigned + "d.child_asin=ANY(%s::text[]))")
        args.append(children)
    return " AND (" + " OR ".join(clauses) + ")", args


def _parent_page(db, release, filters, page, page_size, sort, descending):
    """Rank all families once and aggregate only page members in the same read snapshot."""
    source, args = _facts(release, filters)
    column = {"amount": "amount", "spend": "spend"}[sort]
    direction = "DESC" if descending else "ASC"
    offset = (page - 1) * page_size
    # Amount and spend are NOT NULL in the daily fact table. No extra fields
    # and no SKU expansion may participate in the ranking relation.
    scores = db.execute(f"""
        WITH totals AS (
          SELECT {_GROUP['parent']} AS group_key, sum(d.{column}) AS score
          {source} GROUP BY 1
        ), ranked AS (
          SELECT group_key, row_number() OVER (
            ORDER BY score {direction} NULLS LAST, group_key COLLATE "C" ASC
          ) AS position FROM totals
        )
        SELECT t.n, r.group_key FROM (SELECT count(*) AS n FROM totals) t
        LEFT JOIN ranked r ON r.position BETWEEN %s AND %s ORDER BY r.position""",
        (*args, offset + 1, offset + page_size)).fetchall()
    total = scores[0][0]
    keys = [key for _, key in scores if key is not None]
    if not keys:
        return total, []
    restriction, values = _restrict_keys("parent", keys)
    # Each parent key determines exactly one parent, including NULL for
    # unassigned rows. Fall back to array_agg(DISTINCT ...) for child views.
    records = db.execute(f"""
        SELECT {_GROUP['parent']} AS group_key,min(d.child_asin),
               count(DISTINCT d.child_asin),ARRAY[min(d.parent_asin)],{_STATS}
        {source} {restriction} GROUP BY 1""", (*args, *values)).fetchall()
    by_key = {key: dict(group_key=key, representative=child, child_count=count, parents=parents,
                        control=None, **dict(zip(_KEYS, metrics, strict=True)))
              for key,child,count,parents,*metrics in records}
    if len(records) != len(keys) or set(by_key) != set(keys):
        raise InvalidEvidence("product_page_scope_mismatch")
    return total, [dict(by_key[key], position=i) for i,key in enumerate(keys,offset+1)]


def _general_page(db, release, filters, level, page, page_size, search, sort, descending, reference, limits=None):
    source, args = _facts(release, filters)
    where, search_args = _search(search)
    control, join, period_args = _period_join(reference, release.meta["days"])
    direct = level == "child" and release.start == release.end
    order = _sort(sort, direct)
    predicate, values = _metric_limits(limits, direct)
    direction = "DESC" if descending else "ASC"
    sql = f"""
        WITH grouped AS (
          SELECT {_GROUP[level]} AS group_key,min(d.child_asin) AS representative,
                 count(DISTINCT d.child_asin) AS child_count,
                 array_agg(DISTINCT d.parent_asin ORDER BY d.parent_asin) AS parents,
                 {_STATS}
          {source} GROUP BY 1 {where}
        ), attributed AS (
          SELECT g.*,{control} FROM grouped g {join}
        ), eligible AS (
          SELECT g.* FROM attributed g {predicate}
        ), ranked AS (
          SELECT g.*,row_number() OVER (
              ORDER BY {order} {direction} NULLS LAST,g.group_key COLLATE "C" ASC
          ) AS position FROM eligible g
        )
        SELECT t.n,to_jsonb(p) FROM (SELECT count(*) AS n FROM eligible) t
        LEFT JOIN ranked p ON p.position BETWEEN %s AND %s ORDER BY p.position"""
    args += search_args + period_args + values + [(page - 1) * page_size + 1, page * page_size]
    rows = db.execute(sql, tuple(args)).fetchall()
    return rows[0][0], [row for _, row in rows if row is not None]


def _image(value):
    if not isinstance(value, str):
        return None
    try:
        url = urlsplit(value)
        if (url.scheme == "https" and url.hostname and not url.username and not url.password
                and not url.query and not url.fragment and not any(c.isspace() for c in value)):
            return value
    except ValueError:
        pass
    return None


def _focus_labels(db,release,filters,level,keys):
    """Compute row clocks for exactly the same children and dates as the displayed totals."""
    if release.updates.keys()!=set(release.batches.values()):
        raise InvalidEvidence("incomplete_focus_label_evidence")
    source,args=_facts(release,filters,constrain_release=True)
    sql=f"""
        WITH items AS MATERIALIZED (
            SELECT {_GROUP[level]} AS group_key,d.report_date,d.captured_at,d.batch_id,d.child_asin,
                   d.seller_skus,{_TITLE} AS title,d.raw_payload->>'_prior_batch' AS prior,
                   CASE WHEN jsonb_typeof(d.raw_payload->'small_image_url')='string'
                        THEN d.raw_payload->>'small_image_url' END AS image
            {source} AND {_GROUP[level]}=ANY(%s::text[])
        ), latest AS MATERIALIZED (
            SELECT DISTINCT ON (group_key) group_key,title,image
            FROM items ORDER BY group_key,report_date DESC,captured_at DESC,child_asin COLLATE "C"
        ), history AS (
            SELECT i.group_key,max(i.captured_at) FILTER(WHERE i.prior IS NULL) AS captured,
                   CASE WHEN bool_and(i.prior IS NOT NULL OR b.updated IS NOT NULL)
                        THEN max(b.updated) FILTER(WHERE i.prior IS NULL) END AS updated,
                   jsonb_agg(DISTINCT jsonb_build_array(i.report_date,i.batch_id,i.child_asin,i.prior))
                       FILTER(WHERE i.prior IS NOT NULL) AS carried,
                   array_agg(DISTINCT s.sku ORDER BY s.sku) FILTER(WHERE s.sku IS NOT NULL) AS skus
            FROM items i JOIN unnest(%s::text[],%s::timestamptz[]) b(batch_id,updated) USING(batch_id)
            LEFT JOIN LATERAL unnest(i.seller_skus) AS s(sku) ON true GROUP BY i.group_key
        )
        SELECT group_key,title,image,captured,updated,skus,carried FROM latest JOIN history USING(group_key)"""
    rows=db.execute(sql,(*args,keys,list(release.updates),list(release.updates.values()))).fetchall()
    if any(row[-1] for row in rows):
        from v6_product_clocks import resolve
        return _label_result(resolve(db,release,rows),keys)
    return _label_result([row[:-1] for row in rows],keys)


def _labels(db, release, filters, level, keys):
    if not keys:
        return {}
    if release.meta.get("release_kind")=="focus":
        return _focus_labels(db,release,filters,level,keys)
    if len(keys) > 100:
        return _general_labels(db, release, filters, level, keys)
    source, args = _facts(release, filters)
    restriction, values = _restrict_keys(level, keys)
    # A year of titles may include a full JSON payload per child and day.
    # Materialize only narrow identities, then look up exactly one title/image
    # per group using the same batch/date/ASIN primary key as the original row.
    sql = f"""
        WITH items AS MATERIALIZED (
            SELECT {_GROUP[level]} AS group_key,d.report_date,d.captured_at,d.batch_id,
                   d.child_asin,d.seller_skus
            {source} {restriction}
        ), latest AS MATERIALIZED (
            SELECT DISTINCT ON (group_key) group_key,report_date,batch_id,child_asin
            FROM items ORDER BY group_key,report_date DESC,captured_at DESC,child_asin COLLATE "C"
        ), history AS (
            SELECT i.group_key,max(i.captured_at) AS captured,
                   CASE WHEN count(b.source_updated_at)=count(*) THEN max(b.source_updated_at) END AS updated,
                   array_agg(DISTINCT s.sku ORDER BY s.sku) FILTER(WHERE s.sku IS NOT NULL) AS skus
            FROM items i JOIN {focus.tables(release.meta).batches} b ON b.batch_id=i.batch_id
            LEFT JOIN LATERAL unnest(i.seller_skus) AS s(sku) ON true GROUP BY i.group_key
        )
        SELECT group_key,{_TITLE} AS title,
               CASE WHEN jsonb_typeof(d.raw_payload->'small_image_url')='string'
                    THEN d.raw_payload->>'small_image_url' END AS image,
               captured,updated,skus FROM latest l JOIN history USING(group_key)
        CROSS JOIN LATERAL (
            SELECT raw_payload FROM {focus.tables(release.meta).facts} t
            WHERE t.store_id=%s AND t.scope_id=%s AND t.batch_id=l.batch_id
              AND t.report_date=l.report_date AND t.child_asin=l.child_asin
            LIMIT 1
        ) d"""
    rows = db.execute(sql, (*args, *values, release.store, release.scope)).fetchall()
    return _label_result(rows, keys)


def _general_labels(db, release, filters, level, keys):
    if not keys:
        return {}
    if release.meta.get("release_kind")=="focus":
        return _focus_labels(db,release,filters,level,keys)
    source, args = _facts(release, filters)
    # Unnest only after paging. No metric columns participate in this relation.
    sql = f"""
        WITH items AS MATERIALIZED (
            SELECT {_GROUP[level]} AS group_key,d.report_date,d.captured_at,d.batch_id,d.child_asin,
                   d.seller_skus,d.raw_payload
            {source} AND {_GROUP[level]}=ANY(%s::text[])
        ), latest AS MATERIALIZED (
            SELECT DISTINCT ON (group_key) group_key,raw_payload
            FROM items ORDER BY group_key,report_date DESC,captured_at DESC,child_asin COLLATE "C"
        ), history AS (
            SELECT i.group_key,max(i.captured_at) AS captured,
                   CASE WHEN count(b.source_updated_at)=count(*) THEN max(b.source_updated_at) END AS updated,
                   array_agg(DISTINCT s.sku ORDER BY s.sku) FILTER(WHERE s.sku IS NOT NULL) AS skus
            FROM items i JOIN {focus.tables(release.meta).batches} b ON b.batch_id=i.batch_id
            LEFT JOIN LATERAL unnest(i.seller_skus) AS s(sku) ON true GROUP BY i.group_key
        )
        SELECT group_key,{_TITLE} AS title,
               CASE WHEN jsonb_typeof(d.raw_payload->'small_image_url')='string'
                    THEN d.raw_payload->>'small_image_url' END AS image,
               captured,updated,skus FROM latest d JOIN history USING(group_key)"""
    rows = db.execute(sql, tuple(args + [keys])).fetchall()
    return _label_result(rows, keys)


def _label_result(rows, keys):
    labels = {key: {"title": title, "small_image_url": _image(image), "seller_skus": skus or [],
                    "captured_at": _time(captured), "source_updated_at": _time(updated)}
              for key, title, image, captured, updated, skus in rows}
    if len(rows) != len(keys) or len(labels) != len(keys) or set(labels) != set(keys):
        raise InvalidEvidence("product_label_scope_mismatch")
    return labels


# PostgreSQL combines only adjacent business dates. Return closed PT dates
# without asking the driver to adapt multirange values or sending one row/day.
DAY_RANGES = """ARRAY(SELECT ARRAY[lower(span),upper(span)-1]
                      FROM unnest(active_days) AS days(span) ORDER BY lower(span))"""


def _child_history(db, release, filters, rows):
    """Recover only discontinuous/changed links, from the exact filtered fact set."""
    history, uncertain = {}, []
    for row in rows:
        child = row["representative"]
        if len(row["parents"]) == 1 and row["days"] == release.meta["days"]:
            history[child] = [(release.start, release.end, row["parents"][0])]
        else:
            uncertain.append(child)
            history[child] = []
    if not uncertain:
        return history
    source, args = _facts(release, filters)
    records = db.execute(f"""
        WITH links AS (
            SELECT d.child_asin,d.parent_asin,
                   range_agg(daterange(d.report_date,d.report_date,'[]')) AS active_days
            {source} AND d.child_asin=ANY(%s::text[])
            GROUP BY d.child_asin,d.parent_asin
        )
        SELECT child_asin,parent_asin,{DAY_RANGES} FROM links""",
        (*args, uncertain)).fetchall()
    for child, parent, spans in records:
        history[child].extend((first, last, parent) for first, last in spans)
    for row in rows:
        spans = history[row["representative"]]
        spans.sort(key=lambda x: x[0])
        if ({p for _, _, p in spans} != set(row["parents"])
                or any(not release.start <= a <= b <= release.end for a, b, _ in spans)
                or any(right[0] <= left[1] for left, right in zip(spans, spans[1:]))
                or sum((b-a).days+1 for a, b, _ in spans) != row["days"]):
            raise InvalidEvidence("product_membership_mismatch")
    return history


def products(db, store, scope_id, release_id, start, end, *, level="parent", page=1, page_size=50,
             search="", sort="amount", descending=True, parent_asin=None, child_asin=None,
             sku=None, unassigned=False, include_unassigned=False, stage="verified", category=None, limits=None):
    """Stable PostgreSQL pagination at the requested product level within one release."""
    _PROJECTION_HIT.set(False)
    if (level not in _GROUP or type(page) is not int or page < 1 or type(page_size) is not int
            or not 1 <= page_size <= 500 or type(descending) is not bool):
        raise InvalidEvidence("invalid_product_page")
    filters = Filters.parse(parent_asin, child_asin, sku, unassigned, include_unassigned, category)
    with snapshot(db):
        release = _release(db, store, scope_id, release_id, start, end, stage)
        span = release.start, release.end
        reference = _references(db, release, [span]).get(span) if level == "child" else None
        cached = None
        if not focus.active() and not limits and stage == "preview" and os.environ.get("RUIYI_V6_PRODUCT_ACCELERATION") == "1":
            from v6_acceleration import lookup
            cached = lookup(db, release, filters, level, page, page_size, search, sort, descending, reference)
        if cached is None:
            def query_facts():
                total, rows = _page(db, release, filters, level, page, page_size, search, sort, descending, reference, limits)
                labels = _labels(db, release, filters, level, [r["group_key"] for r in rows])
                return total, rows, labels
            if not focus.active() and os.environ.get("RUIYI_V6_PC_FAST") == "1":
                from v6_pc_pages import cached_page
                (total, rows, labels), hit = cached_page(db, release, filters, level, page, page_size,
                                                       search, sort, descending, reference, limits, query_facts)
                _PROJECTION_HIT.set(hit)
            else:
                total, rows, labels = query_facts()
        else:
            total, rows, labels = cached
            _PROJECTION_HIT.set(True)
        history = _child_history(db, release, filters, rows) if level == "child" else {}
        categories, revisions = {}, {}
        if category is not None:
            ids = sorted({p for r in rows for p in r["parents"] if p})
            for parent, code, revision in db.execute("""SELECT parent_asin,category,revision
                       FROM v6.dim_parent_categories WHERE store_id=%s AND parent_asin=ANY(%s::text[])""",
                       (store,ids)).fetchall():
                categories[parent] = code
                revisions[parent] = revision
            release.meta.update(category=category, category_basis="current_parent_configuration",
                                category_revisions={p: revisions.get(p) for p in ids})
        release.meta["assignment_basis"] = "release_business_day"
        items = []
        for row in rows:
            key = row["group_key"]
            parents = row["parents"]
            parent = parents[0] if len(parents) == 1 else None
            child = row["representative"] if level == "child" or parent is None else None
            assignment = "mixed" if len(parents) > 1 else "unassigned" if parent is None else "assigned"
            metrics = _metrics(row, *span, level == "child", reference=reference, control=row.get("control"))
            items.append({"group_key": key, "child_asin": child, "parent_asin": parent,
                          "parent_asins": parents, "assignment": assignment,
                          "child_count": row["child_count"], **labels[key], **metrics})
            if category is not None:
                codes = {categories.get(p) or "unclassified" for p in parents}
                items[-1]["category"] = next(iter(codes)) if len(codes)==1 else "mixed"
            if level == "child":
                items[-1]["assignment_history"] = [
                    {"start_date": str(a), "end_date": str(b), "parent_asin": p,
                     **({"category": categories.get(p) or "unclassified",
                         "category_revision": revisions.get(p)} if category is not None else {})}
                    for a, b, p in history[child]]
        return {"meta": release.meta, "level": level, "page": page, "page_size": page_size,
                "total": total, "items": items}
