"""Read and cache one US keyword's Xiyou ABA and bidding evidence."""
import argparse
import http.client
import json
import os
import sys
from datetime import date

import psycopg
from pydantic import BaseModel, Field

from mcp_check import CheckError, HTTPSClient, SERVICES, call_wrapper, catalog, tool_data, visible_header
from xiyou_cache import ENV_KEYS, cache_from_env, key_for

TOOL = "get_keyword_info"
SERVICE = SERVICES["xiyou"]


class KeywordEvidence(BaseModel):
    returned: bool
    aba_rank: int | None = Field(gt=0)
    aba_week_start: str | None
    aba_week_end: str | None
    weekly_search_volume: int | None = Field(ge=0)
    cpc: str | None = Field(pattern=r"^[0-9]+(?:\.[0-9]+)?$")
    minimum_suggested_bid: str | None = Field(pattern=r"^[0-9]+(?:\.[0-9]+)?$")
    maximum_suggested_bid: str | None = Field(pattern=r"^[0-9]+(?:\.[0-9]+)?$")


def read_keywords(payloads, keywords):
    payloads = list(payloads)
    if not payloads or not isinstance(payloads[0], dict) or any(item != payloads[0] for item in payloads[1:]):
        raise CheckError("invalid_keyword_response")
    payload = payloads[0]
    if payload.get("status") != 200 or not isinstance(payload.get("data"), dict):
        raise CheckError("keyword_source_rejected")
    rows = payload["data"].get("list")
    if not isinstance(rows, list) or payload["data"].get("total") != len(rows):
        raise CheckError("invalid_keyword_rows")
    by_term = {}
    expected = {word.casefold() for word in keywords}
    for row in rows:
        if not isinstance(row, dict) or not isinstance(row.get("searchTerm"), str):
            raise CheckError("invalid_keyword_rows")
        normalized = row["searchTerm"].casefold()
        if normalized not in expected or normalized in by_term:
            raise CheckError("keyword_response_out_of_scope")
        by_term[normalized] = row
    return {word: keyword_fields(by_term.get(word.casefold())) for word in keywords}


def keyword_fields(record):
    row = record or {}
    aba, bids = row.get("abaReport"), row.get("costPerClick")
    if (aba is not None and not isinstance(aba, dict)) or (bids is not None and not isinstance(bids, dict)):
        raise CheckError("invalid_keyword_metrics")
    aba, bids = aba or {}, bids or {}
    start, end = aba.get("reportFromDate"), aba.get("reportToDate")
    if aba:
        try:
            first, last = date.fromisoformat(start), date.fromisoformat(end)
            if first.isoformat() != start or last.isoformat() != end or first > last:
                raise ValueError
        except (ValueError, TypeError) as exc:
            raise CheckError("invalid_aba_report_dates") from exc
    return {"returned": record is not None, "aba_rank": aba.get("searchFrequencyRank"), "aba_week_start": start,
            "aba_week_end": end, "weekly_search_volume": aba.get("weeklySearchVolume"), "cpc": bids.get("value"),
            "minimum_suggested_bid": bids.get("minSuggestedBid"), "maximum_suggested_bid": bids.get("maxSuggestedBid")}


def read_keyword(payloads, keyword):
    return read_keywords(payloads, [keyword])[keyword]


def live_keywords(token, keywords):
    if not visible_header(token):
        raise CheckError("invalid_credential_format")
    client = HTTPSClient(SERVICE, token, 15)
    schema = catalog(client, token).get(TOOL)
    if not isinstance(schema, dict) or set(schema.get("required", [])) != {"country", "keywords"}:
        raise CheckError("keyword_tool_contract_changed")
    props = schema.get("properties", {})
    if props.get("country", {}).get("type") != "string" or props.get("keywords", {}).get("type") != "array":
        raise CheckError("keyword_tool_contract_changed")
    words = list(dict((word.casefold(), word) for word in keywords).values())
    reply = call_wrapper(client, TOOL, {"country": "US", "keywords": words}, 2200)
    return read_keywords(tool_data(reply), keywords)


def live_keyword(token, keyword):
    return live_keywords(token, [keyword])[keyword]


def aba_protection(result, clicks, orders, click_threshold, aba_threshold):
    if clicks is None or orders is None:
        return None
    if orders != 0 or clicks < click_threshold:
        return False
    data = result.get("data")
    if result["status"] != "OK" or data is None or data["aba_rank"] is None:
        return None
    return data["aba_rank"] <= aba_threshold


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("init", "lookup"))
    parser.add_argument("--keyword")
    parser.add_argument("--clicks", type=int)
    parser.add_argument("--ad-orders", type=int)
    parser.add_argument("--click-threshold", type=int, default=30)
    parser.add_argument("--aba-threshold", type=int, default=50000)
    args = parser.parse_args(argv)
    keyword = (args.keyword or "").strip()
    if args.action == "lookup" and (not keyword or any(ord(char) < 32 for char in keyword)):
        parser.error("关键词必须是非空的单行内容")
    if any(value is not None and value < 0 for value in (args.clicks, args.ad_orders)) or (
        min(args.click_threshold, args.aba_threshold) < 1
    ):
        parser.error("点击、订单或保护阈值无效")
    try:
        cache = cache_from_env()
        if args.action == "init":
            cache.initialize()
            print(json.dumps({"status": "initialized"}))
            return 0
        token = os.environ.get(SERVICE.key_env)
        fetch = (lambda: live_keyword(token, keyword)) if token else None
        result = cache.lookup(key_for("", keyword), KeywordEvidence, fetch)
        if args.clicks is not None or args.ad_orders is not None:
            result["aba_protection"] = aba_protection(result, args.clicks, args.ad_orders,
                                                      args.click_threshold, args.aba_threshold)
        print(json.dumps(result, ensure_ascii=False))
        if result["status"] == "PENDING_CONFIGURATION":
            return 2
        return 0 if result["status"] == "OK" or result["data"] is not None else 1
    except CheckError as exc:
        if str(exc) == "pending_xiyou_cache_configuration":
            print(json.dumps({"status": "PENDING_CONFIGURATION", "required_env": ENV_KEYS}))
            return 2
        print(json.dumps({"status": "failed", "reason": str(exc)}), file=sys.stderr)
        return 1
    except (psycopg.Error, OSError, http.client.HTTPException, ValueError, TypeError, AttributeError):
        print(json.dumps({"status": "failed", "reason": "keyword_cache_or_transport_error"}), file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
