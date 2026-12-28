"""Internal SP configuration observations for one authorized group-day.

A caller-owned repeatable read pins both the group-day and all five sources.
Never expose these private records directly or infer changes during a gap.
"""
from collections import defaultdict
from datetime import date

from fastapi import HTTPException

from lx_contract import strict_loads
import v6_campaign_budget_observations as hourly
import v6_campaigns as campaigns
import v6_focus_settings as settings
from v6_metrics import bounds
from v6_settings_reuse import sql as settings_read
from v6_store import canonical, digest, scope_of


_ENDPOINTS = (48, 49, 50, 51, 52)
_GROUP_IDS = ("ad_group_id", "adGroupId", "group_id", "groupId")
_ALIASES = {50: "adId", 51: "keywordId", 52: "targetId"}


def _authorize(db, ctx, q):
    try:
        settings._check(isinstance(q, campaigns.Options) and type(q.start_date) is date
                        and q.start_date == q.end_date and q.start_date in ctx["batches"]
                        and all(type(x) is str and campaigns.ID.fullmatch(x)
                                for x in (q.profile_id, q.campaign_id, q.ad_group_id)))
        scope = settings._scope(db, ctx, q)
        settings._check(scope[2] == q.profile_id)
        wide, proof = settings._report(db, ctx, q)
        settings._check(wide is True and settings._HASH.fullmatch(proof))
        return scope, proof
    except (HTTPException, *settings._BAD):
        raise HTTPException(403, settings._DENIED) from None


def _group_only(ep, q, records):
    """Do not require a sibling's keyword shape, or accept a crossed group ID."""
    field = settings._FIELDS[ep]
    selected, other = [], set()
    for record in records:
        raw = strict_loads(record[-1])
        if any(str(raw.get(k)) == q.ad_group_id for k in _GROUP_IDS):
            selected.append(record)
        elif ep in (51, 52):
            other.update(str(raw[k]) for k in (field, _ALIASES[ep]) if k in raw)
    return selected, other


def _part(header, ep, pages, ctx, scope, q, members, selected):
    day = q.start_date
    source, records = hourly._snapshot(header, ep, ctx, scope, day, pages)
    other = set()
    if ep in (49, 51, 52):
        records, other = _group_only(ep, q, records)
    result = []
    matched = False
    for raw, at in settings._checked_rows(source, scope, q, records):
        settings._check(str(raw.get("campaignId", q.campaign_id)) == q.campaign_id
                        and str(raw.get("profileId", q.profile_id)) == q.profile_id
                        and raw.get("currency") in (None, "USD") and raw.get("currencyCode") in (None, "USD")
                        and raw.get("sponsoredType", "sp") in ("sp", "SP"))
        if ep != 48:
            gid = str(raw["ad_group_id"])
            settings._check(all(str(raw[k]) == gid for k in _GROUP_IDS if k in raw))
        if ep in _ALIASES:
            obj = str(raw[settings._FIELDS[ep]])
            settings._check(obj not in other and str(raw.get(_ALIASES[ep], obj)) == obj)
        if ep == 50:
            key = day, raw["asin"]
            settings._check(key in members)
            if gid != q.ad_group_id:
                continue
            matched |= key in selected
        result.append((raw, at))
    if ep == 50:
        settings._check(matched)
    trace = [ep, header[3], source.batch, source.version, hourly._stamp(header[5]),
             [[p, i, hourly._stamp(at), digest(text)] for p, i, _, at, text in records]]
    return result, trace


def read_slots(db, ctx, q):
    """Return (private pin, [(UTC hour, {endpoint: [(raw, page time)]})])."""
    scope, proof = _authorize(db, ctx, q)
    day = q.start_date
    lo, hi = bounds(day)
    cutoff = hourly._utc(ctx["published"])
    settings._check(lo <= cutoff)
    paths = [campaigns.PATHS[i] for i in _ENDPOINTS]
    scopes = [digest(canonical(dict(scope_of(path, {"sid":scope[1]}), profile_id=scope[2])))
              for path in paths]
    buckets = defaultdict(lambda: defaultdict(list))
    for header in db.execute(hourly._HEADERS, dict(store=scope[0], sid=scope[1], paths=paths,
                                                   scopes=scopes, day=day, lo=lo, hi=hi, cutoff=cutoff)):
        slot = hourly._utc(header[0])
        settings._check(lo <= slot < hi and slot <= cutoff and header[1] in paths)
        hour = slot.replace(minute=0, second=0, microsecond=0)
        buckets[hour][campaigns.ENDPOINT[header[1]]].append(header)

    # Anchor each slot to exactly one #50. A different checkpoint in the
    # same wall-clock hour is not the same acquisition.
    ready = {}
    for hour, parts in buckets.items():
        if len(parts[50]) != 1 or parts[50][0][-1] is not True:
            continue
        anchor = parts[50][0]
        ready[hour] = {ep: rows[0] for ep, rows in parts.items()
                       if len(rows) == 1 and rows[0][-1] is True and rows[0][9] == anchor[9]
                       and hourly._utc(rows[0][0]) == hourly._utc(anchor[0])}
    pages = defaultdict(list)
    batches = {h[4] for parts in ready.values() for h in parts.values()}
    if batches:
        members, selected = settings._roster_selection(db, ctx, q, day)
        params = dict(batches=sorted(batches), profile=scope[2], campaign=q.campaign_id, group=q.ad_group_id)
        for bid, *row in db.execute(settings_read(db, hourly._GROUP_PAGES), params):
            settings._check(bid in batches)
            pages[bid].append(row)
    slots, evidence = [], []
    count = min((hi-lo)//hourly._HOUR, (cutoff-lo)//hourly._HOUR+1)
    for n in range(count):
        hour = lo + n*hourly._HOUR
        accepted, trace = {}, []
        for ep in (50, 48, 49, 51, 52):
            header = ready.get(hour, {}).get(ep)
            if not header:
                if ep == 50:
                    break
                continue
            try:
                rows, pin = _part(header, ep, pages[header[4]], ctx, scope, q, members, selected)
            except settings._BAD:
                if ep == 50:
                    break
                continue
            accepted[ep] = rows
            trace.append(pin)
        slots.append((hour, accepted))
        evidence.append([hourly._stamp(hour), trace])
    return digest(canonical(["sp-group-configuration-slots/1", *scope, ctx["release_id"],
                             ctx["manifest_sha256"], hourly._stamp(cutoff), str(day), q.campaign_id,
                             q.ad_group_id, q.parent_asin, q.child_asin, q.category, proof, evidence])), slots
