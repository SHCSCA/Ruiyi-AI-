"""One November correction on the four approved families. No caller-selected dates."""
from datetime import date, datetime, timezone
import sys
import time

import v6_focus_recheck as review
import v6_focus_recheck_december as repair
from v6_focus_recheck_pacing import STATE, append
from v6_metrics import PT, InvalidEvidence
from v6_release import days, require


DATES = tuple(days(date(2026, 11, 1), date(2026, 11, 30)))
MEASURES = (*repair.MEASURES, "order_items")
LABEL = "v1.2.4-hotfix.1-november"
# Approval fence only. No projected value or ratio is derived from these
# figures, and neither the daily nor the native range evidence can override it.
APPROVED = dict(amount="25693.30", volume="466", order_items="343",
                spend="4194.23", ad_sales_amount="14559.87")


def confirm_control(control):
    actual = {key: control["lingxing"][key] for key in MEASURES}
    if actual != APPROVED:
        error = InvalidEvidence("november_spec_difference")
        error.evidence = dict(lingxing=actual)
        raise error


class _NovemberWindow(review.job._Round):
    # 31 reads at <=6 per rolling minute cannot fit the ordinary 300s RPC budget.
    # A dedicated 600s one-shot leaves two full minutes for readback and commit.
    def _before_rpc(self):
        now = self._clock()
        require(self._elapsed(now) < 480 and 10 <= now.astimezone(PT).minute < 54, "wait_expired")
        review._capacity(self.db)


def run(db):
    review.cap._service(db)
    review.focus.require_private_roster()
    require(not review.focus.independent(), "invalid_recheck_approval")
    since = time.monotonic()
    with review._guard(db, review.job.LOCK):
        with review.cap.snapshot(db):
            scope = review.job.bound(db)
            started = review.cap._clock(db)
            today = started.astimezone(PT).date()
            plan = repair._pin(db, scope, today, started, dates=DATES, latest_minute=40)
        window = _NovemberWindow(db, scope, started, time.sleep, since)
        # A lost response or interrupted worker must never repeat a request.
        append(STATE / (LABEL + ".once"), dict(release=plan[1]["release_id"], started=started.isoformat()),
               exclusive=True)
        observations = repair._collect(db, scope, window, dates=DATES, measures=MEASURES)
        confirm_control(observations[2])
        report = repair._apply(db, scope, started, window, plan, *observations,
                               dates=DATES, measures=MEASURES, label=LABEL)
        report.update(finished=datetime.now(timezone.utc).isoformat(), elapsed_ms=round((time.monotonic()-since)*1000))
        return report


def main(args):
    return repair.invoke(args, run)


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
