"""Check LingXing OpenAPI connectivity, authorized stores or one closed SP product-report day."""
import argparse
import base64
import csv
import hashlib
import json
import os
import re
import ssl
import sys
import time
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from zoneinfo import ZoneInfo

import httpx
from cryptography.hazmat.primitives import padding
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

from core import KEY_FIELDS, METRIC_FIELDS
from lingxing_sync_log import DIR_ENV, journal_connection
from private_output import private_text

API_ORIGIN = "https://openapi.lingxing.com"
TOKEN_PATH = "/api/auth-server/oauth/access-token"
SELLER_LIST_PATH = "/erp/sc/data/seller/lists"
REPORT_PATH = "/pb/openapi/newad/spProductAdReports"
SD_PRODUCT_PATH = "/pb/openapi/newad/sdProductAdReports"
SP_CAMPAIGN_PATH = "/pb/openapi/newad/spCampaignReports"
SD_CAMPAIGN_PATH = "/pb/openapi/newad/sdCampaignReports"
SB_CAMPAIGN_PATH = "/pb/openapi/newad/hsaCampaignReports"
SB_PURCHASED_PATH = "/pb/openapi/newad/hsaPurchasedAsinReports"
SB_CREATIVE_REPORT_PATH = "/pb/openapi/newad/listHsaProductAdReport"
SP_CAMPAIGN_SETTINGS_PATH = "/pb/openapi/newad/spCampaigns"
SD_CAMPAIGN_SETTINGS_PATH = "/pb/openapi/newad/sdCampaigns"
SB_CAMPAIGN_SETTINGS_PATH = "/pb/openapi/newad/hsaCampaigns"
SB_CREATIVE_SETTINGS_PATH = "/pb/openapi/newad/hsaProductAds"
SP_SEARCH_PATH = "/pb/openapi/newad/queryWordReports"
LISTING_PATH = "/erp/sc/data/mws/listing"
SALES_PATH = "/erp/sc/data/sales_report/asinDailyLists"
FBA_PATH = "/basicOpen/openapi/storage/fbaWarehouseDetail"
PROFIT_MSKU_PATH = "/bd/profit/report/open/report/msku/list"
PRODUCT_PERFORMANCE_PATH = "/bd/productPerformance/openApi/asinList"
ASIN_HOUR_PATH = "/basicOpen/salesAnalysis/productPerformance/performanceTrendByHour"
SP_TARGET_HOUR_PATH = "/pb/openapi/newad/spTargetHourData"
AD_REPORT_PATHS = {REPORT_PATH, SD_PRODUCT_PATH, SP_CAMPAIGN_PATH, SD_CAMPAIGN_PATH,
                   SB_CAMPAIGN_PATH, SB_PURCHASED_PATH, SP_SEARCH_PATH}
AD_GROUP_PATHS = {"SP": "/pb/openapi/newad/spAdGroups", "SB": "/pb/openapi/newad/hsaAdGroups",
                  "SD": "/pb/openapi/newad/sdAdGroups"}
AD_SETTINGS_PATHS = {*AD_GROUP_PATHS.values(), SP_CAMPAIGN_SETTINGS_PATH, SD_CAMPAIGN_SETTINGS_PATH,
                     SB_CAMPAIGN_SETTINGS_PATH, SB_CREATIVE_SETTINGS_PATH}
AD_V2_PATHS = AD_REPORT_PATHS | (AD_SETTINGS_PATHS - {SB_CREATIVE_SETTINGS_PATH})
NESTED_REPORT_ROWS = {PROFIT_MSKU_PATH: "records", PRODUCT_PERFORMANCE_PATH: "list"}
OFFSET_REPORT_PATHS = {LISTING_PATH, SALES_PATH, FBA_PATH, SB_CREATIVE_REPORT_PATH, *NESTED_REPORT_ROWS}
HOURLY_REPORT_PATHS = {ASIN_HOUR_PATH, SP_TARGET_HOUR_PATH}
OPENAPI_ENV_KEYS = ("LINGXING_OPENAPI_APP_ID", "LINGXING_OPENAPI_APP_SECRET", "LINGXING_OPENAPI_SID")
PACIFIC = ZoneInfo("America/Los_Angeles")
PAGE_SIZE = 100
MAX_PAGES = 1000
RATE_LIMIT = 3001008
PRODUCT_PERFORMANCE_RATE_LIMIT = 103
RATE_LIMIT_BACKOFF = (5, 15, 45)
TRANSIENT_BACKOFF = (1, 3)
TRANSIENT_HTTP = {502, 503, 504}
TRANSIENT_TRANSPORT = (httpx.ConnectTimeout, httpx.ConnectError, httpx.ReadTimeout, httpx.WriteTimeout,
                       httpx.ReadError, httpx.WriteError, httpx.RemoteProtocolError)
REPORT_FIELDS = ("impressions", "clicks", "cost", "orders", "units", "sales")
CSV_FIELDS = ("store_id", *KEY_FIELDS, *METRIC_FIELDS)
WINDOW_FIELDS = ("orders_7d", "units_7d", "sales_7d")


class ProbeError(Exception):
    """A safe diagnostic that does not include request URLs or provider bodies."""

    def __init__(self, *args, provider_code=None, http_status=None):
        super().__init__(*args)
        # Numeric status fields only. Never parse messages, URLs or payload
        # fragments for a code; keep the parser's ten-digit reporting limit.
        self.provider_code = (provider_code if type(provider_code) is int
                              and 0 < abs(provider_code) < 10**10 else None)
        self.http_status = (int(http_status) if isinstance(http_status, int)
                            and 100 <= http_status < 600 and not 200 <= http_status < 300 else None)


class GrantRejected(ProbeError):
    """A rejected business request requires a new read-session grant."""


class RateLimitError(ProbeError):
    """The documented rate-limit responses persisted through every retry."""

    failure_kind = "rate_limit"


class TransientRequestError(ProbeError):
    """A temporary network or gateway error exhausted the immediate retries."""

    failure_kind = "transient_request"


def signature(parameters, app_id):
    source = "&".join(
        f"{key}={value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, separators=(',', ':'))}"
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
        raise ProbeError(f"领星请求返回 HTTP {response.status_code}", http_status=response.status_code)
    try:
        result = json.loads(response.content, parse_float=Decimal)
    except (ValueError, UnicodeError) as exc:
        raise ProbeError("领星返回的内容无法解析为 JSON") from exc
    if not isinstance(result, dict):
        raise ProbeError("领星响应结构不是 JSON 对象")
    return result


WINDOWS_CLIENT = os.name=="nt"


def require_ad_host():
    """The Windows workbench never performs an advertising request."""
    if WINDOWS_CLIENT:
        raise ProbeError("ad_collection_server_only")


class OpenApi:
    def __init__(self, transport, app_id, app_secret, *, clock=time.time, sleep=time.sleep):
        self.transport = transport
        self.app_id = app_id
        self.app_secret = app_secret
        self.clock = clock
        self.sleep = sleep
        self.request_stats = dict.fromkeys(("http_attempts", "http_429", "provider_rate_limits",
                                           "transient_failures", "backoff_seconds"), 0)

    def request(self, send, *, success_code, declined, rate_limit_codes=(RATE_LIMIT,)):
        """Retry the token exchange and read-only routes with separate, finite budgets."""
        delays = {RateLimitError: iter(RATE_LIMIT_BACKOFF), TransientRequestError: iter(TRANSIENT_BACKOFF)}
        while True:
            self.request_stats["http_attempts"] += 1
            try:
                return self._request_once(send, success_code, declined, rate_limit_codes)
            except (RateLimitError, TransientRequestError) as exc:
                delay = next(delays[type(exc)], None)
                if delay is None:
                    raise
                self.request_stats["backoff_seconds"] += delay
                self.sleep(delay)

    def _request_once(self, send, success_code, declined, rate_limit_codes):
        try:
            response = send()
        except TRANSIENT_TRANSPORT as exc:
            cause = exc.__cause__
            while cause is not None:
                if isinstance(cause, ssl.SSLCertVerificationError):
                    raise ProbeError("领星 HTTPS 证书校验失败") from exc
                cause = cause.__cause__
            self.request_stats["transient_failures"] += 1
            reason = ("连接领星 OpenAPI 的 443 端口超时" if isinstance(exc, httpx.ConnectTimeout)
                      else "领星网络请求失败")
            raise TransientRequestError(reason) from exc
        status = response.status_code
        if status in TRANSIENT_HTTP:
            self.request_stats["transient_failures"] += 1
            raise TransientRequestError(f"领星网关暂时无法响应，HTTP {status}", http_status=status)
        if status == 401:
            raise GrantRejected("领星请求返回 HTTP 401", http_status=status)
        code = None
        if status == 429:
            self.request_stats["http_429"] += 1
        else:
            result = response_object(response)
            code = provider_code(result)
            if code == success_code:
                return result
            if code == 2001005:
                raise GrantRejected(f"{declined}，状态码 {code}", provider_code=code)
            if code not in rate_limit_codes:
                raise ProbeError(f"{declined}，状态码 {code}", provider_code=code)
            self.request_stats["provider_rate_limits"] += 1
        raise RateLimitError("领星请求持续限流，已用完 5/15/45 秒退避重试",
                             http_status=status, provider_code=code)

    def authenticate(self):
        files = {
            "appId": (None, self.app_id),
            "appSecret": (None, self.app_secret),
        }
        result = self.request(lambda: self.transport.post(API_ORIGIN + TOKEN_PATH, files=files),
                              success_code=200, declined="领星鉴权未通过")
        data = result.get("data")
        token = data.get("access_token") if isinstance(data, dict) else None
        if not isinstance(token, str) or not re.fullmatch(r"[\x21-\x7e]{1,4096}", token):
            raise ProbeError("领星未返回可用的 access token")
        return token

    def signed_query(self, token, params):
        public = {"app_key": self.app_id, "timestamp": int(self.clock())}
        return {**public, "sign": signature({**params, **public, "access_token": token}, self.app_id)}

    def seller_rows(self):
        token = self.authenticate()

        def send():
            return self.transport.get(API_ORIGIN + SELLER_LIST_PATH, params=self.signed_query(token, {}),
                                      headers={"Authorization": f"Bearer {token}"})

        result = self.request(send, success_code=0, declined="领星店铺列表请求未通过")
        rows = result.get("data")
        if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
            raise ProbeError("领星未返回有效的授权店铺列表")
        return rows

    def report_page(self, token, path, params):
        if path not in AD_REPORT_PATHS | AD_SETTINGS_PATHS | OFFSET_REPORT_PATHS | HOURLY_REPORT_PATHS:
            raise ProbeError("不支持该领星只读报表路由")
        if path in AD_REPORT_PATHS | AD_SETTINGS_PATHS | {SB_CREATIVE_REPORT_PATH, SP_TARGET_HOUR_PATH}:
            require_ad_host()
        headers = {"Authorization": f"Bearer {token}"}
        if path in AD_V2_PATHS:
            headers["X-API-VERSION"] = "2"

        def send():
            return self.transport.post(API_ORIGIN + path, json=params,
                params=self.signed_query(token, params),
                headers=headers)

        rate_limit_codes = (RATE_LIMIT, PRODUCT_PERFORMANCE_RATE_LIMIT) if path == PRODUCT_PERFORMANCE_PATH else (RATE_LIMIT,)
        return self.request(send, success_code=0, declined="领星报表请求未通过", rate_limit_codes=rate_limit_codes)

    def product_rows(self, sid, day):
        require_ad_host()
        return self.ad_rows(self.authenticate(), REPORT_PATH, sid, day)

    def ad_rows(self, token, path, sid, day, *, target_type=None):
        if path not in AD_REPORT_PATHS:
            raise ProbeError("不支持该领星广告报表路由")
        params = {"sid": sid, "report_date": day, "length": PAGE_SIZE}
        if path in {REPORT_PATH, SD_PRODUCT_PATH, SP_CAMPAIGN_PATH, SD_CAMPAIGN_PATH, SP_SEARCH_PATH}:
            params["show_detail"] = 1
        if path == SP_SEARCH_PATH:
            if target_type not in {"keyword", "target"}:
                raise ProbeError("SP 搜索词须明确查询关键词或商品投放")
            params["target_type"] = target_type
        return self.cursor_rows(token, path, params)

    def ad_settings_rows(self, token, path, sid):
        if path not in AD_SETTINGS_PATHS:
            raise ProbeError("不支持该领星广告配置路由")
        return self.cursor_rows(token, path, {"sid": sid, "length": PAGE_SIZE})

    def cursor_rows(self, token, path, params):
        rows, cursors = [], set()
        expected = None
        for _ in range(MAX_PAGES):
            response = self.report_page(token, path, params)
            total, page = response.get("total"), response.get("data")
            if (type(total) is not int or total < 0 or not isinstance(page, list)
                    or any(not isinstance(row, dict) for row in page)):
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

    def offset_rows(self, token, path, filters):
        if path not in OFFSET_REPORT_PATHS:
            raise ProbeError("不支持该领星偏移量报表路由")
        rows, page_ids = [], set()
        expected = None
        for _ in range(MAX_PAGES):
            params = {**filters, "offset": len(rows), "length": PAGE_SIZE}
            response = self.report_page(token, path, params)
            if path in NESTED_REPORT_ROWS:
                response = response.get("data")
                if not isinstance(response, dict):
                    raise ProbeError("领星报表缺少嵌套分页数据")
                response = {"data": response.get(NESTED_REPORT_ROWS[path]), "total": response.get("total")}
            page, total = response.get("data"), response.get("total")
            if not isinstance(page, list) or any(not isinstance(row, dict) for row in page) or (
                total is not None and (type(total) is not int or total < 0)
            ) or (total is None and path != SALES_PATH):
                raise ProbeError("领星未返回有效的报表明细和分页信息")
            if expected is not None and expected != total:
                raise ProbeError("分页期间领星报表总数发生变化，请重拉")
            expected = total
            if page:
                fingerprint = hashlib.sha256(json.dumps(page, sort_keys=True, default=str).encode()).digest()
                if fingerprint in page_ids:
                    raise ProbeError("领星偏移量报表重复返回了已读页面")
                page_ids.add(fingerprint)
            rows.extend(page)
            if (expected is None and not page) or expected == len(rows):
                return rows
            if not page or (expected is not None and len(rows) > expected):
                raise ProbeError("领星偏移量报表的返回行数与总数不一致")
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


def money(value, field, *, nonnegative=True):
    if isinstance(value, Decimal) and value.is_finite():
        result = value
    elif type(value) is int or isinstance(value, str) and re.fullmatch(r"-?[0-9]+(?:\.[0-9]+)?", value):
        result = Decimal(value)
    else:
        raise ProbeError(f"领星字段 {field} 缺失或金额格式异常")
    if ((nonnegative and result < 0) or abs(result) >= 10 ** 10
            or result != result.quantize(Decimal("0.0001"))):
        raise ProbeError(f"领星字段 {field} 超出日报金额精度")
    return result


def report_groups(rows, day, ad_type="SP", *, include_direct=False):
    """Roll up ad entities to the pilot report key with exact decimals."""
    if ad_type not in {"SP", "SD"}:
        raise ProbeError("活动分摊尚待核验，需保持 SB 与 SBV 的原始来源")
    window_fields = WINDOW_FIELDS if ad_type == "SP" else ("orders_14d", "units_14d", "sales_14d")
    unique_ads, groups = set(), {}
    coverage = dict.fromkeys(window_fields, 0)
    fields = (*REPORT_FIELDS, "same_sales") if include_direct else REPORT_FIELDS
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
        key = (day, ad_type, str(campaign), str(group), asin)
        metrics = []
        for field in fields:
            value = row.get(field)
            if (field == "orders" and value is None) or (field == "same_sales" and value in (None, "")):
                metrics.append(None)
            elif field in ("cost", "sales", "same_sales"):
                metrics.append(money(value, field))
            else:
                metrics.append(integer(value, field))
        if key in groups:
            metrics = [None if old is None or new is None else old + new
                       for old, new in zip(groups[key], metrics)]
        groups[key] = metrics
        for field in window_fields:
            coverage[field] += row.get(field) is not None
    for metrics in groups.values():
        for field, value in zip(fields, metrics):
            if value is None:
                continue
            if field in ("cost", "sales", "same_sales"):
                money(value, field)
            else:
                integer(value, field)
    return groups, coverage


def write_private_csv(output, store, groups):
    """Write a complete file with owner-only permissions and no overwrite."""
    with private_text(output, encoding="utf-8-sig", newline="") as staging:
        writer = csv.writer(staging)
        writer.writerow(CSV_FIELDS)
        for key, metrics in sorted(groups.items()):
            values = [format(value, ".4f") if isinstance(value, Decimal) else value
                      for value in metrics]
            writer.writerow((store, *key, *values))


def us_sellers(rows):
    result, seen = [], set()
    for row in rows:
        sid = integer(row.get("sid"), "sid", minimum=1)
        country = row.get("country")
        if sid in seen or not isinstance(country, str) or not country.strip():
            raise ProbeError("领星授权店铺列表的 SID 或国家字段不完整")
        seen.add(sid)
        if country.strip().casefold() not in {"us", "usa", "united states", "united states of america", "美国"}:
            continue
        name = row.get("name")
        status = integer(row.get("status"), "status")
        ads = integer(row.get("has_ads_setting"), "has_ads_setting")
        if not isinstance(name, str) or not name.strip() or status not in (0, 1, 2, 3) or ads not in (0, 1):
            raise ProbeError("领星美国站店铺的名称、状态或广告授权字段无效")
        result.append({"sid": sid, "name": name.strip(), "marketplace": "US",
                       "status": status, "advertising_authorized": bool(ads)})
    return sorted(result, key=lambda item: item["sid"])


def check_connection(directory):
    code = None
    try:
        with httpx.Client(follow_redirects=False,timeout=httpx.Timeout(8,connect=6)) as transport:
            code = transport.head(API_ORIGIN + "/").status_code
        status = "reachable"
    except httpx.ConnectTimeout:
        status = "connect_timeout"
    except httpx.HTTPError:
        status = "network_error"
    try:
        result = journal_connection(directory,status,code)
    except OSError:
        print(json.dumps({"status":"status_write_failed","connection_status":status,"http_status":code}),file=sys.stderr)
        return 2
    print(json.dumps(result))
    return 0 if status == "reachable" else 1


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--date", type=date.fromisoformat, help="已结束的美西业务日 YYYY-MM-DD")
    mode.add_argument("--list-us-stores", action="store_true", help="查询领星 OpenAPI 已授权的美国站 SID 候选")
    mode.add_argument("--check-connection", action="store_true", help="检查领星 HTTPS 响应，无需应用凭据")
    parser.add_argument("--store", help="日报中独立的试点标识，写 CSV 时必填")
    parser.add_argument("--output", type=Path, help="可选，私有目录中尚未存在的 CSV 或店铺摘要 JSON")
    parser.add_argument("--status-dir", type=Path, help="已存在的私有同步状态目录，用于 HTTPS 检查")
    args = parser.parse_args(argv)

    if args.check_connection:
        if args.output is not None or args.store is not None:
            parser.error("HTTPS 检查仅使用 --status-dir 写入同步状态")
        return check_connection(args.status_dir or os.environ.get(DIR_ENV))
    if args.status_dir is not None:
        parser.error("--status-dir 仅用于 HTTPS 检查")
    if args.date is not None and args.date >= datetime.now(PACIFIC).date():
        parser.error("请选择一个已结束的美西业务日")
    if args.list_us_stores and args.store is not None:
        parser.error("查询授权店铺时无需指定试点标识")
    if not args.list_us_stores and args.output is not None and (
        not isinstance(args.store, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}", args.store)
        or args.store.upper() == "DEMO"
    ):
        parser.error("写 CSV 时需提供独立的试点标识，使用字母、数字、短横或下划线")
    if args.output is not None and (args.output.exists() or not args.output.parent.is_dir()):
        parser.error("输出目录须已存在，文件名须可用")

    keys = OPENAPI_ENV_KEYS[:2] if args.list_us_stores else OPENAPI_ENV_KEYS
    env = {key: os.environ.get(key) for key in keys}
    missing = [key for key, val in env.items() if not val]
    if missing:
        print(json.dumps({"status": "pending_configuration", "missing": missing}, ensure_ascii=False))
        return 2
    app_id, app_secret = (env[key] for key in OPENAPI_ENV_KEYS[:2])
    try:
        if len(app_id.encode("utf-8")) not in (16, 24, 32):
            raise ProbeError("领星 OpenAPI 的 AppID 无法用作平台要求的签名密钥")
        if args.list_us_stores:
            with httpx.Client(follow_redirects=False, timeout=20) as transport:
                stores = us_sellers(OpenApi(transport, app_id, app_secret).seller_rows())
            usable = sum(row["status"] == 1 and row["advertising_authorized"] for row in stores)
            if args.output is not None:
                with private_text(args.output) as stream:
                    json.dump({"purpose": "lingxing_openapi_us_sellers", "stores": stores}, stream, ensure_ascii=False)
                    stream.write("\n")
            print(json.dumps({"status": "verified", "us_stores": len(stores),
                              "active_ad_stores": usable, "private_output_written": args.output is not None}))
            return 0
        day = args.date.isoformat()
        require_ad_host()
        sid = integer(env[OPENAPI_ENV_KEYS[2]], "sid", minimum=1)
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
        if isinstance(exc, httpx.ConnectTimeout):
            reason = "连接领星 OpenAPI 的 443 端口超时"
        else:
            reason = "领星网络请求失败" if isinstance(exc, httpx.HTTPError) else "私有输出写入失败"
        print(json.dumps({"status": "failed", "reason": reason}, ensure_ascii=False), file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
