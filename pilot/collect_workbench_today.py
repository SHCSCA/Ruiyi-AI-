"""Capture a provisional US sales observation through a whitelisted LingXing client."""
import argparse
from collections import defaultdict
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import tempfile

import httpx
from assemble_reconciliation import PACIFIC
from lingxing_openapi_probe import LISTING_PATH, OPENAPI_ENV_KEYS, PRODUCT_PERFORMANCE_PATH, OpenApi
from lingxing_sources_probe import product_performance_rows
from verify_annual_sales import require


def observe(api, scope):
    token = api.authenticate()
    sid = scope["sid"]
    parents = set(scope["current_parents"].values())
    owners = defaultdict(set)
    for row in api.offset_rows(token, LISTING_PATH, {"sid": str(sid)}):
        require(str(row["sid"]) == str(sid), "Listing 店铺不符")
        child, parent = row.get("asin"), row.get("parent_asin")
        if parent and child and parent != child:
            owners[child].add(parent)
    membership = {child: sorted(values) for child, values in owners.items() if values & parents}
    require(membership == {c:[p] for c,p in scope["current_parents"].items()}, "Listing 归属变化，需要重新核验父体")
    today = str(datetime.now(PACIFIC).date())
    query = {"sid": str(sid), "start_date": today, "end_date": today, "summary_field": "asin",
             "search_field": "asin", "search_value": sorted(membership), "sort_field": "volume", "sort_type":"desc",
             "currency_code": "USD", "is_recently_enum": False, "stat_scope": "ALL"}
    rows, _ = product_performance_rows(api.offset_rows(token, PRODUCT_PERFORMANCE_PATH, query), sid)
    require(sorted(r["child_asin"] for r in rows) == sorted(membership), "今日销售观察缺少子体")
    stamp = datetime.now(PACIFIC)
    require(str(stamp.date()) == today, "已跨过美西午夜，请重新采集")
    return {"sid": sid, "store_id":scope["store_id"],"kind":"intraday_provisional","source": PRODUCT_PERFORMANCE_PATH,
            "start_date": today,"end_date": today,"queried_at":stamp.isoformat(),"query":query,
            "mapping_sha256":hashlib.sha256(json.dumps(scope["current_parents"],sort_keys=True).encode()).hexdigest(),
            "records":[{k:r[k] for k in ("child_asin","total_orders","total_units","total_sales")} for r in rows]}


def save(path, result):
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=path.parent, delete=False) as stream:
        tmp = Path(stream.name)
        json.dump(result,stream,ensure_ascii=False,default=str)
    try:
        os.chmod(tmp,0o640)
        os.replace(tmp,path)
    finally:
        tmp.unlink(missing_ok=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("scope",type=Path)
    parser.add_argument("output",type=Path)
    args = parser.parse_args()
    scope = json.loads(args.scope.read_text(encoding="utf-8"))
    app, secret, sid = (os.environ[k] for k in OPENAPI_ENV_KEYS)
    require(str(scope["sid"])==sid, "采集应用与试点范围不符")
    with httpx.Client(timeout=25,follow_redirects=False) as transport:
        result = observe(OpenApi(transport,app,secret),scope)
    save(args.output,result)
    print(result["queried_at"], len(result["records"]))

