"""Attribute each search-term day before combining metrics for the selected dates."""
from contextlib import closing
import hashlib
import json

from asin_matrix import category_code
import search_terms as terms


def group_owner(children, parents):
    children = tuple(sorted(set(children)))
    known = tuple(sorted({parents[child] for child in children if child in parents}))
    if len(children) == 1:
        return "CHILD_EXACT", children[0], parents.get(children[0]), known
    if len(known) > 1:
        return "CROSS_PARENT_SHARED", "", None, known
    if known and all(child in parents for child in children):
        return "PARENT_SHARED", "", known[0], known
    return "UNATTRIBUTED", "", None, known


def attributed_rows(path, store, start, end, matrix, days, match_type="ALL", search=""):
    parents = {c.child_asin: p.parent_asin for p in matrix.parents for c in p.children}
    categories = {p.parent_asin: category_code(p.category) for p in matrix.parents}
    groups = {}
    for day, entries in days.items():
        for key, (profile, children) in entries.items():
            if key.startswith("SP:") and profile:
                groups[day, key] = group_owner(children, parents), children, profile
    unknown = group_owner((), parents), (), None
    if match_type not in ("ALL", *terms.MATCH_TYPES):
        raise ValueError("匹配方式无效")
    result = {}
    with closing(terms.connection(path)) as db:
        db.execute("BEGIN")
        marks = dict(db.execute("SELECT term_id,ops_status FROM search_term_marks WHERE store_id=?", (store,)))
        rows = db.execute("""SELECT * FROM search_term_daily WHERE store_id=? AND report_date BETWEEN ? AND ?
            AND (?='ALL' OR match_type=?) AND instr(lower(keyword),lower(?))""",
            (store, start, end, match_type, match_type, search.strip()))
        for row in rows:
            source_id = row["term_id"]
            key = f"SP:{row['campaign_id']}:{row['ad_group_id']}"
            (scope, child, parent, related), members, profile = groups.get((row["report_date"], key), unknown)
            if row["target_asin"]:
                members = (row["target_asin"],)
                scope, child, parent, related = group_owner(members, parents)
            bucket = source_id, scope, child, parent, related, profile
            if bucket not in result:
                original_scope = not profile and (row["target_asin"] or scope == "UNATTRIBUTED" and not related)
                review_id = source_id if original_scope else hashlib.sha256(
                    json.dumps(bucket, separators=(",", ":")).encode()).hexdigest()
                result[bucket] = dict(term_id=review_id, source_term_id=source_id, attribution_scope=scope,
                    target_asin=child, parent_asin=parent, related_parents=related, related_children=set(),
                    campaign_id=row["campaign_id"], ad_group_id=row["ad_group_id"], profile_id=profile, match_type=row["match_type"],
                    keyword=row["keyword"], category=categories.get(parent, row["category"] or ""),
                    ops_status=marks.get(review_id, "UNMARKED"), previous_mark=marks.get(source_id) if review_id != source_id else None,
                    clicks=0, spend=0, ad_sales=0, ad_orders=0, ad_units=0)
            item = result[bucket]
            item["related_children"].update(members)
            for field in ("clicks", "spend", "ad_sales", "ad_orders", "ad_units"):
                item[field] = None if item[field] is None or row[field] is None else item[field] + row[field]
    for item in result.values():
        item["related_children"] = sorted(item["related_children"])
    return sorted(result.values(), key=lambda r: (-r["clicks"], r["keyword"], r["term_id"]))


def in_view(row, view, parent, child):
    scope = row.get("attribution_scope")
    if child:
        return row.get("target_asin") == child and scope in ("CHILD_EXACT", None) and (
            not parent or row.get("parent_asin") == parent)
    if parent:
        return row.get("parent_asin") == parent and scope in ("CHILD_EXACT", "PARENT_SHARED")
    if view == "shared":
        return scope in ("CROSS_PARENT_SHARED", "UNATTRIBUTED") or scope is None and not row.get("target_asin")
    if view == "pilot":
        return bool(row.get("parent_asin"))
    if view == "outside":
        return scope == "CHILD_EXACT" and not row.get("parent_asin")
    return True
