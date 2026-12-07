"""Keep rolling campaign coverage and separately dated budget observations."""
from datetime import timedelta

from campaign_evidence import Campaign
from reconcile_30d import DAYS, ScopeError


def replace_days(previous, current, incoming, start, end):
    result = {day: value for day, value in previous.items() if start <= day <= end
              and not incoming.start_date <= day <= incoming.end_date}
    result.update({day: value for day, value in current.items() if start <= day <= end})
    return result


def merge_campaign(previous, current, incoming, start, end):
    template = current or previous
    days = replace_days(previous.days if previous else {}, current.days if current else {}, incoming, start, end)
    brand = replace_days(previous.brand_spend_days if previous else {}, current.brand_spend_days if current else {},
                         incoming, start, end)
    snapshots = [row.snapshot for row in (previous, current) if row and row.snapshot]
    if len(snapshots) == 2 and snapshots[0].observed_to == snapshots[1].observed_to and snapshots[0] != snapshots[1]:
        raise ScopeError("同一采集时刻的活动设置证据不同")
    latest = max(snapshots, key=lambda point:point.observed_to) if snapshots else None
    verified = {}
    conflicts = set()
    # Keep observations made after the closed business day so tomorrow's ledger can use them.
    recent = latest.observed_to.date() - timedelta(days=DAYS) if latest else start
    keep = lambda day: day >= start and (day <= end or day >= recent)
    for row in (previous, current):
        if row is None:
            continue
        conflicts.update(day for day in row.budget_conflicts if keep(day))
        for day, value in row.budget_days.items():
            if not keep(day):
                continue
            prior = verified.get(day)
            if prior and prior.amount != value.amount:
                conflicts.add(day)
            if prior is None or prior.observed_at < value.observed_at:
                verified[day] = value
    for day in conflicts:
        verified.pop(day, None)
    if not (days or brand or verified or current or (latest and latest.observed_to.date() >= start)):
        return None
    return Campaign(ad_type=template.ad_type, profile_id=template.profile_id, campaign_id=template.campaign_id,
                    snapshot=latest, days=days, brand_spend_days=brand, budget_days=verified,
                    budget_conflicts=sorted(conflicts))


def merge_report(previous, current):
    if previous is None:
        return current
    if previous.store_id != current.store_id:
        raise ScopeError("活动发布范围的店铺不同")
    end = max(previous.end_date, current.end_date)
    start = max(min(previous.start_date, current.start_date), end - timedelta(days=DAYS-1))
    old, new = ({(row.ad_type,row.profile_id,row.campaign_id):row for row in report.campaigns}
                for report in (previous,current))
    campaigns = [item for key in sorted(old.keys() | new.keys())
                 if (item := merge_campaign(old.get(key), new.get(key), current, start, end)) is not None]
    coverage = {key: sorted(replace_days(dict.fromkeys(previous.source_days.get(key, [])),
                                        dict.fromkeys(current.source_days.get(key, [])), current, start, end))
                for key in previous.source_days.keys() | current.source_days.keys()}
    hashes = replace_days(previous.day_sha256, current.day_sha256, current, start, end)
    return current.model_copy(update={
        "start_date":start, "end_date":end, "source_days":coverage, "campaigns":campaigns,
        "creative_gaps":replace_days(previous.creative_gaps,current.creative_gaps,current,start,end),
        "day_sha256":hashes, "source_sha256":sorted(set(hashes.values())),
    })
