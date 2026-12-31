"""Read-only explanations for W19 budget incidents. Never create or replace an observation."""
from collections import defaultdict
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation, localcontext

from m1_db import READ
from m1_plan import boundaries
from m1_rule import PT, DAY, stamp

_HOUR_MIN = timedelta(minutes=55)
_HOUR_MAX = timedelta(minutes=65)
_UNREGISTERED = "近 7 天存在分时调预算记录，但系统内尚未登记预期时段，无法预判下一次改写时间。"
_NO_SCHEDULE = "暂无分时预算记录。"
_UNCERTAIN = "已登记分时预算，当前无法确定下一次变动的时间和金额，请先核对登记内容。"


def _allowed(s):
    return READ in s.caps and s.access.allows("ads:read")


def _amount(value):
    """Keep sub-cent precision even for a delta too small to round to a cent."""
    text = format(value, "f")
    main, _, decimals = text.partition(".")
    return main + "." + decimals.rstrip("0").ljust(2, "0")


def _observation(at, spent, budget):
    return dict(at=at.astimezone(PT).isoformat(), spend=_amount(spent), budget=_amount(budget),
                ratio=f"{spent * 100 / budget:.1f}%")


def _incomplete():
    return dict(cause_type="incomplete", prev=None, curr=None, spend_delta=None, budget_delta=None,
                verdict_title="预算变化依据不足", verdict_body="暂未取得两次可比的花费和有效日预算，无法判断花费是否仍在增长。",
                next_step="先核对活动日预算和花费更新时间。", window_label="两次观测间")


def _explain(start, first, base, end, last, current):
    start, end = stamp(start), stamp(end)
    first, base, last, current = (Decimal(str(v)) for v in (first, base, last, current))
    if (start >= end or start.astimezone(PT).date() != end.astimezone(PT).date()
            or not all(v.is_finite() for v in (first, base, last, current))
            or min(first, last) < 0 or min(base, current) <= 0):
        return _incomplete()
    prev = _observation(start, first, base)
    curr = _observation(end, last, current)
    delta, diff = last - first, current - base
    window = "近 1 小时" if _HOUR_MIN <= end - start <= _HOUR_MAX else "两次观测间"
    rate = f"预算使用率从 {prev['ratio']} 变为 {curr['ratio']}。"
    change = f"日预算从 ${prev['budget']} 下调至 ${curr['budget']}。"
    if diff < 0 and delta <= 0:
        cause = "budget_drop"
        title = f"日预算下调，使用率为 {curr['ratio']}，花费未增加"
        spent = (f"两次累计花费均为 ${curr['spend']}。" if delta == 0 else
                 f"累计花费从 ${prev['spend']} 修正至 ${curr['spend']}。")
        body = spent + change + rate
        step = "先确认下调预算是否符合计划，再决定是否调整投放。"
    elif delta > 0 and diff < 0:
        cause = "both"
        title = f"{window}花费增加 +${_amount(delta)}，日预算同时下调"
        body = f"累计花费从 ${prev['spend']} 增至 ${curr['spend']}。" + change + rate
        step = "先确认降额原因，再核对新增花费带来的转化。"
    elif delta > 0:
        cause = "spend_rising"
        title = f"{window}新增花费 +${_amount(delta)}，已使用日预算的 {curr['ratio']}"
        amounts = (f"两次日预算均为 ${curr['budget']}。" if diff == 0 else
                   f"日预算从 ${prev['budget']} 提高至 ${curr['budget']}。")
        body = f"累计花费从 ${prev['spend']} 增至 ${curr['spend']}。" + amounts + rate
        step = "优先核对新增花费对应的搜索词和订单表现，再决定是否调整预算。"
    elif delta == 0 and diff == 0:
        cause = "spend_flat"
        title = f"{window}花费无新增，已使用日预算的 {curr['ratio']}"
        body = f"两次累计花费均为 ${curr['spend']}，日预算均为 ${curr['budget']}。仅凭这两次记录无法确认活动已停投。"
        step = "核对活动现在是否仍在投放，以及今天剩余时段的投放计划。"
    else:
        # A downward correction or a budget increase with no new spend fits none
        # of the four causal patterns. Keep the observed amounts without inventing a cause.
        cause = "incomplete"
        title = "两次记录发生变化，花费未增加"
        body = f"累计花费从 ${prev['spend']} 变为 ${curr['spend']}，日预算从 ${prev['budget']} 变为 ${curr['budget']}。"
        step = "核对日预算调整记录及花费是否有修正。"
    return dict(cause_type=cause, prev=prev, curr=curr, spend_delta=_amount(delta),
                budget_delta=_amount(diff), verdict_title=title, verdict_body=body,
                next_step=step, window_label=window)


def explain(pair):
    if not pair or len(pair) != 6:
        return _incomplete()
    with localcontext() as ctx:
        # Covers both far ends of the numeric text range accepted by the SQL reader.
        ctx.prec = 320
        try:
            return _explain(*pair)
        except (ValueError, InvalidOperation, AttributeError, TypeError, OverflowError):
            return _incomplete()


def scores(s, where, args, counts, *, ranked=False):
    """Compute the queue rank over the entire filtered scope, before grouping or paging."""
    counts.update(budget_pending=0, budget_rising=0, budget_hourly_rising=0)
    if not counts["pending"] or not _allowed(s):
        return [], [], []
    columns = (", array_agg(pid ORDER BY pid),array_agg(delta ORDER BY pid),array_agg(lowered ORDER BY pid)"
               if ranked else "")
    row = s.db.execute(f"""WITH pending AS (
        SELECT array_agg(public_id) AS ids FROM alerting.incident
        WHERE {where} AND admitted AND workflow='pending' AND verdict='hit'
          AND category='budget' AND body->>'rule'='spend' AND severity<>'OPP'
    ), scored AS (
        SELECT p.pid, p.curr_spend-p.prev_spend AS delta,
               p.curr_budget<p.prev_budget AND p.curr_spend<=p.prev_spend AS lowered,
               p.curr_at-p.prev_at AS gap
        FROM pending CROSS JOIN LATERAL alerting.m3_budget_pair(ids, %s) p
    )
    SELECT (SELECT cardinality(ids) FROM pending),
           count(*) FILTER(WHERE delta>0),
           count(*) FILTER(WHERE delta>0 AND gap BETWEEN %s AND %s) {columns}
    FROM scored WHERE delta>0 OR lowered""", (*args, s.access.scope_version, _HOUR_MIN, _HOUR_MAX)).fetchone()
    counts.update(budget_pending=row[0] or 0, budget_rising=row[1], budget_hourly_rising=row[2])
    return tuple(col or [] for col in row[3:])


def ranking(queue, sort, rising_only, values):
    if queue != "pending":
        return "", "", "", []
    if sort != "priority" and not rising_only:
        return "", "", "", []
    join = """LEFT JOIN unnest(%s::text[],%s::numeric[],%s::boolean[]) AS rank(pid,delta,lowered)
                       ON rank.pid=m.public_id"""
    filt = "WHERE rank.delta>0" if rising_only else ""
    order = ("CASE WHEN delta>0 THEN 0 WHEN lowered THEN 1 ELSE 2 END, "
             "CASE WHEN delta>0 THEN delta END DESC, " if sort == "priority" else "")
    return join, filt, order, list(values)



def _next_change(record, day, now):
    starts, ends, confirmed, base, valid_from, valid_to, intervals = record
    if not confirmed or not intervals:
        return _UNCERTAIN
    if day != now.astimezone(PT).date():
        return "该日已登记分时预算，请按当日的时段和预算核对。"
    plan = dict(field="budget", start_date=starts, end_date=ends, intervals=intervals)
    binding = dict(baseline=base, start_date=(valid_from or "")[:10], end_date=(valid_to or "")[:10])
    special = {date.fromisoformat(x["date"]) for x in intervals if x.get("date")}
    # One uninterrupted week suffices to see all recurring transitions. Exceptions can
    # suppress weekly changes, and a distant one-off date may be the only future change.
    candidates = {day + i * DAY for i in range(8)}
    for d in special:
        if d >= day:
            candidates.update(d + i * DAY for i in range(8))
    for d in sorted(candidates):
        if ends and d > ends:
            break
        for point in boundaries(plan, binding, d):
            at = point["utc"]
            if at is None:
                return _UNCERTAIN
            if at <= now:
                continue
            wall = at.astimezone(PT).strftime("%Y-%m-%d %H:%M:%S")
            if valid_from and wall < valid_from or valid_to and wall > valid_to:
                continue
            if point["uncertain"] or point["raw"] <= 0:
                return _UNCERTAIN
            label = "恢复基准日预算" if point["action"] == "base" else "调整日预算至"
            return f"按已登记计划，预计美西 {wall[5:16]} {label} ${_amount(point['raw'])}。"
    return "已登记分时预算，生效期内暂无下一次已知的预算变动。"


def schedule_note(records, day, now, scheduled):
    if not records:
        return _UNREGISTERED if scheduled else _NO_SCHEDULE
    if len(records) != 1:
        return "存在多份分时预算登记，请先核对当前生效的设置。"
    try:
        return _next_change(records[0], day, stamp(now))
    except (InvalidOperation, KeyError, TypeError, ValueError, AttributeError, OverflowError):
        return _UNCERTAIN


def attach(s, items):
    """Batch-load explanations only for the displayed incidents, never expose a raw proof."""
    selected = {}
    for item in items:
        if item["category"] != "budget" or item["rule"] != "spend":
            continue
        item["budget_evidence"] = dict(_incomplete(), changes_restricted=True)
        if (_allowed(s) and item["parents"] and set(item["parents"]) <= s.access.parents
                and item["scene"].get("ad_type") == "SP" and item["scene"].get("campaign_id")):
            selected[item["public_id"]] = item
    if not selected:
        return
    pairs = {pid: row for pid, *row in s.db.execute(
        "SELECT * FROM alerting.m3_budget_pair(%s::text[],%s)", (list(selected), s.access.scope_version))}
    requests = {}
    for pid, item in selected.items():
        pair = pairs.get(pid)
        data = explain(pair)
        item["budget_evidence"] = dict(data, changes_restricted=True)
        day = date.fromisoformat(item["day"])
        start, end = (stamp(pair[0]), stamp(pair[3])) if data["prev"] else (None, None)
        requests[pid] = (item["scene"]["campaign_id"], day, item["parents"], start, end)
    from m3_action_verify import budget_changes
    changes = budget_changes(s.db, s.ctx, s.access, requests)
    if not changes:
        return
    records = defaultdict(list)
    for pid, *row in s.db.execute("SELECT * FROM alerting.m3_budget_plan(%s::text[],%s)",
                                  (list(changes), s.access.scope_version)):
        records[pid].append(row)
    for pid, info in changes.items():
        note = schedule_note(records[pid], requests[pid][1], s.now, info["scheduled"])
        selected[pid]["budget_evidence"].update(changes_restricted=False, mid_changes=info["mid_changes"],
                                                 schedule_note=note)
