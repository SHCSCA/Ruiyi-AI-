"""Load complete LingXing SP user search report captures into the private workbench."""
import argparse
from datetime import datetime, timedelta
import json
from pathlib import Path
import sqlite3
import sys

from assemble_reconciliation import read_json, records, source_scope
from lingxing_capture_batch import day_summary, evidence_path
from lingxing_openapi_probe import ProbeError, integer, money
from lingxing_sources_probe import SEARCH_TYPES
from reconcile_30d import Scope, ScopeError, parse_day
import search_terms as terms


def target_key(row, target_type):
    target = row.get("target_id")
    return (target_type, integer(row.get("campaign_id"), "campaign_id", minimum=1),
            integer(row.get("ad_group_id"), "ad_group_id", minimum=1),
            integer(target, "target_id") if target is not None else None)


def read_assignments(path, sid, scope):
    if path is None:
        return {}
    payload = read_json(path)
    if (not isinstance(payload, dict) or type(payload.get("sid")) is not int or payload["sid"] != sid
            or not isinstance(payload.get("assignments"), list)):
        raise ScopeError("子体归属文件须包含同一试点店铺的 sid 和 assignments")
    assignments = {}
    for row in payload["assignments"]:
        if not isinstance(row, dict) or row.get("target_type") not in SEARCH_TYPES.values():
            raise ScopeError("子体归属文件含无效投放类型")
        key = target_key(row, row["target_type"])
        child, category, evidence = row.get("child_asin"), row.get("category", ""), row.get("evidence")
        if (not key[-1] or not isinstance(child, str) or child not in scope.parent_by_child
                or category not in ("", *terms.CATEGORIES)
                or not isinstance(evidence, str) or not evidence.strip() or key in assignments):
            raise ScopeError("子体归属须唯一、属于试点并包含核验依据")
        assignments[key] = (child, category)
    return assignments


def measure(row, key):
    value = row.get(key)
    if key in ("ad_orders", "ad_units") and value is None:
        return ""
    if key in ("spend", "ad_sales"):
        return format(money(value, key), ".4f")
    return str(integer(value, key))


def collect_day(directory, day, sid, store_id, assignments):
    path = evidence_path(directory, day)
    if not path.is_file():
        raise ScopeError(f"缺少 {day} 的领星搜索词日包")
    return search_day(read_json(path), day, sid, store_id, assignments)


def search_day(payload, day, sid, store_id, assignments):
    sources = source_scope(payload, sid, day)
    evidence = day_summary(payload, sid, day, SEARCH_TYPES)
    entries, seen = {}, set()
    missing_child = unknown_match = 0
    for source, kind in SEARCH_TYPES.items():
        rows = records(sources, source, day.isoformat())
        if len(rows) != sources[source]["source_rows"]:
            raise ScopeError(f"{day} 的 {source} 明细条数与来源总数不符")
        for row in rows:
            query, native_match = row.get("query"), row.get("match_type")
            if (row.get("target_type") != kind or not isinstance(query, str)
                    or (native_match is not None and not isinstance(native_match, str))):
                raise ScopeError(f"{day} 的 {source} 含无效搜索词或投放类型")
            key = target_key(row, kind)
            _, campaign, group, _ = key
            native_match = (native_match or "").strip().upper()
            source_key = (*key, native_match, query.strip())
            if source_key in seen:
                raise ScopeError(f"{day} 的 {source} 含重复搜索明细，请核对领星原始粒度")
            seen.add(source_key)
            match_type = native_match if native_match in terms.MATCH_TYPES else "UNKNOWN"
            child, category = assignments.get(key, ("", ""))
            missing_child += not child
            unknown_match += match_type == "UNKNOWN"
            normalized = terms.normalized_row({
                "store_id": store_id, "report_date": day.isoformat(), "campaign_id": str(campaign),
                "ad_group_id": str(group), "target_asin": child, "category": category,
                "match_type": match_type, "keyword": query,
                **{field: measure(row, field) for field in ("clicks", "ad_orders", "ad_units", "spend", "ad_sales")},
            }, store_id)
            term = normalized[2]
            prior = entries.get(term)
            if prior is not None:
                if prior[6] != normalized[6]:
                    raise ScopeError(f"{day} 的同一搜索词存在冲突品类")
                totals = tuple(None if a is None or b is None else a + b
                               for a, b in zip(prior[9:], normalized[9:]))
                if any(total is not None and total > 2**63 - 1 for total in totals):
                    raise ScopeError(f"{day} 的搜索词汇总超出指标范围")
                normalized = (*normalized[:9], *totals)
            entries[term] = normalized
    return entries, {**evidence, "workbench_rows": len(entries),
                     "child_asin_unconfirmed_rows": missing_child, "unknown_match_rows": unknown_match}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--scope", type=Path, required=True)
    parser.add_argument("--captures", type=Path, required=True)
    parser.add_argument("--database", type=Path, required=True)
    parser.add_argument("--end-date", required=True)
    parser.add_argument("--days", type=int, choices=(1, 14, 30), default=14)
    parser.add_argument("--target-mapping", type=Path)
    args = parser.parse_args(argv)
    try:
        spec = read_json(args.scope)
        scope = Scope.from_json(spec)
        sid = spec.get("lingxing_sid")
        if type(sid) is not int or not 1 <= sid <= 2**63 - 1:
            raise ScopeError("试点范围缺少有效的领星 OpenAPI 店铺 lingxing_sid")
        end = parse_day(args.end_date, "导入期末日期")
        if end.toordinal() < args.days or end >= datetime.now(terms.PACIFIC).date():
            raise ScopeError("导入区间须由已结束的美西业务日组成")
        store_id = terms.store(scope.store)
        assignments = read_assignments(args.target_mapping, sid, scope)
        days, evidence = {}, {}
        for offset in range(args.days - 1, -1, -1):
            day = end - timedelta(days=offset)
            days[day.isoformat()], evidence[day.isoformat()] = collect_day(args.captures, day, sid, store_id, assignments)
        changes = terms.replace_lingxing_days(args.database, store_id, sid, days)
    except (OSError, sqlite3.Error, ValueError, ProbeError, terms.StorageError) as exc:
        print(f"搜索词导入失败：{exc}", file=sys.stderr)
        return 2
    report = {"status": "imported", "store_id": store_id, "sid": sid,
              "days": {day: {**counts, **changes[day]} for day, counts in evidence.items()}}
    print(json.dumps(report, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
