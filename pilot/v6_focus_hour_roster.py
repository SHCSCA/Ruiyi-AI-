"""Select whole SP campaigns for a release-pinned hourly read.

The caller owns a read-only, repeatable-read snapshot. Neither a product
filter nor a row's advertising state may hide a sibling from the veto.
"""
from datetime import date, datetime

import v6_campaigns as campaigns
import v6_focus as focus
from v6_ad_routes import PRODUCT, select_batches
from v6_deployment import STORE
from v6_focus_day_budget import _on_day
from v6_group_sources import _verified
from v6_lingxing_pg import bound
from v6_mcp_product_routes import _members
from v6_metrics import PT, bounds
from v6_release import require
from v6_settings_reuse import sql as settings_read


_REPORT = """
    SELECT campaign_id,ad_group_id,ad_id,child_asin
    FROM v6.dwd_ad_product_daily
    WHERE store_id=%s AND sid=%s AND profile_id=%s AND scope_id=%s
      AND batch_id=%s AND report_date=%s AND ad_type='SP' AND source_report='SP_PRODUCT_AD'
"""
_SETTINGS = """
    SELECT o.raw_payload->>'campaign_id',o.raw_payload->>'ad_group_id',
           o.raw_payload->>'ad_id',o.raw_payload->>'asin',
           (o.raw_payload->>'profile_id'=%s
            AND (NOT (o.raw_payload ? 'sid') OR o.raw_payload->>'sid'=%s)
            AND coalesce(o.raw_payload->>'currency_code','USD')='USD'
            AND coalesce(o.raw_payload->>'sponsored_type','sp') IN ('sp','SP'))
    FROM v6.ods_record o WHERE o.batch_id=%s
"""


def _identity(value):
    return isinstance(value, str) and campaigns.ID.fullmatch(value) is not None


def _exclusive(report, roster, profile, children):
    """Require a product row and a matching same-day ad roster.

    A configured but inactive sibling may veto an activity. It can never
    create a candidate without a product report. A returned zero is valid.
    """
    active, blocked = set(), set()
    owners, ads = {}, {}
    for rows, is_report in ((roster, False), (report, True)):
        seen = set()
        for row in rows:
            cid, gid, aid, child = row[:4]
            if not _identity(cid):
                return ()
            # Even a rejected row can disprove another campaign's ownership.
            # Keep the group and ad namespaces distinct, and use this map
            # only to veto conflicts, never as a positive product link.
            for kind, key in (("group", gid), ("ad", aid)):
                if _identity(key):
                    owner = owners.setdefault((kind, key), cid)
                    if owner != cid:
                        blocked.update((owner, cid))
            if (cid == profile or not _identity(gid) or not _identity(aid)
                    or child not in children or (not is_report and row[4] is not True)):
                blocked.add(cid)
                continue
            entry = (cid, gid, child)
            if aid in seen:
                blocked.add(cid)
            seen.add(aid)
            if not is_report:
                prior = ads.setdefault(aid, entry)
                if prior != entry:
                    blocked.update((prior[0], cid))
            elif ads.get(aid) != entry:
                blocked.add(cid)
            else:
                active.add(cid)
    return tuple(sorted(int(cid) for cid in active - blocked))


def discover(db, ctx, profile, day, *, audit=None) -> tuple[int, ...]:
    """Only D0, D-1 and D-2 of the supplied publication. No provider calls."""
    store, sid, account = bound(db)
    stamp = ctx.get("ad_cutoff",ctx.get("published"))
    product = ctx.get("product_published",ctx.get("published"))
    require(focus.independent() and store.lower() == STORE and _identity(profile)
            and (store, sid, account) == (ctx.get("store_id"), ctx.get("sid"), profile)
            and ctx.get("scope_id") == focus.data_scope(sid)
            and type(ctx.get("release_id")) is int
            and focus.MIN_RELEASE <= ctx["release_id"] <= focus.MAX_RELEASE
            and isinstance(stamp, datetime) and stamp.utcoffset() is not None
            and isinstance(product,datetime) and product.utcoffset() is not None
            and product<=stamp==ctx.get("published") and product.astimezone(PT).date()==ctx.get("last")
            and ctx.get("last") == stamp.astimezone(PT).date()
            and type(day) is date and day in ctx["batches"] and ctx["first"] <= day
            and 0 <= (ctx["last"] - day).days <= 2, "invalid_focus_hour_scope")
    _verified(ctx)
    source = select_batches(db, ctx, day, day, profile, [PRODUCT]).get((day, PRODUCT, ""))
    today = day == ctx["last"]
    if (source is None or (source.day, source.endpoint, source.variant) != (day, PRODUCT, "")
            or source.state != "captured" or source.source != "response"
            or source.reason != ("intraday_as_of_release" if today else None)
            or not source.rows or not source.batch_id or not source.scope_id
            or not source.first_received_at or not source.received_at
            or not bounds(day)[0 if today else 1] <= source.first_received_at <= source.received_at <= stamp):
        if audit is not None:
            audit.update(reason="product_report_unavailable")
        return ()
    options = campaigns.Options(store_id=store, release_id=ctx["release_id"], profile_id=profile,
                                start_date=day, end_date=day, ad_type="SP")
    snapshots = campaigns.snapshots(db, ctx, options, endpoint_ids={50}, observed_day=day)
    snapshot = snapshots.get((profile, 50, ""))
    if not _on_day(snapshot, 50, (store, sid, profile), ctx, day):
        if audit is not None:
            audit.update(reason="same_day_snapshot_unavailable")
        return ()
    members, _ = _members(db, dict(ctx,published=product), options, day, day)
    if members != {(day, child): parent for parent, children in focus.PAIRS.items() for child in children}:
        if audit is not None:
            audit.update(reason="product_scope_unverified")
        return ()
    report = db.execute(_REPORT, (store, sid, profile, source.scope_id, source.batch_id, day)).fetchall()
    roster = db.execute(settings_read(db, _SETTINGS), (profile, str(sid), snapshot.batch)).fetchall()
    if len(report) != source.rows or len(roster) != snapshot.rows:
        if audit is not None:
            audit.update(reason="unverified_source_count")
        return ()
    return _exclusive(report, roster, profile, focus.CHILDREN)
