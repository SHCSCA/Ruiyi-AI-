"""Validate a completed LingXing rolling batch before opening any warehouse transaction."""
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal
import hashlib
import json

from assemble_reconciliation import PACIFIC, captured_metric, check_listing, read_json, source_scope
from campaign_evidence import (CREATIVE_KEY, SETTINGS, CampaignEvidence, budget_history, by_identity, campaign_report,
                               collect_settings, complete_rows, daily_campaigns, daily_fact)
from import_lingxing_search_terms import read_assignments, search_day
from lingxing_backfill_queue import MAX_DAYS
from lingxing_capture_batch import CURRENT_SNAPSHOTS, day_summary, evidence_path, plan
from lingxing_openapi_probe import integer
from reconcile_30d import ASIN, DAYS, Scope, ScopeError
from search_terms import store
from promoted_products import collect_groups
import parent_sales
from verify_lingxing_rolling import capture_times, product_rows


@dataclass(frozen=True)
class CapturedWindow:
    store_id: str
    sid: int
    scope_sha256: str
    as_of: date
    days: dict
    ads: list
    campaigns: list
    search_terms: list
    store_sales: list
    campaign_workbench: CampaignEvidence
    promoted_groups: dict
    child_sales: dict
    sales_listing: tuple | None


def scope_fingerprint(scope):
    serialized = json.dumps(scope.parent_by_child, sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(serialized).hexdigest()


def campaign_records(sources_by_day, settings, today):
    snapshots, classifications = collect_settings(settings, today, sources_by_type={**SETTINGS, "SD": "sd_campaign_settings"})
    metrics, brand, coverage, video_gaps, brand_gaps = daily_campaigns(sources_by_day, classifications)
    for day, sources in sources_by_day.items():
        rows = complete_rows(sources, "sd_campaigns", str(day))
        if rows is None:
            continue
        coverage.setdefault("SD", []).append(day)
        for identity, row in by_identity(rows, CREATIVE_KEY[:2], "SD 活动日报").items():
            metrics["SD", *identity][day] = daily_fact([row], day)
    return metrics, snapshots, classifications, brand, coverage, brand_gaps, video_gaps


def normalized_campaigns(store_id, metrics, snapshots, video_gaps):
    for (kind, profile, campaign), days in sorted(metrics.items()):
        budget_kind = "SBV" if kind == "SB" else kind
        history = budget_history(snapshots.get((budget_kind, profile, campaign), {}))
        for day, row in sorted(days.items()):
            if kind == "SBV" and video_gaps.get(day):
                continue
            budget = history.get(day)
            yield (store_id, day, kind, profile, campaign, Decimal(row.spend), Decimal(row.ad_sales), row.ad_orders,
                   Decimal(budget.amount) if budget else None, budget.observed_at if budget else None)


def store_sales_fact(sources, store_id, day, now):
    inputs = ("sales_amount", "sales_orders")
    metrics, endings = [], []
    for key in inputs:
        rows = complete_rows(sources, key, str(day))
        if rows is None:
            return None
        _, captured_to = capture_times(sources[key], day, key)
        if captured_to > now or sources[key].get("currency") != "USD":
            raise ScopeError(f"{day} 店铺销售取数时间或币种不符")
        seen, total = set(), Decimal(0)
        for i, row in enumerate(rows,1):
            child = row.get("child_asin")
            if not isinstance(child, str) or not ASIN.fullmatch(child) or child in seen:
                raise ScopeError(f"{day} 店铺销售出现无效或重复子 ASIN")
            seen.add(child)
            total += (captured_metric(row, "value", "total_sales", str(day), i) if key == "sales_amount"
                      else integer(row.get("value"), "total_orders"))
        metrics.append(total)
        endings.append(captured_to)
    return store_id, day, *metrics, max(endings)


def capture_window(spec, listing, directory, start, end, *, assignments_path=None, business_dir=None, now=None):
    scope = Scope.from_json(spec)
    sid = spec.get("lingxing_sid")
    if type(sid) is not int or not 1 <= sid <= 2**63-1:
        raise ScopeError("数仓需要已确认的试点店铺 sid")
    now = datetime.now(PACIFIC) if now is None else now.astimezone(PACIFIC)
    count = (end - start).days + 1
    if (not 1 <= count <= MAX_DAYS and count != DAYS) or end >= now.date():
        raise ScopeError("仅导入 1 至 14 天的回刷日包或完整 30 天取证日包")
    check_listing(scope, source_scope(listing, sid))
    store_id = store(scope.store)
    assignments = read_assignments(assignments_path, sid, scope)
    scope_sha = scope_fingerprint(scope)
    sources_by_day, windows, search_rows, products, store_sales = {}, {}, [], {}, []
    child_sales = {}
    sales_listing = parent_sales.listing_observation(source_scope(listing, sid))
    for day, required in plan(end, count).items():
        file = evidence_path(directory, day)
        if not file.is_file():
            raise ScopeError(f"数仓缺少 {day} 的领星日包")
        payload = read_json(file)
        sources = source_scope(payload, sid, day)
        if "listing" in sources:
            check_listing(scope, sources)
        summary = day_summary(payload, sid, day, required)
        intervals = [capture_times(sources[name], day, name) for name in required if name not in CURRENT_SNAPSHOTS]
        captured_from = min(first for first, _ in intervals)
        captured_to = max(last for _, last in intervals)
        if captured_to > now:
            raise ScopeError(f"{day} 的日包采集时间晚于当前时间")
        windows[day] = (summary["data_sha256"], captured_from, captured_to)
        product_rows(sources, scope, day, products)
        entries, _ = search_day(payload, day, sid, store_id, assignments)
        for row in entries.values():
            _, _, term, campaign, group, child, category, match, keyword, clicks, orders, units, spend, sales = row
            search_rows.append((store_id, day, term, campaign, group, child or None, scope.parent_by_child.get(child),
                                category or None, match, keyword, clicks, orders, units,
                                Decimal(spend).scaleb(-4), Decimal(sales).scaleb(-4)))
        separate = evidence_path(business_dir, day) if business_dir else None
        business = source_scope(read_json(separate), sid, day) if separate and separate.is_file() else sources
        child_sales[day] = summary["data_sha256"], parent_sales.sale_observation(business, day)
        sales_listing = parent_sales.latest(sales_listing, parent_sales.listing_observation(sources))
        if business is not sources:
            sales_listing = parent_sales.latest(sales_listing, parent_sales.listing_observation(business))
        if (fact := store_sales_fact(business, store_id, day, now)) is not None:
            store_sales.append(fact)
        sources_by_day[day] = sources
    metrics, snapshots, classifications, brand, coverage, brand_gaps, video_gaps = campaign_records(
        sources_by_day, sources_by_day.values(), now)
    ads = [(store_id, date.fromisoformat(day), kind, campaign, group, child, scope.parent_by_child[child],
            impressions, clicks, Decimal(spend).scaleb(-4), orders, units, Decimal(sales).scaleb(-4),
            date.fromisoformat(day) >= now.date() - timedelta(days=3))
           for (day, kind, campaign, group, child), (impressions, clicks, spend, orders, units, sales) in products.items()]
    days = {day: (*window, brand_gaps.get(day, 0), video_gaps.get(day, 0)) for day, window in windows.items()}
    campaigns = list(normalized_campaigns(store_id, metrics, snapshots, video_gaps))
    day_hashes = {day:window[0] for day, window in windows.items()}
    report = campaign_report(store_id, start, end, metrics, brand, coverage, video_gaps, snapshots,
                             classifications, set(day_hashes.values()))
    report = report.model_copy(update={"day_sha256":day_hashes})
    groups = {day: (day_hashes[day], collect_groups(sources, day)) for day, sources in sources_by_day.items()}
    return CapturedWindow(store_id, sid, scope_sha, now.date(), days, ads, campaigns, search_rows, store_sales,
                          report, groups, child_sales, sales_listing)
