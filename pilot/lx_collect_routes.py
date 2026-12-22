"""Read-only request contracts. IDs match the 66 rows of the advertising inventory.

No URLs, request bodies or credentials are accepted from callers. The filters are
constructed from the store scope established by the authorised upstream worker.
"""
from dataclasses import dataclass
from datetime import date, timedelta
import hashlib
import json
import re
from types import MappingProxyType

PATHS = MappingProxyType({
    1: "/pb/openapi/newad/apiLogStandard",
    2: "/basicOpen/openapi/newad/autoRuleLogs",
    3: "/pb/openapi/newad/spCampaignReports",
    4: "/pb/openapi/newad/campaignPlacementReports",
    5: "/pb/openapi/newad/spAdGroupReports",
    6: "/pb/openapi/newad/spProductAdReports",
    7: "/pb/openapi/newad/spKeywordReports",
    8: "/pb/openapi/newad/spTargetReports",
    9: "/pb/openapi/newad/asinReports",
    10: "/pb/openapi/newad/queryWordReports",
    11: "/pb/openapi/newad/hsaCampaignReports",
    12: "/pb/openapi/newad/hsaCampaignPlacementReports",
    13: "/pb/openapi/newad/hsaAdGroupReports",
    14: "/pb/openapi/newad/listHsaTargetingReport",
    15: "/pb/openapi/newad/hsaQueryWordReports",
    16: "/pb/openapi/newad/hsaPurchasedAsinReports",
    17: "/pb/openapi/newad/listHsaProductAdReport",
    19: "/pb/openapi/newad/sdCampaignReports",
    20: "/pb/openapi/newad/sdAdGroupReports",
    21: "/pb/openapi/newad/sdProductAdReports",
    22: "/pb/openapi/newad/sdTargetReports",
    23: "/pb/openapi/newad/sdAsinReports",
    24: "/pb/openapi/newad/sdMatchTargetReports",
    26: "/pb/openapi/newad/spAdPlacementHourData",
    27: "/pb/openapi/newad/spAdGroupHourData",
    29: "/pb/openapi/newad/spTargetHourData",
    34: "/pb/openapi/newad/sdCampaignHourData",
    38: "/newad/dspAdvertiserList",
    39: "/basicOpen/dspReport/order/list",
    40: "/basicOpen/adReport/productOrderAnalysis/list",
    41: "/pb/openapi/newad/sbDivideAsinReports",
    42: "/pb/openapi/newad/spAudienceReports",
    43: "/pb/openapi/newad/hsaAudienceReports",
    44: "/pb/openapi/newad/asinRankReportData",
    45: "/basicOpen/adReport/analyze/keyword",
    46: "/basicOpen/adReport/analyze/searchTerm",
    47: "/pb/openapi/newad/portfolios",
    48: "/pb/openapi/newad/spCampaigns",
    49: "/pb/openapi/newad/spAdGroups",
    50: "/pb/openapi/newad/spProductAds",
    51: "/pb/openapi/newad/spKeywords",
    52: "/pb/openapi/newad/spTargets",
    53: "/pb/openapi/newad/spNegativeTargetsOrKeywords",
    54: "/pb/openapi/newad/hsaCampaigns",
    55: "/pb/openapi/newad/hsaAdGroups",
    56: "/pb/openapi/newad/sbTargeting",
    57: "/pb/openapi/newad/hsaProductAds",
    58: "/pb/openapi/newad/hsaNegativeKeywords",
    59: "/pb/openapi/newad/hsaNegativeTargets",
    60: "/pb/openapi/newad/sdCampaigns",
    61: "/pb/openapi/newad/sdAdGroups",
    62: "/pb/openapi/newad/sdProductAds",
    63: "/pb/openapi/newad/sdTargets",
    64: "/pb/openapi/newad/sdNegativeTargets",
    66: "/pb/openapi/newad/abaReport",
})
CATALOG_ONLY = frozenset(range(1, 67)) - PATHS.keys()
OPERATIONS = ("campaigns", "adGroups", "productAds", "keywords", "negativeKeywords",
              "targets", "negativeTargets", "profiles", "portfolios")
DAILY = frozenset(range(3, 18)) | frozenset(range(19, 25))
SETTINGS = frozenset(range(47, 65))
HOURS = {26: "sp", 27: "sp", 29: "sp", 34: "sd"}
AUDIENCES = {42: "sp", 43: "sb"}
ATTRIBUTION = {3, 4, 5, 6, 7, 8, 9, 10, 19, 20, 21, 23, 24}
TARGETED = {10, 15, 53}
# Use the strictly documented offset contract where next_token was not documented.
CURSOR = (DAILY | SETTINGS | {39, 41}) - {20, 22, 24}
SINGLE = set(HOURS) | {40, 66}


def _positive(value):
    if isinstance(value, bool) or not re.fullmatch(r"[1-9]\d{0,30}", str(value), re.ASCII):
        raise ValueError("需要正整数 ID")
    return int(value)


def _texts(items):
    if isinstance(items, str):
        raise ValueError("需要非空字符串列表")
    items = tuple(items)
    if not all(isinstance(x, str) and x.strip() for x in items):
        raise ValueError("需要非空字符串列表")
    return tuple(sorted(set(items)))


def _chunks(items, size):
    for i in range(0, len(items), size):
        yield items[i:i + size]


@dataclass(frozen=True)
class Job:
    endpoint_id: int
    sid: int
    report_date: str
    profile_id: str | None = None
    sponsored_type: str = ""
    operate_type: str = ""
    target_type: str = ""
    campaign_ids: tuple[int, ...] = ()
    items: tuple[str, ...] = ()
    country: str = ""
    advertiser_id: int | None = None
    department_scope: bool = False
    group_type: str = ""
    # A single campaign is an optional SP-negative snapshot scope. Never
    # turn a plural parameter for hourly/audience reports into a silent fallback.
    campaign_id: int | None = None

    def __post_init__(self):
        i = self.endpoint_id
        if type(i) is not int or i not in PATHS or type(self.sid) is not int or self.sid < 1:
            raise ValueError("缺少已确认的只读路由或店铺")
        if date.fromisoformat(self.report_date).isoformat() != self.report_date:
            raise ValueError("业务日期须为 YYYY-MM-DD")
        if self.profile_id is not None:
            object.__setattr__(self, "profile_id", str(_positive(self.profile_id)))
        if self.campaign_id is not None:
            if i != 53 or type(self.campaign_id) not in (int, str):
                raise ValueError("仅 SP 否定投放支持单个活动 ID")
            object.__setattr__(self, "campaign_id", _positive(self.campaign_id))
        if i == 53 and self.campaign_ids:
            raise ValueError("SP 否定投放请使用单个 campaign_id")
        if i == 1 and (self.sponsored_type not in ("sp", "sb", "sd")
                       or self.operate_type not in OPERATIONS
                       or self.operate_type == "portfolios" and self.sponsored_type != "sp"):
            raise ValueError("广告类型或日志对象不受支持")
        if i in TARGETED and self.target_type not in ("keyword", "target"):
            raise ValueError("须分别采集关键词及商品投放")
        if i in HOURS or i in AUDIENCES:
            if not self.profile_id or not 1 <= len(self.campaign_ids) <= 50 or (
                tuple(sorted({_positive(x) for x in self.campaign_ids})) != self.campaign_ids
            ):
                raise ValueError("需以同广告账号且已核实的活动分组，每组最多 50 条")
        if i == 41 and not self.profile_id:
            raise ValueError("分摊接口需要广告账号")
        if i == 38 and self.department_scope is not True:
            raise ValueError("DSP 广告主列表需要明确部门范围")
        if i == 39:
            _positive(self.advertiser_id)
        if i in {40, 45, 46}:
            if not 1 <= len(self.items) <= 10 or _texts(self.items) != self.items:
                raise ValueError("每批需提供 1 至 10 个已授权商品")
            if i == 40 and self.group_type not in {"hourly", "weekly"}:
                raise ValueError("出单时段只支持小时或周")
            if i != 40 and any(not re.fullmatch(r"[A-Z0-9]{10}", x) for x in self.items):
                raise ValueError("ASIN 格式无效")
        if i in {44, 66} and not re.fullmatch(r"[A-Z]{2}", self.country):
            raise ValueError("ABA 需提供国家代码")
        if i == 66 and date.fromisoformat(self.report_date).weekday() != 6:
            raise ValueError("ABA 周起始日期必须是周日")

    @property
    def path(self):
        return PATHS[self.endpoint_id]

    @property
    def kind(self):
        if self.endpoint_id in SETTINGS or self.endpoint_id == 38:
            return "snapshot"
        return "weekly" if self.endpoint_id == 66 else "daily"

    @property
    def filters(self):
        i, d = self.endpoint_id, self.report_date
        if i == 1:
            return dict(sid=self.sid, sponsored_type=self.sponsored_type, operate_type=self.operate_type,
                        log_source="all", start_date=d, end_date=d)
        if i == 2:
            return dict(sid=self.sid, startDate=d, endDate=d)
        if i in DAILY or i in SETTINGS:
            fields = {"sid": self.sid}
            if i in DAILY:
                fields["report_date"] = d
            if i in ATTRIBUTION:
                fields["show_detail"] = 1
            if i in TARGETED:
                fields["target_type"] = self.target_type
            if i == 53 and self.campaign_id is not None:
                fields["campaign_id"] = self.campaign_id
            if i == 14:
                fields.update(sponsored_type="ALL", target_type="ALL")
            if i == 56:
                fields.update(ads_type="ALL", targeting_type="ALL")
            return fields
        if i in HOURS:
            fields = dict(report_date=d, campaign_ids=list(self.campaign_ids))
            if i == 29:
                fields["agg_dimension"] = "all_ad_target_placement"
            return fields
        if i == 38:
            return {}
        if i == 39:
            return dict(start_date=d, end_date=d, dsp_advertiser_id=self.advertiser_id)
        if i == 40:
            return dict(sid=str(self.sid), start_date=d, end_date=d, group_type=self.group_type, sku=list(self.items))
        if i == 41:
            return dict(profile_id=int(self.profile_id), report_date=d)
        if i in AUDIENCES:
            return dict(profile_id=int(self.profile_id), start_date=d, end_date=d, campaign_ids=list(self.campaign_ids))
        if i == 44:
            return dict(country=self.country, report_period="DAY", start_date=d)
        if i in (45, 46):
            return dict(sid=self.sid, startDate=d, endDate=d, asin=list(self.items))
        if i == 66:
            return dict(country=self.country, data_start_time=d)
        raise ValueError("未定义只读参数")

    @property
    def scope(self):
        # Current configuration has an observation timestamp, never a historical effective date.
        return {"endpoint_id": self.endpoint_id, "endpoint": self.path, "sid": self.sid,
                "profile_id": self.profile_id, "kind": self.kind, "filters": self.filters,
                "report_date": None if self.kind == "snapshot" else self.report_date}

    @property
    def key(self):
        payload = json.dumps(self.scope, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
        return hashlib.sha256(payload.encode("utf8")).hexdigest()

    def request(self, page_size, page, count, cursor):
        i = self.endpoint_id
        params = self.filters
        if i == 2:
            params["limit"] = min(100, page_size)
            if cursor:
                params["nextToken"] = cursor
        elif i in (45, 46):
            params.update(limit=page_size, page=page)
        elif i not in SINGLE:
            params["length"] = page_size
            if i in CURSOR:
                if cursor:
                    params["next_token"] = cursor
            elif i == 38:
                # This route names a page index 'offset'. Its first page is zero.
                params["offset"] = page - 1
            else:
                params["offset"] = count
        return params


def plan_for_day(sid, day, *, ids=None, profile_id=None, campaign_ids=None, asins=(), mskus=(),
                 country=None, advertiser_ids=(), department_scope=False):
    """Return (jobs, skipped-by-id). IDs and profile bindings must come from this store's inventory."""
    sid = _positive(sid)
    if profile_id is not None:
        profile_id = str(_positive(profile_id))
    today = date.fromisoformat(day)
    if today.isoformat() != day:
        raise ValueError("业务日期须为 YYYY-MM-DD")
    jobs, skipped = [], {}
    selected = range(1, 67) if ids is None else sorted(set(ids))
    for i in selected:
        if type(i) is not int or not 1 <= i <= 66:
            raise ValueError("广告目录编号无效")
        if i not in PATHS:
            skipped[i] = "catalog_only"
            continue
        if i == 1:
            for channel in ("sp", "sb", "sd"):
                for op in OPERATIONS:
                    if op != "portfolios" or channel == "sp":
                        jobs.append(Job(i, sid, day, profile_id, channel, op))
        elif i in TARGETED:
            for target in ("keyword", "target"):
                jobs.append(Job(i, sid, day, profile_id, target_type=target))
        elif i in HOURS or i in AUDIENCES:
            channel = HOURS.get(i) or AUDIENCES[i]
            campaigns = (campaign_ids or {}).get(channel, ())
            if isinstance(campaigns, str):
                raise ValueError("需传入活动 ID 列表")
            if not profile_id or not campaigns:
                skipped[i] = f"missing_{channel}_campaign_scope"
            else:
                for chunk in _chunks(tuple(sorted({_positive(c) for c in campaigns})), 50):
                    jobs.append(Job(i, sid, day, profile_id, campaign_ids=chunk))
        elif i == 38 and not department_scope:
            skipped[i] = "department_scope_required"
        elif i == 39:
            if not advertiser_ids or isinstance(advertiser_ids, str):
                skipped[i] = "dsp_advertiser_required"
            else:
                for ad in sorted({_positive(x) for x in advertiser_ids}):
                    jobs.append(Job(i, sid, day, advertiser_id=ad))
        elif i in {40, 45, 46}:
            items = _texts(mskus if i == 40 else asins)
            if not items:
                skipped[i] = "msku_required" if i == 40 else "asin_required"
            for chunk in _chunks(items, 10):
                for group in (("hourly", "weekly") if i == 40 else ("",)):
                    jobs.append(Job(i, sid, day, profile_id, items=chunk, group_type=group))
        elif i == 41 and not profile_id:
            skipped[i] = "profile_required"
        elif i in {44, 66}:
            if not country:
                skipped[i] = "country_required"
            else:
                start = today - timedelta(days=(today.weekday() + 1) % 7) if i == 66 else today
                jobs.append(Job(i, sid, start.isoformat(), country=country))
        else:
            jobs.append(Job(i, sid, day, profile_id, department_scope=department_scope))
    return jobs, skipped


def jobs_for_day(sid, day, **scope):
    """Strict subset. Use plan_for_day when filtering an entire catalog by available evidence."""
    jobs, skipped = plan_for_day(sid, day, **scope)
    if scope.get("ids") is not None and skipped:
        raise ValueError(f"所选接口尚未具备请求范围 {skipped}")
    return jobs
