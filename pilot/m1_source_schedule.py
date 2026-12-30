"""Bounded offline extraction. Only selected campaign fields leave the source owner."""
from collections import defaultdict
from decimal import InvalidOperation

from m1_rule import DAY, D, PT, UTC, HOUR, fingerprint, stamp, midnight, money, STORE


def _bindings(w, ctx, scope, day, allowed):
    from v6_focus_timing import directory_bindings

    active = []
    selected = sorted(allowed)
    for i in range(0, len(selected), 200):
        links = directory_bindings(w.db, ctx, scope, day, set(selected[i:i+200]))
        for cid, row in links.items():
            if (cid not in allowed or not row["name"] or row["template_type"] != 2
                    or row["timezone"] != PT.key or row["status"] != 1 or row["is_valid"] != 1):
                continue
            at = stamp(row["observed_at"])
            if at > ctx["published"] or at.astimezone(PT).date() != day:
                continue
            values = dict(plan_key=row["template_key"], name=row["name"], field="budget",
                          baseline=row["base_budget"], start_date=row["start_date"][:10],
                          end_date=row["end_date"][:10], campaign_id=cid,
                          campaign_name=row["campaign_name"] or w.head.get(cid, {}).get("name") or cid,
                          valid_from=row["start_date"], valid_to=row["end_date"])
            proof = fingerprint("binding", day, at, cid, values, allowed[cid])
            w.put("binding", cid, day, values, parents=allowed[cid], proof=proof, at=at)
            active.append(proof)
    # An absent binding in a later source must not implicitly carry forward.
    w.put("binding_set", "active", day, dict(proofs=sorted(active)))


def _settings(w, ctx, scope, day, allowed):
    """Keep two independent matching receipts even when the value is unchanged."""
    from lx_collect_routes import PATHS
    from v6_campaign_budget_observations import _HEADERS
    from v6_store import scope_of, canonical, digest
    from v6_settings_reuse import sql
    from w5_ads_offline import _same

    paths = [PATHS[48], PATHS[50]]
    scopes = [digest(canonical(dict(scope_of(path, {"sid": scope[1]}), profile_id=scope[2])))
              for path in paths]
    args = dict(store=scope[0], sid=scope[1], day=day, paths=paths, scopes=scopes,
                lo=midnight(day), hi=midnight(day+DAY), cutoff=ctx["published"])
    headers = defaultdict(lambda: defaultdict(list))
    for row in w.db.execute(_HEADERS, args):
        slot = row[0].astimezone(UTC).replace(minute=0, second=0, microsecond=0)
        headers[slot][row[1]].append(row)
    query = sql(w.db, """SELECT o.batch_id,o.raw_payload,p.observed_at FROM v6.ods_record o
            JOIN v6.ods_response p USING(batch_id,page_no)
            WHERE o.batch_id=ANY(%s::text[]) AND o.raw_payload->>'campaign_id'=ANY(%s::text[])""")
    for slot, by_path in sorted(headers.items()):
        if any(len(by_path[path]) != 1 for path in paths):
            continue
        a, b = (by_path[path][0] for path in paths)
        if not (a[-1] and b[-1] and (a[0], a[9]) == (b[0], b[9]) and a[4] != b[4]
                and all(h[0] <= h[7] <= h[8] <= h[5] <= ctx["published"]
                        and h[7] < slot+HOUR for h in (a, b))):
            continue
        identity = fingerprint("sp-setting", scope[:2], w.version, slot, a[4], b[4])
        if identity in w.known:
            continue
        rows = defaultdict(lambda: defaultdict(list))
        observed = {}
        for batch, raw, seen in w.db.execute(query, ([a[4], b[4]], sorted(allowed))):
            cid = str(raw["campaign_id"])
            rows[cid][batch].append(raw)
            if batch == a[4]:
                observed[cid] = seen
        measures = {}
        for cid, fields in rows.items():
            members = fields[b[4]]
            if not members or len(fields[a[4]]) != 1:
                continue
            raw = fields[a[4]][0]
            if not a[0] <= observed[cid] <= a[7]:
                continue
            if not all(_same(x, scope[2], scope[1]) for x in (raw, *members)):
                continue
            owners = {w.roster.get(x.get("asin")) for x in members}
            if owners != set(allowed[cid]):
                continue
            amount = raw.get("daily_budget")
            if amount is None or amount == "":
                amount = raw.get("budget")
            try:
                amount = D(str(amount))
                if not amount.is_finite() or amount <= 0 or str(raw.get("budget_type","daily")).lower() != "daily":
                    amount = None
            except InvalidOperation:
                amount = None
            state = str(raw.get("state", "")).upper()
            if state not in ("ENABLED", "PAUSED", "ARCHIVED"):
                continue
            serving = state == "ENABLED" and str(raw.get("serving_status")).upper() == "CAMPAIGN_STATUS_ENABLED"
            measures[cid] = [amount, state, serving, sorted(owners), observed[cid].isoformat()]
        if measures:
            w.put("slot", "SP", day, dict(rows=measures, slot=slot.isoformat()), at=a[7], proof=identity)


def _operations(w, ctx, scope, day, allowed):
    from v6_ad_routes import repeated_selection, select_batches, LOG
    from v6_native_operations import _calendar, _originals
    from v6_campaign_budget_log import _operation, _state_change

    seal = w.db.execute("""SELECT a.log_complete FROM w5.publish_day p
       JOIN w5.ad_day_seal a USING(store_id,sid,marketplace,pacific_date,batch_id)
       WHERE p.store_id=%(store)s AND p.release_id=%(release)s AND p.domain='ads'
         AND p.pacific_date=%(inspect)s""", dict(w.args, inspect=day)).fetchone()
    if seal != (True,):
        w.put("operation", "SP", day, dict(complete=False))
        return
    with repeated_selection(w.db, ctx):
        calendar, chosen = _calendar(w.db, ctx, scope, day, day)
        refs = select_batches(w.db, ctx, day, day, scope[2], [LOG])
    days = [v for (d, _, _), v in refs.items() if d == day]
    if not calendar or len(days) != 7 or any(not r.first_received_at for r in days):
        w.put("operation", "SP", day, dict(complete=False))
        return
    # A later rejected request means the retained good batch is not a fresh negative proof.
    latest = w.db.execute("""SELECT max(rejected_at) FROM lx_source.sp_log_rejection
           WHERE store_id=%s AND report_day=%s AND provider_code=102 AND rejected_at<=%s AND recorded_at<=%s""",
                          (STORE, day, ctx["published"], ctx["published"])).fetchone()[0]
    earliest = min(r.first_received_at for r in days)
    rejected = latest is not None and latest >= earliest
    subset = {k: v for k, v in chosen.items() if v.variant == "campaigns"}
    signal = fingerprint("log", day, w.version, sorted(r.batch_id for r in days), rejected, allowed)
    if signal in w.known:
        return
    actions = defaultdict(list)
    uncertain = set()
    for cid in sorted(allowed):
        if not subset:
            break
        for entry in _originals(w.db, scope, subset, cid, None, True):
            try:
                pair = _operation(scope, cid, entry)
                state = _state_change(scope, cid, entry)
            except (ValueError, KeyError, TypeError):
                uncertain.add(cid)
                continue
            for field, value in (("budget", pair), ("state", state)):
                if not value:
                    continue
                at = stamp(value["at"])
                if at > ctx["published"] or at.astimezone(PT).date() != day:
                    uncertain.add(cid)
                    continue
                val = value["after"]
                shown = money(D(val)) if field == "budget" else ("已暂停" if val == "paused" else "投放中")
                origin = value["origin"]
                label = {"schedule":"分时策略", "manual":"手动修改"}.get(origin,"其他操作")
                history = dict(campaign_id=cid, at=at.astimezone(PT).isoformat(), text=f"{label} · {shown}")
                proof = fingerprint(cid, field, value)
                w.put("history", cid, day, history, parents=allowed[cid], proof=proof, at=at)
                actions[cid].append([field, value["at"], origin, value["before"], val, proof, allowed[cid]])
    w.put("operation", "SP", day, dict(complete=not rejected, until=earliest.isoformat(), blocked=sorted(uncertain),
                                        actions=actions), proof=signal)


def project_days(w):
    """Only a deployed, approved original can certify a binding or an execution."""
    if w.db.info.dbname != "ruiyi":
        return
    import v6_focus as focus
    from v6_lingxing_pg import bound
    from v6_focus_release import head
    from lx_contract import strict_loads
    from psycopg.types.json import set_json_loads

    if not focus.independent():
        raise RuntimeError("independent_pilot_required")
    focus.require_private_roster()
    set_json_loads(strict_loads, w.db)
    scope = bound(w.db)
    if scope[:2] != (STORE, w.args["sid"]):
        raise RuntimeError("unknown_source_store")
    ctx = head(w.db, dict(store_id=STORE, sid=scope[1], stage="preview"), w.args["source_release"])
    if ctx["last"] != w.day or ctx["published"] > w.args["cut"]:
        raise RuntimeError("inconsistent_store_calendar")
    ctx = dict(ctx, published=w.args["cut"])
    by_day = defaultdict(dict)
    for d, c, parents in w.db.execute("""SELECT p.pacific_date,a.campaign_id,a.parents
        FROM w5.publish_day p JOIN w5.dm_campaign_daily a USING(store_id,sid,marketplace,pacific_date,batch_id)
        WHERE p.store_id=%(store)s AND p.release_id=%(release)s AND p.domain='ads'
           AND p.pacific_date BETWEEN %(day)s::date-2 AND %(day)s""", w.args):
        if parents and set(parents) <= set(w.parents):
            by_day[d][c] = sorted(parents)
    for cid, item in w.head.items():
        if item["ad_type"] == "SP":
            by_day[w.day][cid] = item["parents"]
    for day, selected in sorted(by_day.items()):
        _bindings(w, ctx, scope, day, selected)
        _settings(w, ctx, scope, day, selected)
        from v6_metrics import InvalidEvidence
        try:
            _operations(w, ctx, scope, day, selected)
        except InvalidEvidence:
            w.put("operation", "SP", day, dict(complete=False, reason="incomplete"))
