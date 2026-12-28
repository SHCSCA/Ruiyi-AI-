"""A single witnessed SP binding and its independent budget adjustments.

Dates from the campaign index only identify candidates. A campaign-wide
authorization and the original selected receipt are mandatory on each date.
A template seen on one day never establishes an earlier binding.
"""
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from itertools import groupby

from fastapi import HTTPException

import v6_campaigns as campaigns
import v6_directory_budget as directory
import v6_focus as focus
from v6_focus_timing import TEMPLATE_FIELDS
from v6_metrics import PT, InvalidEvidence
import v6_timing_budget_log as service


_DAY = timedelta(days=1)
_COUNT = 7
# The store/campaign/group/date index can find candidate dates without
# loading every hour, account-wide originals, or the raw JSON column.
_CANDIDATES = """
    SELECT DISTINCT event_date_pst FROM v6.dwd_ad_operation_timeline
    WHERE store_id=%s AND sid=%s AND profile_id=%s AND ad_type='SP'
      AND campaign_id=%s AND ad_group_id='' AND object_type='CAMPAIGN'
      AND object_id=campaign_id AND execution_source='DAYPARTING'
      AND action_type='DAYPART_BUDGET' AND field_changed='BUDGET_AMOUNT'
      AND event_date_pst BETWEEN %s AND %s AND occurred_at<=captured_at AND captured_at<=%s
    ORDER BY event_date_pst DESC LIMIT 365
"""


def _candidate_days(db, ctx, scope, cid, day):
    first = max(ctx["first"], day - 364 * _DAY)
    dates = [d for d, in db.execute(_CANDIDATES, (*scope, cid, first, day, ctx["published"]))]
    service._check(dates == sorted(set(dates), reverse=True) and
                   all(first <= d <= day and d in ctx["batches"] for d in dates))
    return dates


def _authorized(db, ctx, scope, cid, parents, dates):
    # A sparse set of candidates must not grant access to intervening days.
    # Keep the selection windows contiguous and at most seven days each.
    allowed = set()
    for _, run in groupby(enumerate(dates), lambda pair: pair[0] + pair[1].toordinal()):
        span = [day for _, day in run]
        for parent in parents:
            q = campaigns.Options(store_id=scope[0], release_id=ctx["release_id"], profile_id=scope[2],
                                  ad_type="SP", parent_asin=parent, start_date=span[-1], end_date=span[0])
            by_id = directory._active(db, ctx, q, {cid})
            selected = set(by_id.get(cid, ()))
            service._check(by_id.keys() <= {cid} and selected <= set(span))
            allowed.update(selected)
    return allowed


def _instant(value):
    stamp = datetime.fromisoformat(value)
    service._check(stamp.utcoffset() is not None and
                   stamp.astimezone(PT).isoformat(timespec="seconds") == value)
    return stamp.astimezone(timezone.utc)


def _events(day, log, cutoff):
    if not log or log["status"] != "received":
        return []
    received = _instant(log["received_at"])
    service._check(received <= cutoff.astimezone(timezone.utc))
    events = []
    for event in log["events"]:
        if event["origin"] != "schedule" or event["changed"] is not True:
            continue
        instant = _instant(event["at"])
        old, new = event["before"], event["after"]
        service._check(instant <= received and instant.astimezone(PT).date() == day and
                       Decimal(old) != Decimal(new))
        events.append(dict(at=event["at"], before=old, after=new))
    return events


def _history(db, ctx, scope, cid, parents, observed):
    candidates = _candidate_days(db, ctx, scope, cid, observed)
    selected = []
    for start in range(0, len(candidates), _COUNT):
        days = candidates[start:start+_COUNT]
        approved = _authorized(db, ctx, scope, cid, parents, days)
        entries = service._logs(db, ctx, scope, cid, approved)
        for day in days:
            if day not in approved:
                continue
            log = entries[day]
            events = _events(day, log, ctx["published"])
            if events:
                selected.append(dict(day=day, received_at=log["received_at"], events=events))
                if len(selected) == _COUNT:
                    return selected
    return selected


def _patterns(days):
    # A range describes the earliest/latest observed minute of a particular
    # adjustment within an hour. It is never an interval of scheduled activity.
    buckets = defaultdict(list)
    for row in days:
        for event in row["events"]:
            key = (event["at"][11:13], Decimal(event["before"]), Decimal(event["after"]))
            buckets[key].append(event)
    result = []
    for _, events in sorted(buckets.items()):
        minutes = [v["at"][11:16] for v in events]
        result.append(dict(earliest=min(minutes), latest=max(minutes),
                           before=events[0]["before"], after=events[0]["after"],
                           days=len({v["at"][:10] for v in events}), count=len(events)))
    return result


def read(db, ctx, observed_day, template_key, campaign_id):
    service._validate(observed_day, template_key, observed_day, observed_day, [campaign_id])
    service._verified(ctx)
    scope = service.bound(db)
    service._allow(db.info.dbname == service.DATABASE and scope[:2] == (ctx["store_id"], ctx["sid"])
                   and scope[0].lower() == service.STORE and ctx["scope_id"] == focus.data_scope(scope[1])
                   and campaigns.ID.fullmatch(scope[2]) and scope[2] != campaign_id
                   and ctx["published"].astimezone(PT).date() == ctx["last"])
    if not ctx["first"] <= observed_day <= ctx["last"] or observed_day not in ctx["batches"]:
        raise HTTPException(409, "观测日不在所选发布版本内。")
    with service.repeated_selection(db, ctx):
        data = service.roster.read(db, ctx, observed_day)
        parents = service._parents(data, ctx, observed_day, template_key, [campaign_id])
        template, = [t for t in data["templates"] if t["template_key"] == template_key]
        card, = [c for c in template["campaigns"] if c["campaign_id"] == campaign_id]
        # Only the public, sanitized projection is eligible. No template UUID,
        # operator identity or top-level timing_base_value is copied.
        binding = {k: template[k] for k in service.roster._TEMPLATE}
        binding.update(base_budget=card["base_budget"], **card["template_fields"])
        service._check(set(binding) == set(TEMPLATE_FIELDS))
        history = _history(db, ctx, scope, campaign_id, parents, observed_day)
        return dict(store_id=scope[0], release_id=ctx["release_id"], stage="preview",
                    published_at=ctx["published"], timezone=PT.key, currency="USD",
                    campaign_id=campaign_id, campaign_status=card["campaign_status"],
                    observed_day=observed_day, observed_at=card["observed_at"],
                    daily_budget=card["daily_budget"], template_key=template_key,
                    binding_source="lingxing-mcp", applied_template=binding,
                    log_source="lingxing-openapi", function_name="TimingTactics",
                    status="observed" if history else "no_verified_changes",
                    days=history, patterns=_patterns(history))


def serve(request, store_id, release_id, observed_day: date, template_key, campaign_id):
    expected = dict(store_id=store_id, release_id=str(release_id), observed_day=str(observed_day),
                    template_key=template_key, campaign_id=campaign_id)
    q = request.query_params
    if dict(q) != expected or len(q.multi_items()) != len(expected):
        raise HTTPException(422, "请核对店铺、版本、观测日和活动。")
    service._validate(observed_day, template_key, observed_day, observed_day, [campaign_id])
    if (not focus.independent() or store_id.lower() != service.STORE
            or not focus.MIN_RELEASE <= release_id <= focus.MAX_RELEASE):
        raise HTTPException(403, "仅开放本店已核实的试点活动。")
    try:
        with service.connect() as db, db.transaction():
            db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
            ctx = service.current(db, store_id, release_id=release_id)
            service._check(ctx["release_id"] == release_id)
            return service.response(read(db, ctx, observed_day, template_key, campaign_id))
    except InvalidEvidence as exc:
        if str(exc) == "focus_release_unavailable":
            raise HTTPException(409, "所选版本不可用。") from None
        if str(exc) == "store_not_authorized":
            raise HTTPException(403, "无法核实店铺授权。") from None
    except directory._BAD as exc:
        if isinstance(exc, HTTPException):
            raise
    raise HTTPException(503, "本版分时实测记录暂时无法核实。")
