"""Read-only group-day conclusions. Use only the caller's already authorized evidence."""
from decimal import Decimal, localcontext

from v6_release import require

# Searches are click-conditioned. Preserve impression columns but never infer
# a missing order, click, attribution or expenditure from their difference.
MEASURES = ("sales", "orders", "units", "cost", "clicks")


def _delta(a, b, key):
    if a["status"] != "ready" or b["status"] != "ready":
        return None
    x, y = a["values"][key], b["values"][key]
    if x is None or y is None:
        return None
    require(all(type(v) is int or type(v) is Decimal and v.is_finite() for v in (x, y)),
            "invalid_group_comparison")
    with localcontext() as ctx:
        ctx.prec = 92
        return x - y


def pair(row):
    """Do not mint a source-group link from a term, a count or a missing day."""
    if not row["linked"]:
        return None
    product, terms = row["product"], row["terms"]
    available = product["status"] == "ready"
    fields = [k for k in MEASURES if row["difference"][k] not in (None, 0)]
    if "intraday" in (product["status"], terms["status"]):
        status = "intraday"
    elif not available:
        status = "product_unavailable"
    elif terms["status"] in ("empty", "no_record"):
        status = "empty_terms" if terms["status"] == "empty" else "no_group_terms"
    elif terms["status"] != "ready":
        status = "terms_unavailable"
    elif fields:
        status = "different"
    elif any(row["difference"][k] is None for k in MEASURES):
        status = "incomplete"
    else:
        status = "matched"
    return dict(status=status, differing_fields=fields, shared=row["shared"],
                impressions_comparable=False, allocation_allowed=False)


def references(reports):
    """Independent report checks. Never add keywords to their search queries.

    Targeting branches are subsets. A smaller amount alone is not anomalous
    unless the other branch is confirmed empty and group and product agree.
    """
    group, product = reports["group"], reports["product"]
    issues = []
    for key in (*MEASURES, "impressions"):
        gap = _delta(group, product, key)
        if gap is None:
            continue
        if gap:
            issues.append(dict(field=key, source="group", against="product", delta=gap))
        # Only query reports are click-conditioned. The keyword and target
        # reports still have independent checks against both full baselines.
        roles = ("keyword", "target") if key == "impressions" else ("keyword", "target", "keyword_terms", "target_terms")
        for role in roles:
            side = reports[role]
            versus_group = _delta(side, group, key)
            versus_product = _delta(side, product, key)
            if versus_group is None or versus_product is None:
                continue
            other = {"keyword":"target", "target":"keyword"}.get(role)
            lower = (other and key in ("cost", "clicks") and gap == 0 and versus_group < 0
                     and reports[other]["status"] in ("no_record", "empty"))
            if min(versus_group, versus_product) > 0 or lower:
                issues.append(dict(field=key, source=role, against="group", delta=versus_group,
                                   versus_product=versus_product))
    return dict(issues=issues, allocation_allowed=False, query_impressions_comparable=False)


def annotated(detail, reports_digest, refs_digest):
    from v6_store import canonical, digest
    detail["reconciliation"] = references(detail["reports"])
    detail["detail_digest"] = digest(canonical(["sp-day-reports/2", reports_digest, refs_digest, detail]))
    return detail
