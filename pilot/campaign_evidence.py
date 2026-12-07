"""Assemble scoped SP, whole-brand and SBV campaign facts from LingXing captures."""
import argparse
import json
import os
import sys
from collections import defaultdict
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Annotated, Literal

from pydantic import AwareDatetime, BaseModel, Field

from asin_matrix import Amount, Quantity, StoreID
from assemble_reconciliation import PACIFIC, capture_with_digest, captured_metric, read_json, records
from core import total_if_complete
from lingxing_sources_probe import CREATIVE_DAILY, CREATIVE_KEY, CREATIVE_SETTINGS, CREATIVE_TYPES
from private_output import private_text
from reconcile_30d import Scope, ScopeError, parse_day

DATA_ENV = "RUIYI_CAMPAIGNS_FILE"
AdType = Literal["SP", "SD", "SB", "SBV"]
NumericID = Annotated[int, Field(strict=True, ge=1, le=2**63-1)]
SETTINGS = {"SP": "sp_campaign_settings", "SBV": "sb_campaign_settings"}


class CampaignDay(BaseModel):
    spend: Amount
    ad_sales: Amount
    ad_orders: Quantity | None
    ad_units: Quantity | None = None


class CampaignSnapshot(BaseModel):
    portfolio_id: str | None = None
    targeting_type: str | None = None
    observed_from: AwareDatetime
    observed_to: AwareDatetime
    name: str | None
    state: str | None
    budget_type: str | None
    budget: Amount | None
    daily_budget: Amount | None


class BudgetObservation(BaseModel):
    amount: Amount
    observed_at: AwareDatetime


class Campaign(BaseModel):
    ad_type: AdType
    profile_id: NumericID
    campaign_id: NumericID
    snapshot: CampaignSnapshot | None
    days: dict[date, CampaignDay]
    budget_days: dict[date, BudgetObservation]
    brand_spend_days: dict[date, Amount]
    budget_conflicts: list[date] = Field(default_factory=list)


class CampaignEvidence(BaseModel):
    purpose: Literal["lingxing_campaign_daily"]
    store_id: StoreID
    currency: Literal["USD"] = "USD"
    start_date: date
    end_date: date
    source_days: dict[AdType, list[date]]
    creative_gaps: dict[date, int]
    campaigns: list[Campaign]
    source_sha256: list[str]
    day_sha256: dict[date, str] = Field(default_factory=dict)


def complete_rows(sources, name, label):
    node = sources.get(name)
    if not isinstance(node, dict) or node.get("status") not in {"records_returned", "empty_source"}:
        return None
    rows = records(sources, name, label)
    if len(rows) != node["source_rows"]:
        raise ScopeError(f"{label} 的 {name} 来源条数不完整")
    return rows


def row_identity(row, keys, label):
    key = tuple(row.get(field) for field in keys)
    if any(type(value) is not int or not 1 <= value <= 2**63-1 for value in key):
        raise ScopeError(f"{label} 包含无效或重复的活动或创意 ID")
    return key


def by_identity(rows, keys, label):
    result = {}
    for row in rows:
        key = row_identity(row, keys, label)
        if key in result:
            raise ScopeError(f"{label} 包含无效或重复的活动或创意 ID")
        result[key] = row
    return result


def observation_interval(node, basis_field, now):
    if node.get(basis_field) != "current_query_interval":
        raise ScopeError("活动或创意设置缺少实际采集时间口径")
    try:
        begin, end = (datetime.fromisoformat(node[field]) for field in ("collected_from", "collected_to"))
        if begin.utcoffset() is None or end.utcoffset() is None or not begin <= end <= now:
            raise ValueError()
    except (KeyError, TypeError, ValueError) as exc:
        raise ScopeError("活动或创意设置采集时间无效") from exc
    return begin.astimezone(PACIFIC), end.astimezone(PACIFIC)


def amount(row, field, label, *, optional=False):
    if optional and row.get(field) is None:
        return None
    return format(captured_metric(row, field, "spend", label, 1), ".4f")


def settings_snapshot(row, begin, end):
    budget = amount(row, "budget", "活动预算", optional=True)
    reported_daily = amount(row, "daily_budget", "活动日预算", optional=True)
    daily = budget if row.get("budget_type") == "daily" else None
    if daily != reported_daily or budget is not None and Decimal(budget) < 0:
        raise ScopeError("活动预算数值与预算类型不一致")
    return CampaignSnapshot(observed_from=begin, observed_to=end, name=row.get("name"), state=row.get("state"),
                            budget_type=row.get("budget_type"), budget=budget, daily_budget=daily,
                            portfolio_id=str(row["portfolio_id"]) if row.get("portfolio_id") else None,
                            targeting_type=row.get("targeting_type"))


def collect_settings(captures, now, *, sources_by_type=SETTINGS):
    snapshots = defaultdict(dict)
    creative_types = defaultdict(set)
    for sources in captures:
        for kind, name in sources_by_type.items():
            rows = complete_rows(sources, name, "活动设置")
            if rows is None:
                continue
            begin, end = observation_interval(sources[name], "budget_time_basis", now)
            for identity, row in by_identity(rows, CREATIVE_KEY[:2], name).items():
                snapshot = settings_snapshot(row, begin, end)
                observed = snapshots[kind, *identity]
                if end in observed and observed[end] != snapshot:
                    raise ScopeError("同一时刻的活动设置证据不一致")
                observed[end] = snapshot
        rows = complete_rows(sources, CREATIVE_SETTINGS, "创意设置")
        if rows is not None:
            observation_interval(sources[CREATIVE_SETTINGS], "creative_time_basis", now)
            identified = (row for row in rows if row.get("ad_creative_id", 0) is not None)
            for identity, row in by_identity(identified, CREATIVE_KEY, CREATIVE_SETTINGS).items():
                raw_type, captured_type = row.get("creative_type"), row.get("ad_type")
                kind = CREATIVE_TYPES.get(raw_type)
                old_manual_collection = raw_type == "MANUAL_COLLECTION" and captured_type is None
                if captured_type != kind and not old_manual_collection:
                    raise ScopeError("SB 创意配置的类型与原始字段不一致")
                creative_types[identity].add(kind)
    classified = {identity: next(iter(kinds)) for identity, kinds in creative_types.items() if len(kinds) == 1}
    return snapshots, classified


def budget_history(snapshots):
    dated = defaultdict(list)
    for stamp in snapshots.values():
        if stamp.observed_from.date() == stamp.observed_to.date():
            dated[stamp.observed_to.date()].append(stamp)
    result = {}
    for day, stamps in dated.items():
        latest = max(stamps, key=lambda stamp: stamp.observed_to)
        if latest.daily_budget is not None and all(stamp.daily_budget == latest.daily_budget for stamp in stamps):
            result[day] = BudgetObservation(amount=latest.daily_budget, observed_at=latest.observed_to)
    return result


def budget_conflicts(snapshots, confirmed):
    return sorted({stamp.observed_to.date() for stamp in snapshots.values()
                   if stamp.observed_from.date() == stamp.observed_to.date()} - confirmed.keys())


def daily_fact(rows, day):
    for row in rows:
        if row.get("report_date") != str(day):
            raise ScopeError("活动或创意指标日期与日包日期不同")
    counts = {key: total_if_complete(None if row.get(key) is None else
                                     int(captured_metric(row, key, key, str(day), 1)) for row in rows)
              for key in ("ad_orders", "ad_units")}
    values = {key: format(sum(Decimal(amount(row, key, str(day))) for row in rows), ".4f")
              for key in ("spend", "ad_sales")}
    return CampaignDay(**counts, **values)


def daily_campaigns(daily_sources, classifications):
    metrics, brand_spend = defaultdict(dict), defaultdict(dict)
    source_days = {"SP": [], "SB": [], "SBV": []}
    gaps, brand_gaps = {}, {}
    for day, sources in daily_sources.items():
        rows = complete_rows(sources, "sp_campaigns", str(day))
        if rows is not None:
            source_days["SP"].append(day)
            for key, row in by_identity(rows, CREATIVE_KEY[:2], "SP 活动日报").items():
                metrics["SP", *key][day] = daily_fact([row], day)
        rows = complete_rows(sources, "sb_campaigns", str(day))
        if rows is not None:
            qualified = [row for row in rows if row.get("profile_id") is not None and row.get("campaign_id") is not None]
            missing = len(rows) - len(qualified)
            if missing:
                brand_gaps[day] = missing
            else:
                source_days["SB"].append(day)
            for key, row in by_identity(qualified, CREATIVE_KEY[:2], "SB 活动日报").items():
                if row.get("report_date") != str(day):
                    raise ScopeError("SB 活动日报的日期与日包日期不同")
                brand_spend[key][day] = amount(row, "spend", str(day))
                if not missing:
                    metrics["SB", *key][day] = daily_fact([row], day)
        rows = complete_rows(sources, CREATIVE_DAILY, str(day))
        if rows is None:
            continue
        source_days["SBV"].append(day)
        by_video, incomplete = defaultdict(list), set()
        gaps[day] = 0
        identified = []
        for row in rows:
            if row.get("report_date") != str(day):
                raise ScopeError("活动或创意指标日期与日包日期不同")
            if row.get("ad_creative_id", 0) is None:
                incomplete.add(row_identity(row, CREATIVE_KEY[:-1], "SB 创意日报")[:2])
                gaps[day] += 1
            else:
                identified.append(row)
        for identity, row in by_identity(identified, CREATIVE_KEY, "SB 创意日报").items():
            kind = classifications.get(identity)
            if kind == "SBV":
                by_video[identity[:2]].append(row)
            elif kind is None:
                incomplete.add(identity[:2])
                gaps[day] += 1
        for key, video in by_video.items():
            if key not in incomplete:
                metrics["SBV", *key][day] = daily_fact(video, day)
    return metrics, brand_spend, source_days, gaps, brand_gaps


def campaign_report(store_id, start, end, metrics, brand, source_days, gaps, snapshots, classifications, digests):
    keys = {key for key in metrics if key[0] in {"SP", "SD", "SB", "SBV"}}
    keys.update(("SB" if kind == "SBV" else kind, profile, campaign)
                for kind, profile, campaign in snapshots if kind in {*SETTINGS, "SD"})
    keys.update(("SBV", *key[:2]) for key, kind in classifications.items() if kind == "SBV")
    if not keys and not any(source_days.values()):
        raise ScopeError("未取得广告活动日指标或可归类的活动配置")
    campaigns = []
    for kind, profile, campaign in sorted(keys):
        key = kind, profile, campaign
        observed = snapshots.get(("SBV" if kind == "SB" else kind, profile, campaign), {})
        latest = observed[max(observed)] if observed else None
        budgets = budget_history(observed)
        campaigns.append(Campaign(ad_type=kind, profile_id=profile, campaign_id=campaign, snapshot=latest,
                                  days=metrics.get(key, {}), budget_days=budgets,
                                  budget_conflicts=budget_conflicts(observed, budgets),
                                  brand_spend_days=brand.get((profile, campaign), {}) if kind == "SBV" else {}))
    return CampaignEvidence(purpose="lingxing_campaign_daily", store_id=store_id, start_date=start, end_date=end,
                            source_days=source_days, creative_gaps=gaps, campaigns=campaigns, source_sha256=sorted(digests))


def build(scope_spec, directory, settings=(), *, now=None):
    now = now if now is not None else datetime.now(PACIFIC)
    scope = Scope.from_json(scope_spec)
    sid = scope_spec.get("lingxing_sid")
    if type(sid) is not int or not 1 <= sid <= 2**63-1 or scope.end >= now.astimezone(PACIFIC).date():
        raise ScopeError("广告活动需要有效领星 sid 和已结束的美西业务日")
    if not directory.is_dir():
        raise ScopeError("广告活动日包目录不存在")
    captures, digests = {}, set()
    for day in scope.days:
        path = directory / f"lingxing-sources-{day}.json"
        if path.is_file():
            captures[day], digest = capture_with_digest(path, sid, day)
            digests.add(digest)
    configurations = list(captures.values())
    for path in settings:
        sources, digest = capture_with_digest(path, sid)
        if digest not in digests:
            configurations.append(sources)
            digests.add(digest)
    snapshots, classifications = collect_settings(configurations, now)
    metrics, brand, source_days, gaps, _ = daily_campaigns(captures, classifications)
    return campaign_report(scope.store, scope.start, scope.end, metrics, brand, source_days, gaps,
                           snapshots, classifications, digests)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--scope", type=Path, required=True)
    parser.add_argument("--captures", type=Path, required=True)
    parser.add_argument("--settings", type=Path, action="append", default=[])
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--group-readable", action="store_true")
    args = parser.parse_args(argv)
    try:
        result = build(read_json(args.scope), args.captures, args.settings)
        with private_text(args.output) as stream:
            if args.group_readable and hasattr(os, "fchmod"):
                os.fchmod(stream.fileno(), 0o640)
            stream.write(result.model_dump_json() + "\n")
    except (OSError, ValueError, TypeError) as exc:
        print(json.dumps({"status": "failed", "reason": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 1
    print(json.dumps({"status": "built", "campaigns": len(result.campaigns),
                      "covered_days": {name: len(days) for name, days in result.source_days.items()}}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
