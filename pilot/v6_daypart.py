"""Summarize the pinned SP timeline. Observed point changes never imply a schedule."""
from __future__ import annotations

from datetime import timezone
from decimal import Decimal, InvalidOperation
import re

from v6_ad_facts import LEVELS, LOG
from v6_metrics import InvalidEvidence, PT, bounds, instant
from v6_release import days


_CATEGORIES = {
    "DAYPART_BUDGET": "budget", "BUDGET_CHANGE": "budget",
    "DAYPART_BID": "bid", "BID_CHANGE": "bid",
    "PLACEMENT_ADJUST": "placement", "STATE_TOGGLE": "state", "STRATEGY_CHANGE": "strategy",
}
_NEGATIVE = {"NEGATIVE_KEYWORD", "NEGATIVE_TARGET"}
_COUNTERS = ("observed_events", "events", "fields", "daypart_events", "daypart_fields",
             "other_events", "other_fields", "unpaired_events", "unpaired_fields",
             "negative_adds", "negative_removals", "enabled", "paused", "archived", "possible_duplicate_events",
             "cross_source_pairs")
_SAMPLE = ("event_id", "batch_id", "level", "object_type", "object_id", "object_name",
           "action_type", "execution_source", "function_name", "field_changed", "before_value",
           "after_value", "context_note", "negative_match_type", "possible_duplicate", "cross_source_candidate")
_ORDINAL = re.compile(r"[1-9][0-9]{0,17}")
_NUMBER = re.compile(r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)%?")
# Never make an annual review accumulate one unbounded list per active day.
# The normal timeline retains every source, even when the overview has to be
# narrowed to one day or paged via the existing budget action filters.
_MULTI_DAY_POINTS = 8192
_PER_DAY_POINTS = 256
_SINGLE_DAY_POINTS = 4096


def _stream(db, ctx, q, refs):
    # Reuse the timeline's join by selected day + batch + scope, level rule, duplicate
    # window and removal evidence. Numeric source coordinates keep one event contiguous.
    from v6_ad_routes import _timeline_sql, attach_removal_evidence
    sql, args = _timeline_sql(ctx, q, refs, include_campaign=True)
    with db.cursor(name="sp_daypart") as cursor:
        cursor.itersize = 512
        cursor.execute(sql + """
            SELECT * FROM result
            ORDER BY day,occurred_at,batch_id COLLATE "C",
                     split_part(event_id,':',2)::bigint,split_part(event_id,':',3)::bigint,
                     split_part(event_id,':',4)::bigint""", args)
        names = [c.name for c in cursor.description]
        for record in cursor:
            row = dict(zip(names, record))
            yield attach_removal_evidence(row, row.pop("prior_fields", None), row.pop("later_fields", None))


def _position(row):
    # v6_ad_facts._events: batch:page:original_row:projected_field (all one-based).
    parts = row["event_id"].split(":")
    if (len(parts) != 4 or not parts[0] or parts[0] != row["batch_id"]
            or any(not _ORDINAL.fullmatch(part) for part in parts[1:])):
        raise InvalidEvidence("invalid_operation_position")
    return (parts[0], *(int(x) for x in parts[1:]))


def _text(value):
    return value.strip() if isinstance(value, str) else ""


def _classify(row):
    """Explicit negative actions are evidence even when no update field was emitted."""
    negative = row["object_type"] in _NEGATIVE
    action, note = row["action_type"], row["context_note"]
    field = row["field_changed"]
    category = "negative" if negative else _CATEGORIES.get(action, "other")
    old, new = (_text(row[key]) for key in ("before_value", "after_value"))
    paired = bool(note == "changed" and _text(field) and old and new and old != new
                  and old.casefold() != "null" and new.casefold() != "null")
    if paired and category in ("bid", "budget", "placement"):
        numeric = len(old) <= 512 and len(new) <= 512 and _NUMBER.fullmatch(old) and _NUMBER.fullmatch(new)
        try:
            paired = bool(numeric and old.endswith("%") == new.endswith("%"))
            if paired:
                before, after = Decimal(old.rstrip("%")), Decimal(new.rstrip("%"))
                paired = before != after and (category == "placement" or
                         (not old.endswith("%") and before >= 0 and after >= 0))
        except InvalidOperation:
            paired = False
    status = field == "STATUS"
    if status:
        old, new = old.upper(), new.upper()
        paired = paired and old != new
    operation = None
    if negative and action == "NEGATIVE_ADD" and note == "create":
        operation = "negative_adds"
    elif (negative and action == "NEGATIVE_REMOVE" and
          (note in ("delete", "archive") or paired and status and new in ("ARCHIVED", "DELETED"))):
        operation = "negative_removals"
    elif paired and status and action == "STATE_TOGGLE" and {old, new} == {"ENABLED", "PAUSED"}:
        operation = "enabled" if new == "ENABLED" else "paused"
    elif paired and status and action == "STATE_TOGGLE" and new == "ARCHIVED":
        operation = "archived"
    return category, paired, operation


def _budget_day(day, slots, limit):
    start, end = bounds(day)
    ref = slots.get("campaigns")
    state = ref.state if ref else "missing"
    status = {"captured": "no_record", "empty": "empty"}.get(state, "unavailable")
    return dict(start_at=start.astimezone(PT).isoformat(timespec="seconds"),
                end_at=end.astimezone(PT).isoformat(timespec="seconds"),
                seconds=int((end-start).total_seconds()), scope="campaign",
                basis="paired_budget_changes", status=status, receipt_state=state,
                total=0 if status != "unavailable" else None, limit=limit, truncated=False,
                peak_after=None, points=[])


def _budget_point(series, row, position, at):
    # Only observed changes in the selected campaign log. A configuration
    # receipt, a bid, or a shared portfolio cannot establish a daily budget.
    if row["object_type"] != "CAMPAIGN" or row["field_changed"] != "BUDGET_AMOUNT":
        return
    if series["receipt_state"] != "captured":
        raise InvalidEvidence("unverified_budget_source")
    series["status"] = "ready"
    series["total"] += 1
    value = Decimal(_text(row["after_value"]))
    if series["peak_after"] is None or value > Decimal(series["peak_after"]):
        series["peak_after"] = format(value, "f")
    if series["total"] > series["limit"]:
        series["truncated"] = True
        return
    # Subtract instants, never local wall times. At fall-back the two 01:30
    # points carry different offsets and are 3600 elapsed seconds apart.
    elapsed = (at.astimezone(timezone.utc) - instant(series["start_at"])).total_seconds()
    if not 0 <= elapsed < series["seconds"]:
        raise InvalidEvidence("budget_point_outside_day")
    point = {key: row.get(key) for key in (
        "event_id", "batch_id", "action_type", "function_name", "execution_source",
        "before_value", "after_value", "possible_duplicate", "cross_source_candidate")}
    point.update(occurred_at=at.isoformat(), elapsed_seconds=elapsed if at.microsecond else int(elapsed),
                 page_no=position[1], row_no=position[2], field_no=position[3])
    series["points"].append(point)


def _coverage(selected, variants, observed):
    states = {k: selected[k].state if k in selected else "missing" for k in variants}
    missing = [k for k, state in states.items() if state not in ("captured", "empty")]
    available = len(variants) - len(missing)
    if not available:
        status = "unavailable"
    elif missing:
        status = "partial"
    elif observed:
        status = "ready"
    elif all(state == "empty" for state in states.values()):
        status = "empty"
    else:
        status = "no_record"
    return dict(status=status, available=available, required=len(variants), missing_variants=missing)


def _finish(stats, selected, variants):
    coverage = _coverage(selected, variants, stats["observed_events"])
    if not stats["observed_events"] and coverage["missing_variants"]:
        stats.update(dict.fromkeys(_COUNTERS))
    return {**coverage, **stats}


def _count(stats, bucket, flags, row, paired, channel, action):
    # One source can change several fields in this category and in other categories.
    # The event counters are sets only for the current source, never the whole period.
    def once(name):
        if (bucket, name) not in flags:
            stats[name] += 1
            flags.add((bucket, name))

    once("observed_events")
    if paired:
        once("events")
        once(channel + "_events")
        stats["fields"] += 1
        stats[channel + "_fields"] += 1
    else:
        once("unpaired_events")
        if _text(row["field_changed"]):
            stats["unpaired_fields"] += 1
    if action:
        once(action)
    if row["possible_duplicate"]:
        once("possible_duplicate_events")
    # Mutual candidates are symmetric. Count the web/copy side once per matched
    # detail, independently of both the raw event count and the exact-time flag.
    if row.get("cross_source_candidate") and row.get("function_name") in ("WebPage", "CopyCampaign"):
        stats["cross_source_pairs"] += 1


def _record(stats, row, position, at, flags):
    daypart = row["execution_source"] == "DAYPARTING"
    if daypart != (row["function_name"] == "TimingTactics"):
        raise InvalidEvidence("inconsistent_daypart_source")
    channel = "daypart" if daypart else "other"
    category, paired, operation = _classify(row)
    if category == "budget" and paired and row["level"] == "campaign":
        _budget_point(stats["budget_series"], row, position, at)
    if category not in stats["categories"]:
        stats["categories"][category] = dict.fromkeys(_COUNTERS, 0)
        stats["categories"][category].update(first=None, last=None, action_first=None, action_last=None)
    part = stats["categories"][category]
    _count(stats, None, flags, row, paired, channel, operation)
    _count(part, category, flags, row, paired, channel, operation)
    if not paired and operation not in ("negative_adds", "negative_removals"):
        return
    sample = {key: row.get(key) for key in _SAMPLE}
    sample.update(occurred_at=at.isoformat(), page_no=position[1], row_no=position[2], field_no=position[3],
                  negative_match_source=(row.get("negative_details") or {}).get("match_source"))
    prefix = "" if paired else "action_"
    part[prefix + ("first" if part[prefix + "first"] is None else "last")] = sample


def _summarize(q, refs, variants, rows):
    calendar = days(q.start, q.end)
    selected = {day: {} for day in calendar}
    accepted = {}
    for ref in refs:
        if (ref.endpoint != LOG or ref.day not in selected or ref.variant not in variants
                or ref.variant in selected[ref.day]):
            raise InvalidEvidence("invalid_daypart_selection")
        selected[ref.day][ref.variant] = ref
        if ref.state == "captured":
            key = (ref.day, ref.batch_id)
            if not ref.batch_id or not ref.scope_id or key in accepted:
                raise InvalidEvidence("duplicate_daypart_source")
            accepted[key] = LEVELS[ref.variant]

    campaign = tuple(k for k in variants if LEVELS[k] == "CAMPAIGN" or LEVELS[k] in _NEGATIVE)
    group = tuple(k for k in variants if LEVELS[k] != "CAMPAIGN")
    levels = ("campaign", "group")
    stats = {(day, level): dict(dict.fromkeys(_COUNTERS, 0), categories={})
             for day in calendar for level in levels}
    limit = (_SINGLE_DAY_POINTS if len(calendar) == 1 else
             min(_PER_DAY_POINTS, _MULTI_DAY_POINTS // max(1, len(calendar))))
    for day, slots in selected.items():
        stats[day, "campaign"]["budget_series"] = _budget_day(day, slots, limit)
    previous, source, identity = None, None, None
    flags = set()
    for row in rows:
        day, level = row["day"], row["level"]
        at = instant(row["occurred_at"]).astimezone(PT)
        pos = _position(row)
        if (at.date() != day or level not in levels or accepted.get((day, pos[0])) != row["object_type"]
                or row["context_note"] == "unchanged"):
            raise InvalidEvidence("unexpected_daypart_evidence")
        # A repeated local hour on fallback day is two different instants.
        order = (day, at.astimezone(timezone.utc), *pos)
        if previous is not None and order <= previous:
            raise InvalidEvidence("daypart_source_order")
        current = (day, order[1], level, row["object_type"], row["object_id"], row["execution_source"],
                   row["function_name"])
        if source != pos[:3]:
            flags.clear()
            source, identity = pos[:3], current
            expected = 1
        else:
            expected = previous[-1] + 1
        if identity != current or pos[3] != expected:
            raise InvalidEvidence("invalid_operation_fields")
        previous = order
        _record(stats[day, level], row, pos, at, flags)

    items = []
    for day, slots in selected.items():
        any_events = any(stats[day, level]["observed_events"] for level in levels)
        items.append(dict(day=day.isoformat(), **_coverage(slots, variants, any_events),
                          campaign=_finish(stats[day, "campaign"], slots, campaign),
                          group=_finish(stats[day, "group"], slots, group)))
    return dict(items=items, schedule=None, daily_budget=None)


def summarize(db, ctx, q, refs):
    """Call from the SP read-only transaction after selecting all unfiltered log variants."""
    from v6_ad_routes import VARIANTS
    if (q.ad_type != "SP" or not q.campaign_id or not q.profile_id or not q.ad_group_id
            or not ctx["first"] <= q.start <= q.end <= ctx["last"] or (q.end-q.start).days >= 366
            or q.release_id not in (None, ctx["release_id"]) or q.store_id not in (None, ctx["store_id"])):
        raise InvalidEvidence("invalid_daypart_scope")
    refs = tuple(refs)
    rows = _stream(db, ctx, q, refs) if any(b.state == "captured" for b in refs) else ()
    return _summarize(q, refs, VARIANTS[LOG], rows)
