"""Read-only date evidence for one quarantined SP campaign retry.

The two UTC candidates of a repeated Pacific wall time are never materialized
as events. Only the local day and the source occurrence count are reported.
No transport, DWD writer, publisher or queue mutation is exposed here.
"""
from collections import Counter
from datetime import date, datetime, timedelta, timezone

import lx_collect as collect
from lx_contract import V3_VERSION
import v6_ad_facts as facts
import v6_log_partial_review as partial
import v6_log_span as span
from v6_metrics import PT, bounds, instant
import v6_queue as queue
from v6_release import days, require
import v6_schedule as live
from v6_store import Page, canonical, digest, inspect_batch


FIRST, LAST = date(2026, 10, 26), date(2026, 11, 1)
_ROLE = "campaigns"
_OLD, _TOTAL = 6000, 7719
_UTC = timezone.utc


def _job(job):
    return (type(job) is span.SpanJob and job.endpoint_id == 1
            and job.sponsored_type == "sp" and job.operate_type == _ROLE
            and (job.first, job.last) == (FIRST, LAST))


def eligible(job, old):
    """Narrow a caller's already authorized, exact-fence partial retry."""
    return (_job(job) and isinstance(old, partial.Prefix)
            and (old.pages, old.rows, old.total) == (6, _OLD, _TOTAL)
            and isinstance(old.events, Counter) and old.events.total() == _OLD
            and all(type(n) is int and n > 0 for n in old.events.values())
            and isinstance(old.run, str) and bool(old.run)
            and isinstance(old.signature, str) and bool(queue.HASH.fullmatch(old.signature))
            and isinstance(old.updated, datetime) and old.updated.utcoffset() is not None)


def inspect_row(job, row, stamp):
    """Return (PT day, ambiguous) without choosing an offset for a naive fold."""
    require(_job(job) and isinstance(row, dict), "invalid_sp_log_span")
    observed = instant(stamp).astimezone(_UTC)
    require(observed >= bounds(LAST)[1], "invalid_span_clock")
    try:
        return span._operation(job, row, observed), False
    except facts.Conflict as exc:
        # The strict parser has already verified the account, type, channel
        # and source timestamp format. No other validation error is tolerated.
        if str(exc) != "ambiguous_pacific_time":
            raise
    wall = datetime.fromisoformat(row["operate_time"])
    require(wall.tzinfo is None and wall.date() == LAST and wall.hour == 1
            and row.get("report_date") in (None, str(LAST)), "outside_sp_log_span")
    candidates = sorted({wall.replace(tzinfo=PT, fold=i).astimezone(_UTC) for i in (0, 1)})
    left, right = bounds(LAST)
    require(len(candidates) == 2 and candidates[1] - candidates[0] == timedelta(hours=1)
            and all(left <= t < right and t <= observed
                    and t.astimezone(PT).replace(tzinfo=None) == wall for t in candidates),
            "invalid_span_clock")
    return LAST, True


def _observations(job, pages):
    seen, daily, ambiguous = Counter(), Counter(), Counter()
    for no, page in enumerate(pages, 1):
        for ordinal, raw in enumerate(page.data, 1):
            day, folded = inspect_row(job, raw, page.observed)
            signature = digest(canonical(raw))
            if folded:
                # Validate non-clock fields independently. Do not substitute
                # a synthetic offset or pass an altered row to the projector.
                require(facts._id(raw, "campaign_id") == facts._id(raw, "object_id")
                        and facts._id(raw, "ad_group_id", optional=True) == ""
                        and facts._text(raw, "function_name") and list(facts._changes(raw)),
                        "partial_projection_invalid")
                ambiguous[day] += 1
            else:
                fields = list(facts._events(raw, job.filters, signature, no, ordinal))
                require(fields and all(d == day and field["object_type"] == facts.LEVELS[_ROLE]
                        and field["event_id"] == f"{signature}:{no}:{ordinal}:{seq}"
                        for seq, (d, field) in enumerate(fields, 1)), "partial_projection_invalid")
            seen[day, signature] += 1
            daily[day] += 1
    return seen, daily, ambiguous


def _replay(db, current, job, policy, pages, old):
    require((current.page, current.offset, current.total) == (8, _TOTAL, _TOTAL)
            and len(pages) == 8 and policy.max_pages >= 8, "invalid_manual_checkpoint")
    progress = span._Progress()
    prior = old.updated.astimezone(_UTC)
    first = None
    used = 0
    verified = []
    for no, ((meta, raw), observed) in enumerate(zip(live._restore(db, current, policy), pages, strict=True), 1):
        used += len(raw)
        require(used <= policy.max_batch_mib * live.MIB, "ad_batch_limit")
        stamp = collect._validate_observed(meta["observed"])
        at = instant(stamp).astimezone(_UTC)
        first = first or at
        require(prior <= at and at > old.updated.astimezone(_UTC)
                and at.astimezone(PT).date() == first.astimezone(PT).date(), "invalid_span_clock")
        request = job.request(span._SIZE, no, progress.count, None)
        receipt = collect._receipt(job, request, stamp, progress, collect._safe_body(raw), raw, span._SIZE)
        require(canonical(receipt) == canonical(meta) and progress.expected == _TOTAL
                and progress.count == min(no * span._SIZE, _TOTAL), "invalid_partial_chain")
        page = Page.parse(dict(meta, capture_state="complete"), raw)
        require(page.path == observed.path == ("data",) and not page.extracted and not observed.extracted
                and observed.meta.get("capture_state", "complete") == "complete"
                and page.body == observed.body and page.observed == observed.observed
                and canonical(page.envelope) == canonical(observed.envelope)
                and canonical(page.data) == canonical(observed.data)
                and canonical(page.meta) == canonical(dict(observed.meta, capture_state="complete")),
                "changed_manual_receipt")
        prior = at
        verified.append(page)
    require(progress.status == "complete" and progress.count == _TOTAL, "invalid_partial_chain")
    scope, start, end, count, state, issues = inspect_batch(verified, job.sid, version=V3_VERSION)
    require((start, end, count, state) == (FIRST, LAST, _TOTAL, "captured")
            and not issues["blocking"] and digest(canonical(scope)) == live._scope(job),
            "invalid_span_receipt")
    return verified


def verify(db, job, lease, policy, pages, old):
    """Re-read both runs in the caller's transaction. No publication on folds."""
    require(eligible(job, old) and policy.profile == job.profile_id and policy.ads == (1,)
            and not policy.hourly and lease.run_id != old.run and lease.attempt == 2
            and (lease.page, lease.offset, lease.total) == (0, 0, None)
            and lease.phase == "manual", "partial_restart_refused")
    ctx = dict(store_id=lease.store_id, sid=job.sid, stage="preview")
    require(span.task(ctx, job).task_key == lease.task_key, "unapproved_lease")
    current = queue.assert_owner(db, lease)
    previous = partial._read(db, lease, job, policy, old.run, old.updated, old.pages, old.rows, old.total)
    require(previous == old, "partial_archive_changed")
    verified = _replay(db, current, job, policy, pages, old)
    observed, daily, ambiguous = _observations(job, verified)
    require(observed.total() == _TOTAL and old.events <= observed, "partial_events_missing")
    require(set(ambiguous) == {LAST} and ambiguous.total() > 0, "ambiguous_pacific_time_required")
    queue.assert_owner(db, lease)
    return dict(rows=daily.total(), prefix_rows=old.rows, ambiguous=ambiguous.total(),
                days={str(d):daily.get(d) for d in days(FIRST, LAST)},
                ambiguous_days={str(d):n for d, n in ambiguous.items()}, publication=False)
