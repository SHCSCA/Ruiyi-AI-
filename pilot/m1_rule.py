"""Side-effect-free alert decisions. No HTTP, model calls or publication writes."""
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
import hashlib
import json
from zoneinfo import ZoneInfo

STORE = "GOTONOVO-US"
PT = ZoneInfo("America/Los_Angeles")
BJ = ZoneInfo("Asia/Shanghai")
UTC = timezone.utc
DAY = timedelta(days=1)
HOUR = timedelta(hours=1)
D = Decimal


def fingerprint(*items):
    data = json.dumps(items, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(data.encode()).hexdigest()


def stamp(value):
    instant = datetime.fromisoformat(value) if isinstance(value, str) else value
    if instant.tzinfo is None or instant.utcoffset() is None:
        raise ValueError("missing_time_offset")
    return instant.astimezone(UTC)


def midnight(day):
    return datetime.combine(day, datetime.min.time(), PT).astimezone(UTC)


def money(value):
    return "—" if value is None else "$" + f"{value:,.2f}"


def percent(value):
    return f"{value:.1f}%"


def thresholds(config, parents, day, names):
    """Determine each parent's final values independently before joining."""
    areas = []
    for parent in parents:
        values = {name: config["rules"][name] for name in names}
        for patch in config.get("overrides", []):
            if (patch["parent_asin"] == parent and str(patch["start_date"]) <= str(day)
                    and (not patch.get("end_date") or str(patch["end_date"]) >= str(day))):
                values.update({k: v for k, v in patch["patch"].items() if k in names})
        areas.append(tuple(D(str(values[name])) for name in names))
    return areas[0] if len(set(areas)) == 1 else None


@dataclass
class Item:
    day: date
    parents: list
    product: str
    name: str
    scene: dict
    groups: list = field(default_factory=list)

    def result(self, category, rule, verdict, title, reason, actual="", standard="", *,
               severity="P1", proofs=(), occurrence=None, group_key=None):
        keys = ("ad_type", "campaign_id", "group_id", "term", "keyword", "child_asin")
        key = fingerprint(rule, [self.scene.get(k) for k in keys], sorted(self.parents), occurrence)
        out = dict(key=key, category=category, rule=rule, verdict=verdict, severity=severity,
                   parents=sorted(self.parents), product=self.product, object=self.name, title=title,
                   reason=reason, actual=actual, standard=standard, day=str(self.day),
                   scene=dict(start_date=str(self.day), end_date=str(self.day)),
                   groups=self.groups, proofs=list(dict.fromkeys(proofs)))
        out["scene"].update(self.scene)
        if group_key:
            out["group_key"] = group_key
        return out

    def conflict(self, category, rule, **options):
        return self.result(category, rule, "waiting", "提醒标准不一致",
                           "这个活动关联的产品使用不同的提醒标准，暂时无法比较。", **options)


@dataclass(frozen=True)
class Sample:
    at: datetime
    digest: str
    spend: Decimal
    clicks: int
    impressions: int
    budget: Decimal | None
    state: str | None
    observed: datetime | None = None

    @property
    def used(self):
        return self.spend * 100 / self.budget if self.budget and self.budget > 0 else None


def independent(samples):
    """A repeated release, same receipt or a second read at the same instant never counts twice."""
    if len(samples) < 2:
        return False
    a, b = samples[-2:]
    return bool(a.digest and b.digest and a.digest != b.digest and a.at < b.at)


def budget(item, samples, config):
    rules = thresholds(config, item.parents, item.day, ("budget_pct", "hours_left"))
    if not rules:
        return item.conflict("budget", "spend", occurrence=item.day)
    threshold, hours = rules
    stop = midnight(item.day + DAY) - timedelta(seconds=int(hours * 3600))

    def result(status, title, reason, severity="P1"):
        return item.result("budget", "spend", status, title, reason,
                           percent(current.used) if current.used is not None else "—",
                           f"日预算 {money(current.budget)} · {threshold}% 提醒",
                           severity=severity, occurrence=item.day, proofs=[s.digest for s in samples[-2:]])

    current = samples[-1]
    if current.used is None or current.state not in ("ENABLED", "PAUSED"):
        return result("waiting", "日预算待同步", "暂时无法核实当天的日预算或活动状态。")
    if current.used < threshold or current.state != "ENABLED":
        return result("normal", "当前无需预算提醒", "活动已暂停或花费未达到提醒标准。")
    if current.at > stop or (current.observed is not None and current.observed > stop):
        # No new signal after the window. Never infer recovery from the passing of time.
        return None
    if not independent(samples) or samples[-2].used is None:
        return result("waiting", "预算使用进度待确认", "已看到一次较快消耗，正在等下一次花费更新。")
    prior = samples[-2]
    if prior.state != "ENABLED":
        return result("waiting", "预算使用进度待确认", "等待活动恢复投放后的第二次花费更新。")
    # A third equal reading after a budget cut still has the same mechanical cause.
    # Do not let a fresh receipt alone promote it to an overspend warning.
    cut = next((before for before, after in reversed(list(zip(samples, samples[1:])))
                if before.used is not None and after.used is not None
                and current.budget <= after.budget < before.budget
                and any(before.used < limit <= after.used and current.used >= limit
                        and current.spend * 100 < before.budget * limit for limit in (threshold, 100))), None)
    if cut:
        return result("hit", "预算下调后，花费占比升高",
                      f"日预算从 {money(cut.budget)} 调至 {money(current.budget)}，"
                      f"已花费 {money(current.spend)}，请核对调整后的投放计划。")
    if prior.used < threshold:
        return result("waiting", "预算使用进度待确认", "本次花费刚达到提醒标准，正在等下一次更新。")
    urgent = min(current.used, prior.used) >= 100
    left = (midnight(item.day + DAY) - current.at).total_seconds() / 3600
    return result("hit", "花费已达到日预算" if urgent else "日预算消耗较快",
                  f"当天已花费 {money(current.spend)}，连续两次达到提醒标准。更新时距美西日终还有 {left:.1f} 小时。",
                  "P0" if urgent else "P1")
