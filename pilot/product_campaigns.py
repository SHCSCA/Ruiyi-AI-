"""Product performance and campaign settings retain their original reporting grain."""
from collections import defaultdict
from decimal import Decimal

from asin_matrix import category_code, ratio


def performance(rows):
    spend = sum((r[0] for r in rows), Decimal(0))
    sales = sum((r[1] for r in rows), Decimal(0))
    orders = sum(r[2] for r in rows) if all(r[2] is not None for r in rows) else None
    return {"spend": format(spend, ".4f"), "ad_sales": format(sales, ".4f"), "ad_orders": orders,
            "ad_units": sum(r[3] for r in rows), "acos_pct": ratio(spend, sales),
            "roas": ratio(sales, spend, percentage=False)}


def product_tree(facts, groups, matrix, report, skus, *, parent_asin, child_asin, category, product,
                 ad_type, status, search, portfolio, targeting, end):
    from campaign_routes import budget_view

    campaigns_by_id = {(r.ad_type, str(r.profile_id), str(r.campaign_id)): r for r in report.campaigns}
    categories = {p.parent_asin: category_code(p.category) for p in matrix.parents}
    scope = {c.child_asin: p.parent_asin for p in matrix.parents for c in p.children}
    members = defaultdict(set)
    for entries in groups.values():
        for key, (profile, children) in entries.items():
            kind, campaign, _ = key.split(":")
            if profile:
                members[kind, profile, campaign].update(children)
    selected = defaultdict(lambda: defaultdict(lambda: defaultdict(lambda: defaultdict(list))))
    product_search, campaign_search = product.strip().casefold(), search.strip().casefold()
    portfolios, targetings = set(), set()
    for day, kind, campaign, group, child, parent, spend, sales, orders, units in facts:
        if scope.get(child) != parent or category not in ("ALL", categories[parent]):
            continue
        if (parent_asin and parent_asin != parent) or (child_asin and child_asin != child) or ad_type not in ("ALL",kind):
            continue
        if product_search and not any(product_search in value.casefold() for value in (parent,child,*skus.get(child,()))):
            continue
        evidence = groups.get(str(day), {}).get(f"{kind}:{campaign}:{group}")
        profile = evidence[0] if evidence and child in evidence[1] else None
        identity = kind, profile, campaign
        campaign_fact = campaigns_by_id.get(identity)
        snapshot = campaign_fact.snapshot if campaign_fact else None
        name, state = (snapshot.name, snapshot.state) if snapshot else (None,None)
        port, target = (snapshot.portfolio_id, snapshot.targeting_type) if snapshot else (None,None)
        if port:
            portfolios.add(port)
        if target:
            targetings.add(target)
        if status != "ALL" and status != (state or "UNKNOWN").upper():
            continue
        if (portfolio and portfolio != port) or (targeting and targeting != target):
            continue
        if campaign_search and not any(campaign_search in value.casefold() for value in (name or "",campaign,group)):
            continue
        selected[parent][child][identity][group].append((spend,sales,orders,units))
    output = []
    for parent, variants in selected.items():
        children, parent_facts = [], []
        for child, identities in variants.items():
            campaigns, child_facts = [], []
            for identity, by_group in identities.items():
                kind, profile, campaign = identity
                record = campaigns_by_id.get(identity)
                all_rows = [r for rows in by_group.values() for r in rows]
                child_facts.extend(all_rows)
                campaigns.append({"ad_type":kind, "campaign_id":campaign, "profile_id":profile,
                    "product_count":len(members[identity]) if profile else None,
                    **(budget_view(record,end) if record else {"settings":None,"yesterday_budget":None}),
                    **performance(all_rows), "groups":[{"ad_group_id":group, **performance(rows)}
                                                       for group,rows in sorted(by_group.items())]})
            parent_facts.extend(child_facts)
            children.append({"child_asin":child,"skus":sorted(skus.get(child,())),**performance(child_facts),
                             "campaigns":sorted(campaigns, key=lambda r:-Decimal(r["spend"]))})
        output.append({"parent_asin":parent, "category":categories[parent], **performance(parent_facts),
                       "children":sorted(children,key=lambda r:-Decimal(r["spend"]))})
    return {"items":sorted(output,key=lambda r:-Decimal(r["spend"])), "portfolios":sorted(portfolios),
            "targetings":sorted(targetings)}
