"""Read-only verification of published campaign operations. No attribution by adjacency."""
from bisect import bisect_right
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal
import re

from m1_rule import DAY, PT, midnight, stamp

MANUAL, SCHEDULE, UNKNOWN = "网页手动", "分时策略", "来源待核实"
SOURCES = {"manual": MANUAL, "schedule": SCHEDULE, "timing_tactics": SCHEDULE,
           "rule": "自动规则", "auto_rule": "自动规则"}
STATES = {"ENABLED":"已开启", "PAUSED":"已暂停", "ARCHIVED":"已归档", "DISABLED":"已停用"}
STATE_NAMES = {**STATES, **{k:k for k in STATES.values()},
               "开启":"已开启", "启用":"已开启", "投放中":"已开启", "暂停":"已暂停",
               "归档":"已归档", "停用":"已停用"}
MONEY = re.compile(r"(?:每日预算|日预算|预算|默认竞价|竞价|出价)?\s*[$]?\s*(\d{1,16}(?:[.]\d{1,16})?)")
COST = ("budget","bid")
LEVELS = {"group":"ad_group", "target":"product_target"}


def source(value):
    return SOURCES.get(value, UNKNOWN)


def field_value(kind, text):
    if text is None:
        return None
    pieces = str(text).split(" · ")
    if kind in COST:
        found = [Decimal(m[1]) for piece in pieces if (m := MONEY.fullmatch(piece.strip()))]
        return found[0] if len(found)==1 and found[0]>0 else None
    if kind == "state":
        found = [v for p in pieces if (v := STATE_NAMES.get(p.strip().removeprefix("状态").strip().upper()))]
        return found[0] if len(found)==1 else None
    if kind == "negative":
        status = field_value("state",text)
        return status or ("已开启" if str(text).strip() not in ("","—") else None)
    return text if kind=="name" and text else None


def shown(value):
    if isinstance(value,Decimal):
        return "$"+format(value, "f" if value.as_tuple().exponent < -2 else ".2f")
    return value or "—"


def local(at):
    return at.astimezone(PT).isoformat(timespec="seconds") if isinstance(at,datetime) else str(at)


def span(seconds):
    hours, rest = divmod(seconds,3600)
    minutes = rest//60
    return (f"{hours} 小时 " if hours else "") + (f"{minutes} 分钟" if hours or minutes else f"{rest} 秒")


@dataclass(frozen=True)
class Operation:
    key: tuple
    at: datetime
    origin: str
    field: tuple  # group, entity type, immutable object ID, field
    before: object
    after: object
    complete: bool = True

    @property
    def day(self):
        return self.at.astimezone(PT).date()

    @property
    def kind(self):
        return self.field[-1]

    @property
    def label(self):
        return source(self.origin)

    @property
    def changed(self):
        return self.complete and self.after is not None and self.after != self.before


@dataclass(frozen=True)
class Readback:
    at: date | datetime
    value: object

    @property
    def earliest(self):
        return self.at if isinstance(self.at,datetime) else midnight(self.at)

    @property
    def latest(self):
        return self.at if isinstance(self.at,datetime) else midnight(self.at+DAY)-timedelta(microseconds=1)


def campaign_field(cid,kind):
    return ("","campaign",cid,kind)


class Review:
    """One scoped SP campaign. All action filters run *after* collecting context."""
    def __init__(self, cid, closed):
        self.cid = cid
        self.closed = closed
        self.events = []
        self.wide = {}
        self.sealed = set()
        self.groups = set()
        self.values = defaultdict(list)
        self.current_budget = None
        self.current_parents = None
        self.current_day = None
        self._counts = defaultdict(Counter)
        self._records = {}
        self._conflicts = set()
        self._covered = {}
        self._contiguous = {}

    def freeze(self):
        self.events.sort(key=lambda x:(x.at,x.key))
        by_field = defaultdict(list)
        for e in self.events:
            self._counts[e.day][e.label] += 1
            by_field[e.field].append(e)
        # Do not bridge a day without the same complete authorization.
        for d in sorted(self.wide,reverse=True):
            self._contiguous[d] = (self._contiguous[d+DAY]
                                   if self.wide[d]==self.wide.get(d+DAY) else d)
        for field, group in by_field.items():
            self._assess(group, self.values[field])
        return self

    def _assess(self, group, readings):
        readings.sort(key=lambda r:r.earliest)
        seen = [r.earliest for r in readings]
        same_time = Counter(e.at for e in group)
        cutoff = None
        for e in reversed(group):
            day_limit = self._contiguous.get(e.day, e.day)
            boundary = midnight(day_limit+DAY)
            # Tied timestamps or invalid targets block exact same-field reconstruction.
            if same_time[e.at]>1 or not e.complete or e.after is None:
                cutoff = e
                continue
            if e.before == e.after:
                continue
            later = cutoff if cutoff and cutoff.at < boundary else None
            cutoff = e
            if later:
                boundary = later.at
                if (same_time[later.at]==1 and later.changed and later.after!=e.after
                        and later.before==e.after):
                    self._covered[e.key]=later
                    if ((e.label==MANUAL and later.label==SCHEDULE and later.at-e.at<=DAY)
                            or (e.label==SCHEDULE and later.label==MANUAL)):
                        self._conflicts.add(e.key)
            for i in range(bisect_right(seen,e.at),len(readings)):
                r = readings[i]
                if r.earliest>=boundary:
                    break
                if r.latest>=boundary or r.value!=e.after or r.value is None:
                    continue
                if not isinstance(r.at,datetime):
                    # The target-day table cannot supply the original capture hour.
                    if r.at>self.closed:
                        continue
                if e.kind=="negative" and r.earliest.astimezone(PT).date()!=e.day+DAY:
                    continue
                self._records[e.key]=r
                break

    def _followup(self, day):
        days = [day+n*DAY for n in range(1,8) if day+n*DAY<=self.closed]
        authorized = [d for d in days if d<=self._contiguous.get(day,day-DAY)]
        counts = sum((self._counts[d] for d in authorized), Counter())
        complete = len(authorized)==7 and all(d in self.sealed for d in authorized)
        mature = complete and self.closed>=day+14*DAY
        n, auto, manual = sum(counts.values()), counts[SCHEDULE], counts[MANUAL]
        prefix = "后 7 个完整日内" if complete else f"后 7 日中已核对 {len(authorized)} 个结日，"
        note = f"{prefix}同活动另有 {n} 条操作（分时 {auto} 条，网页 {manual} 条）。"
        if not complete:
            note += "后 7 日记录尚不完整。"
        if self.closed<day+14*DAY:
            note += "7 日点击归因仍可能回补。"
        note += "仅供过程观察，不能将订单变化单独归因给本次调整。"
        return dict(total=n,schedule=auto,manual=manual,complete=complete,mature=mature),note

    def conflict(self, event):
        return event.key in self._conflicts

    def verification(self,e):
        reading = self._records.get(e.key)
        later = self._covered.get(e.key)
        override = None
        if reading:
            at = reading.at
            label = (at.astimezone(PT).strftime("%m/%d %H:%M:%S") if isinstance(at,datetime)
                     else f"{at:%m/%d} 日表（无具体时刻）")
            text = f"美西 {label} 配置读回一致，已核实生效"
            status = "ok"
        else:
            text = "暂未见一致的配置读回，仅见操作记录"
            status = "pending"
        if later:
            seconds = int((later.at-e.at).total_seconds())
            duration = span(seconds)
            override = dict(at=local(later.at),source_label=later.label,
                            duration=duration,duration_seconds=seconds,after=shown(later.after))
            text += f"。操作后 {duration}，美西 {later.at.astimezone(PT):%m/%d %H:%M:%S} 由{later.label}改为 {shown(later.after)}"
            status = "warn"
        followup,note = self._followup(e.day)
        return dict(source_label=e.label,readback="confirmed" if reading else "unconfirmed",
                    readback_at=local(reading.at) if reading else None,
                    conflict=self.conflict(e),override=override,verify_text=text+"。",
                    verify_status=status,followup_note=note,followup=followup)

    def _controller(self):
        field = campaign_field(self.cid,"budget")
        op = next((e for e in reversed(self.events) if e.field==field and
                   (e.after is None or e.before!=e.after)),None)
        if (not op or op.label==UNKNOWN or op.key not in self._records
                or self._contiguous.get(op.day)!=self.current_day or self.current_budget!=op.after):
            return UNKNOWN
        read = self._records[op.key]
        if any(record.earliest>=read.earliest and record.value!=op.after for record in self.values[field]):
            return UNKNOWN
        return f"{op.label} · 美西 {op.at.astimezone(PT):%m/%d %H:%M} 设置"

    def summary(self,selected):
        events = [e for e in self.events if e.day in selected]
        durations = [int((self._covered[e.key].at-e.at).total_seconds()) for e in events if self.conflict(e)]
        conflict = (f"所选期间有 {len(durations)} 次交替改写，最短间隔 {span(min(durations))}"
                    if durations else "所选期间未核实到交替改写")
        source_count = Counter(e.label for e in events)
        total = len(events)
        note = f"所选期间同活动可见 {total} 次操作（分时 {source_count[SCHEDULE]} 次，网页 {source_count[MANUAL]} 次）。"
        note += "仅供过程观察，不能单独归因。"
        return dict(current_budget=shown(self.current_budget) if self.current_budget else None,
                    current_controller=self._controller(),conflict_summary=conflict,
                    conflict_count=len(durations),attribution_summary=note)

    def mid_changes(self,day,first,last):
        result = []
        for e in reversed(self.events):
            if e.day!=day or e.kind not in ("state","budget") or e.field!=campaign_field(self.cid,e.kind):
                continue
            verified=self.verification(e)
            result.append(dict(at=local(e.at),source_label=e.label,
                               in_gap=bool(first and last and first<e.at<=last),
                               action="改预算" if e.kind=="budget" else "启停",before=shown(e.before),
                               after=shown(e.after),verify_status=verified["verify_status"],
                               verify_text=verified["verify_text"]))
        return result


def budget_changes(db,ctx,access,requests):
    """Only use the server-selected parent scope. No activity is inferred from missing history."""
    if not requests or not access.allows("ads:read"):
        return {}
    from m3_action_data import campaigns
    first=max(ctx["first"],min(row[1] for row in requests.values())-6*DAY)
    cids={row[0] for row in requests.values() if row[2] and set(row[2])<=access.parents}
    views=campaigns(db,ctx,access,cids,first,brief=True)
    results={}
    for key,(cid,day,parents,prev,curr) in requests.items():
        view=views.get(cid)
        if not view or view.wide.get(day)!=frozenset(parents):
            continue
        recent=any(e.day>=day-6*DAY and e.day<=day and e.field==campaign_field(cid,"budget")
                   and e.label==SCHEDULE for e in view.events)
        changes=view.mid_changes(day,stamp(prev) if prev else None,stamp(curr) if curr else None)
        results[key]=dict(mid_changes=changes,scheduled=recent)
    return results
