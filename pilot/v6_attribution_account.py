"""Private, read-only account report evidence for one authorized SP group-day.

The caller must first prove the day-specific group roster and select the sealed
capture in the same snapshot. Raw dictionaries are for internal arithmetic only.
"""
from __future__ import annotations

from datetime import date, datetime, timezone
import re

from lx_contract import strict_loads
import v6_focus as focus
import v6_mcp_product as sp
import v6_term_seal as terms
from v6_lingxing_pg import bound
from v6_lingxing_read import clean_keys
from v6_metrics import InvalidEvidence, PT
from v6_release import require
from v6_store import canonical


_HASH = re.compile("[0-9a-f]{64}")
# Pin the entire manifest. Only fetch compressed bytes for pages containing
# the target group (or the one page proving an empty account day).
_PRODUCT_PAGES = f"""
    SELECT p.page_no,p.row_count,p.received_at,p.request,p.body_sha256,p.gzip_sha256,p.items_sha256,
           (sha256(p.body_gzip)=p.gzip_sha256 AND t.n=p.row_count AND t.sha=p.items_sha256) AS intact,
           CASE WHEN t.wanted OR p.row_count=0 THEN p.body_gzip END
    FROM lx_source.product_day_page p
    CROSS JOIN LATERAL (
        SELECT count(*) AS n,{sp._SUM} AS sha,
               bool_or(i.ad_type='SP' AND i.campaign_id=%s AND i.group_id=%s) AS wanted
        FROM lx_source.product_day_item i
        WHERE i.store_id=p.store_id AND i.capture_id=p.capture_id AND i.page_no=p.page_no
    ) t
    WHERE p.store_id=%s AND p.capture_id=%s ORDER BY p.page_no
"""


def _group_rows(db, store, key, cid, gid, *, product):
    table, columns = ("product_day_item", sp._ITEM) if product else ("term_item", terms._ITEM)
    return db.execute(f"""SELECT {columns} FROM lx_source.{table}
        WHERE store_id=%s AND capture_id=%s AND ad_type='SP' AND campaign_id=%s AND group_id=%s
        ORDER BY page_no,row_no""", (store, key, cid, gid)).fetchall()


def _raw_page(scope, day, raw):
    """Validate optional scope echoes too. Ordinals include the summary at 1."""
    store, sid, profile = scope
    doc = strict_loads(raw)
    data = doc["data"]
    rows = data["data"]
    require(isinstance(rows, list) and clean_keys(doc), "invalid_attribution_body")
    for x in (doc, data, *rows):
        require((x.get("sid") is None or str(x["sid"]) == str(sid))
                and (x.get("profile_id") is None or str(x["profile_id"]) == profile)
                and (x.get("store_name") is None or str(x["store_name"]).lower() == store.lower())
                and x.get("store_country") in (None, "US") and x.get("currency_code") in (None, "USD")
                and x.get("report_date") in (None, str(day), f"{day} - {day}"),
                "invalid_attribution_scope")
    return rows


def _products(db, scope, day, cid, gid, capture):
    from v6_gap_audit import _original

    key, manifest, seen, count = capture
    store, _, profile = scope
    meta = db.execute("""SELECT first_seen,page_count,recovered,sheet_totals
        FROM lx_source.product_day_batch
        WHERE store_id=%s AND sid=%s AND profile_id=%s AND report_day=%s AND capture_id=%s
          AND manifest_sha256=%s AND last_seen=%s AND row_count=%s AND tool_id=%s
          AND status=CASE WHEN row_count=0 THEN 'empty' ELSE 'checked' END
          AND last_seen<=sealed_at AND sealed_at<=statement_timestamp()""",
        (*scope, day, *capture, sp.AD_PRODUCT)).fetchone()
    require(meta, "missing_attribution_product_batch")
    first, n, recovered, totals = meta
    age = (seen.astimezone(PT).date() - day).days
    require(type(recovered) is bool and (3 <= age <= 365 if recovered else 0 <= age <= 2)
            and first.astimezone(PT).date() == seen.astimezone(PT).date()
            and n == max(1, (count + sp.LENGTH - 1) // sp.LENGTH) <= sp.MAX_PAGES,
            "invalid_attribution_product_batch")
    trace, parts, facts, result = [], [], [], []
    previous = first.astimezone(timezone.utc)
    for no, size, at, query, sha, zipped, typed, ok, body in db.execute(
            _PRODUCT_PAGES, (cid, gid, store, key)):
        stamp = at.astimezone(timezone.utc)
        require(ok is True and no == len(parts) + 1 <= n
                and size == min(sp.LENGTH, count - (no - 1) * sp.LENGTH)
                and previous <= stamp <= seen.astimezone(timezone.utc)
                and (no != 1 or stamp == previous) and (no != n or stamp == seen.astimezone(timezone.utc))
                and canonical(query) == canonical(sp.parameters(profile, day, no)),
                "invalid_attribution_product_page")
        previous = stamp
        trace.append([sp._instant(at), query, sha])
        parts.append([no, size, zipped.hex(), typed])
        if body is None and count:
            continue
        raw = _original(body, zipped, sha)
        total, head, rows = sp._parse(scope, day, raw, no, _recovery=recovered)
        require(total == count and len(rows) == size and head == totals,
                "invalid_attribution_product_header")
        source = _raw_page(scope, day, raw)
        before = len(facts)
        for ordinal, row in enumerate(rows, 2):
            if row[:3] == ("SP", cid, gid):
                require(row[4] in focus.CHILDREN, "unapproved_attribution_asin")
                facts.append((store, key, no, ordinal, *row))
                result.append(source[ordinal - 1])
        require(not count or len(facts) > before, "invalid_attribution_product_location")
    require(len(parts) == n and sp._identity(scope, day, trace) == key
            and sp._manifest(scope, day, key, parts, totals) == manifest
            and len({r[7] for r in facts}) == len(facts)
            and facts == _group_rows(db, store, key, cid, gid, product=True),
            "invalid_attribution_product_projection")
    return result


def _terms(db, scope, day, cid, gid, capture):
    key, manifest, seen, count = capture
    store = scope[0]
    saved = db.execute(f"""SELECT {terms._BATCH} FROM lx_source.term_batch
        WHERE store_id=%s AND sid=%s AND profile_id=%s AND report_day=%s AND capture_id=%s
          AND manifest_sha256=%s AND last_seen=%s AND row_count=%s
          AND last_seen<=sealed_at AND sealed_at<=statement_timestamp()""", (*scope, day, *capture)).fetchone()
    require(saved, "missing_attribution_term_batch")
    cap = db.execute(terms._CAPTURE, (*scope, key, terms.TERM, day, day)).fetchone()
    picked = {}

    def pages():
        # The seal verifies every page and its raw ordinal index. Keep original
        # fields only for matching SP records, without normalizing the query.
        for page in db.execute(terms._PAGES, (store, key, terms.TERM)):
            no, _, _, raw, _, _, _, _, index = page
            yield page
            if any(pair[2:] == [cid, gid] for pair in index):
                for ordinal, row in enumerate(_raw_page(scope, day, raw)[1:], 2):
                    if (row["sponsored_type"] == "sp" and str(row["campaign_id"]) == cid
                            and str(row["ad_group_id"]) == gid):
                        require(row.get("asin") is None or row["asin"] in focus.CHILDREN,
                                "unapproved_attribution_asin")
                        picked[no, ordinal] = row

    facts, meta = terms._verify(scope, day, key, cap, pages())
    wanted = [r for r in facts if r[4:6] == ("SP", cid) and r[7] == gid]
    require((meta[9], meta[6], meta[7]) == (manifest, seen, count)
            and saved[:-1] == meta[:-1] and canonical(saved[-1]) == canonical(meta[-1])
            and wanted == _group_rows(db, store, key, cid, gid, product=False)
            and list(picked) == [r[2:4] for r in wanted], "invalid_attribution_term_projection")
    return list(picked.values())


def account_rows(db, scope, day, cid, gid, capture, *, product):
    """Replay a pinned account report; a proven absence is [], never a zero row."""
    try:
        require(type(product) is bool and type(day) is date and type(scope) is tuple and len(scope) == 3
                and type(scope[1]) is int and scope[1] > 0
                and all(isinstance(x, str) and sp.NUMERIC_ID.fullmatch(x) for x in (cid, gid, scope[2]))
                and isinstance(capture, tuple) and len(capture) == 4
                and all(isinstance(x, str) and _HASH.fullmatch(x) for x in capture[:2])
                and isinstance(capture[2], datetime) and capture[2].utcoffset() is not None
                and capture[2].astimezone(PT).date() >= day
                and type(capture[3]) is int and capture[3] >= 0 and scope == bound(db),
                "invalid_account_attribution_selection")
        return (_products if product else _terms)(db, scope, day, cid, gid, capture)
    except InvalidEvidence:
        raise
    except (ValueError, AttributeError, IndexError, KeyError, TypeError, ArithmeticError, RecursionError):
        raise InvalidEvidence("invalid_account_attribution_evidence") from None
