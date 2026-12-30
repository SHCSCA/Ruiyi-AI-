"""Pacific-date interval interpretation shared by preview and execution checks."""
from datetime import datetime, time, timedelta

from m1_rule import D, DAY, PT, UTC, midnight, money


def _active(plan, day):
    return (not plan.get("start_date") or str(plan["start_date"]) <= str(day)) and (
        not plan.get("end_date") or str(plan["end_date"]) >= str(day))


def _wall(day, minute):
    """Reject ambiguous folds and gaps unless an authoritative offset resolves them."""
    wall = datetime.combine(day, time()) + timedelta(minutes=minute)
    candidates = {wall.replace(tzinfo=PT, fold=k).astimezone(UTC) for k in (0, 1)}
    kept = [d for d in candidates if d.astimezone(PT).replace(tzinfo=None) == wall]
    return kept[0] if len(kept) == 1 else None


def _value(row, base, field):
    if row["action"] == "base":
        return base
    if row["action"] == "enable":
        return "ENABLED"
    if row["action"] == "pause":
        return "PAUSED"
    val = D(str(row["value"]))
    if row["action"] == "fixed":
        return val
    if row["action"] != "percent" or field != "bid":
        raise ValueError("unsupported_interval")
    if base is None:
        return None
    scaled = D(str(base))*(1 + val/100)
    cap = row.get("cap")
    return min(scaled, D(str(cap))) if cap is not None else scaled


def _timeline(plan, binding, day):
    if not (_active(plan, day) and _active(binding, day)):
        return []
    field = plan["field"]
    base = binding.get("baseline")
    if field == "state":
        base = str(base).upper() if str(base).upper() in {"PAUSED", "ENABLED"} else None
    elif base is not None:
        base = D(str(base))
    intervals = plan["intervals"]
    exceptions = [s for s in intervals if str(s.get("date")) == str(day)]
    intervals = exceptions or [s for s in intervals if not s.get("date") and s["mask"] & 1 << day.weekday()]
    points = []
    last = 0
    for s in sorted(intervals, key=lambda x: x["start"]):
        a, b = s["start"], s["end"]
        if not (last <= a < b <= 1440):
            raise ValueError("conflicting_interval")
        if a > last:
            points.append((last, base, "base"))
        points.append((a, _value(s, base, field), s["action"]))
        last = b
    if last < 1440:
        points.append((last, base, "base"))
    return points


def _label(value):
    if value is None:
        return "基准值待确认"
    if value in ("PAUSED", "ENABLED"):
        return "已暂停" if value == "PAUSED" else "投放中"
    return money(value)


def boundaries(plan, binding, day):
    """Adjacent intervals meet at exactly one transition, even over Sunday midnight."""
    prev = _timeline(plan, binding, day-DAY)
    old = prev[-1][1:] if prev else (None, "base")
    boundaries = []
    for offset in (0, 1):
        target = day + offset*DAY
        for minute, value, action in _timeline(plan, binding, target):
            unchanged = value == old[0] and (value is not None or old[1] == action)
            if unchanged or (not prev and not minute and not offset and action == "base"):
                old = value, action
                continue
            at = _wall(target, minute)
            if boundaries:
                boundaries[-1]["next_utc"] = at
            if offset:
                return boundaries
            boundaries.append(dict(day=str(day), at=f"{minute//60:02}:{minute%60:02}",
                campaign_id=binding.get("campaign_id", ""), expected=_label(value), action=action,
                uncertain=at is None or value is None, at_utc=at.isoformat() if at else None, utc=at,
                next_utc=midnight(day+DAY), raw=value))
            old = value, action
    return boundaries


def preview(plan, first, days=7):
    """Return business-readable values only. The preview cannot authorize live evaluation."""
    result = []
    for binding in plan.get("bindings") or [{"baseline": None}]:
        for n in range(days):
            for row in boundaries(plan, binding, first + n*DAY):
                result.append({k:v for k,v in row.items() if k not in ("raw", "utc", "next_utc")})
    return result
