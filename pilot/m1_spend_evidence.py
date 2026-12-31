"""Read-only SP feed certification. Empty never supplies a per-campaign observation."""
from collections import defaultdict
from decimal import InvalidOperation
import re
import zlib

from m1_rule import D, HOUR, PT, STORE, stamp

DATA = "DATA"
EMPTY = "VERIFIED_EMPTY"
MISSING = "UNVERIFIED"
FRESHNESS = 2 * HOUR
_HEX = re.compile(r"[0-9a-f]{64}")


def _number(value):
    if isinstance(value, bool):
        return None
    try:
        n = D(str(value))
        return n if n.is_finite() and n >= 0 else None
    except InvalidOperation:
        return None


def _manifest(w):
    # The catalog is pinned by the published release. Compare the normalized set in the
    # signed source book to *all* rows at native grain, before any joins can hide them.
    return w.db.execute("""SELECT r.evidence->'mapping', r.evidence#>'{evidence,portfolios}',
        r.evidence#>>'{evidence,scope}',r.evidence->'days',r.evidence->'portfolio_sp',r.evidence->'campaigns'
        FROM w5.ad_catalog_receipt r
        WHERE r.store_id=%(store)s AND r.sid=%(sid)s AND r.marketplace='US'
          AND r.scope_version=%(version)s AND r.catalog_id=%(catalog)s
          AND r.through_day=%(day)s AND r.verified_at<=transaction_timestamp()""", w.args).fetchone()


def _joined(w):
    return w.db.execute("""SELECT a.campaign_id,a.spend,a.clicks,a.impressions,c.daily_budget,
                 c.state,c.parents,a.group_id,a.child_asin
        FROM w5.ad_channel_day a LEFT JOIN w5.ad_directory c
          ON c.store_id=a.store_id AND c.catalog_id=a.catalog_id AND c.ad_type=a.ad_type
          AND c.campaign_id=a.campaign_id AND c.group_id='' AND c.observed_day=a.pacific_date
          AND a.parents=c.parents
        WHERE a.store_id=%(store)s AND a.catalog_id=%(catalog)s AND a.ad_type='SP'
          AND a.pacific_date=%(day)s ORDER BY a.campaign_id""", w.args).fetchall()


def _validated(w, days, native, counts):
    if not isinstance(days, list):
        return None
    expected = {}
    for fact in days:
        if fact["day"] != str(w.day) or fact["ad_type"] != "SP":
            continue
        cid = fact["campaign_id"]
        if cid in expected or fact.get("group_id") or fact.get("child_asin"):
            return None
        expected[cid] = tuple(_number(fact[k]) for k in ("spend", "clicks", "impressions"))
    counts.update(normalized=len(expected), native=len(native), joined=0)
    rows = {}
    for cid, amount, clicks, impressions, budget, state, parents, group, child in native:
        head = w.head.get(cid)
        metrics = tuple(map(_number, (amount, clicks, impressions)))
        if (not parents or group or child or not head or head.get("ad_type") != "SP"
                or cid in rows or head["parents"] != sorted(parents)
                or not set(parents) <= set(w.parents) or head["state"] != state or head["budget"] != budget
                or None in metrics or metrics != expected.get(cid)):
            return None
        rows[cid] = [amount, clicks, impressions, budget, state, sorted(parents)]
        counts["joined"] += 1
    return rows if rows.keys() == expected.keys() else None


def _zero_portfolios(w, book):
    mapping, portfolios, _, _, aggregates, _ = book
    if (not mapping or not isinstance(mapping, dict) or not isinstance(portfolios, dict)
            or set(mapping.values()) != set(w.parents) or len(mapping) != len(w.parents)
            or mapping.keys() != portfolios.keys() or not isinstance(aggregates, list)):
        return False
    listed = [(r["portfolio_id"], _number(r["spend"])) for r in aggregates if r["day"] == str(w.day)]
    if len(listed) != len(mapping) or dict(listed) != dict.fromkeys(mapping, 0):
        return False
    totals = w.db.execute("""SELECT portfolio_id,parents,spend FROM w5.ad_portfolio_day
        WHERE store_id=%(store)s AND catalog_id=%(catalog)s AND pacific_date=%(day)s""", w.args).fetchall()
    return (len(totals) == len(mapping) and {p for p, _, _ in totals} == mapping.keys()
            and all(owners == [mapping[p]] and _number(total) == 0 for p, owners, total in totals))


def _same_directory(w, originals, mapping, campaigns):
    from w9_catalog import directory
    # Recheck the pinned W9 pilot inventory. Raw #48 is store-wide, not the pilot set.
    if not isinstance(campaigns, list):
        return False
    approved = {}
    for item in campaigns:
        if item["ad_type"] != "SP":
            continue
        cid = item["campaign_id"]
        if cid in approved:
            return False
        directory(item, w.roster, mapping)  # Require valid W9 owner/child/group attribution.
        approved[cid] = item
    members = defaultdict(set)
    configured = {}
    for raw in originals[48].rows:
        cid = str(raw["campaign_id"])
        if cid in configured:
            return False
        configured[cid] = raw
    for raw in originals[50].rows:
        members[str(raw["campaign_id"])].add(raw.get("asin"))
    scoped = {c: h for c, h in w.head.items() if h["ad_type"] == "SP"}
    if (not scoped or scoped.keys() != approved.keys() or scoped.keys() != w.spend_members.keys()
            or scoped.keys() != w.spend_portfolios.keys() or not scoped.keys() <= configured.keys()):
        return False
    for cid, h in scoped.items():
        children = members[cid]
        item = approved[cid]
        raw = configured[cid]
        portfolio = raw.get("portfolio_id")
        pid = None if portfolio in (None, "", 0, "0") else str(portfolio)
        amount = raw.get("daily_budget")
        if (not children or item["observed_day"] != str(w.day)
                or sorted(children) != w.spend_members[cid] or sorted(children) != sorted(item["asins"])
                or not children <= w.roster.keys()
                or {w.roster[a] for a in children} != set(h["parents"])
                or sorted(item["parents"]) != h["parents"]
                or pid != item["portfolio_id"] or pid != w.spend_portfolios[cid]
                or item["status"] != h["state"] or _number(item["daily_budget"]) != h["budget"]
                or amount not in (None, "") and _number(amount) is None
                or _number(amount) != h["budget"]
                or str(raw.get("state", "")).upper() != h["state"]):
            return False
    return True


class _PinnedSettings:
    """Read W9's precise #48/#50 batches even when new settings arrived after publication."""
    def __init__(self, db, receipts):
        self.db = db
        self.settings = [receipts[i]["proof"] for i in (48, 50)]

    def execute(self, sql, args):
        from lx_collect_routes import PATHS
        # Keep the latest-verified requirement for #3. Never resuscitate an older empty report.
        return self.db.execute(sql + " AND (endpoint=%s OR batch_id=ANY(%s::text[]))",
                               (*args, PATHS[3], self.settings))


def _archive_empty(w, book):
    # Select only immutable, validated V6 responses; never call Relay or a supplier.
    from v6_lingxing_pg import bound
    from v6_store import canonical, digest
    from w9_source_archive import select, pages

    scope = bound(w.db)
    if (scope[:2] != (STORE, w.args["sid"])
            or digest(canonical([list(scope), w.args["scope_id"], book[0]])) != book[2]):
        return False
    endpoints = (3, 48, 50)
    bindings = {}
    for ep in endpoints:
        binding = [r for r in w.receipts if r.get("endpoint") == ep and r.get("day") == str(w.day)]
        if len(binding) != 1 or binding[0].get("source") != "v6":
            return False
        if not _HEX.fullmatch(binding[0]["proof"]):
            return False
        bindings[ep] = binding[0]
    chosen = select(_PinnedSettings(w.db, bindings), scope, endpoints, w.day, w.day, w.args["cut"])
    originals = {}
    for ep, r in bindings.items():
        b = chosen.get((ep, w.day))
        if (not b or b.batch_id != r["proof"] or b.received_at != stamp(r["observed_at"])
                or b.received_at.astimezone(PT).date() != w.day or b.received_at > w.args["cut"]
                or b.pages != len(r["body_sha256"]) or not 0 < b.pages <= 64
                or b.state != ("empty" if ep == 3 else "captured") or b.expected != b.received
                or (ep == 3) != (b.received == 0)):
            return False
        receipt = pages(w.db, scope, ep, w.day, b, intraday=ep == 3)
        if (not receipt or list(receipt.bodies) != r["body_sha256"] or len(receipt.rows) != b.received
                or receipt.observed != b.received_at or receipt.proof != b.batch_id):
            return False
        originals[ep] = receipt
    return not originals[3].rows and _same_directory(w, originals, book[0], book[5])


def _contradiction(w):
    # Presence of prior positive activity is not disproved by a subsequent empty receipt.
    return bool(w.db.execute("""SELECT EXISTS (
        SELECT FROM w5.ad_catalog_receipt r
        WHERE r.store_id=%(store)s AND r.sid=%(sid)s AND r.marketplace='US'
          AND r.scope_version=%(version)s AND r.through_day=%(day)s AND (
              EXISTS(SELECT FROM w5.ad_channel_day a WHERE a.store_id=r.store_id
                        AND a.catalog_id=r.catalog_id AND a.pacific_date=r.through_day
                        AND a.ad_type='SP' AND a.spend>0)
              OR EXISTS(SELECT FROM w5.ad_portfolio_day p WHERE p.store_id=r.store_id
                        AND p.catalog_id=r.catalog_id AND p.pacific_date=r.through_day AND p.spend>0)))""",
                             w.args).fetchone()[0])


def prior_spend(db, day, version):
    """Call only under the existing projector role, before RESET ROLE."""
    return db.execute("""SELECT observed_at,source_digest,payload FROM alerting.source_proof
        WHERE store_id=%s AND kind='spend' AND object_key='SP' AND day=%s
          AND payload->>'_scope'=%s ORDER BY observed_at DESC,source_digest DESC""",
                      (STORE, day, str(version))).fetchall()


def _compare(w, spend, settings, rows):
    for at, ref, payload in w.spend_history:
        if at > spend[0] or (at == spend[0] and ref != spend[1]):
            return False
        existing = payload.get("rows", {})
        if ref == spend[1] and (payload.get("setting_digest") != settings[1] or set(existing) != set(rows)):
            return False
        # Daily amounts can be corrected downwards. Only a purported *empty* report
        # conflicts with earlier positive activity across different observations.
        if rows and ref != spend[1]:
            continue
        for cid, data in existing.items():
            if not rows:
                if _number(data[0]) != 0:
                    return False
                continue
            amount, clicks, impressions, daily, state, parents = data
            if [_number(amount), clicks, impressions, _number(daily), state, parents] != rows[cid]:
                return False
    return True


def assess(w):
    """Return the legacy covered flag, storing the richer health contract on w.spend."""
    from m1_proof import _receipt
    from lx_collect import CaptureError
    from v6_metrics import InvalidEvidence
    info = w.spend = dict(spend_status=MISSING, coverage_reason="receipt", scoped_counts={})
    try:
        spend = _receipt(w.receipts, 3, w.day, w.args["cut"])
        settings = _receipt(w.receipts, 48, w.day, w.args["cut"])
        if not spend or not settings:
            return False
        info.update(spend_observed_at=spend[0].isoformat(), spend_source_ref=spend[1], setting_ref=settings[1])
        info["coverage_reason"] = "coverage"
        seals = w.db.execute("""SELECT complete FROM w5.ad_channel_coverage
            WHERE store_id=%(store)s AND catalog_id=%(catalog)s AND ad_type='SP'
              AND pacific_date=%(day)s""", w.args).fetchall()
        if seals != [(True,)]:
            return False
        info["coverage_reason"] = "membership"
        counts = info["scoped_counts"]
        counts["campaigns"] = sum(h["ad_type"] == "SP" for h in w.head.values())
        if not counts["campaigns"]:
            return False
        book = _manifest(w)
        if not book:
            return False
        rows = _validated(w, book[3], _joined(w), counts)
        if rows is None or not _compare(w, spend, settings, rows):
            return False
        if rows:
            w.put("spend", "SP", w.day, dict(rows=rows, setting_at=settings[0].isoformat(),
                      setting_digest=settings[1]), proof=spend[1], at=spend[0])
            info.update(spend_status=DATA, coverage_reason="reported")
            return True
        info["coverage_reason"] = "contradiction"
        if _contradiction(w):
            return False
        info["coverage_reason"] = "portfolios"
        if not _zero_portfolios(w, book):
            return False
        info["coverage_reason"] = "archive"
        if not _archive_empty(w, book):
            return False
        info["coverage_reason"] = "expired"
        if not 0 <= (w.now - spend[0]).total_seconds() <= FRESHNESS.total_seconds():
            return False
        info.update(spend_status=EMPTY, coverage_reason="confirmed_empty")
        return False
    except (CaptureError, InvalidEvidence, KeyError, TypeError, ValueError, AttributeError, OverflowError,
            IndexError, OSError, EOFError, zlib.error, InvalidOperation):
        return False


def _expired(at):
    return "花费数据尚未更新，上次更新为美西 " + at.astimezone(PT).strftime("%H:%M")


def status(source, day, head, active, *, historic=False):
    """Resolve the current observation, not an earlier same-day sample or a fresh directory."""
    missing = (MISSING, "等待当天的广告花费和预算更新。")
    if "spend_status" not in head:
        return (DATA, "") if head.get("covered") and active else missing
    state = head["spend_status"]
    try:
        at = stamp(head["spend_observed_at"])
        digest, setting = head["spend_source_ref"], head["setting_ref"]
        if (at.astimezone(PT).date() != day or at > source.now or not _HEX.fullmatch(digest)
                or not _HEX.fullmatch(setting) or not head["directory"]):
            return missing
        if state == DATA and head["covered"] and active:
            rows = source.rows["spend", day]
            if (rows and rows[-1][0] == at and rows[-1][1] == digest
                    and rows[-1][2].get("setting_digest") == setting):
                return DATA, ""
        if head.get("covered") or state not in (MISSING, EMPTY):
            return missing
        if state == MISSING and head.get("coverage_reason") != "expired":
            return missing
        counts = head["scoped_counts"]
        if not counts["campaigns"] or any(counts[n] != 0 for n in ("native", "normalized", "joined")):
            return missing
        if not historic and (day != source.today or source.now - at > FRESHNESS):
            return MISSING, _expired(at)
        if state != EMPTY or head["coverage_reason"] != "confirmed_empty" or active:
            return missing
        return EMPTY, "截至美西 " + at.astimezone(PT).strftime("%H:%M") + "，已核实的广告花费为 $0.00。"
    except (KeyError, AttributeError, TypeError, ValueError, OverflowError):
        return missing
