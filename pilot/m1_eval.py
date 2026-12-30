"""Consume the approved projection only. Service invocations do not call suppliers."""
from collections import defaultdict
from datetime import date, datetime, time
import argparse

from m1_rule import STORE, PT, BJ, DAY, D, Item, Sample, budget, fingerprint, stamp


class Proofs:
    """One snapshot per request, shared by all channels and both backtest configurations."""
    def __init__(self, db, now, days):
        self.replaying = False
        self.now = stamp(now)
        self.today = self.now.astimezone(PT).date()
        self.rows = defaultdict(list)
        self.latest = {}
        self.parents = []
        self.checks = []
        # Keep timed receipts in order, but take only the most recent correction of each day.
        rows = db.execute("""WITH candidates AS (
            SELECT kind,object_key,day,observed_at,parents,source_digest,payload,
                row_number() OVER(PARTITION BY kind,object_key,day ORDER BY observed_at DESC,source_digest DESC) n
              FROM alerting.source_proof WHERE store_id=%s AND observed_at<=%s
               AND day BETWEEN %s AND %s AND kind NOT IN ('settings','history')
               AND (kind NOT IN ('slot','spend','operation','binding','binding_set') OR day>=%s)
          ) SELECT kind,object_key,day,observed_at,parents,source_digest,payload
            FROM candidates WHERE n=1 OR kind IN ('slot','spend','binding')
            ORDER BY day DESC,observed_at DESC,source_digest DESC""",
                          (STORE, self.now, self.today - (days+17)*DAY, self.today,
                           self.today - max(3, days+1)*DAY))
        version = None
        self.ids = {}
        material = rows.fetchall()
        for kind, _, day, at, parents, _, data in material:
            if kind == "head":
                self.parents = parents
                version = data.get("_scope")
                break
        for kind, key, day, at, parents, proof, data in reversed(material):
            if data.get("_scope") != version:
                continue
            self.rows[kind, day].append((at, proof, data, parents, key))
            self.latest[kind, day, key] = data
            self.ids[kind, day, key] = proof

    def get(self, kind, day, key):
        return self.latest.get((kind, day, key), {})

    def meta(self, day):
        return self.get("directory", day, "ads")

    def item(self, day, cid, head):
        parents = head["parents"]
        name = head["name"]
        product = self.meta(day).get("titles", {}).get(parents[0]) or parents[0]
        scene = dict(campaign_id=cid, ad_type=head["ad_type"])
        if len(parents) == 1:
            scene["parent_asin"] = parents[0]
        else:
            product = f"共同投放 · {len(parents)} 个产品"
        return Item(day, parents, product, name, scene, head.get("groups", []))

    def samples(self, day):
        grouped = defaultdict(list)
        directory = self.meta(day).get("heads", {})
        for at, proof, payload, _, _ in self.rows["spend", day]:
            if at.astimezone(PT).date() != day:
                continue
            if not self.replaying:
                for missing in grouped.keys() - payload["rows"].keys():
                    del grouped[missing]
            for cid, row in payload["rows"].items():
                amount, clicks, impressions, daily, state, parents = row
                if parents != directory.get(cid, {}).get("parents"):
                    grouped.pop(cid, None)
                    continue
                grouped[cid].append(Sample(stamp(at), proof, D(str(amount)), clicks, impressions,
                                            D(str(daily)) if daily is not None else None,
                                            state, stamp(payload["setting_at"])))
        return grouped


def daily_due(now, day):
    """One 07:15 Beijing gate per closed Pacific day, not 'yesterday in Beijing'."""
    local = stamp(now).astimezone(BJ)
    return datetime.combine(day + 2*DAY, time(7, 15), BJ) <= local


def decisions(source, day, config, plans, *, historic=False):
    released = source.get("head", day, "current")
    active = source.samples(day)
    heads = source.meta(day).get("heads", {})
    if config["rules"]["budget"]:
        if not released.get("covered") or not active:
            if source.parents:
                yield Item(day, source.parents, "授权产品", "广告活动", {}).result(
                    "budget", "spend_feed", "waiting", "广告花费待同步", "等待当天的广告花费和预算更新。")
        else:
            yield Item(day, source.parents, "授权产品", "广告活动", {}).result(
                "budget", "spend_feed", "normal", "广告花费已更新", "已收到当天的广告花费和预算。")
            for cid, samples in active.items():
                item = source.item(day, cid, heads[cid])
                if historic:
                    # Keep an actual confirmed crossing even when the day's last receipt is after the gate.
                    signals = [budget(item, samples[:i+1], config) for i in range(len(samples))]
                    results = [s for s in signals if s is not None]
                    outcome = next((s for s in reversed(results) if s["verdict"] == "hit"),
                                   results[-1] if results else None)
                else:
                    outcome = budget(item, samples, config)
                if outcome is not None:
                    yield outcome


    if released.get("directory") or released.get("covered"):
        from m1_rule_ads import intraday
        yield from intraday(source, day, active if released.get("covered") else {}, config, historic=historic)
    if config["rules"]["schedule"]:
        from m1_rule_schedule import schedule
        yield from schedule(source, day, plans, config, historic=historic)


def daily(source, day, config):
    from m1_rule_ads import closed
    from m1_rule_terms import terms, ranks

    if config["rules"]["efficiency"] or config["rules"]["impression"]:
        yield from closed(source, day, config)
    if config["rules"]["term"]:
        yield from terms(source, day, config)
    if config["rules"]["rank"]:
        yield from ranks(source, day, config)


def _closed(source):
    head = source.get("head", source.today, "current")
    if not head or not head.get("closed"):
        return None
    end = date.fromisoformat(head["closed"])
    return end if end < source.today and daily_due(source.now, end) else None


def evaluate(db, now, config, plans):
    from m1_store import publish

    if not db.execute("SELECT pg_try_advisory_xact_lock(hashtextextended('m1:eval',0))").fetchone()[0]:
        return 0
    from m1_rule_terms import late_corrections
    from m1_rule_schedule import schedule, persist_checks

    source = Proofs(db, now, 20)
    end = _closed(source)
    records = list(decisions(source, source.today, config, plans))
    if config["rules"]["schedule"]:
        for age in (1, 2):
            records.extend(schedule(source, source.today - age*DAY, plans, config))
    if end:
        records.extend(daily(source, end, config))
        if config["rules"]["term"]:
            existing = db.execute("""SELECT body FROM alerting.incident
                WHERE store_id=%s AND category='term' AND body->>'rule'='waste' AND verdict='hit'
                  AND business_day BETWEEN %s AND %s""", (STORE, end-29*DAY, end)).fetchall()
            records.extend(late_corrections(source, [r for r, in existing]))
    persist_checks(db, source.checks)
    publish(db, now, records)
    position = fingerprint(sorted(source.ids.values()), end, config.get("revision"),
                           [(p["plan_key"], p["revision"]) for p in plans])
    db.execute("""INSERT INTO alerting.eval_cursor(store_id,kind,position,checked_at)
          VALUES (%s,'eval',%s,%s) ON CONFLICT(store_id,kind) DO UPDATE
          SET position=EXCLUDED.position,checked_at=EXCLUDED.checked_at""", (STORE, position, now))
    return len(records)


def backtest(db, now, days, config, plans):
    if days not in (7, 30):
        raise ValueError("unsupported_horizon")
    source = Proofs(db, now, days)
    source.replaying = True
    hits = eligible = waiting = 0
    for offset in range(1, days + 1):
        day = source.today - offset*DAY
        if not daily_due(source.now, day):
            waiting += 1
            continue
        items = list(decisions(source, day, config, plans, historic=True))
        items.extend(daily(source, day, config))
        if not any(items):
            waiting += 1
        for record in items:
            if not record:
                continue
            if record["verdict"] == "waiting":
                waiting += 1
            elif not record["rule"].endswith("_feed"):
                eligible += 1
                hits += record["verdict"] == "hit"
    return dict(hits=hits, eligible=eligible, waiting=waiting)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--project", action="store_true", help="Run the approved owner projection only")
    parser.add_argument("--once", action="store_true", help="Evaluate once (default)")
    args = parser.parse_args()
    from m1_db import connection
    if args.project:
        import v6_focus
        v6_focus.enable(independent=True)
        from m1_proof import project
        with connection("project") as db:
            count = project(db)
    else:
        from m1_store import settings, plans
        with connection("eval") as db:
            now = db.execute("SELECT transaction_timestamp()").fetchone()[0]
            count = evaluate(db, now, settings(db), plans(db))
    print("completed", count)


if __name__ == "__main__":
    main()
