"""Release-bound, authorized evidence. Keep the original attribution clocks separate."""
from datetime import timezone

from fastapi import HTTPException

import v6_ad_routes as ads
import v6_campaigns as campaigns
import v6_focus as focus
from v6_group_observations import read as read_observations
from v6_metrics import PT
from v6_release import require
from v6_sp_reconciliation import MEASURES, _delta, pair, references

ROLES = ("group", "product", "keyword", "target", "keyword_terms", "target_terms")


def _bound_day(ctx, day, parent):
    if day not in ctx["batches"]:
        raise HTTPException(409, "日期不在所选发布版本内。")
    if parent not in focus.PARENTS:
        raise HTTPException(403, "该父体不在当前试点范围。")


def _row(day, shared, product, terms, cutoff):
    # Archived account supplements can postdate a pinned version. They may
    # disprove ownership but never supply a value for that earlier version.
    if any(side["received_at"] is not None and side["received_at"] > cutoff
           for side in (product, terms)):
        raise HTTPException(409, "后续收件晚于所选版本，请选择更新的版本核对。")
    difference = {k: _delta(product, terms, k) for k in MEASURES}
    result = dict(day=day, linked=True, shared=shared, product=product, terms=terms,
                  difference=difference)
    return dict(result, reconciliation=pair(result))


def groups(db, ctx, scope, day, parent, page):
    """R06/R07. Include a verified empty receipt even when there is no keyword row."""
    from v6_mcp_terms import read
    _bound_day(ctx, day, parent)
    # The existing reader is PG-only. No supplier requests or extra receipts.
    product = dict(child_asin=None, parent_asin=parent, unassigned=False, category="ALL",
                   campaign_id=None, ad_group_id=None, search_mode="contains",
                   match_type="ALL", shared="ALL", include_partial=True)
    options = dict(ad_type="SP", profile_id=scope[2], product=product, page_size=1,
                   through=ctx["published"].astimezone(timezone.utc))
    pin = read(db, ctx, day, day, **options)["evidence_id"]
    detail = read(db, ctx, day, day, **options, evidence_id=pin, source_groups_day=day,
                  source_groups_page=page)["group_day"]
    items = []
    for entry in detail["items"]:
        check = _row(day, entry["shared"], entry["product"], entry["terms"], ctx["published"])
        items.append(dict(campaign_id=entry["campaign_id"], group_id=entry["group_id"], **check))
    return dict(release_id=ctx["release_id"], day=day, parent_asin=parent, items=items,
                attribution="provider_default", page=page, page_size=detail["page_size"],
                total=detail["total"])


def reports(db, ctx, scope, day, parent, campaign, group, window):
    """R28. Read all six sides from the same repeatable-read PG transaction."""
    from v6_native_group_window import compare
    from v6_sp_group_references import read
    from v6_product_terms import prepare
    _bound_day(ctx, day, parent)
    opts = dict(parent_asin=parent, child_asin=None, unassigned=False, category="ALL",
                campaign_id=campaign, ad_group_id=group)
    proof = prepare(db, ctx, scope[2], [day], opts, "SP", through=ctx["published"])
    links = proof["links"]
    key = day, campaign, group
    if key not in links:
        raise HTTPException(403, "无法核实该广告组当天的所有关联商品。")
    roster, chosen = links[key]
    if not chosen or not set(chosen) <= focus.members(parent) or not set(chosen) <= set(roster) <= focus.CHILDREN:
        raise HTTPException(403, "仅可读取完整归属试点的广告组。")
    supplement = proof["supplemental"].get(day)
    if supplement and supplement["last_seen"] > ctx["published"]:
        raise HTTPException(409, "归属回执晚于所选版本，请选择更新的版本。")
    q = ads.Scope(day, day, scope[2], campaign, group, scope[0], ctx["release_id"], window)
    direct = compare(db, ctx, scope, campaign, group, [day], window, links, source_day=day)
    extra, _ = read(db, ctx, q, day, links)
    sources = extra | direct["source_reports"]
    require(set(sources) == set(ROLES), "invalid_evidence_sources")
    row = direct["days"][0]
    delta = _row(day, row["shared"], row["product"], row["terms"], ctx["published"])
    result = references(sources)
    matrix = []
    for role in ROLES:
        side = sources[role]
        stamp = side["received_at"]
        require(stamp is None or day <= stamp.astimezone(PT).date() and stamp <= ctx["published"],
                "invalid_evidence_clock")
        matrix.append(dict(role=role, **{k: side[k] for k in ("status", "rows", "received_at", "values")}))
    return dict(release_id=ctx["release_id"], window=window, campaign_id=campaign, group_id=group,
                sources=matrix, issues=result["issues"], attribution="openapi_window", **delta)


def page_slots(data, page, page_size):
    # Never expose profile IDs, private campaign names, raw payloads or
    # campaign/keyword settings from a slot with an unverified product list.
    slots = data["slots"]
    start = (page - 1) * page_size
    items = []
    for n, slot in enumerate(slots[start:start + page_size], start + 1):
        entry = dict(round=n, start=slot["start"])
        for key in ("campaign", "group", "products", "keywords", "targets"):
            entry[key] = slot[key] if slot["products"] else None
        items.append(campaigns.focus_public(entry))
    return dict(release_id=data["release_id"], evidence_id=data["evidence_id"],
                day=data["start_date"], status=data["status"], page=page,
                page_size=page_size, total=len(slots), items=items)


def snapshots(db, ctx, scope, day, parent, campaign, group, page, page_size, expected):
    _bound_day(ctx, day, parent)
    opts = campaigns.Options(store_id=ctx["store_id"], release_id=ctx["release_id"],
                             start_date=day, end_date=day, ad_type="SP", profile_id=scope[2],
                             campaign_id=campaign, ad_group_id=group, parent_asin=parent)
    # W2 verifies every sibling of the campaign and the #50 product anchor
    # before exposing the time-aligned #48–52 object projections.
    data = read_observations(db, ctx, opts)
    if (page > 1 or expected is not None) and expected != data["evidence_id"]:
        raise HTTPException(409, "配置快照依据已变，请从第一页重新打开。")
    return page_slots(data, page, page_size)
