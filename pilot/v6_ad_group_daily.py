"""Group-day product metrics and the separately authorized whole-campaign placements."""
from psycopg import Error as DatabaseError

import v6_ad_routes as ads
import v6_focus as focus
from v6_metrics import InvalidEvidence
from v6_release import days


def _focus_placements(db, ctx, q, refs):
    # The caller verified every campaign sibling for each requested date.
    # Reuse the same #4 receipts. An invalid #4 must never erase #6.
    import v6_sp_placement_reference as placement
    period = days(q.start, q.end)
    try:
        with db.transaction():
            checked = placement.read_many(db, ctx, q, refs)
            if set(checked) != set(period):
                raise InvalidEvidence("incomplete_placement_period")
    except (DatabaseError, InvalidEvidence):
        checked = {day: placement._blank("unavailable") for day in period}
    positions = []
    for day in period:
        for part in checked[day]["items"]:
            display = part["display"]
            metrics = dict(part["values"], display=display, cpc=display["cpc"])
            positions.append(dict(day=day, placement_code=part["placement"], metrics=metrics))
    return dict(placement_scope="campaign_only", campaign_placements=positions,
                placement_days=[dict(day=day, **checked[day]) for day in period])


def read(db, ctx, q, refs):
    items = ads._daily(db, ctx, q, refs, ads.PRODUCT)
    if focus.independent() and ctx.get("release_kind") == "focus" and q.ad_type == "SP":
        return dict(items=items, source="spProductAdReports", **_focus_placements(db, ctx, q, refs))
    if q.ad_type == "SD":
        return dict(items=items, source="sdAdGroupReports", campaign_placements=[],
                    placement_scope="unsupported")
    source, args = ads._facts(ctx, q, refs, ads.PLACEMENT)
    creative = "creative_type," if q.ad_type == "SB" else ""
    suffix = ", creative_type" if creative else ""
    placements = ads._rows(db, source + f"""
        SELECT report_date AS day, batch_id, placement_code, {creative} bidding_strategy, bid_adjustment_pct,
               {','.join(ads.COLUMNS)} FROM facts ORDER BY report_date,placement_code COLLATE "C" {suffix}""", args)
    for r in placements:
        r["metrics"] = ads._metrics(r, q.window, q.ad_type)
    return dict(items=items, source="spProductAdReports" if q.ad_type == "SP" else "hsaAdGroupReports",
                campaign_placements=placements, placement_scope="campaign_only")
