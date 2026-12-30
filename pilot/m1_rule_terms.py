"""Exact within-group term windows and organic/advertised page transitions."""
from collections import defaultdict
from datetime import date

from m1_rule import D, DAY, Item, money, percent, fingerprint, thresholds


def _blocked(term, rows):
    # Keep phrase boundaries. "shower" must not match a fragment of "showers".
    word = " ".join(term.casefold().split())
    for kind, value in rows:
        target = " ".join(value.casefold().split())
        if target == word or (kind == "词组否定" and f" {target} " in f" {word} "):
            return True
    return False


def _sum(block):
    if any(v is None or D(str(v)) < 0 for row in block for v in row):
        return None
    return tuple(sum(D(str(v)) for v in column) for column in zip(*block, strict=True))


def term(item, periods, valid_days, first, negative, goal, config):
    parent_rule = thresholds(config, item.parents, item.day, ("waste_spend", "growth_orders"))
    if not parent_rule:
        yield item.conflict("term", "waste")
        return
    recent, prior = periods
    word = item.scene["term"]
    proof = fingerprint(word, periods, valid_days, first, negative, goal)
    def decision(rule, status, title, reason, actual="", standard=""):
        return item.result("term", rule, status, title, reason, actual, standard,
                           severity="OPP" if rule == "growth" else "P1", proofs=[proof])

    if not recent or valid_days < 5 or not negative:
        yield decision("waste", "waiting", "搜索词数据待补齐", "报告、否定词或首次出现后的有效天数不足。")
        return
    clicks, spend, orders, sales = recent
    floor = config.get("click_waste")
    if not floor:
        yield decision("waste", "waiting", "点击提醒标准待同步", "尚未取得当前的无单点击标准。")
    elif orders == 0 and clicks >= floor and spend >= parent_rule[0] and not _blocked(word, negative[1]):
        yield decision("waste", "hit", "搜索词持续花费，尚未出单",
                       f"近 7 天获得 {clicks} 次点击、没有订单，未发现生效的否定词。",
                       money(spend), f"花费达到 {money(parent_rule[0])} · {floor} 次点击")
    else:
        yield decision("waste", "normal", "搜索词已不符合浪费条件", "订单、花费或否定词情况已更新。")
    if orders < parent_rule[1] or clicks < 15 or sales < 50:
        yield decision("growth", "normal", "未达到起量标准", "近期订单、点击或广告销售额不足。")
        return
    if prior is None:
        yield decision("growth", "waiting", "上周销售数据待同步", "需要完整的前 7 天记录才能核对增长。")
        return
    if goal is None:
        yield decision("growth", "waiting", "目标 ACOS 待确认", "该词关联的产品尚无一致的目标。")
        return
    rate = spend*100/sales
    prior_orders = prior[2]
    newly_seen = item.day - 6*DAY <= first <= item.day
    growing = prior_orders > 0 and orders >= prior_orders*2
    if rate <= D(str(goal)) and (growing or (prior_orders == 0 and newly_seen)):
        comparison = f"前 7 天 {prior_orders} 单" if growing else "本周首次出现"
        yield decision("growth", "hit", "起量好词 · 出单翻倍" if growing else "起量好词 · 新词冒头",
                       f"近 7 天已出 {orders} 单，广告销售额 {money(sales)}，ACOS {percent(rate)}。",
                       f"{orders} 单", comparison)
    else:
        yield decision("growth", "normal", "未达到起量标准", "当前表现未达到增长或成本标准。")


def group_status(source, day, c, g, scope=()):
    """Current status chooses whether to alert. It never supplies historical membership."""
    meta = source.meta(day if source.replaying else source.today)
    head = meta.get("heads", {}).get(c, {})
    group = head.get("group_states", {}).get(g, {})
    parents = set(head.get("parents", ()))
    owners = set(group.get("parents", ()))
    if (head.get("ad_type") != "SP" or not parents or not parents <= set(source.parents)
            or not set(scope) <= parents or (group and (not owners or not owners <= parents))):
        return "unknown", [], None
    if head.get("state") in ("PAUSED", "ARCHIVED") or group.get("state") in ("PAUSED", "ARCHIVED"):
        status = "paused"
    elif head.get("state") == group.get("state") == "ENABLED":
        status = "active"
    else:
        status = "unknown"
    return status, sorted(parents), group.get("name")


def paused_without_rows(source, day, c, g, parents):
    status, _, _ = group_status(source, day, c, g, parents)
    data = source.get("terms", day, "groups")
    key = c+"/"+g
    return (status == "paused" and data.get("complete") is True and "reported" in data
            and key not in data["reported"]
            and not any(row[:2] == [c,g] for row in data.get("rows", ())))


def terms(source, day, config, review=()):
    """Classify shared evidence once per authorized group, never once per word."""
    days = [day - n*DAY for n in range(14)]
    slices = {d: source.get("terms", d, "groups") for d in days}
    facts = defaultdict(lambda:defaultdict(dict))
    selected = set(review)
    for d in days:
        for c, g, term_text, first, *amounts in slices[d].get("rows", ()):
            facts[c,g][term_text][d] = (date.fromisoformat(first), amounts)
            if d >= day-6*DAY:
                selected.add((c,g))
    meta = source.meta(day)
    if not meta and not source.replaying:
        meta = source.meta(source.today)
    # A real in-flight group may have no term rows precisely because the reports are missing.
    directory = source.meta(day if source.replaying else source.today).get("heads", {})
    for c, head in directory.items():
        if head.get("ad_type") == "SP" and head.get("state") == "ENABLED":
            for g, state in head.get("group_states", {}).items():
                if state.get("state") == "ENABLED":
                    selected.add((c,g))
    if source.parents:
        missing = not selected and not facts and slices[day].get("complete") is not True
        yield Item(day, source.parents, "授权产品", "搜索词", {}).result(
            "term", "term_feed", "waiting" if missing else "normal",
            "搜索词数据待同步" if missing else "搜索词数据已更新",
            "暂时没有可完整核对的搜索词。" if missing else "已按广告组核对搜索词记录。")
    for c, g in sorted(selected):
        group = c+"/"+g
        members = {d:slices[d].get("members", {}).get(group) for d in days}
        parents = {p for data in members.values() if data for p in data[0]}
        negatives = slices[day].get("negatives", {}).get(group)
        if negatives:
            parents.update(negatives[0])
        status, current, label = group_status(source, day, c, g, parents)
        if not parents and not current:
            continue
        parents = sorted(parents | set(current))
        if not set(parents) <= set(source.parents):
            continue
        scene = dict(ad_type="SP", campaign_id=c, group_id=g,
                     start_date=str(day-6*DAY), end_date=str(day))
        if len(parents) == 1:
            scene["parent_asin"] = parents[0]
        title = meta.get("titles", {}).get(parents[0]) if len(parents) == 1 else f"共同投放 · {len(parents)} 个产品"
        item = Item(day, parents, title or parents[0], label or "广告组", scene)
        if paused_without_rows(source, day, c, g, parents):
            signal = item.result("term", "term_group_feed", "normal", "暂停后暂无新投放",
                                 "活动或广告组已停止投放，并无当日投放记录，暂不核查。")
            signal["not_applicable"] = True
            yield signal
            continue
        gaps = [d for d in days[:7] if not members[d] or slices[d].get("complete") is False]
        if gaps or not negatives:
            reason = ("近 7 天的搜索词报告或产品归属尚未齐全。" if gaps
                      else "该组的生效否定词尚未核实。")
            yield item.result("term", "term_group_feed", "waiting", "广告组搜索词待同步", reason)
            continue
        children = {a for d in days[:7] for a in members[d][1]}
        goals = {meta.get("targets", {}).get(a) for a in children}
        goal = next(iter(goals)) if len(goals) == 1 else None
        reasons = set()
        for text, values in facts[c,g].items():
            if not values.keys() & set(days[:7]):
                continue
            first = min(v[0] for v in values.values())
            win = [(values[d][1] if d in values else [0, 0, 0, 0]) if members[d] else None for d in days]
            eligible = [v for d,v in zip(days[:7],win[:7]) if d >= first]
            recent = _sum(eligible) if eligible else None
            if recent is not None and len(eligible) < 5:
                # Complete evidence for a new word. There is no data outage.
                continue
            prior = _sum(win[7:]) if None not in win[7:] else None
            if prior and day-13*DAY < first <= day-7*DAY:
                prior = None
            word = Item(day, parents, item.product, text, dict(scene,term=text))
            for result in term(word, (recent,prior), len(eligible), first, negatives, goal, config):
                if result["verdict"] == "waiting":
                    reasons.add(result["reason"])
                else:
                    yield result
        if reasons:
            yield item.result("term", "term_group_feed", "waiting", "广告组搜索词待同步", " ".join(sorted(reasons)))
        else:
            yield item.result("term", "term_group_feed", "normal", "广告组搜索词已同步", "已核对该组的搜索词资料。")


def late_corrections(source, existing):
    """Recheck the exact original evidence window, even if it has since rolled off the queue."""
    for record in existing:
        sc = record["scene"]
        day = date.fromisoformat(record["day"])
        key = sc["campaign_id"] + "/" + sc["group_id"]
        for n in range(7):
            period = source.get("terms", day-n*DAY, "groups")
            member = period.get("members", {}).get(key)
            if not member or not set(member[0]) <= set(record["parents"]):
                continue
            found = any(c == sc["campaign_id"] and g == sc["group_id"] and t == sc["term"]
                        and count is not None and count > 0
                        for c, g, t, _, _, _, count, _ in period.get("rows", ()))
            if found:
                yield dict(record, verdict="revoked", title="已自动撤销", actual="已补入订单",
                           reason="原提醒统计期内补入了广告订单，已自动撤销浪费提醒。")
                break


def ranks(source, day, config):
    def pages(d):
        return {(child, parent, word): vals for child, parent, word, *vals
                in source.get("ranks", d, "daily").get("rows", ())}
    old = pages(day-DAY)
    current = pages(day)
    meta = source.meta(day)
    if not meta and not source.replaying:
        meta = source.meta(source.today)
    registry = source.get("head", day if source.replaying else source.today, "current")
    watch = registry.get("watch")
    owners = registry.get("owners", {})
    for parent in sorted(set(owners.values())):
        group = {(child, parent, word) for child, p in owners.items() if p == parent
                 for word in watch.get(child, [])}
        item = Item(day, [parent], meta.get("titles", {}).get(parent) or parent,
                    "核心词", dict(parent_asin=parent))
        if group - (current.keys() & old.keys()):
            yield item.result("rank", "rank_feed", "waiting", "核心词排名待同步",
                              "部分监控词尚未取得连续两天的有效排名。")
        else:
            yield item.result("rank", "rank_feed", "normal", "核心词排名已同步", "已收到排名记录。")
    for child, parent, word in sorted(old.keys() | current.keys()):
        if watch is not None and (owners.get(child) != parent or word not in watch.get(child, [])):
            continue
        key = child, parent, word
        item = Item(day, [parent], meta.get("titles", {}).get(parent) or parent, word,
                    dict(parent_asin=parent, child_asin=child, keyword=word))
        for n, field, label in ((0, "organic", "自然位"), (2, "ad", "广告位")):
            if field == "ad" and config["rules"]["rank_scope"] == "organic":
                continue
            previous = old.get(key, [None]*4)
            actual = current.get(key, [None]*4)
            before, p = previous[n:n+2]
            after, r = actual[n:n+2]
            if not all((before, p, after, r)):
                if before == 1:
                    yield item.result("rank", field, "waiting", f"{label}排名待同步",
                                      "还没有连续两天可核实的页码，暂不判断是否掉出首页。")
                continue
            if before == 1 and after >= 2:
                yield item.result("rank", field, "hit", f"核心词{label}掉出首页",
                                  f"从首页第 {p} 位降至第 {after} 页第 {r} 位。",
                                  f"第 {after} 页 · {r} 位", "前一日首页",
                                  proofs=[fingerprint(previous), fingerprint(actual)])
            elif after == 1:
                yield item.result("rank", field, "normal", f"{label}在首页", "最近一天已在首页。")
