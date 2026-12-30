"""Evaluate business intervals without inferring the plan from past operations."""
from datetime import timedelta
from decimal import InvalidOperation

from m1_rule import DAY, D, HOUR, PT, Item, STORE, stamp, midnight, fingerprint, money, thresholds
from m1_plan import boundaries, _active


def _slots(source, item, day):
    result = []
    cid = item.scene["campaign_id"]
    for at, proof, data, _, _ in source.rows["slot", day]:
        info = data["rows"].get(cid)
        if info and sorted(info[3]) == sorted(item.parents) and at.astimezone(PT).date() == day:
            amount, state, serving, _ = info[:4]
            observed = stamp(info[4]) if len(info) > 4 else stamp(at)
            if observed <= at and observed.astimezone(PT).date() == day:
                result.append((observed, proof, D(str(amount)) if amount is not None else None, state, serving))
    return result


def _ledger(source, item, day):
    cid = item.scene["campaign_id"]
    status = source.get("operation", day, "SP")
    entries = []
    for field, at, origin, old, new, proof, parents in status.get("actions", {}).get(cid, []):
        if sorted(parents) != sorted(item.parents):
            return None, []
        try:
            val = D(str(new)) if field == "budget" else str(new).upper()
        except InvalidOperation:
            return None, []
        entries.append((stamp(at), field, origin, val, proof))
    until = (stamp(status["until"]) if status.get("complete") and cid not in status.get("blocked", [])
             and status.get("until") else None)
    return until, sorted(entries)


def service_since(source, item, end):
    coverage, logs = _ledger(source, item, item.day)
    if not coverage or coverage < end:
        return None
    slots = _slots(source, item, item.day)
    previous, since = None, None
    for t, _, _, state, serving in reversed(slots):
        if t > end:
            continue
        if (state != "ENABLED" or not serving or
                (previous or end)-t > HOUR + timedelta(minutes=10)):
            break
        if any(t <= at <= end and key == "state" for at, key, *_ in logs):
            break
        previous = since = t
    return since


def state_history(source, item):
    states = []
    changed = None
    for d in (item.day-DAY, item.day):
        for at, _, _, state, _ in _slots(source, item, d):
            if not states or states[-1] != state:
                changed = at
                states.append(state)
    if not changed or changed.astimezone(PT).date() != item.day:
        return [], ""
    until, entries = _ledger(source, item, item.day)
    witnessed = [x for x in entries if x[1] == "state" and x[3] == "PAUSED" and x[0] <= changed]
    label = "操作来源待确认。"
    if witnessed and until and until >= changed:
        label = {"manual":"操作记录显示为手动暂停。","schedule":"操作记录显示为分时暂停。"}.get(
            witnessed[-1][2], label)
    return states, label


def _consecutive(rows, n):
    if len(rows) < n:
        return False
    latest = rows[-n:]
    slots = [x[0].replace(minute=0, second=0, microsecond=0) for x in latest]
    return len({x[1] for x in latest}) == n and all(
        b-a == HOUR for a, b in zip(slots, slots[1:]))


def classify(point, field, slots, until, actions, now, grace, required):
    """The interval ends before the next scheduled value. Timer ticks are never samples."""
    start, end, target = point["utc"], point["next_utc"], point["raw"]

    def wait(reason):
        return ("waiting", reason, "", [])
    if point["uncertain"] or not start or not end:
        return wait("当地时间重复、缺失或基准值未知，暂时无法比较。")
    if start > now:
        return None
    deadline = start + timedelta(minutes=grace)
    if now < min(deadline, end):
        return None
    if not until or until < min(end, deadline, now):
        return wait("操作记录还未同步完整，稍后会自动复查。")
    events = [a for a in actions if a[1] == field and start <= a[0] < end and a[0] <= now]
    if len({a[0] for a in events}) != len(events):
        return wait("同一时间有多次调整，暂时无法确认先后顺序。")
    if events and events[-1][2] == "manual":
        return "manual", "活动已由人工调整，已移出分时异常提醒。", "已人工调整", [events[-1][4]]
    if any(e[2] != "schedule" for e in events):
        return wait("时段内还有其他调整，正在核实调整来源。")
    idx = 2 if field == "budget" else 3
    samples = [(t, proof, row[idx]) for row in slots for t, proof in [row[:2]]
               if start <= t < end and t <= now and row[idx] is not None]
    matching = [e for e in events if e[2] == "schedule" and e[3] == target]
    if not samples or until < samples[-1][0]:
        return wait("已到检查时间，正在等待相应时段的设置和操作记录。")
    value = samples[-1][2]
    label = ("投放中" if value == "ENABLED" else "已暂停") if field == "state" else money(value)
    if matching and samples[-1][0] < matching[-1][0]:
        return wait("已看到符合预期的操作，正在确认调整结果。")
    if value == target:
        if matching:
            return "normal", "已看到与预期一致的分时操作，结果符合预期。", label, [matching[-1][4], samples[-1][1]]
        return "normal", "结果符合预期，具体调整来源待核实。", label, [samples[-1][1]]
    if events:
        return wait("已看到分时调整，但结果与预期不一致，正在核查。")
    post = [s for s in samples if s[0] >= deadline]
    if (not _consecutive(post, required) or any(v == target for _, _, v in samples)
            or any(s[0] == start for s in samples)):
        return wait("本时段的有效观测次数不足，暂时无法判断是否未生效。")
    prior = [s for s in slots if s[0] < start and s[idx] is not None]
    if not prior or start-prior[-1][0] > HOUR or prior[-1][idx] == target:
        return wait("调整前的设置尚未核实，暂时无法判断是否未生效。")
    return ("hit", f"宽限期后连续 {required} 次与预期不符，未看到对应的分时操作，请核查。",
            label, [prior[-1][1]] + [s[1] for s in post[-required:]])


def _current_bindings(source, day):
    current = source.get("binding_set", day, "active")
    latest = {}
    for at, proof, values, parents, cid in source.rows["binding", day]:
        if current and proof not in current["proofs"]:
            continue
        latest[cid, values["field"]] = at, proof, values, parents
    return latest


def _paused(source, day, known):
    # A catalog that has lost the association is not evidence of an unbind.
    old = _current_bindings(source, day-DAY)
    for (cid, field), (_, _, _, parents) in old.items():
        head = source.meta(day).get("heads", {}).get(cid)
        if (field != "budget" or (cid, field) in known or not head or head["ad_type"] != "SP"
                or sorted(parents) != head["parents"]):
            continue
        item = source.item(day, cid, head)
        if head["state"] == "PAUSED":
            yield item.result("schedule", "paused_binding", "waiting", "暂停活动的分时设置待确认",
                              "昨天有分时记录，今天暂未确认是否仍有关联。")
        elif head["state"] == "ENABLED":
            yield item.result("schedule", "paused_binding", "normal", "活动已恢复投放", "活动已不再暂停。")
    for (cid, field), (_, proof, meta, parents) in known.items():
        head = source.meta(day).get("heads", {}).get(cid)
        if not head or head["ad_type"] != "SP" or sorted(parents) != head["parents"]:
            continue
        if field != "budget" or not head.get("template") or meta["name"] != head["template"]:
            continue
        item = source.item(day, cid, head)
        paused = head["state"] == "PAUSED"
        yield item.result("schedule", "paused_binding", "hit" if paused else "normal",
                          "活动已暂停，仍有分时预算" if paused else "活动未暂停",
                          "请确认是否仍需要保留分时设置。" if paused else "活动已恢复投放。",
                          "已暂停" if paused else "投放中", meta["name"], proofs=[proof],
                          group_key=fingerprint(meta["plan_key"], "paused_binding"))


def _missing(source, day, binding, plan, head, missing=True):
    # Never reveal a stale name, an old group or a campaign link without current authorization.
    parents = sorted(binding["parents"])
    if not parents or not set(parents) <= set(source.parents):
        return None
    if head and head["ad_type"] == "SP" and head["parents"] == parents:
        item = source.item(day, binding["campaign_id"], head)
    else:
        item = Item(day, parents, "授权产品", "分时设置", {})
    record = item.result("schedule", "binding_missing_" + plan["field"], "waiting" if missing else "normal",
                       "分时设置待确认" if missing else "分时设置已同步",
                       "尚未取得当天有效的分时关联记录，暂不核查执行情况。" if missing else "已取得当天的分时设置。",
                       occurrence=(plan["plan_key"], binding["campaign_id"]))
    record["key"] = fingerprint(record["rule"], parents, plan["plan_key"], binding["campaign_id"])
    return record


def schedule(source, day, plans, config, *, historic=False):
    known = _current_bindings(source, day)
    current_day = day == source.today or historic
    if current_day:
        yield from _paused(source, day, known)
    for plan in plans:
        field = plan["field"]
        if (field not in ("budget", "state") or not plan["intervals"] or not _active(plan, day)
                or any(i["action"] == "percent" for i in plan["intervals"])
                or (plan.get("created_at") and stamp(plan["created_at"]) >= midnight(day+DAY))):
            continue
        observed = {r["campaign_id"] for r in plan["bindings"] if str(r["observed_day"]) == str(day)}
        observed.update(r["campaign_id"] for r in plan["bindings"] if r.get("manual"))
        if current_day:
            approved = {r["campaign_id"]:r for r in sorted(plan["bindings"], key=lambda r:str(r["observed_day"]))
                        if str(r["observed_day"]) < str(day)}
            for cid, old in approved.items():
                if cid not in observed and _active(old, day):
                    yield _missing(source, day, old, plan, source.meta(day).get("heads", {}).get(cid))
        for binding in plan["bindings"]:
            manual = (binding.get("manual") is True and binding.get("confirmed") is True
                      and field == "budget" and plan["plan_key"].startswith("activity-"))
            if (not manual and str(binding["observed_day"]) != str(day)) or not _active(binding, day):
                continue
            cid = binding["campaign_id"]
            current = known.get((cid, field))
            head = source.meta(day).get("heads", {}).get(cid)
            if not head or head["ad_type"] != "SP" or sorted(binding["parents"]) != head["parents"]:
                if current_day:
                    yield _missing(source, day, binding, plan, None)
                continue
            if manual:
                # A confirmed registration never masquerades as a provider-originated binding.
                # Any subsequently verified supplier binding takes precedence and suspends this check.
                if current or head.get("template") or not plan.get("created_at") or not binding.get("baseline"):
                    if current_day:
                        yield _missing(source, day, binding, plan, head)
                    continue
                current = (stamp(plan["created_at"]), binding["proof"],
                           dict(plan_key=plan["plan_key"], baseline=binding["baseline"]), binding["parents"])
            item = source.item(day, cid, head)
            limits = thresholds(config, item.parents, day, ("grace", "confirmations"))
            if not limits:
                yield item.conflict("schedule", field, occurrence=day)
                continue
            if (not current or binding["proof"] != current[1] or current[2]["plan_key"] != plan["plan_key"]
                    or sorted(current[3]) != item.parents or current[2].get("baseline") != binding.get("baseline")):
                if current_day:
                    yield _missing(source, day, binding, plan, head)
                continue
            if current_day and not historic:
                yield _missing(source, day, binding, plan, head, False)
            slots = _slots(source, item, day-DAY) + _slots(source, item, day)
            until, events = _ledger(source, item, day)
            for point in boundaries(plan, binding, day):
                at = point["utc"]
                if at and ((plan.get("created_at") and at < stamp(plan["created_at"])) or at < current[0]):
                    continue
                if at and at > source.now:
                    continue
                if at and current[2].get("valid_to") and at.astimezone(PT).strftime("%Y-%m-%d %H:%M:%S") > current[2]["valid_to"]:
                    continue
                if at and point["next_utc"]:
                    point["next_utc"] = min(point["next_utc"], midnight(day+DAY))
                outcome = classify(point, field, slots, until, events, source.now, int(limits[0]), max(2, int(limits[1])))
                if outcome is None:
                    continue
                status, reason, actual, proofs = outcome
                proofs = [current[1], *proofs]
                title = "疑似未恢复原设置" if point["action"] == "base" else "分时调整疑似未生效"
                if status != "hit":
                    title = dict(waiting="分时设置待同步", manual="已由人工调整", normal="设置符合预期")[status]
                group = fingerprint(plan["plan_key"], plan["revision"], day, point["at"], field, point["action"])
                label = f"{plan['name']} · 美西 {point['at']}。"
                if at and not historic:
                    source.checks.append((STORE, plan["plan_key"], plan["revision"], cid, at, field, status,
                                          reason, proofs, item.parents))
                yield item.result("schedule", "plan_"+field, status, title, label+reason, actual,
                                  point["expected"], occurrence=group, group_key=group, proofs=proofs)


def persist_checks(db, rows):
    if not rows:
        return
    with db.cursor() as cur:
        cur.executemany("""INSERT INTO alerting.plan_check
           (store_id,plan_key,revision,campaign_id,at_utc,field,verdict,reason,proofs,parents)
           VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
           ON CONFLICT (store_id,plan_key,revision,campaign_id,at_utc,field)
            DO UPDATE SET verdict=excluded.verdict,reason=excluded.reason,proofs=excluded.proofs
            WHERE (plan_check.verdict,plan_check.reason,plan_check.proofs)
            IS DISTINCT FROM (excluded.verdict,excluded.reason,excluded.proofs)""", rows)
