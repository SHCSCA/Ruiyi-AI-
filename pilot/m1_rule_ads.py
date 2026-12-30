"""Campaign-level comparisons. A known number and a missing day are different states."""
from statistics import median

from m1_rule import DAY, HOUR, D, independent, money, percent, thresholds, fingerprint


def _daily(source, item, end, size, fields=(0, 1, 2, 3, 4)):
    """None is unverified. [] is a fully covered channel with too few campaign days."""
    rows = []
    cid = item.scene["campaign_id"]
    channel = item.scene.get("ad_type", "SP")
    for n in range(size):
        period = source.get("daily", end-n*DAY, "campaigns")
        detail = period.get("rows", {}).get(cid)
        if cid in period.get("invalid", ()):
            return None
        # Before the upgrade only individually certified daily rows were retained.
        # The absence of a row in that old format is not a coverage certificate.
        if "coverage" in period and period["coverage"].get(channel) is not True:
            return None
        if detail is None:
            if "coverage" not in period:
                return None
            continue  # Still inspect every other day for real evidence gaps.
        if (len(detail) < 6 or not detail[5] or sorted(detail[5]) != sorted(item.parents)
                or any(detail[i] is None for i in fields)
                or any(v is not None and D(str(v)) < 0 for v in detail[:5])):
            return None
        rows.append(detail)
    return rows if len(rows) == size else []


def _short(item, category, rule):
    result = item.result(category, rule, "normal", "活动还在观察期",
                         "渠道报告已齐，活动自身可比较的天数不足，暂不作比较。")
    result["not_applicable"] = True
    return result


def total(rows, index):
    if not rows or any(r[index] is None or D(str(r[index])) < 0 for r in rows):
        return None
    return sum(D(str(r[index])) for r in rows)


def _ratio(rows, denominator, scale=1):
    base = total(rows, denominator)
    cost = total(rows, 2)
    return cost*scale/base if base and cost is not None else None


def cpc(item, samples, baseline, config):
    def result(status, title, reason, actual="", standard=""):
        return item.result("efficiency", "cpc", status, title, reason, actual, standard,
                           proofs=[s.digest for s in samples[-2:]])

    rule = thresholds(config, item.parents, item.day, ("cpc_mult",))
    if not rule:
        return item.conflict("efficiency", "cpc")
    weighted = _ratio(baseline, 1)
    now = samples[-1]
    if now.clicks < 20 or now.spend < 20:
        return result("normal", "点击成本未达到提醒条件", "点击或花费未达到提醒标准。")
    if baseline == []:
        return _short(item, "efficiency", "cpc")
    if weighted is None or weighted <= 0:
        return result("waiting", "点击成本待比较", "近 14 天可比花费或点击数尚不完整。")

    def above(s):
        return (s.clicks >= 20 and s.spend >= 20 and s.spend/s.clicks >= weighted*rule[0]
                and s.spend/s.clicks-weighted >= D("0.30"))

    if not above(now):
        return result("normal", "点击成本正常", "当前点击成本低于提醒标准。")
    if not independent(samples) or not above(samples[-2]):
        return result("waiting", "点击成本待确认", "单次点击成本上涨，正在等第二次花费更新。")
    return result("hit", "点击成本异常上涨", f"连续两次达到近期水平的 {rule[0]} 倍，且每次点击至少多花 $0.30。",
                  money(now.spend/now.clicks), f"前 14 天 {money(weighted)}")


def acos(item, period, baseline, target, config):
    def result(status, title, reason, actual="", standard=""):
        record = item.result("efficiency", "acos", status, title, reason, actual, standard,
                             proofs=[fingerprint(period, baseline, target)])
        record["scene"]["start_date"] = str(item.day - 2*DAY)
        return record

    rule = thresholds(config, item.parents, item.day, ("acos_pp",))
    if not rule:
        return item.conflict("efficiency", "acos")
    if period == [] and baseline is not None:
        return _short(item, "efficiency", "acos")
    amounts = [total(period, k) for k in (1, 2, 3)]
    if any(value is None for value in amounts):
        return result("waiting", "广告销售成本待比较", "近 3 天的广告花费、点击或订单尚未齐全。")
    if amounts[0] < 20 or amounts[1] < 30 or amounts[2] < 3:
        return result("normal", "广告成本未达到提醒标准", "点击、花费或订单未达到提醒条件。")
    if target is None:
        return result("waiting", "目标 ACOS 待确认", "未找到一致的产品目标，暂不判断广告成本是否超标。")
    if baseline == [] and _ratio(period, 4, 100) is not None:
        return _short(item, "efficiency", "acos")
    value, base = _ratio(period, 4, 100), _ratio(baseline, 4, 100)
    if value is None or base is None:
        return result("waiting", "广告销售成本待比较", "销售额为零或可比较的历史数据不足。")
    if value <= D(str(target)) or value-base < rule[0]:
        return result("normal", "广告成本已回落", "当前 ACOS 低于提醒标准。")
    return result("hit", "ACOS 异常上涨", f"近 3 天高于近期水平 {value-base:.1f} 个百分点，超过目标 {target}%。",
                  percent(value), "前 14 天 " + percent(base))


def collapse(item, current, baseline, config):
    rule = thresholds(config, item.parents, item.day, ("impression_min", "impression_pct"))
    if not rule:
        return item.conflict("impression", "collapse")
    if baseline == [] and total(current, 0) is not None:
        return _short(item, "impression", "collapse")
    if total(current, 0) is None or total(baseline, 0) is None:
        return item.result("impression", "collapse", "waiting", "曝光数据待比较", "最近的完整曝光数据不足。")
    value = current[0][0]
    reference = median(D(str(r[0])) for r in baseline)
    if reference < rule[0] or reference <= 0 or value*100 > rule[1]*reference:
        return item.result("impression", "collapse", "normal", "曝光未达到提醒条件", "曝光没有明显下降。")
    return item.result("impression", "collapse", "hit", "曝光明显下滑",
                       f"当天曝光仅为前 14 天中间水平的 {value*100/reference:.1f}%。",
                       f"{value:,} 次", f"前 14 天 {reference:,.0f} 次", proofs=[fingerprint(current, baseline)])


def zero(item, samples, service_since, isolated=False):
    now = samples[-1]
    if now.impressions is not None and now.impressions > 0:
        return item.result("impression", "zero", "normal", "已恢复曝光", "已经看到广告曝光。")
    if now.impressions != 0:
        return item.result("impression", "zero", "waiting", "曝光待同步", "广告活动的曝光数据尚未核实。")
    if now.state != "ENABLED":
        return None
    if isolated:
        return item.result("impression", "zero", "waiting", "曝光待同步", "部分广告组的曝光数据尚未核实。")
    if (not independent(samples) or samples[-2].impressions != 0 or samples[-2].state != "ENABLED"
            or service_since is None or samples[-2].at - service_since < 4*HOUR):
        return item.result("impression", "zero", "waiting", "零曝光待确认",
                           "暂未确认两次都没有曝光，或还不能确认可投时长已满 4 小时。")
    return item.result("impression", "zero", "hit", "活动持续没有曝光",
                       "已可投至少 4 小时，最近两次完整记录的曝光都是 0。", "0 次", "至少 4 小时",
                       severity="P0", proofs=[s.digest for s in samples[-2:]])


def pause(item, states, previous, source_label):
    if states[-1] == "ENABLED":
        return item.result("budget", "pause", "normal", "活动已恢复投放", "活动状态已恢复。")
    if len(states) < 2 or states[-2:] != ["ENABLED", "PAUSED"]:
        return None
    spend = total(previous, 2)
    if spend is None:
        return item.result("budget", "pause", "waiting", "活动暂停待确认", "前两个完整日的广告花费尚未齐全。")
    if spend < 10:
        return None
    return item.result("budget", "pause", "hit", "主力活动已暂停",
                       f"前两日平均每天花费 {money(spend/2)}，活动从投放中变为已暂停。{source_label}",
                       "已暂停", "投放中", severity="P0", proofs=[fingerprint(previous, states, source_label)])


def closed(source, day, config):
    current = source.get("daily", day, "campaigns")
    directory = source.meta(day).get("heads", {})
    if not directory and not source.replaying:
        directory = source.meta(source.today).get("heads", {})
    for cid, head in directory.items():
        if cid not in current.get("rows", {}) and cid not in current.get("invalid", []):
            # A complete report without this campaign is not a zero. A missing report for
            # an enabled campaign still requires attention even if no row was returned.
            if (head.get("state") != "ENABLED" or not current
                    or current.get("coverage", {}).get(head["ad_type"]) is True):
                continue
        item = source.item(day, cid, head)
        if config["rules"]["efficiency"]:
            yield acos(item, _daily(source, item, day, 3, (1,2,3,4)), _daily(source, item, day-3*DAY, 14, (2,4)),
                       head.get("target"), config)
        if config["rules"]["impression"]:
            yield collapse(item, _daily(source, item, day, 1, (0,)), _daily(source, item, day-DAY, 14, (0,)), config)


def intraday(source, day, samples, config, *, historic=False):
    from m1_rule_schedule import service_since, state_history

    directory = source.meta(day).get("heads", {})
    isolated = source.get("isolation", day, "campaigns").get("isolated", [])
    for cid, head in directory.items():
        if head["ad_type"] != "SP":
            continue
        item = source.item(day, cid, head)
        if config["rules"]["budget"]:
            chain, label = state_history(source, item)
            if chain:
                yield pause(item, chain, _daily(source, item, day-DAY, 2, (2,)), label)
        if cid not in samples:
            continue
        readings = samples[cid]
        if config["rules"]["efficiency"]:
            previous = _daily(source, item, day-DAY, 14, (1,2))
            yield _choose(readings, historic, lambda s: cpc(item, s, previous, config))
        if config["rules"]["impression"]:
            yield _choose(readings, historic, lambda s: zero(
                item, s, service_since(source, item, s[-1].at) if s[-1].impressions == 0 else None, cid in isolated))


def _choose(readings, historic, run):
    if not historic:
        return run(readings)
    latest = None
    for i in range(len(readings)):
        result = run(readings[:i+1])
        if result and result["verdict"] == "hit":
            return result
        latest = result or latest
    return latest
