"""One SP business day, discovered from proven product links, not term rows.

The caller has verified the product-term list pin in this read-only snapshot.
Reuse its default-window observations, including empty and unmatched receipts.
"""
from collections import defaultdict
from datetime import date, datetime, timezone
import re

import v6_ad_routes as ads
import v6_focus as focus
import v6_group_archive as archive
import v6_group_compare as pair
import v6_group_sources as sources
import v6_native_product as native
from v6_metrics import InvalidEvidence, PT
from v6_release import require
from v6_store import canonical, digest


_SIZE = 20
_HASH = re.compile("[a-f0-9]{64}")
_BINDING = ("store_id", "release_id", "stage", "timezone", "currency", "ad_type",
            "targeted_as_of", "start_date", "end_date", "evidence_id")


def _check(ok):
    require(ok, "invalid_term_group_day")


def _account_sql(product):
    # Expand only authorized IDs, never a child predicate. Keep no-match groups
    # in the output, but do not turn their missing values into zeroes.
    table = "product_day" if product else "term"
    columns = ("impressions", "clicks", "spends", "orders", "ad_units", "sales") if product else pair._FIELDS
    sums = ", ".join(f"CASE WHEN count(i.{col})=count(*) THEN sum(i.{col})"
                     + ("::bigint" if key in pair._COUNTS else "") + " END AS " + key
                     for key, col in zip(pair._FIELDS, columns, strict=True))
    identity = ("count(DISTINCT i.ad_id),array_agg(DISTINCT i.child_asin)" if product
                else "count(*),NULL::text[]")
    check = ("AND b.tool_id='ad_campaign_product_report' AND b.status="
             "CASE WHEN b.row_count=0 THEN 'empty' ELSE 'checked' END" if product else "")
    return f"""
        WITH wanted AS MATERIALIZED (
            SELECT * FROM unnest(%s::text[],%s::text[]) AS w(cid,gid)
        ), amounts AS (
            SELECT w.cid,w.gid,count(*) AS n,{identity},{sums}
            FROM wanted w JOIN lx_source.{table}_item i
              ON i.campaign_id=w.cid AND i.group_id=w.gid AND i.ad_type='SP'
            WHERE i.store_id=%s AND i.capture_id=%s GROUP BY w.cid,w.gid
        )
        SELECT w.cid,w.gid,b.manifest_sha256,b.first_seen,b.last_seen,b.row_count,
               (b.first_seen<=b.last_seen AND b.last_seen<=b.sealed_at
                AND b.sealed_at<=statement_timestamp() {check}) IS TRUE,a.*
        FROM lx_source.{table}_batch b CROSS JOIN wanted w
        LEFT JOIN amounts a ON (a.cid,a.gid)=(w.cid,w.gid)
        WHERE b.store_id=%s AND b.sid=%s AND b.profile_id=%s AND b.report_day=%s AND b.capture_id=%s
    """


_PRODUCT, _TERMS = _account_sql(True), _account_sql(False)


def _account(db, scope, day, links, source, *, product):
    cap, manifest, stamp, total = source
    _check(_HASH.fullmatch(cap) and _HASH.fullmatch(manifest) and type(total) is int and total >= 0)
    cids, gids = zip(*links, strict=True)
    args = (list(cids), list(gids), scope[0], cap, *scope, day, cap)
    out = {}
    count = 0
    for cid, gid, sha, lo, hi, n, valid, c, g, size, unique, children, *values in db.execute(
            _PRODUCT if product else _TERMS, args):
        key = cid, gid
        _check(key in links and key not in out and valid is True and (sha, hi, n) == (manifest, stamp, total)
               and lo <= hi and lo.astimezone(PT).date() == hi.astimezone(PT).date())
        if size is None:
            _check(c is g is unique is children is None and all(x is None for x in values))
            size = 0
        else:
            _check((c, g) == key and type(size) is int and size > 0 and unique == size)
        side = pair._side(day, "account", hi, total, size, values)
        if product and size:
            advertised, chosen = links[key]
            _check(children and set(children) <= set(advertised))
            if not set(children).intersection(chosen):
                side = pair._blank("unavailable")
        out[key] = side
        count += size
    _check(out.keys() == links.keys() and count <= total)
    return out


def _products(db, ctx, scope, products, day, links, through):
    ref = products["refs"][day]
    _check((ref.day, ref.endpoint, ref.variant) == (day, ads.PRODUCT, ""))
    group = {k[1:]: v for k, v in products.get("group_roster", {}).items() if k[0] == day}
    common = products["comparison_batches"].get(day)
    if ref.state == "captured" and ref.source == "response":
        _check(not group and common is None)
        owners = {c: p for p in focus.PARENTS for c in focus.members(p)}
        members = {(day, c): owners[c] for roster, _ in links.values() for c in roster}
        selected, facts, costs = native.build(db, ctx, scope, [day], members)
        _check(selected.keys() == {day} and selected[day]["capture_id"] == ref.batch_id
               and selected[day]["last_seen"] == ref.received_at and selected[day]["row_count"] == ref.rows)
        seen, rows = defaultdict(list), defaultdict(list)
        for (d, child), entries in costs.items():
            _check((d, child) in members)
            for _, _, cid, gid, _ in entries:
                key = cid, gid
                if key in links:
                    _check(child in links[key][0])
                    seen[key].append(child)
        for d, cid, gid, _, _, metrics in facts:
            _check(d == day)
            if (cid, gid) in links:
                rows[cid, gid].append(metrics)
        for key, (_, chosen) in links.items():
            _check(set(seen[key]).intersection(chosen) and len(rows[key]) == len(seen[key]))
        return {k: pair._summed(day, ref.received_at, ref.rows, rows[k]) for k in links}
    if common is not None:
        _check(not group and not any(common.get(k) for k in ("partial", "pending", "targeted_children")))
        source = tuple(common[k] for k in ("capture_id", "manifest_sha256", "last_seen", "row_count"))
        return _account(db, scope, day, links, source, product=True)
    _check(group.keys() == links.keys() and ref.state == "missing" and day <= ctx["closed_through"])
    _check(all(r.seen <= through for r in group.values()))
    return {k: pair._exact(group[k], scope, (day, *k), links[k], product=True) for k in links}


def _terms(db, ctx, scope, products, selected, day, links, through):
    common = products["common_terms"].get(day)
    native_day = products.get("native_terms", {}).get(day)
    exact = {k[1:]: v for k, v in products.get("group_words", {}).items() if k[0] == day}
    if day not in selected:
        _check(not exact and common is native_day is None)
        return {}
    cap, manifest, at, n, state = selected[day]
    _check(type(n) is int and n >= 0 and _HASH.fullmatch(cap) and _HASH.fullmatch(manifest)
           and state == ("intraday" if at.astimezone(PT).date() == day else "ready" if n else "empty"))
    if common is not None:
        _check(not exact and native_day is None and common[:3] == selected[day][:3])
        items = _account(db, scope, day, links, common[:4], product=False)
    elif native_day is not None:
        proof = products["native_proof"][str(day)]
        total = proof["account_rows"]
        _check(not exact and native_day == selected[day] and at <= ctx["published"]
               and (proof["source"], proof["capture_id"], proof["manifest"], proof["rows"]) ==
                   ("openapi", cap, manifest, n)
               and type(total) is int and total >= n and proof["account_empty"] is (total == 0))
        rows, positions = defaultdict(list), set()
        for row in products.get("group_rows", ()):
            if row[1] != cap:
                continue
            key = row[5], row[7]
            _check(len(row) == 23 and row[0] == scope[0] and row[4] == "SP" and key in links
                   and row[2:4] not in positions)
            positions.add(row[2:4])
            rows[key].append(pair._values(row[i] for i in (14, 15, 16, 18, 19, 17)))
        # This is the same per-group count vector pinned by native_terms.build.
        counts = sorted((c, g, len(rows[c, g])) for c, g in links)
        _check(cap == digest(canonical(["openapi/sp-query/10/v1", *scope, str(day),
                                        ctx["batches"][day], proof["batches"], counts])))
        items = {k: pair._summed(day, at, total, rows[k]) for k in links}
    else:
        # The synthetic day timestamp covers all groups. Each displayed
        # group's timestamp, including a certified empty, comes from its own page.
        _check(exact and exact.keys() <= links.keys() and day <= ctx["closed_through"])
        trace = [(k, exact[k].ids) for k in sorted(exact)]
        _check(manifest == digest(canonical(trace)) and at == max(r.seen for r in exact.values())
               and at <= through and cap == digest(canonical(["group-term-day/1", ctx["scope_id"],
                                                              ctx["batches"][day], str(day), trace])))
        items = {k: pair._exact(r, scope, (day, *k), links[k], product=False) for k, r in exact.items()}
    _check(sum(item["rows"] for item in items.values()) == n)
    return items


def _read(db, ctx, scope, products, selected, report, day, page):
    sources._verified(ctx)
    start, end = report["start_date"], report["end_date"]
    stamp = report["targeted_as_of"]
    through = datetime.fromisoformat(stamp)
    _check(scope == archive._scope(db, ctx) and scope[0] == report["store_id"]
           and ctx["stage"] == report["stage"] and ctx["release_id"] == report["release_id"]
           and focus.MIN_RELEASE <= ctx["release_id"] <= focus.MAX_RELEASE
           and report["ad_type"] == "SP" and report["currency"] == "USD" and report["timezone"] == PT.key
           and report["attribution"] == "provider_default" and report["published_at"] == ctx["published"]
           and stamp == through.astimezone(timezone.utc).isoformat(timespec="microseconds")
           and ctx["published"] <= through and _HASH.fullmatch(report["evidence_id"])
           and type(start) is type(end) is type(day) is date and ctx["first"] <= start <= day <= end <= ctx["last"]
           and (end-start).days < 365 and day in ctx["batches"] and type(page) is int and 1 <= page <= 100000000)
    opts = products["product"]
    parent, child = opts.get("parent_asin"), opts.get("child_asin")
    _check((parent or child) and focus.allowed(parent, child) and not opts.get("unassigned")
           and all(report.get(k) is None for k in ("campaign_id", "group_id"))
           and all(opts.get(k) is None for k in ("campaign_id", "ad_group_id")))
    links = {}
    for (d, cid, gid), (advertised, chosen) in products["links"].items():
        if d != day:
            continue
        _check(type(d) is date and all(isinstance(x, str) and archive._ID.fullmatch(x) for x in (cid, gid))
               and scope[2] not in (cid, gid) and chosen and set(chosen) <= set(advertised) <= focus.CHILDREN
               and len(set(chosen)) == len(chosen) and len(set(advertised)) == len(advertised)
               and (not child or set(chosen) == {child}) and (not parent or set(chosen) <= focus.members(parent)))
        links[cid, gid] = advertised, chosen
    offset = (page-1)*_SIZE
    items = []
    if offset < len(links):
        promotion = _products(db, ctx, scope, products, day, links, through)
        terms = _terms(db, ctx, scope, products, selected, day, links, through)
        for k in sorted(links)[offset:offset+_SIZE]:
            items.append(dict(campaign_id=k[0], group_id=k[1], shared=len(links[k][0]) > 1,
                              product=promotion[k], terms=terms.get(k, pair._blank("missing"))))
    return dict({k: report[k] for k in _BINDING}, day=day, page=page, page_size=_SIZE, total=len(links),
                basis="whole_group", attribution="provider_default", items=items)


def read(db, ctx, scope, products, selected, report, day, page):
    try:
        return _read(db, ctx, scope, products, selected, report, day, page)
    except InvalidEvidence:
        raise
    except (KeyError, ValueError, TypeError, AttributeError, IndexError, ArithmeticError):
        raise InvalidEvidence("invalid_term_group_day") from None
