"""Read one SP product-report day through the official LingXing OpenAPI."""
import argparse
import base64
import csv
import hashlib
import json
import os
import re
import sys
import tempfile
import time
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from zoneinfo import ZoneInfo

import httpx
from cryptography.hazmat.primitives import padding
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

from core import KEY_FIELDS, METRIC_FIELDS

API_ORIGIN = "https://openapi.lingxing.com"
TOKEN_PATH = "/api/auth-server/oauth/access-token"
REPORT_PATH = "/pb/openapi/newad/spProductAdReports"
PACIFIC = ZoneInfo("America/Los_Angeles")
PAGE_SIZE = 100
MAX_PAGES = 1000
RATE_LIMIT = 3001008
REPORT_FIELDS = ("impressions", "clicks", "cost", "orders", "units", "sales")
CSV_FIELDS = ("store_id", *KEY_FIELDS, *METRIC_FIELDS)
WINDOW_FIELDS = ("orders_7d", "units_7d", "sales_7d")


class ProbeError(Exception):
    """A safe diagnostic that does not include request URLs or provider bodies."""


def signature(parameters, app_id):
    source = "&".join(
        f"{key}={json.dumps(value, ensure_ascii=False) if value is None else value}"
        for key, value in sorted(parameters.items())
        if value != ""
    )
    digest = hashlib.md5(source.encode("utf-8"), usedforsecurity=False).hexdigest().upper()
    padder = padding.PKCS7(128).padder()
    padded = padder.update(digest.encode("ascii")) + padder.finalize()
    cipher = Cipher(algorithms.AES(app_id.encode("utf-8")), modes.ECB()).encryptor()
    return base64.b64encode(cipher.update(padded) + cipher.finalize()).decode("ascii")


def provider_code(payload):
    code = payload.get("code")
    if type(code) is int:
        return code
    if isinstance(code, str) and re.fullmatch(r"[0-9]{1,10}", code):
        return int(code)
    raise ProbeError("领星返回了无法识别的状态码")


def response_object(response):
    if not response.is_success:
        raise ProbeError(f"领星请求返回 HTTP {response.status_code}")
    try:
        result = json.loads(response.content, parse_float=Decimal)
    except (ValueError, UnicodeError) as exc:
        raise ProbeError("领星返回的内容无法解析为 JSON") from exc
    if not isinstance(result, dict):
        raise ProbeError("领星响应结构不是 JSON 对象")
    return result


class OpenApi:
    def __init__(self, transport, app_id, app_secret, *, clock=time.time, sleep=time.sleep):
        self.transport = transport
        self.app_id = app_id
        self.app_secret = app_secret
        self.clock = clock
        self.sleep = sleep

    def authenticate(self):
        response = self.transport.post(API_ORIGIN + TOKEN_PATH, files={
            "appId": (None, self.app_id),
            "appSecret": (None, self.app_secret),
        })
        result = response_object(response)
        code = provider_code(result)
        if code != 200:
            raise ProbeError(f"领星鉴权未通过，状态码 {code}")
        data = result.get("data")
        token = data.get("access_token") if isinstance(data, dict) else None
        if not isinstance(token, str) or not re.fullmatch(r"[\x21-\x7e]{1,4096}", token):
            raise ProbeError("领星未返回可用的 access token")
        return token

    def report_page(self, token, params):
        for attempt in range(3):
            timestamp = int(self.clock())
            public = {"app_key": self.app_id, "timestamp": timestamp}
            sign = signature({**params, **public, "access_token": token}, self.app_id)
            response = self.transport.post(API_ORIGIN + REPORT_PATH, json=params,
                params={**public, "sign": sign},
                headers={"Authorization": f"Bearer {token}", "X-API-VERSION": "2"})
            if response.status_code != 429:
                result = response_object(response)
                code = provider_code(result)
                if code == 0:
                    return result
                if code != RATE_LIMIT:
                    raise ProbeError(f"领星广告报表请求未通过，状态码 {code}")
            if attempt < 2:
                self.sleep(2 ** attempt)
        raise ProbeError("领星广告报表持续限流，请稍后重试")

    def product_rows(self, sid, day):
        token = self.authenticate()
        params = {"sid": sid, "report_date": day, "show_detail": 1, "length": PAGE_SIZE}
        rows, cursors = [], set()
        expected = None
        for _ in range(MAX_PAGES):
            response = self.report_page(token, params)
            total, page = response.get("total"), response.get("data")
            if type(total) is not int or total < 0 or not isinstance(page, list):
                raise ProbeError("领星未返回有效的广告报表明细和总行数")
            if expected is not None and total != expected:
                raise ProbeError("分页期间领星报表总数发生变化，请重拉该业务日")
            expected = total
            rows.extend(page)
            if len(rows) == expected:
                return rows
            cursor = response.get("next_token")
            if len(rows) > expected or not page or not isinstance(cursor, str) or not cursor:
                raise ProbeError("领星报表的游标或明细行数不完整")
            if cursor in cursors:
                raise ProbeError("领星报表返回了重复游标")
            cursors.add(cursor)
            params["next_token"] = cursor
        raise ProbeError("领星报表超出本次探针的最大分页范围")


def integer(value, field, *, minimum=0):
    if type(value) is int:
        result = value
    elif isinstance(value, str) and re.fullmatch(r"[0-9]{1,32}", value):
        result = int(value)
    elif (isinstance(value, Decimal) and value.is_finite() and minimum <= value <= 2 ** 63 - 1
          and value == value.to_integral_value()):
        result = int(value)
    else:
        raise ProbeError(f"领星字段 {field} 缺失或不是整数")
    if not minimum <= result <= 2 ** 63 - 1:
        raise ProbeError(f"领星字段 {field} 的整数值超出范围")
    return result


def money(value, field):
    if isinstance(value, Decimal) and value.is_finite():
        result = value
    elif type(value) is int or isinstance(value, str) and re.fullmatch(r"[0-9]+(?:\.[0-9]+)?", value):
        result = Decimal(value)
    else:
        raise ProbeError(f"领星字段 {field} 缺失或金额格式异常")
    if not 0 <= result < 10 ** 10 or result != result.quantize(Decimal("0.0001")):
        raise ProbeError(f"领星字段 {field} 超出日报金额精度")
    return result


def report_groups(rows, day):
    """Roll up ad entities to the pilot report key with exact decimals."""
    unique_ads, groups = set(), {}
    coverage = dict.fromkeys(WINDOW_FIELDS, 0)
    for row in rows:
        if not isinstance(row, dict) or row.get("report_date") != day:
            raise ProbeError("领星明细日期与请求业务日不一致")
        ad_id = integer(row.get("ad_id"), "ad_id", minimum=1)
        if ad_id in unique_ads:
            raise ProbeError("领星明细出现重复广告 ID，需重拉该业务日")
        unique_ads.add(ad_id)
        asin = row.get("asin")
        if not isinstance(asin, str) or not re.fullmatch(r"[A-Z0-9]{10}", asin):
            raise ProbeError("领星明细缺少可用的推广子 ASIN")
        campaign = integer(row.get("campaign_id"), "campaign_id", minimum=1)
        group = integer(row.get("ad_group_id"), "ad_group_id", minimum=1)
        key = (day, "SP", str(campaign), str(group), asin)
        metrics = []
        for field in REPORT_FIELDS:
            value = row.get(field)
            if field == "orders" and value is None:
                metrics.append(None)
            elif field in {"cost", "sales"}:
                metrics.append(money(value, field))
            else:
                metrics.append(integer(value, field))
        if key in groups:
            metrics = [None if old is None or new is None else old + new
                       for old, new in zip(groups[key], metrics)]
        groups[key] = metrics
        for field in WINDOW_FIELDS:
            coverage[field] += row.get(field) is not None
    for metrics in groups.values():
        for field, value in zip(REPORT_FIELDS, metrics):
            if field in {"cost", "sales"}:
                money(value, field)
            elif value is not None:
                integer(value, field)
    return groups, coverage


def write_private_csv(output, store, groups):
    """Write a complete file with owner-only permissions and no overwrite."""
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8-sig", newline="",
            prefix=f".{output.name}.", dir=output.parent, delete=False) as staging:
        temp = Path(staging.name)
        try:
            writer = csv.writer(staging)
            writer.writerow(CSV_FIELDS)
            for key, metrics in sorted(groups.items()):
                values = [format(value, ".4f") if isinstance(value, Decimal) else value
                          for value in metrics]
                writer.writerow((store, *key, *values))
            staging.close()
            os.link(temp, output)
        finally:
            staging.close()
            temp.unlink(missing_ok=True)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--date", required=True, type=date.fromisoformat,
                        help="已结束的美西业务日 YYYY-MM-DD")
    parser.add_argument("--store", help="日报中独立的试点标识，写 CSV 时必填")
    parser.add_argument("--output", type=Path, help="可选，私有目录中尚未存在的 CSV 文件")
    args = parser.parse_args(argv)

    day = args.date.isoformat()
    if args.date >= datetime.now(PACIFIC).date():
        parser.error("请选择一个已结束的美西业务日")
    if args.output is not None and (
        not isinstance(args.store, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}", args.store)
        or args.store.upper() == "DEMO"
    ):
        parser.error("写 CSV 时需提供独立的试点标识，使用字母、数字、短横或下划线")
    if args.output is not None and (args.output.exists() or not args.output.parent.is_dir()):
        parser.error("CSV 输出目录须已存在，文件名须可用")

    keys = ("LINGXING_OPENAPI_APP_ID", "LINGXING_OPENAPI_APP_SECRET", "LINGXING_OPENAPI_SID")
    env = {key: os.environ.get(key) for key in keys}
    missing = [key for key, val in env.items() if not val]
    if missing:
        print(json.dumps({"status": "pending_configuration", "missing": missing}, ensure_ascii=False))
        return 2
    app_id, app_secret, raw_sid = (env[key] for key in keys)
    try:
        if len(app_id.encode("utf-8")) not in (16, 24, 32):
            raise ProbeError("领星 OpenAPI 的 AppID 无法用作平台要求的签名密钥")
        sid = integer(raw_sid, "sid", minimum=1)
        with httpx.Client(follow_redirects=False, timeout=20) as transport:
            rows = OpenApi(transport, app_id, app_secret).product_rows(sid, day)
        groups, coverage = report_groups(rows, day)
        if args.output is not None:
            write_private_csv(args.output, args.store, groups)
        print(json.dumps({"status": "verified", "report_date": day, "source_rows": len(rows),
            "daily_rows": len(groups), "missing_order_groups": sum(r[3] is None for r in groups.values()),
            "attribution_7d_field_coverage": coverage, "csv_written": args.output is not None},
            ensure_ascii=False))
        return 0
    except ProbeError as exc:
        print(json.dumps({"status": "failed", "reason": str(exc)}, ensure_ascii=False), file=sys.stderr)
    except (httpx.HTTPError, OSError) as exc:
        reason = "领星网络请求失败" if isinstance(exc, httpx.HTTPError) else "私有 CSV 写入失败"
        print(json.dumps({"status": "failed", "reason": reason}, ensure_ascii=False), file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
