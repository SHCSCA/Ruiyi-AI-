"""One authorized December catch-up on the test host after the Pacific close.

No range parameters, alternate providers or retries. One read per business day
plus an independent asinList range control. Only changed dates write original
bytes, and one transaction publishes or rejects the entire correction.
"""
from datetime import date
from decimal import Decimal, localcontext, ROUND_HALF_UP
import sys
import time

import v6_focus_recheck as review
from v6_focus_recheck_pacing import ticket
from v6_metrics import PT, InvalidEvidence
from v6_release import days, require
from v6_store import canonical, digest


FIRST = date(2026, 12, 1)
LAST = date(2026, 12, 28)
DATES = tuple(days(FIRST, LAST))
MEASURES = ("amount", "volume", "spend", "ad_sales_amount")
SAFE = {"recheck_period_difference", "recheck_day_difference", "recheck_already_applied",
        "november_spec_difference",
        "recheck_outside_window", "recheck_same_hour", "recheck_missing_close",
        "incomplete_recheck_projection", "invalid_recheck_membership"}


def _totals(rows, measures=MEASURES):
    with localcontext() as ctx:
        ctx.prec = 100
        totals = {k: sum((Decimal(row[k]) for row in rows), Decimal(0)) for k in measures}
        counts = {"volume", "order_items"}
        require(all(totals[k] == int(totals[k]) for k in counts.intersection(measures)), "invalid_recheck_count")
        return {k: str(int(v)) if k in counts else
                format(v.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP), "f")
                for k, v in totals.items()}


def _pin(db, scope, today, start, *, dates=None, latest_minute=47):
    first, last = (FIRST, LAST) if dates is None else (dates[0], dates[-1])
    require(last < today <= first + 60*review.DAY, "recheck_missing_close")
    require(10 <= start.astimezone(PT).minute <= latest_minute, "recheck_outside_window")
    review._capacity(db)
    plan = review._plan(db, scope, today, None)
    prior = plan[1]
    require(prior["first"] <= first and prior["closed_through"] >= last, "recheck_missing_close")
    require(not db.execute("""SELECT EXISTS(SELECT FROM v6.focus_recheck
        WHERE store_id=%s AND sid=%s AND scope_id=%s AND run_day=%s AND checkpoint=0
        AND report_date BETWEEN %s AND %s)""",
        (*scope[:2], prior["scope_id"], today, first, last)).fetchone()[0], "recheck_already_applied")
    review.publication._verify_dates(db, prior, first, last)
    # One bounded preflight before the first RPC. The exact per-day latest
    # check is still enforced inside the write transaction for each change.
    collision = db.execute("""SELECT EXISTS (SELECT FROM lx_source.receipt
        WHERE store_id=%s AND attrs->>'kind'=%s AND acquired_at>=%s
          AND (attrs->>'day' BETWEEN %s AND %s
               OR attrs#>>'{query,start_date}' BETWEEN %s AND %s))""",
        (scope[0], review.cap.KIND, review.job._hour(start), str(first), str(last),
         str(first), str(last))).fetchone()
    require(collision == (False,), "recheck_same_hour")
    return plan


def _collect(db, scope, window, *, dates=None, measures=MEASURES):
    dates = DATES if dates is None else dates
    first, last = dates[0], dates[-1]
    observations, daily = {}, {}
    quota_wait_ms = 0
    with review.primary.session():
        reader = review.primary.current_primary()
        require(reader is not None, "missing_explicit_connector")
        reader.single_attempt = True
        for day in dates:
            with review._guard(db, f"ruiyi:focus-product:{scope[0]}:{day}"):
                with ticket(required=True) as delay:
                    quota_wait_ms += delay
                    window.ready()
                    params, raw = reader.read(scope[1], day, sorted(review.focus.CHILDREN), window._before_rpc)
                    observations[day] = review.Observation(window._clock(), raw)
                _, daily[day] = review.api.decode(scope, day, params, raw)
        with ticket(required=True) as delay:
            quota_wait_ms += delay
            window.ready()
            params, raw = reader.read_period(scope[1], first, last, window._before_rpc)
            at = window._clock()
        _, rows = review.api.period_decode(scope, first, last, params, raw)
    return observations, daily, dict(lingxing=_totals(rows, measures), control_sha256=digest(raw),
                                      requests=len(observations)+1, quota_wait_ms=quota_wait_ms,
                                      control_at=at.isoformat(), start=str(first), end=str(last))


def _compare_daily(daily, actual, *, dates=None, measures=MEASURES):
    dates = DATES if dates is None else dates
    require(tuple(daily) == tuple(actual) == dates, "recheck_day_difference")
    checked = unequal = 0
    for day in dates:
        left, right = daily[day], actual[day]
        # Validate membership and required typed fields before indexing by ASIN.
        review.compare(right, left)
        values = {r["child_asin"]: r for r in right}
        for row in left:
            for key in measures:
                checked += 1
                unequal += int(row[key] != values[row["child_asin"]][key])
    if unequal:
        exc = InvalidEvidence("recheck_day_difference")
        exc.evidence = dict(checked_cells=checked, unequal_cells=unequal)
        raise exc
    return dict(checked_cells=checked, unequal_cells=unequal)


def _apply(db, scope, started, window, plan, observations, daily, control, *, dates=None,
           measures=MEASURES, label="v1.2.4-december"):
    dates = DATES if dates is None else dates
    today = started.astimezone(PT).date()
    legacy, prior, _, pin = plan
    require(tuple(observations) == dates, "recheck_plan_changed")
    totals = _totals([r for day in dates for r in daily[day]], measures)
    if totals != control["lingxing"]:
        exc = InvalidEvidence("recheck_period_difference")
        exc.evidence = dict(control, daily_sum=totals)
        raise exc
    # A 0 denotes a supplemental review, not completion of the 18:35 pass.
    selected = dict.fromkeys(dates, 0)
    with review._publishing(db, scope, today, None, window, plan) as now:
        original = {d: review._rows(db, prior, d) for d in dates}
        before = _totals([r for d in dates for r in original[d]], measures)
        result = review._apply(db, scope, legacy, prior, selected, observations, started, now)
        current = review.publication.head(db, legacy)
        actual = {d: review._rows(db, current, d) for d in dates}
        proof = _compare_daily(daily, actual, dates=dates, measures=measures)
        after = _totals([r for day in dates for r in actual[day]], measures)
        require(after == totals, "recheck_period_difference")
        for d, entry in zip(dates, result["days"], strict=True):
            require(entry["day"] == str(d), "recheck_day_difference")
            if entry["revised"]:
                entry.update(before=_totals(original[d], measures), after=_totals(actual[d], measures))
        binding = digest(canonical([label, pin, str(dates[0]), str(dates[-1]), prior["manifest_sha256"]]))
        result.update(control, before=before, after=after, daily_sum=totals, **proof,
                      plan_sha256=binding, catchup_days=len(dates)-int(label=="v1.2.4-december"),
                      revised_dates=[entry["day"] for entry in result["days"] if entry["revised"]],
                      closed_day=str(dates[-1]), closed_day_revised=result["days"][-1]["revised"])
    return result


def run(db):
    review.cap._service(db)
    review.focus.require_private_roster()
    require(not review.focus.independent(), "invalid_recheck_approval")
    since = time.monotonic()
    with review._guard(db, review.job.LOCK):
        with review.cap.snapshot(db):
            scope = review.job.bound(db)
            started = review.cap._clock(db)
            plan = _pin(db, scope, started.astimezone(PT).date(), started)
        window = review.job._Round(db, scope, started, time.sleep, since)
        received = _collect(db, scope, window)
        return _apply(db, scope, started, window, plan, *received)


def invoke(args, action):
    if args != ["--apply"]:
        return 2
    try:
        with review.job.host_connection("check") as db:
            report = action(db)
        print(canonical(report), flush=True)
        return 0
    except Exception as exc:
        reason = str(exc) if isinstance(exc, InvalidEvidence) and str(exc) in SAFE else review._reason(exc)
        report = dict(status="withheld", reason=reason)
        if reason in ("recheck_period_difference", "recheck_day_difference", "november_spec_difference"):
            report.update(getattr(exc, "evidence", {}))
        print(canonical(report), flush=True)
        return 3


def main(args):
    return invoke(args, run)


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
