"""Archival exceptions and gaps are annotations, never substitute observations."""
from datetime import datetime, timedelta, timezone

from v6_metrics import PT
from v6_release import require

HOLDS = """
SELECT DISTINCT report_day, feed, reason
  FROM lx_source.report_recovery_attempt
 WHERE store_id=%s AND sid=%s AND profile_id=%s AND report_day BETWEEN %s AND %s
   AND state='held' AND attempted_at<=%s
   AND ((feed IN ('brand','sp') AND reason='incomplete_recovery_summary')
     OR (feed='brand' AND reason='independent_daily_totals_differ'))
 ORDER BY report_day, feed, reason
"""


def archive_notes(db, ctx, scope, first, last):
    """Only the caller's scope and release. Return no account amounts or identifiers.

    A later repair or another attempt must not erase an earlier raw-file warning.
    These labels describe the archived source, not a verified successor batch.
    """
    require(scope[:2] == (ctx["store_id"], ctx["sid"]) and ctx["first"] <= first <= last <= ctx["last"]
            and (last-first).days < 366, "invalid_history_scope")
    notes = []
    for day, feed, reason in db.execute(HOLDS, (*scope, first, last, ctx["published"])):
        require(first <= day <= last and day in ctx["batches"], "invalid_history_day")
        notes.append(dict(day=day, feed=feed, status="held_conflict" if reason ==
                          "independent_daily_totals_differ" else "held_incomplete",
                          label="待核/字段不全", usable_for_totals=False))
    return notes


def snapshot_gaps(slots, published):
    """Use UTC elapsed hours, including both fall-back slots. Empty arrays
    for keyword/target are verified empties; a missing roster never is."""
    limit = published.astimezone(timezone.utc)
    spans = []
    for slot in slots:
        start = datetime.fromisoformat(slot["start"]).astimezone(timezone.utc)
        end = start + timedelta(hours=1)
        if end > limit:
            continue
        missing = [k for k in ("products","campaign","group","keywords","targets")
                   if slot[k] is None or (k in ("products","campaign","group") and not slot[k])]
        if not missing:
            continue
        if spans and spans[-1]["end"] == start and spans[-1]["layers"] == missing:
            spans[-1]["end"] = end
            spans[-1]["hours"] += 1
        else:
            spans.append(dict(start=start, end=end, hours=1, layers=missing))
    for gap in spans:
        for name in ("start","end"):
            gap[name] = gap[name].astimezone(PT).isoformat(timespec="seconds")
    return spans
