"""Prepare one manually reviewed Sponsored Products negative-keyword row per ad group and term."""
import csv
import hashlib
import io
import json
import re
from collections import Counter, defaultdict
from dataclasses import dataclass


COLUMNS = ("Campaign ID", "Ad Group ID", "Keyword text", "Match type",
           "store_id", "start_date", "end_date", "target_asins", "aba_rank", "source_term_count")
ASCII_ID = re.compile(r"[0-9]+")
ASIN_TERM = re.compile(r"B0[A-Z0-9]{8}", re.IGNORECASE)
PREVIEW_LIMIT = 20


def group_key(row):
    return row["campaign_id"], row["ad_group_id"], " ".join(row["keyword"].casefold().split())


def withheld_reason(row, peers, demo):
    if row["rule_category"] == "PROTECTED":
        return "aba_protected"
    if row["rule_category"] != "WASTE":
        return "rule_changed"
    if not row["target_asin"]:
        return "unconfirmed_child"
    if not demo and any(not ASCII_ID.fullmatch(row[key]) or not row[key].lstrip("0")
                        for key in ("campaign_id", "ad_group_id")):
        return "unconfirmed_ad_group"
    keyword = " ".join(row["keyword"].split())
    if ASIN_TERM.fullmatch(keyword) or keyword.upper() == row["target_asin"].upper():
        return "product_target"
    if len(keyword) > 80 or len(keyword.split()) > 10 or not all(word.isalnum() for word in keyword.split()):
        return "keyword_format"
    if any(peer["rule_category"] == "PROTECTED" or peer["ops_status"] == "TO_SCALE" for peer in peers):
        return "conflicting_group_evidence"
    if row["reason"] == "high_click_no_order" and any((peer["ad_orders"] or 0) > 0 for peer in peers):
        return "conflicting_group_evidence"
    if row["aba_review_pending"]:
        return "aba_pending"
    return None


@dataclass(frozen=True)
class Handoff:
    scope: dict
    items: list
    withheld: list

    @property
    def revision(self):
        content = json.dumps((self.scope, self.items, self.withheld), ensure_ascii=False, separators=(",", ":"))
        return hashlib.sha256(content.encode()).hexdigest()

    def preview(self):
        return {**self.scope, "revision": self.revision,
                "ready_count": len(self.items), "withheld_count": len(self.withheld),
                "source_term_count": sum(item["source_term_count"] for item in self.items),
                "withheld_by_reason": dict(Counter(item["reason"] for item in self.withheld)),
                "items": self.items[:PREVIEW_LIMIT], "withheld": self.withheld[:PREVIEW_LIMIT]}

    def csv(self):
        buffer = io.StringIO(newline="")
        writer = csv.writer(buffer)
        writer.writerow(COLUMNS)
        yield buffer.getvalue().encode("utf-8-sig")
        for item in self.items:
            buffer.seek(0)
            buffer.truncate()
            writer.writerow((item["campaign_id"], item["ad_group_id"], item["keyword"], item["match_type"],
                             self.scope["store_id"], self.scope["start_date"], self.scope["end_date"],
                             "|".join(item["target_asins"]), item["aba_rank"], item["source_term_count"]))
            yield buffer.getvalue().encode("utf-8")


def prepare(rows, *, store_id, start, end, category, match_type, rule_cat, search, selected_ids=None, product_scope=None):
    demo = store_id == "DEMO"
    scope = {"store_id": store_id, "start_date": start, "end_date": end, "category": category,
             "source_match_type": match_type, "rule_cat": rule_cat, "search": search, "demo": demo}
    by_group, candidates = defaultdict(list), defaultdict(list)
    if product_scope:
        scope.update(product_scope)
    for row in rows:
        key = group_key(row)
        by_group[key].append(row)
        if ((selected_ids is None or row["term_id"] in selected_ids)
                and row["ops_status"] == "TO_NEGATE" and category in ("ALL", row["category"])
                and match_type in ("ALL", row["match_type"]) and rule_cat in ("ALL", row["rule_category"])
                and search.lower() in row["keyword"].lower()):
            candidates[key].append(row)
    items, withheld = [], []
    for key, group in sorted(candidates.items()):
        accepted = []
        for row in group:
            reason = withheld_reason(row, by_group[key], demo)
            if reason is None:
                accepted.append(row)
            else:
                withheld.append({"keyword": row["keyword"], "campaign_id": row["campaign_id"],
                                 "ad_group_id": row["ad_group_id"], "target_asin": row["target_asin"], "reason": reason})
        if accepted:
            ranks = [row["aba_rank"] for row in accepted if row["aba_rank"] is not None]
            keyword = " ".join(accepted[0]["keyword"].split())
            items.append({"campaign_id": key[0], "ad_group_id": key[1], "keyword": keyword, "match_type": "Negative exact",
                          "target_asins": sorted({row["target_asin"] for row in accepted}),
                          "aba_rank": min(ranks) if ranks else None, "source_term_count": len(accepted)})
    return Handoff(scope, items, withheld)
