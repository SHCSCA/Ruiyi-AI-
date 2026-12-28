"""Rebuild the V6.2 contract from the *local* review evidence, with no I/O to Lingxing.

Provenance hashes describe decoded receipt bytes. The review and the two
supplemental collections overlap; these row counts are not store totals.
"""
from __future__ import annotations

import argparse
import csv
import gzip
import hashlib
import json
import re
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path

from lx_contract import (
    CONTRACT_PATH, ENCODED, VERSION, V1_SHA256, V2_CONTRACT_PATH, V2_SHA256, V2_VERSION,
    V3_CONTRACT_PATH, V3_SHA256, V3_VERSION, _type, encoded_fields, load_contract, snapshot_bytes, strict_loads, walk_row,
)

STATUS = {"已返回明细": "observed", "本次所选日期或条件返回空": "empty", "本次未实查": "unverified"}
CHECKLIST_STATUS = {"observed": "有明细", "empty": "空结果", "unverified": "未实测"}
HISTORY = {"12月7日有行": "prior_rows", "12月7日成功为空": "prior_empty",
           "12月8日三类广告组合计53个名称，分广告类型行数未核": "prior_shared",
           "无独立店铺回执，本轮未核权": "none"}
# These are business projection gates, not claims that every API guarantees
# these fields. A key may have to be present while the value may be null.
DIMENSIONS = {
    1: "profile_id campaign_id ad_group_id object_id sponsored_type operate_type operate_time "
       "change_type function_name operate_before operate_after operate_before[].code "
       "operate_after[].code operate_before[].value operate_after[].value",
    3: "", 4: "placement_type", 5: "ad_group_id",
    6: "ad_group_id ad_id asin sku", 7: "ad_group_id keyword_id keyword_text match_type",
    8: "ad_group_id target_id targeting_type targeting_expression",
    10: "ad_group_id target_id query match_type target_text", 11: "", 13: "ad_group_id",
    15: "ad_group_id target_id query match_type target_text",
    48: "daily_budget bidding", 49: "ad_group_id default_bid",
    50: "ad_group_id ad_id sku asin", 51: "ad_group_id keyword_id keyword_text match_type bid",
    52: "ad_group_id target_id expression expression_type resolved_expression bid",
    53: "ad_group_id target_id negative_type negative_text negative_match_type",
    54: "budget budget_type bidding", 55: "ad_group_id", 60: "budget budget_type",
    61: "ad_group_id default_bid",
}
NULLABLE = {(1, "ad_group_id"), (1, "operate_before[].value"), (1, "operate_after[].value"),
            (51, "bid"), (52, "bid"), (53, "ad_group_id")}
WINDOW = re.compile(r"(?<!\d)(?:_)?(1|7|14|30)d$")


def require(condition, problem):
    if not condition:
        raise ValueError(problem)


def read_json(filename):
    return strict_loads(filename.read_text(encoding="utf-8-sig"))


def receipt_bytes(root, filename, expected):
    path = (root / filename.replace("\\", "/")).resolve()
    require(path.is_relative_to(root.resolve()), "receipt escapes evidence root")
    raw = gzip.decompress(path.read_bytes())
    require(hashlib.sha256(raw).hexdigest() == expected, "receipt SHA-256 mismatch")
    return raw


def keys(cell):
    return set(cell.split(" | ")) if cell and cell != "无" else set()


def critical(index, docs):
    if index not in DIMENSIONS:
        return set()
    result = set(DIMENSIONS[index].split())
    if 3 <= index <= 15:
        result.update("profile_id report_date campaign_id impressions clicks cost orders sales".split())
        if index <= 10:
            result.update(k for k in docs if re.fullmatch(
                r"(?:same_)?(?:orders|sales|units)(?:_(?:1|7|14|30)d)?", k))
    if index >= 48:
        result.update(("campaign_id", "profile_id", "state"))
    return result


def unit_of(path):
    raw = path.rsplit(".", 1)[-1]
    stem = WINDOW.sub("", raw).rstrip("_")
    if stem in {"asin", "sku", "msku", "other_asin", "transaction_uuid"} or stem.endswith("Uuid"):
        return "text"
    if stem.endswith(("_id", "Id")) or stem == "id":
        return "identifier"
    if stem in {"cost", "spends", "spend", "cpc", "cpa", "bid", "default_bid", "daily_budget",
                "order_budget", "keyword_bid", "target_bid", "unitPrice", "total_cost",
                "directSales", "indirectSales", "vcpmSpends", "sales"} or stem.endswith("_sales"):
        return "currency"
    if stem in {"impressions", "clicks", "orders", "units", "units_sold", "adUnits"} or stem.endswith(
            ("_orders", "_units", "_units_sold", "_impressions", "_clicks", "_views")):
        return "count"
    if stem == "roas":
        return "multiple"
    if stem == "report_date":
        return "business_date"
    if stem == "operate_time":
        return "source_timestamp"
    if stem in {"acos", "ctr", "cvr", "vtr", "vctr"} or stem.endswith(
            ("_percent", "_percentage", "_share", "_rate")):
        return "ratio_scale_unverified"
    return "unverified"


class Profile:
    def __init__(self):
        self.types = defaultdict(set)
        self.raw = set()
        self.decoded = set()
        self.blanks = set()
        self.pages = []

    def add(self, rows, when, digest, reported, source, *, encoded_keys=ENCODED):
        require(isinstance(rows, list) and all(isinstance(v, dict) for v in rows), "invalid row array")
        require(isinstance(reported, int) and reported >= len(rows), "invalid advertised total")
        require(datetime.fromisoformat(when).tzinfo is not None, "receipt time missing timezone")
        self.pages.append({"collection": source, "received_at": when, "sha256": digest,
                           "rows": len(rows), "reported": reported})

        def emit(path, val, encoded):
            (self.decoded if encoded else self.raw).add(path)
            self.types[path].add(_type(val))
            if val == "":
                self.blanks.add(path)

        def stop(code, path, blocking):
            raise ValueError(f"{code} at {path} in evidence")

        for row in rows:
            walk_row(row, emit, stop, encoded_keys=encoded_keys)

    def fields(self, index, docs, same, *, required=None, encoded_keys=ENCODED):
        if required is None:
            required = critical(index, docs)
        require(required <= self.types.keys(), f"critical baseline not observed for {index}")
        results = []
        for key in sorted(docs | self.types.keys()):
            types = sorted(self.types.get(key, ()))
            match = WINDOW.search(key)
            row = {
                "path": key,
                "types": types,
                "source": ("documented_observed" if types else "documented") if key in docs
                          else ("decoded" if key in self.decoded else "observed"),
                "unit": "currency" if key == "budget" and index in {54, 60} else unit_of(key),
                "window_days": int(match[1]) if match else None,
                "required": key in required,
                # Unknown is different from observing no nulls in the sample.
                "nullable": (index, key) in NULLABLE if key in required else None,
                "mapping": "draft_same_name" if key in same else "pending",
                "storage_column": ("v6.ods_record.nested_json" if key in self.decoded
                                   else "v6.ods_record.raw_payload"),
                "conversion": "strict_json_decode" if key in self.decoded else "identity",
            }
            if key in self.blanks:
                row["blank_observed"] = True
            if key in encoded_keys and "string" in types:
                row["encoding"] = "json_string"
            if key in {"url", "nextToken"}:
                row["sensitive"] = True
                row["conversion"] = "redact"
            results.append(row)
        return results


def review_profile(entry, spec, evidence_dir):
    profile = Profile()
    audit = entry["12月14日只读复核"]
    status = STATUS[audit["状态"]]
    require(entry["官方目录项"] == spec["领星广告目录项"]
            and (entry["接口路径"] or "") == spec["接口路径（空白表示仅见目录）"]
            and CHECKLIST_STATUS[status] == spec["12/14 复核状态"], "catalogue identity mismatch")
    for proof in audit["请求证据"]:
        blob = receipt_bytes(evidence_dir, proof["文件"], proof["摘要"])
        body = strict_loads(blob)
        require(int(body["code"]) == 0 and len(body["data"]) == proof["记录数"]
                and int(body["total"]) == int(proof["接口报告总数"]), "invalid API receipt")
        profile.add(body["data"], proof["美西接收时刻"], proof["摘要"], int(body["total"]), "baseline")
    top = {k for k in profile.raw if "." not in k and "[" not in k}
    require(top == set(audit["实见顶层键"]) and profile.raw == set(audit["实见字段路径"])
            and profile.raw == keys(spec["样本字段路径（含嵌套）"])
            and profile.decoded == keys(spec["字符串解码后额外路径"]), "baseline field mismatch")
    require((status == "observed") == bool(top)
            and (status == "unverified") == (not profile.pages)
            and len(profile.pages) == int(spec["样本请求数"]), "baseline status mismatch")
    return profile


def build(evidence_dir, checklist, supplements):
    root = read_json(evidence_dir / "领星广告字段与实盘返回对照.json")
    with checklist.open(encoding="utf-8-sig", newline="") as f:
        specs = list(csv.DictReader(f))
    items = root["接口"]
    require([x["序号"] for x in items] == [int(x["序号"]) for x in specs] == list(range(1, 67)),
            "expected all 66 catalogue identities")
    by_path = {x["接口路径"]: x["序号"] for x in items if x["接口路径"]}
    require(len(by_path) == 55, "unexpected document/API path count")
    profiles = {entry["序号"]: review_profile(entry, spec, evidence_dir)
                for entry, spec in zip(items, specs)}
    baseline_paths = {i: profile.raw.copy() for i, profile in profiles.items()}
    baseline_decoded = {i: profile.decoded.copy() for i, profile in profiles.items()}
    for source, manifest in supplements:
        for receipt in read_json(manifest):
            if receipt["endpoint"] == "/bd/productPerformance/openApi/asinList":
                continue
            index = by_path[receipt["endpoint"]]
            rows = strict_loads(receipt_bytes(manifest.parent, receipt["file"], receipt["sha256"]))
            require(len(rows) == receipt["records"], "invalid supplement count")
            profiles[index].add(rows, receipt["observed"], receipt["sha256"], receipt["total"], source)
    endpoints = []
    counts = Counter()
    for entry, spec in zip(items, specs):
        index = entry["序号"]
        profile = profiles[index]
        documented = set(entry["业务字段名下限"])
        same = keys(spec["文档同名候选键"])
        require(documented == keys(spec["12/10 文档或示例键名下限"])
                and same == set(entry["V6草案比对"]["形同名的业务键与草案列"])
                and (documented - same) == keys(spec["文档待映射键"]), "draft mapping mismatch")
        extras = [p for p in profile.pages if p["collection"] == "review_extra"]
        require(len(extras) == int(spec["补采响应页数"] or 0)
                and sum(p["rows"] for p in extras) == int(spec["补采返回行数（不与原样本相加）"] or 0),
                "review supplement count mismatch")
        path = entry["接口路径"]
        doc_url = entry["文档页"]
        if path:
            require(re.fullmatch(r"/[a-zA-Z0-9/_-]+", path)
                    and re.fullmatch(r"https://apidoc\.lingxing\.com/[a-zA-Z0-9/_.-]+", doc_url),
                    "unexpected endpoint or documentation URL")
        fields = profile.fields(index, documented, same)
        observed = {k for k in profile.raw if "." not in k and "[" not in k}
        status = STATUS[entry["12月14日只读复核"]["状态"]]
        old = HISTORY[entry["历史权限"]]
        note = entry.get("本次店铺只读抽样")
        if note and note["HTTP"] == 200 and note["领星状态码"] == 0:
            old = "prior_rows" if note["实际取到行数"] else "prior_empty"
        endpoint = {
            "id": index, "path": path, "name": entry["官方目录项"], "group": entry["类别"],
            "documentation": doc_url, "status": status, "prior_evidence": old,
            "permission_evidence": {"observed": "sample_rows", "empty": "empty_response",
                                    "unverified": "not_checked"}[status],
            "next_action": spec["采集待办"], "acceptance": spec["业务验收要点"],
            "proposed_table": spec["建议落点（待评审）"], "pg_readback": "pending",
            "documented_keys": len(documented), "observed_keys": len(observed),
            "added_decoded_paths": sorted(profile.decoded - baseline_decoded[index]),
            "receipts": profile.pages, "fields": fields,
        }
        endpoints.append(endpoint)
        counts.update([status])
        counts.update(documented_keys=len(documented), draft_same_name=len(same),
                      observed_keys=len(observed), baseline_paths=len(baseline_paths[index]),
                      baseline_decoded_paths=len(baseline_decoded[index]),
                      decoded_paths=len(profile.decoded), fields=len(fields),
                      receipts=len(profile.pages))
    require(counts == Counter(observed=21, empty=3, unverified=42, documented_keys=1345,
                              draft_same_name=704, observed_keys=474, baseline_paths=478,
                              baseline_decoded_paths=15, decoded_paths=20, fields=1370, receipts=69),
            "evidence differs from this version; review before creating a new contract")
    return {"version": VERSION, "review_date": "2026-12-14", "counts": dict(counts),
            "endpoints": endpoints}


# This is a finite, reviewed upgrade. Updating either digest alone cannot
# promote a new type or an undocumented path. No live requests are made.
LEDGER_SHA256 = "2f56d182c3a6542f5739e7d8354e6e031013492989f5367a326295b0182ffda3"
INVENTORY_SHA256 = "35574c7c18ad95b64ea4bab5ae833fab4d38a7ec32bd3b518f31dc73a7e47b07"

DAILY_KEYS = "profile_id report_date campaign_id "
PERFORMANCE_KEYS = DAILY_KEYS + "impressions clicks cost orders sales "
HOUR_KEYS = PERFORMANCE_KEYS + "hour units same_orders same_sales same_units acos roas cpc cvr cpa ctr "
ANALYSIS_KEYS = "key impressions clicks spends sales orders adUnits acos roas cpc cvr cpa ctr "
# Gate the grains actually present in each report. Purchased ASIN and
# divided-ASIN data have different attribution measures from campaign data.
V2_DIMENSIONS = {
    9: DAILY_KEYS + "ad_group_id keyword_id target_id asin sku other_asin currency match_type "
       + " ".join("other_" + measure + suffix for measure in ("orders", "sales", "units")
                  for suffix in ("", "_1d", "_7d", "_14d", "_30d")),
    12: PERFORMANCE_KEYS + "placement_type creative_type units",
    14: PERFORMANCE_KEYS + "ad_group_id keyword_id target_id creative_type same_orders same_sales units",
    16: DAILY_KEYS + "ad_group_id attribution_type asin sales14d orders14d units_sold14d",
    17: PERFORMANCE_KEYS + "ad_group_id ad_creative_id same_orders same_sales units",
    26: HOUR_KEYS + "placement",
    27: HOUR_KEYS + "group_id",
    29: HOUR_KEYS + "group_id ad_id targeting_id targeting placement match_type asin msku",
    40: "key key_chart key_table store_orders store_sales store_units ad_orders ad_sales ad_units "
        "spend impressions clicks acos roas",
    41: DAILY_KEYS + "department_id ad_group_id asin sku impressions clicks spends orders sales "
        "units_sold same_orders same_sales same_units_sold divide_asin_md5 percent",
    45: ANALYSIS_KEYS + "keywordText",
    46: ANALYSIS_KEYS + "query sponsoredType",
    47: "portfolio_id profile_id name budget state",
    56: "campaign_id ad_group_id profile_id ads_type targeting_type keyword_id keyword_text keyword_state "
        "keyword_bid match_type target_id target_state target_bid expression resolved_expression",
    62: "campaign_id ad_group_id profile_id ad_id asin sku state",
    63: "campaign_id ad_group_id profile_id target_id expression_type expression resolved_expression bid state",
}
V2_NULLABLE = {
    14: {"keyword_id", "target_id"}, 16: {"campaign_id", "ad_group_id"},
    **{i: {"acos", "roas", "cpc", "cvr", "cpa", "ctr"} for i in (26, 27, 29)},
    45: {"acos", "cpa"}, 46: {"acos", "cpa"},
    56: set("keyword_id keyword_text keyword_state keyword_bid match_type target_id target_state "
            "target_bid expression resolved_expression".split()),
}
V2_DECODED = {
    47: {"budget.policy", "budget.currencyCode"},
    56: {key + "[]." + leaf for key in ("expression", "resolved_expression")
         for leaf in ("type", "value")},
    63: {key + "[]." + leaf for key in ("expression", "resolved_expression")
         for leaf in ("type", "value", "value[].type", "value[].value")},
}


def reviewed_type_changes(index):
    if index in (3, 4, 5, 6, 7, 8, 10):
        windows = ("", "_7d", "_14d", "_30d") if index == 4 else ("", "_1d", "_7d", "_14d", "_30d")
        paths = {"cost"} | {stem + suffix for suffix in windows for stem in ("sales", "same_sales")}
        if index == 7:
            paths.add("top_of_search_impression_share")
        return paths
    if index in (11, 13):
        return set("cost vtr vctr same_sales sales new_to_brand_order_percentage "
                   "new_to_brand_order_rate new_to_brand_sales".split())
    return {15: {"cost", "sales", "video_5_second_view_rate"}, 48: {"daily_budget"},
            49: {"default_bid"}, 51: {"bid"}, 52: {"bid"}, 54: {"budget", "bid_multiplier"},
            60: {"budget"}, 61: {"default_bid"}}.get(index, set())


def _digest(data):
    return hashlib.sha256(data).hexdigest()


def _canonical_digest(value):
    return _digest(json.dumps(value, sort_keys=True, ensure_ascii=False, allow_nan=False,
                              separators=(",", ":")).encode())


def intake_jobs(root, ledger_sha256=LEDGER_SHA256, inventory_sha256=INVENTORY_SHA256, count=81):
    # Pin metadata as a set, including failed/rejected scopes and page receipts.
    # Read only the job identity from the ledger. Do not export scope identifiers.
    ledger = (root.parent / "ledger.jsonl").read_bytes().replace(b"\r\n", b"\n")
    require(_digest(ledger) == ledger_sha256, "intake ledger changed")
    inventory = hashlib.sha256()
    for f in sorted([f for pattern in ("*/manifest.json", "*/invalid.json", "*/*.receipt.json")
                     for f in root.glob(pattern)]):
        require(not f.is_symlink() and not f.parent.is_symlink(), "unsafe intake pointer")
        inventory.update(f.relative_to(root).as_posix().encode() + b"\0")
        inventory.update(hashlib.sha256(f.read_bytes()).digest())
    require(inventory.hexdigest() == inventory_sha256, "unreviewed intake metadata")
    jobs = [strict_loads(line) for line in ledger.decode("utf-8-sig").splitlines() if line]
    jobs = [row for row in jobs if "id" in row and "audit_only" not in row]
    require(len(jobs) == len({row["scope"] for row in jobs}) == count
            and {d.name for d in root.iterdir() if d.is_dir()} == {row["scope"] for row in jobs},
            "intake inventory mismatch")
    return jobs


def add_scope(root, job, endpoint, profiles, source="intake_01"):
    """Verify one scope. Only committed pages can supply field evidence."""
    i = endpoint["id"]
    folder = root / job["scope"]
    if "failed" in job:
        # Never inspect a rejected body, or treat its structure as evidence.
        return "failed"
    manifest = read_json(folder / "manifest.json")
    scope = manifest["scope"]
    state = manifest["status"]
    notices = sorted(folder.glob("*.receipt.json"))
    require(scope["endpoint_id"] == i and scope["endpoint"] == endpoint["path"]
            and _canonical_digest(scope) == job["scope"] == manifest["scope_key"]
            and all(manifest[k] == job[k] for k in ("pages", "status", "records", "total"))
            and not manifest["failure"] and state in {"complete", "empty", "partial"}
            and manifest["pagination_complete"] == (state != "partial")
            and len(notices) == manifest["pages"] > 0, "scope identity or completeness mismatch")
    profile = profiles[state]
    count, cursor = 0, None
    for page, notice in enumerate(notices, 1):
        m = read_json(notice)
        require(notice.name == f"{page:07}.receipt.json" and m["file"] == f"{page:07}.json.gz"
                and m["page"] == page and m["index"] == page - 1 and m["scope"] == scope
                and m["scope_key"] == job["scope"] and m["contract_version"] == VERSION
                and all(m[k] == v for k, v in scope.items()), "page identity mismatch")
        params = m["request"].copy()
        if cursor:
            require(params.pop("cursor_sha256", None) == _digest(cursor.encode()), "broken cursor")
            params["nextToken" if i == 2 else "next_token"] = cursor
        require(_canonical_digest(params) == m["request_sha256"], "request digest mismatch")
        body = strict_loads(receipt_bytes(folder, m["file"], m["sha256"]))
        require(type(body["code"]) is int and body["code"] == 0 and not body.get("error_details")
                and body["request_id"] == m["request_id"] and body["total"] == m["page_total"],
                "invalid intake response")
        rows = body["data"]["list"] if i in (40, 45, 46) else body["data"]
        count += len(rows)
        cursor = body.get("next_token")
        final = page == len(notices) and state != "partial"
        # #40 reports total=0 even for a nonempty summary. #2 reports a page
        # count. Neither is a result-set total.
        if i == 40:
            require(m["total_scope"] == "summary" and final and not cursor, "invalid summary")
        elif i == 2:
            require(m["total_scope"] == "page" and body["total"] == len(rows)
                    and bool(cursor) != final, "invalid rule page")
        else:
            require(m["total_scope"] == "result" and body["total"] == manifest["total"]
                    and (i not in (45, 46) or body["data"]["total"] == body["total"]),
                    "inconsistent result total")
        require(len(rows) == m["records"] and count == m["records_through_page"]
                and m["pagination_complete"] == final and m["total"] == manifest["total"]
                and m["status"] == (state if final else "partial"), "page count mismatch")
        profile.add(rows, m["observed"], m["sha256"], m["total"], source,
                    encoded_keys=encoded_fields(i, V2_VERSION))
        profile.pages[-1].update(scope_status=state, page=page, page_total=m["page_total"],
                                 total_scope=m["total_scope"])
    require(count == manifest["records"] and (count == 0) == (state == "empty")
            and ((count < manifest["total"] and cursor) if state == "partial" else count == manifest["total"]),
            "scope count mismatch")
    return state


def apply_intake(endpoint, profiles, scopes, changes):
    index = endpoint["id"]
    base = {f["path"]: f for f in endpoint["fields"]}
    docs = {k for k, f in base.items() if f["source"].startswith("documented")}
    same = {k for k, f in base.items() if f["mapping"] == "draft_same_name"}
    endpoint["v1_status"] = endpoint["status"]
    endpoint["intake_01"] = {"scopes": dict(sorted(scopes.items()))}
    for state in ("complete", "empty", "partial"):
        endpoint["receipts"].extend(profiles[state].pages)
    if scopes["empty"] and endpoint["status"] == "unverified":
        endpoint.update(status="empty", permission_evidence="empty_response",
                        next_action="换用已知有投放的日期或条件补验")
    require(not (scopes["complete"] and scopes["partial"]), "review mixed page evidence")
    if not scopes["complete"] and not scopes["partial"]:
        if scopes["failed"]:
            endpoint["next_action"] = "核实失败原因，在原授权范围重新采样"
        return

    partial = bool(scopes["partial"])
    state = "partial" if partial else "complete"
    sample = profiles[state]
    fresh = sample.types.keys() - base.keys()
    require(fresh == V2_DECODED.get(index, set()) and fresh <= sample.decoded,
            f"unreviewed field change on endpoint {index}")
    changes["new_paths"] += len(fresh)
    required = set(V2_DIMENSIONS.get(index, "").split())
    fields = sample.fields(index, docs, same, required=required, encoded_keys=encoded_fields(index, V2_VERSION))
    drift = set()
    for field in fields:
        k = field["path"]
        incoming = set(field["types"])
        if not incoming:
            continue
        previous = base.get(k, {}).get("types", [])
        if previous and incoming - set(previous):
            expected = {"null", "number"} if k == "top_of_search_impression_share" else {"number"}
            require("string" in previous and incoming - set(previous) == expected,
                    f"unreviewed type change on endpoint {index}")
            drift.add(k)
        if partial:
            # No widening of a required bid, no acceptance of a first-time sample.
            base[k]["partial_types"] = sorted(incoming)
            if not previous:
                changes["first_partial_paths"] += 1
            continue
        if previous:
            if k in drift:
                base[k]["v1_types"] = previous
                base[k]["types"] = sorted(set(previous) | incoming)
            if "blank_observed" in field:
                require(base[k].get("blank_observed"), "unexpected blank")
        else:
            if field["required"]:
                field["nullable"] = k in V2_NULLABLE.get(index, set())
                require(field["nullable"] or "null" not in incoming, "unreviewed null")
                require(not field.get("blank_observed"), "unreviewed critical blank")
            if index == 41 and field["unit"] == "count":
                field["unit"] = "allocated_count"
            if index == 40 and k not in {"key", "key_chart", "key_table"}:
                # Mixed percentage, decimal and no-value displays. Never substitute zero.
                field["representation"] = "display_text"
            if (index, k) in {(12, "video5secondviewrate"), (41, "percent")}:
                field["unit"] = "ratio_scale_unverified"
            base[k] = field
            changes["first_complete_paths"] += 1
        base[k]["intake_01_types"] = sorted(incoming)

    require(drift == reviewed_type_changes(index), f"type evidence mismatch on endpoint {index}")
    changes[state + "_type_changes"] += len(drift)
    endpoint["intake_01"].update(type_changes=sorted(drift), new_paths=sorted(fresh))
    if partial:
        endpoint["next_action"] = "只有部分页，补齐并重新核对字段类型及唯一键后再验收"
        return
    if endpoint["status"] != "observed":
        require(index in V2_DIMENSIONS, "missing grain gate")
        endpoint.update(status="observed", permission_evidence="sample_rows",
                        next_action="核对业务粒度、范围、日期、唯一键及入库后的逐字段读回")
    endpoint["fields"] = [base[k] for k in sorted(base)]
    endpoint["observed_keys"] = sum(bool(f["types"]) and "." not in k and "[" not in k
                                    for k, f in base.items())
    endpoint["added_decoded_paths"] = sorted(set(endpoint["added_decoded_paths"]) | fresh)


def build_v2(root):
    bundle = load_contract(VERSION)
    profiles = defaultdict(lambda: defaultdict(Profile))
    scope_counts = defaultdict(Counter)
    for job in intake_jobs(root):
        i = job["id"]
        state = add_scope(root, job, bundle["endpoints"][i - 1], profiles[i])
        scope_counts[i][state] += 1
    changes = Counter()
    totals = Counter()
    counts = Counter()
    for endpoint in bundle["endpoints"]:
        i = endpoint["id"]
        apply_intake(endpoint, profiles[i], scope_counts[i], changes)
        totals.update(scope_counts[i])
        counts.update([endpoint["status"]])
        counts.update(observed_keys=endpoint["observed_keys"], receipts=len(endpoint["receipts"]),
                      fields=len(endpoint["fields"]),
                      decoded_paths=sum(f["conversion"] == "strict_json_decode" for f in endpoint["fields"]))
    require(totals["failed"] == 6 and totals["partial"] == 5 and counts["receipts"] == 152
            and counts["fields"] == 1384 and counts["observed"] == 37, "intake statistics mismatch")
    bundle["counts"].update(counts)
    bundle.update(version=V2_VERSION, base_version=VERSION, base_sha256=V1_SHA256,
                  intake_01={"ledger_sha256": LEDGER_SHA256, "inventory_sha256": INVENTORY_SHA256,
                             "scopes": dict(sorted(totals.items())), "changes": dict(sorted(changes.items()))})
    return bundle


# Each subsequent collection is an independent observation. Rejected and
# failed attempts remain visible even after a later scope succeeds.
V3_SOURCES = {
    "02": ("0924de7ec620e4f383a228e703024b746fc2767f7da07ab82969ee48c9f6f4c1",
           "6606d010ef97bea51c36f017202bb471dbb0cd45ce059b399bb00f432598d5cc", 9),
    "03": ("97c564bd805ae50b2c016d2d54b90957272a0ab520d1dbd740d0e3816a3e7c2e",
           "6d8b3cdfd596fa1048717aefc9875e59c749da4e044639a2a620cae71aaafadb", 1),
    "06": ("a397dac741e0e67d99b40ecb4b9db1beacfab895ffcf78a471c94c7edb414bdb",
           "ae5ddd2cff1d99244f1f6b8e7e6cda0ec4d3ff2b8c52fb39d2682e72b53adc74", 2),
}
V3_RAW = {
    50: {"video_details[]." + k for k in "asset_id asset_version description headline name url".split()},
    57: {"asin[]", "landing_page.pageType", "landing_page.url"}
        | {"creative." + k for k in (
            "asins asins[] brandLogoAssetID brandLogoCrop brandLogoUrl brandName collectionType "
            "consentToTranslate creativeStatus creativeVersion customImageAssetId customImageCrop "
            "customImageUrl customImages customImages[].assetId customImages[].crop customImages[].url "
            "headline originalHeadline originalVideoAssetIds originalVideoAssetIds[] title type "
            "videoAssetIds videoAssetIds[]").split()}
        | {f"creative.{crop}.{k}" for crop in ("brandLogoCrop", "customImageCrop", "customImages[].crop")
           for k in ("height", "width", "top", "left")},
}
V3_DIMENSIONS = {
    57: "profile_id campaign_id ad_group_id creative_id ad_creative_id creative_type "
        "state asin creative landing_page",
    58: "profile_id campaign_id ad_group_id keyword_id keyword_text match_type state",
}


def apply_v3(endpoint, sample, changes):
    """Promote only complete V3 observations. Keep all earlier type evidence."""
    i = endpoint["id"]
    base = {f["path"]: f for f in endpoint["fields"]}
    docs = {k for k, f in base.items() if f["source"].startswith("documented")}
    same = {k for k, f in base.items() if f["mapping"] == "draft_same_name"}
    fresh = sample.types.keys() - base.keys()
    require(fresh == V3_RAW.get(i, set()) and fresh <= sample.raw, "unreviewed V3 raw paths")
    changes["new_paths"] += len(fresh)
    required = set(V3_DIMENSIONS.get(i, "").split())
    actual_drift = {k: sorted(t - set(base[k]["types"])) for k, t in sample.types.items()
                    if k in base and base[k]["types"] and t - set(base[k]["types"])}
    require(actual_drift == {50: {"asin": ["null"]}, 51: {"bid": ["number"]},
                             52: {"bid": ["number"]}}.get(i, {}), "unreviewed V3 type change")
    changes["complete_type_changes"] += len(actual_drift)
    for field in sample.fields(i, docs, same, required=required):
        key = field["path"]
        incoming = field["types"]
        if not incoming:
            continue
        prior = base.get(key, {})
        if prior.get("partial_types"):
            require(set(prior["partial_types"]) <= set(incoming), "unresolved partial evidence")
            field["partial_types"] = prior["partial_types"]
        if prior.get("types"):
            if key in actual_drift:
                prior["v2_types"] = prior["types"]
                prior["types"] = sorted(set(incoming) | set(prior["types"]))
                if i == 50 and key == "asin":
                    prior.update(nullable=True, attribution="unresolved_when_null")
        else:
            if field["required"]:
                require("null" not in incoming and not field.get("blank_observed"), "unexpected missing value")
            if i == 57 and key == "asin":
                field["unit"] = "text_array"
            if key.endswith(".url"):
                field.update(sensitive=True, conversion="allowlisted_amazon_url")
            base[key] = field
            changes["first_complete_paths"] += 1
        base[key]["v3_types"] = incoming
    endpoint.update(status="observed", permission_evidence="sample_rows",
                    fields=[base[k] for k in sorted(base)],
                    observed_keys=sum(bool(f["types"]) and "." not in k and "[" not in k
                                      for k, f in base.items()),
                    next_action="逐项核对业务粒度、完整性、日期和字段读回，未归属商品另列")
    endpoint["v3_changes"] = {"new_paths": sorted(fresh), "type_changes": sorted(actual_drift)}


def build_v3(parent):
    bundle = load_contract(V2_VERSION)
    profiles = defaultdict(lambda: defaultdict(Profile))
    sources = {}
    changes = Counter()
    for seq, signature in V3_SOURCES.items():
        root = parent / ("intake-" + seq) / "ads"
        label = "intake_" + seq
        scopes = Counter()
        for job in intake_jobs(root, *signature):
            index = job["id"]
            endpoint = bundle["endpoints"][index - 1]
            state = add_scope(root, job, endpoint, profiles[index], label)
            require(state in {"complete", "empty", "failed"} and label not in endpoint, "unexpected V3 scope")
            endpoint[label] = {"scopes": {state: 1}}
            scopes[state] += 1
        sources[label] = {"ledger_sha256": signature[0], "inventory_sha256": signature[1],
                          "scopes": dict(sorted(scopes.items()))}
    counts = Counter()
    for endpoint in bundle["endpoints"]:
        i = endpoint["id"]
        endpoint["v2_status"] = endpoint["status"]
        for state in ("complete", "empty"):
            endpoint["receipts"].extend(profiles[i][state].pages)
        if profiles[i]["complete"].pages:
            apply_v3(endpoint, profiles[i]["complete"], changes)
        elif profiles[i]["empty"].pages and endpoint["status"] == "unverified":
            endpoint.update(status="empty", permission_evidence="empty_response",
                            next_action="换用已知有投放的日期或条件补验")
        counts.update([endpoint["status"]])
        counts.update(observed_keys=endpoint["observed_keys"], receipts=len(endpoint["receipts"]),
                      fields=len(endpoint["fields"]))
    require(counts["receipts"] == 208 and counts["fields"] == 1430 and counts["observed"] == 39
            and counts["empty"] == 13, "V3 statistics mismatch")
    bundle["counts"].update(counts)
    bundle.update(version=V3_VERSION, base_version=V2_VERSION, base_sha256=V2_SHA256,
                  v3_sources=sources, v3_changes=dict(sorted(changes.items())))
    return bundle


def serialize(obj):
    # One field definition per line for reviewable, deterministic schema diffs.
    chunks = []
    for endpoint in obj["endpoints"]:
        heading = json.dumps({k: v for k, v in endpoint.items() if k not in {"receipts", "fields"}},
                             ensure_ascii=False)[:-1]
        def items(k):
            return ",\n".join("      " + json.dumps(v, ensure_ascii=False) for v in endpoint[k])
        chunks.append("    " + heading + ',\n    "receipts": [\n' + items("receipts") +
                      '\n    ],\n    "fields": [\n' + items("fields") + '\n    ]}')
    head = json.dumps({k: v for k, v in obj.items() if k != "endpoints"}, ensure_ascii=False)
    return head[:-1] + ',\n  "endpoints": [\n' + ",\n".join(chunks) + "\n  ]\n}\n"


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--evidence-dir", type=Path)
    cli.add_argument("--review-dir", type=Path)
    cli.add_argument("--intake-v2", type=Path, help="private intake-01/ads directory")
    cli.add_argument("--intake-v3", type=Path, help="parent folder of intake-02, intake-03 and intake-06")
    cli.add_argument("--out", type=Path)
    args = cli.parse_args()
    if args.intake_v3:
        if args.evidence_dir or args.review_dir or args.intake_v2:
            cli.error("use --intake-v3 alone for the V3 upgrade")
        bundle = build_v3(args.intake_v3)
        out = args.out or V3_CONTRACT_PATH
    elif args.intake_v2:
        if args.evidence_dir or args.review_dir:
            cli.error("use --intake-v2 alone for the V2 upgrade")
        bundle = build_v2(args.intake_v2)
        out = args.out or V2_CONTRACT_PATH
    else:
        if not args.evidence_dir or not args.review_dir:
            cli.error("V1 requires both --evidence-dir and --review-dir")
        first = args.review_dir / "_src" / "proof"
        bundle = build(args.evidence_dir, args.review_dir / "03-广告接口验收清单.csv",
                       [("review_extra", first / "receipt.json"), ("review_extra", first / "ops_receipt.json"),
                        ("v62_extra", args.review_dir / "_v62" / "proof" / "receipts.json")])
        out = args.out or CONTRACT_PATH
    raw = serialize(bundle).encode()
    require(strict_loads(raw) == bundle, "serialization would lose evidence")
    expected = {VERSION: V1_SHA256, V2_VERSION: V2_SHA256, V3_VERSION: V3_SHA256}[bundle["version"]]
    require(_digest(raw) == expected, "immutable contract differs")
    if out.exists():
        require(snapshot_bytes(out, bundle["version"]) == raw, "refusing to overwrite an existing file")
    else:
        with out.open("xb") as stream:
            stream.write(raw)
    print(json.dumps(bundle["counts"], sort_keys=True))


if __name__ == "__main__":
    main()
