"""One authorized Pacific day's SP settings from the existing PG snapshot."""

from datetime import date, timezone

from fastapi import HTTPException

import v6_campaigns as campaigns
from v6_deployment import DATABASE, STORE
import v6_focus as focus
import v6_focus_settings as settings
from v6_group_sources import _verified
from v6_metrics import PT, bounds


def _on_day(source, endpoint, scope, ctx, day):
    if settings._grade(source, endpoint, scope, ctx) != "captured":
        return False
    # UTC ordering distinguishes the two 01:xx hours on the November fold.
    lo, hi = bounds(day)
    pages = tuple(stamp.astimezone(timezone.utc) for stamp in source.page_times)
    return (lo <= pages[0] <= pages[-1] < hi and tuple(sorted(pages)) == pages
            and pages[-1] <= ctx["published"].astimezone(timezone.utc))


def _item(db, ctx, scope, options, sources, endpoint, day):
    source = sources.get((scope[2], endpoint, ""))
    if not _on_day(source, endpoint, scope, ctx, day):
        return None
    rows = list(settings._rows(db, source, scope, options))
    if len(rows) != 1:
        return None
    row, stamp = rows[0]
    if stamp.astimezone(PT).date() != day:
        return None
    return settings._project(endpoint, row, stamp, scope[2])


def read(db, ctx, profile, campaign_id, group_id, day):
    """Optional context for an already authorized SP timeline, never a rule or schedule.

    The caller owns the publication-pinned read transaction. No external reader
    or current-day fallback may supply settings for an earlier business day.
    """
    try:
        if (not focus.independent() or db.info.dbname != DATABASE or type(day) is not date
                or ctx.get("release_kind") != "focus" or ctx["stage"] != "preview"
                or ctx["store_id"].lower() != STORE or ctx["scope_id"] != focus.data_scope(ctx["sid"])
                or type(ctx["release_id"]) is not int or not focus.MIN_RELEASE <= ctx["release_id"] <= focus.MAX_RELEASE
                or not settings._aware(ctx["published"]) or not ctx["first"] <= day <= ctx["last"]
                or day not in ctx["batches"] or not all(isinstance(v, str) and campaigns.ID.fullmatch(v)
                    for v in (profile, campaign_id, group_id)) or profile in (campaign_id, group_id)):
            return None
        _verified(ctx)
        verified = campaigns.require_focus_group(db, ctx, profile, campaign_id, group_id, day, day,
                                                  ad_type="SP", campaign_wide=True)
        if verified != profile:
            return None
        scope = (ctx["store_id"], ctx["sid"], profile)
        options = campaigns.Options(store_id=scope[0], release_id=ctx["release_id"], profile_id=profile,
                                    campaign_id=campaign_id, ad_group_id=group_id, ad_type="SP",
                                    start_date=day, end_date=day)
        sources = campaigns.snapshots(db, ctx, options, endpoint_ids={48, 49, 50}, observed_day=day)
        roster = sources.get((profile, 50, ""))
        if not _on_day(roster, 50, scope, ctx, day):
            return None
        # A non-pilot sibling invalidates the whole campaign, even if paused.
        if settings._owner(db, ctx, scope, options, roster, day, True) != (True, True):
            return None
        campaign = _item(db, ctx, scope, options, sources, 48, day)
        if campaign is None:
            return None
        try:
            group = _item(db, ctx, scope, options, sources, 49, day)
        except settings._BAD:
            group = None
        return campaigns.focus_public(dict(
            day=str(day), timezone=PT.key, ad_type="SP", currency="USD", source="lingxing-openapi",
            basis="day_snapshot", campaign_id=campaign_id, group_id=group_id, release_id=ctx["release_id"],
            observed_at=campaigns._pt(campaign["observed_at"]), daily_budget=campaign["daily_budget"],
            state=campaign["state"], strategy=campaign["strategy"],
            campaign_facts=campaign["campaign_facts"],
            placement_adjustments=campaign["placement_adjustments"],
            default_bid=group["default_bid"] if group else None,
            group_state=group["state"] if group else None,
            group_observed_at=campaigns._pt(group["observed_at"]) if group else None,
            roster_observed_at=campaigns._pt(roster.received_at), rule_definition=None))
    except (HTTPException, *settings._BAD):
        return None
