"""Owner-side receipt and projection verification inside a single read-only PG snapshot.
Only protected, ephemeral reference data crosses the pinned SSH session.
"""
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, ROUND_HALF_UP, localcontext
import hashlib
import re
import secrets
from zoneinfo import ZoneInfo

SHOP = "GOTONOVO-US"
BASE = "https://ruiyi.shcai.top"
PT = ZoneInfo("America/Los_Angeles")
ONE = timedelta(days=1)
FIELDS = ("sales", "spend", "ad_sales", "acos", "tacos", "roas")
RAW = ("amount", "spend", "ad_sales_amount", "acos", "tacos", "roas")
CSV = ("销售额", "广告花费", "广告销售额", "ACOS%", "TACOS%", "ROAS")
DOMAINS = ("product", "parent", "ads", "xiyou")


def need(ok, code):
    if not ok:
        raise RuntimeError("reconciliation: " + code)


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def encode(values):
    return [None if x is None else format(x, "f") for x in values]


def key(salt, parent, child):
    need(bool(re.fullmatch("[A-Z0-9]{10}", parent)) and
         (not child or bool(re.fullmatch("[A-Z0-9]{10}", child))), "invalid member identity")
    return sha(f"{salt}/{parent}/{child or ''}".encode())


def days(a, b):
    return [a+i*ONE for i in range((b-a).days+1)]


def number(x):
    if x is None or x == "":
        return None
    need(type(x) in (str, int, Decimal), "nondecimal input")
    value = Decimal(x)
    need(value.is_finite(), "nonfinite input")
    return value


def rates(values):
    """Amounts are unrounded. Compute all three ratios *after* aggregation."""
    sales, spend, ad_sales = values
    def ratio(n, d, scale):
        if d <= 0:
            return None
        return (n*scale/d).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    return sales, spend, ad_sales, ratio(spend, ad_sales, 100), ratio(spend, sales, 100), ratio(ad_sales, spend, 1)


def total(records):
    data = list(records)
    need(bool(data) and all(None not in row[:3] for row in data), "missing amount")
    return rates(tuple(sum((v[i] for v in data), Decimal(0)) for i in range(3)))


def verify(label, expected, actual):
    need(set(expected) == set(actual) and len(expected) > 0, label + " keys or cardinality")
    max_abs = {f: Decimal(0) for f in FIELDS}
    mismatches = Counter()
    nulls = Counter()
    for idx, values in expected.items():
        for f, left, right in zip(FIELDS, values, actual[idx], strict=True):
            left, right = number(left), number(right)
            if left is None and right is None:
                nulls[f] += 1
            if left != right:
                mismatches[f] += 1
                if None in (left, right):
                    max_abs[f] = None
                elif max_abs[f] is not None:
                    max_abs[f] = max(max_abs[f], abs(left-right))
    return dict(ok=not mismatches, rows=len(actual), unequal_cells=sum(mismatches.values()),
                by_field=dict(mismatches), both_null=dict(nulls),
                max_abs={f: None if n is None else format(n, "f") for f, n in max_abs.items()})


def verify_intraday(db, ctx, binding, version, cutoff, mapped):
    """Only a proved single-day legacy refresh may carry forward an older advertising clock."""
    pub, today = ctx["published"], ctx["last"]
    need(cutoff is not None and cutoff < pub and today == ctx["closed_through"] + ONE,
         "invalid W10 cutoff")
    rows = db.execute("""SELECT v.previous_id,b.source_release_id,u.receipt_id,u.report_date,
               u.received_at,v.product_received_at,m.source_release_id,
               m.ad_cutoff,b.ad_cutoff,a.catalog_id,z.catalog_id,
               (m.scope_id,m.scope_version,m.first_day,m.last_day,m.closed_through)
                  = (b.scope_id,b.scope_version,b.first_day,b.last_day,b.closed_through),
               m.rank_cutoff IS NOT DISTINCT FROM b.rank_cutoff,
               v.batches->>u.report_date::text=u.receipt_id,
               (v.batches-u.report_date::text)=(p.batches-u.report_date::text),
               p.batches->>u.report_date::text<>u.receipt_id
          FROM w5.publish_manifest m
          JOIN w5.publish_manifest b ON b.store_id=m.store_id AND b.sid=m.sid AND b.marketplace=m.marketplace
               AND b.release_id=m.release_id-1
          JOIN v6.focus_manifest v ON v.store_id=m.store_id AND v.sid=m.sid AND v.scope_id=m.scope_id
               AND v.release_id=m.source_release_id AND v.published_at=m.published_at
               AND v.manifest_sha256=m.product_digest AND v.last_day=m.last_day
          JOIN v6.focus_manifest p ON p.store_id=b.store_id AND p.sid=b.sid AND p.scope_id=b.scope_id
               AND p.release_id=b.source_release_id AND p.manifest_sha256=b.product_digest
          JOIN v6.focus_intraday_update u ON u.store_id=m.store_id AND u.sid=m.sid
               AND u.release_id=m.source_release_id AND u.report_date=m.last_day
          JOIN w5.ad_catalog_release a ON a.store_id=m.store_id AND a.sid=m.sid AND a.marketplace=m.marketplace
               AND a.release_id=m.release_id
          JOIN w5.ad_catalog_release z ON z.store_id=b.store_id AND z.sid=b.sid AND z.marketplace=b.marketplace
               AND z.release_id=b.release_id
         WHERE m.store_id=%s AND m.sid=%s AND m.marketplace='US' AND m.release_id=%s AND m.head
           AND b.ad_cutoff<=b.published_at AND b.published_at<=u.received_at
           AND u.received_at<=m.published_at AND p.product_received_at<u.received_at""",
        (*binding[:2], version)).fetchall()
    need(len(rows) == 1, "W10 marker or predecessor")
    previous, prior_source, receipt, day, received, product_at, source, current, older, ad, prior_ad, *valid = rows[0]
    need(previous == prior_source < source == ctx["release_id"] and day == today and
         received == product_at == ctx["product_received_at"] and received.astimezone(PT).date() == day
         and receipt == ctx["batches"][day] and all(verdict is True for verdict in valid),
         "W10 product marker mismatch")
    need(current == older == cutoff and ad == prior_ad and re.fullmatch("[a-f0-9]{64}", ad or ""),
         "W10 catalog or cutoff mismatch")
    prior = db.execute("""SELECT domain,pacific_date,batch_id,source_batch FROM w5.publish_day
         WHERE store_id=%s AND sid=%s AND marketplace='US' AND release_id=%s""",
         (*binding[:2], version-1)).fetchall()
    was = {(k,d):(batch,origin) for k,d,batch,origin in prior}
    now = {(k,d):(batch,origin) for k,d,batch,origin in mapped}
    need(len(prior) == len(was) == len(mapped) == len(now) == 4*366 and was.keys() == now.keys(),
         "W10 predecessor calendar")
    key = ("product", today)
    need({k for k in now if was[k] != now[k]} == {key} and now[key][1] == receipt
         and was[key][0] != now[key][0] and was[key][1] != receipt, "W10 inherited batch mismatch")
    return dict(prior=version-1, previous_source=prior_source, unchanged=len(now)-1, changed_product_day=str(day))


def pin(db):
    import v6_focus as focus
    from v6_focus_release import head
    from v6_lingxing_pg import bound
    from v6_store import canonical, digest
    focus.require_private_roster()
    binding = bound(db)
    need(binding[0] == SHOP, "store")
    rec = db.execute("""SELECT release_id,source_release_id,scope_version,scope_id,
        manifest_sha256,product_digest,first_day,last_day,closed_through,published_at,ad_cutoff
        FROM w5.publish_manifest WHERE store_id=%s AND sid=%s AND marketplace='US' AND head
        AND published_at<=transaction_timestamp()""", binding[:2]).fetchall()
    need(len(rec) == 1, "approved W5 head")
    version, source, rule, scope_id, signature, original, first, last, closed, pub, cutoff = rec[0]
    ctx = head(db, dict(store_id=SHOP, sid=binding[1], stage="preview"))
    need((ctx["release_id"], ctx["scope_id"], ctx["manifest_sha256"], ctx["last"], ctx["closed_through"],
          ctx["published"]) == (source, scope_id, original, last, closed, pub)
         and first == closed-364*ONE, "source publication and W5 differ")
    roster = db.execute("""SELECT parent_asin,child_asin,scope_version FROM w5.sys_scope_rule
        WHERE store_id=%s AND sid=%s AND marketplace='US' AND active ORDER BY parent_asin,child_asin""",
        binding[:2]).fetchall()
    need(len(roster) == 28 and len(focus.PARENTS) == 4 and len(focus.CHILDREN) == 28 and
         set(roster) == {(p, c, rule) for p in focus.PARENTS for c in focus.members(p)}, "pilot scope")
    membership = digest(canonical(roster))
    mapped = db.execute("""SELECT domain,pacific_date,batch_id,source_batch FROM w5.publish_day
         WHERE store_id=%s AND sid=%s AND marketplace='US' AND release_id=%s
         ORDER BY array_position(ARRAY['product','parent','ads','xiyou'],domain),pacific_date""",
         (*binding[:2], version)).fetchall()
    need([(k, d) for k, d, *_ in mapped] == [(k, d) for k in DOMAINS for d in days(first, last)],
         "incomplete four-domain calendar")
    need(signature == digest(canonical([source, original, membership,
             [[k, str(d), bid] for k, d, bid, _ in mapped]])), "combination digest")
    proofs = {d: bid for k, d, bid, _ in mapped if k == "parent"}
    for kind, day, batch, origin in mapped:
        if kind == "product":
            proof = proofs[day] if proofs[day] != "absent" else None
            need(ctx["batches"][day] == origin and
                 digest(canonical(["w5-products/1", membership, str(day), origin, proof])) == batch,
                 "product batch mapping")
    meta = dict(store_id=SHOP, release_id=version, source_release_id=source, manifest_sha256=signature,
                product_digest=original, first_day=str(first), last_day=str(last), closed_through=str(closed),
                published_at=pub.astimezone(PT).isoformat(timespec="seconds"), parents=4, children=28)
    if cutoff is not None and cutoff < pub:
        meta["intraday"] = verify_intraday(db, ctx, binding, version, cutoff, mapped)
        meta["ad_cutoff"] = cutoff.astimezone(PT).isoformat(timespec="seconds")
    check_catalog(db, meta, binding, last, pub, cutoff, {p for p, _, _ in roster})
    return ctx, binding, [(p, c) for p, c, _ in roster], meta


def check_catalog(db, meta, binding, last, published, cutoff, parents):
    """A newer same-day advertising cutoff is independent of the verified product timestamp."""
    need(cutoff is not None and (cutoff <= published or cutoff.astimezone(PT).date() == last),
         "invalid advertising clock")
    args = (*binding[:2], meta["release_id"])
    bound = db.execute("""SELECT c.catalog_id FROM w5.publish_manifest m
         JOIN w5.ad_catalog_release c USING(store_id,sid,marketplace,release_id)
         JOIN w5.ad_catalog_receipt r USING(store_id,sid,marketplace,scope_version,catalog_id)
         WHERE m.store_id=%s AND m.sid=%s AND m.marketplace='US' AND m.release_id=%s AND m.head
           AND m.ad_cutoff<=transaction_timestamp() AND r.through_day<=m.last_day
           AND r.verified_at<=transaction_timestamp()""", args).fetchall()
    need(len(bound)==1 and re.fullmatch("[a-f0-9]{64}", bound[0][0]), "invalid ad catalog")
    sealed = db.execute("""SELECT d.pacific_date,s.parents FROM w5.publish_day d
         JOIN w5.ad_day_seal s USING(store_id,sid,marketplace,pacific_date,batch_id)
         WHERE d.store_id=%s AND d.sid=%s AND d.marketplace='US' AND d.release_id=%s AND d.domain='ads'
         ORDER BY d.pacific_date""", args).fetchall()
    need([d for d, _ in sealed] == days(date.fromisoformat(meta["first_day"]),last) and
         all(len(p)==4 and set(p)==parents for _,p in sealed), "invalid ad seal or scope")
    meta.update(catalog_id=bound[0][0], ad_cutoff=cutoff.astimezone(PT).isoformat(timespec="seconds"),
                ad_days=len(sealed))


def visits(db, version, selected, ranges, parents):
    rows = db.execute("""SELECT d.pacific_date,p.parent_asin,t.sessions_total,t.page_views_total,
              p.sessions,p.page_views
           FROM w5.publish_manifest m JOIN w5.publish_day d USING(store_id,sid,marketplace,release_id)
           JOIN w5.dm_parent_daily p USING(store_id,sid,marketplace,pacific_date,batch_id)
           LEFT JOIN w4.parent_traffic_day t ON t.store_id=m.store_id AND t.sid=m.sid
             AND t.scope_id=m.scope_id AND t.child_batch=d.source_batch AND t.report_date=d.pacific_date
             AND t.parent_asin=p.parent_asin AND t.anchor_release<=m.source_release_id
           WHERE m.store_id=%s AND m.marketplace='US' AND m.release_id=%s AND d.domain='product'
             AND d.pacific_date=ANY(%s::date[])""", (SHOP,version,selected)).fetchall()
    need(len(rows)==len(selected)*4 and {(d,p) for d,p,*_ in rows}=={(d,p) for d in selected for p in parents},
         "parent traffic membership")
    need(all((s,v)==(a,b) and (s is None)==(v is None) for d,p,s,v,a,b in rows), "parent traffic mismatch")
    for spec in ranges:
        totals = {}
        for parent in parents:
            cells = [(s,v) for d,p,s,v,*_ in rows if parent == p and str(d) in spec["days"]]
            need(len(cells)==len(spec["days"]), "parent calendar")
            totals[parent] = [sum(col) if None not in col else None for col in zip(*cells)]
        spec["traffic"] = totals
    return dict(expected=len(rows), verified=sum(s is not None for d,p,s,*_ in rows),
                missing_dates=sorted({str(d) for d,p,s,*_ in rows if s is None}), source_unequal=0)


def public_head(db, meta):
    from w11_slot import public_id
    physical = meta["release_id"]
    meta["physical_id"] = physical
    meta["release_id"] = public_id(db, SHOP, physical)
    slot = db.execute("""SELECT observed_at FROM w5.intraday_head
          WHERE store_id=%s AND pacific_date=%s AND observed_at<=transaction_timestamp()""",
          (SHOP, meta["last_day"])).fetchone()
    if slot:
        observed = slot[0].astimezone(PT).isoformat(timespec="seconds")
        if slot[0] > datetime.fromisoformat(meta["published_at"]):
            meta["published_at"] = observed


def origin_rows(db, ctx, binding, pairs, selected):
    """Replay archived Lingxing envelopes, legacy ODS positions and approved manual ancestry."""
    import v6_product_traffic_source as traffic
    from v6_focus_release import _verify_dates
    from v6_metrics import identity
    from v6_focus_capture import _validate_labels
    from lx_contract import strict_loads
    segments = []
    for d in selected:
        if not segments or segments[-1][1]+ONE != d:
            segments.append([d, d])
        else:
            segments[-1][1] = d
    facts = [r for a, b in segments for r in _verify_dates(db, ctx, a, b)]
    positions = {(d, bid) for d, bid, *_ in facts}
    need(len(positions) == len(selected) and {d for d, _ in positions} == set(selected), "source positions")
    raw_rows, focus_rows, sources = {}, {}, Counter()
    for p, c in pairs:
        args = dict(store=SHOP, sid=binding[1], scope=ctx["scope_id"], parent=p, child=c,
                    first=ctx["first"], last=ctx["last"], effective=ctx["effective_day"],
                    anchor=ctx["legacy_release_id"], latest=ctx["product_received_at"].astimezone(timezone.utc),
                    signature=ctx["manifest_sha256"], release=ctx["release_id"],
                    published=ctx["published"].astimezone(timezone.utc))
        initial = traffic._rows(db, args, positions)
        chosen = traffic._resolve(db, args, initial)
        originals = traffic._receipts(db, binding, args, chosen.values())
        for d, batch, stamp, _, source, *_ in facts:
            current, chosen_row = initial[d, batch], chosen[d, batch]
            need((current.source, current.at) == (source, stamp), "receipt and release differ")
            raw = originals[d, chosen_row.bid] if chosen_row.kind else strict_loads(chosen_row.original)
            _validate_labels(raw, binding[1], d)
            ident = identity(raw, binding[1], "USD")
            need((ident.parent, ident.child) == (p, c) and list(ident.skus) == chosen_row.skus and
                 raw.get("asin") in (None, c) and raw.get("parent_asin") in (None, p), "source member")
            sources[chosen_row.source] += 1
            index = d, p, c
            raw_rows[index] = tuple(number(raw[f]) for f in RAW)
            values = dict(zip(traffic._COLUMNS, current.measures, strict=True))
            focus_rows[index] = tuple(number(values[f]) for f in RAW)
    need(len(raw_rows) == 28*len(selected), "source children")
    return raw_rows, focus_rows, dict(sources)


def projected(db, version, selected, table):
    need(table in ("dm_child_daily", "dm_parent_daily", "product_store_day"), "unexpected table")
    records = db.execute(f"""SELECT d.pacific_date,f.parent_asin,f.child_asin,
              f.sales,f.spend,f.ad_sales,f.acos,f.tacos,f.roas
            FROM w5.publish_day d JOIN w5.{table} f USING(store_id,sid,marketplace,pacific_date,batch_id)
           WHERE d.store_id=%s AND d.marketplace='US' AND d.release_id=%s AND d.domain='product'
             AND d.pacific_date=ANY(%s::date[])""", (SHOP, version, selected))
    result = {}
    for d, parent, child, *values in records:
        index = d, parent, child
        need(index not in result, "duplicate projection")
        values = tuple(number(v) for v in values)
        need(None not in values[:3], "missing projected amount")
        result[index] = values if table == "dm_child_daily" else rates(values[:3])
    return result


def reference(db, intervals):
    ctx, binding, pairs, meta = pin(db)
    end = ctx["closed_through"]
    today = db.execute("SELECT (transaction_timestamp() AT TIME ZONE 'America/Los_Angeles')::date").fetchone()[0]
    periods = [("7d", end-6*ONE, end), ("30d", end-29*ONE, end)]
    for label, first, last in intervals:
        periods.append((label, date.fromisoformat(first), date.fromisoformat(last)))
    need(all(str(a) >= meta["first_day"] and a <= b <= end for _, a, b in periods), "unpublished period")
    selected = sorted({d for _, a, b in periods for d in days(a, b)})
    original, normalized, counts = origin_rows(db, ctx, binding, pairs, selected)
    families, daily = defaultdict(list), defaultdict(list)
    for (d, p, c), amounts in original.items():
        families[d, p, ""].append(amounts)
        daily[d, "", ""].append(amounts)
    expected_parents = {i: total(rows) for i, rows in families.items()}
    expected_daily = {i: total(rows) for i, rows in daily.items()}
    version = meta["release_id"]
    checks = {
        "original_to_focus": verify("focus", original, normalized),
        "original_to_child": verify("child", original, projected(db, version, selected, "dm_child_daily")),
        "original_to_parent": verify("parent", expected_parents, projected(db, version, selected, "dm_parent_daily")),
        "original_to_store": verify("store", expected_daily, projected(db, version, selected, "product_store_day")),
    }
    need(len(expected_parents) == len(selected)*4 and len(expected_daily) == len(selected), "source totals")
    # Compare exact memberships without returning raw item names or identifiers.
    salt = secrets.token_hex(16)
    ranges = []
    for label, a, b in periods:
        span = days(a, b)
        child = {key(salt, p, c): encode(total(original[d,p,c] for d in span)) for p, c in pairs}
        parent = {key(salt, p, ""): encode(total(expected_parents[d,p,""] for d in span)) for p in sorted({p for p,_ in pairs})}
        stores = {str(d): encode(expected_daily[d,"",""]) for d in span}
        summary = encode(total(expected_daily[d,"",""] for d in span))
        ranges.append(dict(label=label, start=str(a), end=str(b), child=child, parent=parent, days=stores, summary=summary))
    traffic = visits(db, version, selected, ranges, {p for p,c in pairs})
    public_head(db, meta)
    return dict(head=meta, traffic=traffic, source_checks=checks, source_counts=counts, selected_days=len(selected),
                as_of=str(today), unclosed_gap_days=(today-end).days-1, salt=salt, ranges=ranges)


def collect_reference(db, intervals=()):
    """Use an idle, dedicated psycopg connection via v6_store.connect (exact JSON numerics)."""
    need(int(db.info.transaction_status) == 0, "dedicated idle connection required")
    with localcontext() as precision, db.transaction():
        precision.prec = 96
        db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        db.execute("SET LOCAL statement_timeout='120s'")
        db.execute("SET LOCAL timezone='UTC'")
        db.execute("SET LOCAL jit=off")
        db.execute("SET LOCAL search_path=pg_catalog")
        need(db.execute("""SELECT current_database(),current_user,current_setting('port'),
                    current_setting('transaction_read_only'),current_setting('server_version_num')::int/10000""")
             .fetchone() == ("ruiyi", "ruiyi", "5432", "on", 18), "unexpected auditor identity")
        return reference(db, intervals)
