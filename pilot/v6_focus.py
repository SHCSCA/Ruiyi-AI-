"""Business scope of the GOTONOVO-US pilot. Only published parent + child pairs.

Seed validated against release 564 for 2025-12-16..2026-12-15 and the next
intraday snapshot. Unknown additions stay out until their membership is checked.
Collectors and archive maintenance have no implicit business-view authority.
"""
import os
import json
import hashlib
import stat
from pathlib import Path
import re
from types import MappingProxyType
from typing import NamedTuple

from fastapi import HTTPException


SCOPE="four-parents-v1"
_EXAMPLE=MappingProxyType({
    "B0QA000018": frozenset((
        "B0QA000014", "B0QA000015", "B0QA000016", "B0QA000019", "B0QA000020", "B0QA000022", "B0QA000023", "B0QA000025")),
    "B0QA000032": frozenset((
        "B0QA000002", "B0QA000003", "B0QA000004", "B0QA000007", "B0QA000008", "B0QA000009", "B0QA000010", "B0QA000011", "B0QA000021", "B0QA000024")),
    "B0QA000031": frozenset((
        "B0QA000005", "B0QA000006", "B0QA000012")),
    "B0QA000029": frozenset((
        "B0QA000001", "B0QA000013", "B0QA000017", "B0QA000026", "B0QA000027", "B0QA000028", "B0QA000030")),
})

# The public repository contains synthetic offline fixtures. Install only the
# approved, immutable roster beside this module on a bound runtime. The release
# manifest binds these same identities independently via data_scope().
_ROSTER_DIGEST="b2a7550fcf979219f4c7e306e5be40d7df9b406aff3a0699031ec8307a5c33d8"


def _unique_pairs(pairs):
    value=dict(pairs)
    if len(value)!=len(pairs):
        raise RuntimeError("invalid_pilot_membership")
    return value


def _members_file(path):
    if path.is_symlink():
        raise RuntimeError("invalid_pilot_membership")
    if not path.exists():
        return _EXAMPLE
    if not path.is_file() or path.resolve()!=path.absolute():
        raise RuntimeError("invalid_pilot_membership")
    try:
        flags=os.O_RDONLY|getattr(os,"O_NOFOLLOW",0)|getattr(os,"O_NONBLOCK",0)|getattr(os,"O_BINARY",0)
        with os.fdopen(os.open(path,flags),"rb") as stream:
            info=os.fstat(stream.fileno())
            if (not stat.S_ISREG(info.st_mode) or not 0<info.st_size<=4096 or
                    os.name=="posix" and (info.st_uid not in (0,os.geteuid()) or stat.S_IMODE(info.st_mode) & ~0o640)):
                raise RuntimeError("invalid_pilot_membership")
            raw=stream.read(4097)
        if len(raw)!=info.st_size:
            raise RuntimeError("invalid_pilot_membership")
        value=json.loads(raw.decode("utf8"),object_pairs_hook=_unique_pairs)
    except (OSError,ValueError,RecursionError):
        raise RuntimeError("invalid_pilot_membership") from None
    # Validate against the actual roster, never a caller-controlled allowlist.
    fingerprint=json.dumps(value,sort_keys=True,separators=(",",":"))
    if hashlib.sha256(fingerprint.encode()).hexdigest()!=_ROSTER_DIGEST:
        raise RuntimeError("invalid_pilot_membership")
    return MappingProxyType({p:frozenset(items) for p,items in value.items()})


def _roster(*,required=False):
    source=Path(__file__).with_name("v6_focus_members.private.json")
    # The systemd OpenAPI job imports CHILDREN before host_connection sets
    # the deployment marker. Its own mode already requires a real roster.
    selected=_members_file(source)
    if required or os.environ.get("RUIYI_V6_DEPLOYMENT") or os.environ.get("RUIYI_FOCUS_OPENAPI"):
        if selected is _EXAMPLE:
            selected=_members_file(source.parent/"data"/"deployment"/source.name)
        if selected is _EXAMPLE:
            raise RuntimeError("missing_pilot_membership")
    return selected


def require_private_roster():
    # Other modules import PAIRS or CHILDREN by value. Never swap a cached
    # example for a live roster in-process, even if a file appeared later.
    if PAIRS is _EXAMPLE or _roster(required=True)!=PAIRS:
        raise RuntimeError("missing_pilot_membership")


PAIRS=_roster()
PARENTS=frozenset(PAIRS)
CHILDREN=frozenset().union(*PAIRS.values())
if (len(CHILDREN)!=28 or sum(map(len,PAIRS.values()))!=len(CHILDREN)
    or len(PARENTS)!=4 or PARENTS & CHILDREN
    or not all(re.fullmatch(r"[A-Z0-9]{10}",a) for a in PARENTS|CHILDREN)):
    raise RuntimeError("invalid_pilot_membership")


def active():
    return os.environ.get("RUIYI_V6_BUSINESS_SCOPE")==SCOPE


def enable(*,independent=False):
    os.environ["RUIYI_V6_BUSINESS_SCOPE"]=SCOPE
    if independent:
        os.environ["RUIYI_V6_FOCUS_RELEASE"]="1"


def independent():
    return active() and os.environ.get("RUIYI_V6_FOCUS_RELEASE")=="1"


def hosted_publication(db):
    """Is a separate pilot manifest present on this single-store test host?"""
    if db.execute("SELECT to_regclass('v6.focus_manifest') IS NOT NULL").fetchone()!=(True,):
        return False
    row=db.execute("""SELECT EXISTS(SELECT FROM v6.focus_manifest
                         WHERE lower(store_id)='gotonovo-us')""").fetchone()
    if row not in ((False,),(True,)):
        raise ValueError("invalid_product_lane")
    return row[0]


MIN_RELEASE=1_000_000_001
MAX_RELEASE=1_999_999_999


def data_scope(sid):
    from v6_store import canonical,digest
    if type(sid) is not int or sid<=0:
        raise ValueError("invalid_focus_store")
    return digest(canonical(["product-pilot/1",SCOPE,sid,
                             [[p,sorted(PAIRS[p])] for p in sorted(PAIRS)]]))


class ProductTables(NamedTuple):
    days: str
    facts: str
    batches: str

    @property
    def day_facts(self):
        """Bind a single immutable product day before joining a campaign or ASIN."""
        if self.facts=="v6.dwd_product_performance_daily":
            return self.facts
        return """LATERAL (SELECT * FROM v6.focus_product_daily f
                   WHERE f.store_id=r.store_id AND f.scope_id=r.scope_id
                     AND f.batch_id=r.batch_id AND f.report_date=r.report_date OFFSET 0)"""


_FOCUSED=ProductTables("v6.focus_release_day","v6.focus_product_daily","v6.focus_batch")
_ARCHIVE=ProductTables("v6.sys_release_day","v6.dwd_product_performance_daily","v6.sys_batch")


def tables(ctx):
    return _FOCUSED if ctx.get("release_kind")=="focus" else _ARCHIVE


def product_endpoints(ctx):
    from v6_metrics import PERFORMANCE
    return ([PERFORMANCE,"query_product_performance_asin_lists"]
            if ctx.get("release_kind")=="focus" else [PERFORMANCE])


def product_test(ctx,alias):
    if not re.fullmatch(r"[A-Za-z_][A-Za-z_0-9]*",alias):
        raise ValueError("invalid_focus_alias")
    original=product_endpoints(ctx)[0]
    if ctx.get("release_kind")=="focus":
        return (f"(({alias}.endpoint='{original}' AND {alias}.source_kind IN ('response','extracted','lingxing_openapi'))"
                f" OR ({alias}.endpoint='query_product_performance_asin_lists'"
                f" AND {alias}.source_kind='lingxing_mcp'))")
    return f"{alias}.endpoint='{original}'"


def members(parent):
    return PAIRS.get(parent,frozenset())


def allowed(parent=None,child=None):
    return ((not parent or parent in PARENTS) and
            (not child or child in (members(parent) if parent else CHILDREN)))


def require_scope(parent=None,child=None,*,required=False):
    if active() and (required and not (parent or child) or not allowed(parent,child)):
        raise HTTPException(403,"仅开放试点父体和已核验的子体。")


def SQL_FOCUS(alias):
    """Fixed constants only. Require the actual day pair on the fact alias."""
    if not re.fullmatch(r'[a-zA-Z_][a-zA-Z0-9_]*',alias):
        raise ValueError("invalid_focus_alias")
    if not active():
        return "TRUE"
    clauses=[]
    for parent,children in PAIRS.items():
        ids=",".join("'"+s+"'" for s in sorted(children))
        clauses.append(f"({alias}.parent_asin='{parent}' AND {alias}.child_asin IN ({ids}))")
    return "("+" OR ".join(clauses)+")"


def public_config(ctx=None):
    data=dict(enabled=True,label="四父体试点",parents=list(PAIRS),children=sorted(CHILDREN),
              pairs={parent:sorted(children) for parent,children in PAIRS.items()})
    if ctx and ctx.get("release_kind")=="focus":
        data.update(release_kind="focus",scope_id=ctx["scope_id"])
    return data


_V1 = frozenset({
    "stores", "user/preferences/columns", "ads/parent-matrix", "ads/parent-categories",
    "overview/summary-cards", "overview/trend", "overview/today", "overview/category-contribution",
    "overview/parent-contribution", "overview/action-center", "daily/period-logs", "daily/snapshot",
    "daily/export", "daily/anomalies", "ai/mcp-chat/capabilities",
})
_V2 = frozenset({"products","metrics","sync"})
_PRODUCT_APIS = frozenset({"ads/campaigns","ads/groups","ads/product-terms","ads/product-performance-evidence"})
_GROUP_APIS = frozenset({"ads/execution-evidence","ads/mcp-terms","ads/group","ads/timeline",
                        "ads/terms","ads/term-days","ads/negatives"})
REVIEW_ACTIVE_PATH = "/api/v2/product-review/active/"


def reviewable_asin(asin):
    """An active-job lookup accepts one exact, authorized product identifier."""
    return independent() and isinstance(asin,str) and (asin in PARENTS or asin in CHILDREN)


def permits(path,params):
    """API allowlist applies to preview users at every privilege level.

    Group endpoints must additionally prove daily ownership using PostgreSQL
    before retrieving the requested evidence. Legacy store-wide downloads,
    raw comparisons, sync actions and unscoped reports are never forwarded.
    """
    if not active():
        return True
    if path.startswith("/api/v2/alerts/"):
        from m1_policy import accepts
        return independent() and accepts(path,params)
    if path.startswith(("/api/v2/auth/", "/api/v2/admin/")):
        from w3_policy import permits as registered
        return independent() and registered(path, params)
    if independent() and path.startswith("/api/v2/"):
        from w4_access import required
        if required("GET",path) or required("PUT",path) or required("POST",path):
            return len(params.multi_items())==len(params)
    if path.startswith(REVIEW_ACTIVE_PATH):
        return not params and reviewable_asin(path[len(REVIEW_ACTIVE_PATH):])
    path=path.rstrip("/")
    if path in {"/workbench/review/ads","/search-terms","/sample-search-terms.csv","/sample.csv"}:
        return False
    if not path.startswith("/api/"):
        return True
    if path in {"/api/v1/auth/session","/api/v1/auth/token","/api/v1/auth/logout","/api/v1/auth/me"}:
        return True
    if independent() and "release_id" in params:
        number=params["release_id"]
        if (len(params.getlist("release_id"))!=1 or not re.fullmatch("[0-9]{10}",number)
                or not MIN_RELEASE<=int(number)<=MAX_RELEASE):
            return False
    if any(len(params.getlist(k))!=1 for k in
           ("parent_asin","child_asin","campaign_id","group_id","ad_group_id","family_key","ad_type")
           if k in params):
        return False
    parent=(params.get("parent_asin") or "").upper()
    child=(params.get("child_asin") or "").upper()
    if parent=="ALL" and path.startswith(("/api/v1/overview/","/api/v1/daily/")):
        parent=""
    if not allowed(parent,child):
        return False
    if "family_key" in params:
        if params["family_key"] not in {"parent:"+p for p in PARENTS}:
            return False
    if path.startswith("/api/v1/"):
        key=path[8:]
        match=re.fullmatch(r"asins/([A-Za-z0-9]{10})/(detail|profile|refresh-ranks)",key)
        if match:
            return match[1].upper() in CHILDREN and (not child or match[1].upper()==child)
        return key in _V1
    if path.startswith("/api/v2/"):
        key=path[8:]
        if key=="sync/reviews":
            return (independent() and {"store_id","release_id"}<=set(params)<={"store_id","release_id","run_day","report_date"}
                    and not {"run_day","report_date"}<=set(params)
                    and len(params.multi_items())==len(params) and params["store_id"].lower()=="gotonovo-us"
                    and all(re.fullmatch("[0-9]{4}-[0-9]{2}-[0-9]{2}",params[k])
                            for k in ("run_day","report_date") if k in params))
        if key in ("sync/product-reviews","sync/product-traffic"):
            keys={"store_id","release_id","child_asin","start_date","end_date"}
            permitted=keys|{"report_date"} if key=="sync/product-reviews" else keys
            return (independent() and keys<=set(params)<=permitted and
                    len(params.multi_items())==len(params) and params["store_id"].lower()=="gotonovo-us"
                    and params["child_asin"] in CHILDREN and
                    all(re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}",params[k])
                        for k in ("start_date","end_date","report_date") if k in params))
        if key=="ads/timing-strategy":
            fields={"store_id","release_id","observed_day","template_key","campaign_id"}
            return (independent() and set(params)==fields and len(params.multi_items())==len(fields)
                    and params["store_id"].lower()=="gotonovo-us"
                    and re.fullmatch("[a-f0-9]{64}",params["template_key"])
                    and re.fullmatch("[0-9]{4}-[0-9]{2}-[0-9]{2}",params["observed_day"])
                    and bool(re.fullmatch("[1-9][0-9]{0,30}",params["campaign_id"])))
        if key=="ads/timing-budget-log":
            # The endpoint replays the witnessed template and proves each
            # whole campaign again on every day before reading its operations.
            fields={"store_id","release_id","observed_day","template_key","start_date","end_date","campaign_ids"}
            if not (independent() and set(params)==fields and len(params.multi_items())==len(fields)
                    and params["store_id"].lower()=="gotonovo-us"
                    and re.fullmatch("[a-f0-9]{64}",params["template_key"])
                    and all(re.fullmatch("[0-9]{4}-[0-9]{2}-[0-9]{2}",params[k])
                            for k in ("observed_day","start_date","end_date"))):
                return False
            ids=params["campaign_ids"].split(",")
            return (1<=len(ids)<=20 and ids==sorted(set(ids)) and
                    all(re.fullmatch("[1-9][0-9]{0,30}",cid) for cid in ids))
        if key=="ads/timing-roster":
            return (independent() and {"store_id","release_id"}<=set(params)<={"store_id","release_id","observed_day","before_day"}
                    and not {"observed_day","before_day"}<=set(params)
                    and len(params.multi_items())==len(params) and params["store_id"].lower()=="gotonovo-us"
                    and all(re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}",params[k])
                            for k in ("observed_day","before_day") if k in params))
        if key=="ads/timing-supplement":
            return (independent() and set(params)=={"store_id","release_id"}
                    and params["store_id"]=="GOTONOVO-US" and len(params.multi_items())==2)
        if key=="sync/receipts":
            return (independent() and set(params)=={"store_id","release_id"} and
                    len(params.multi_items())==2 and params["store_id"].lower()=="gotonovo-us")
        if re.fullmatch(r"product-review(?:/[0-9a-f]{64}(?:/(?:confirm|cancel))?)?",key):
            return independent() and not params
        if key in ("products/channels","products/coverage"):
            return independent() and bool(parent or child)
        if key in ("ads/focus-group-hours","ads/focus-group-observations"):
            return (independent() and bool(parent or child) and params.get("ad_type")=="SP"
                    and all(params.get(k) for k in ("store_id","release_id","campaign_id","ad_group_id",
                                                    "profile_id","start_date","end_date"))
                    and params["start_date"]==params["end_date"] and "group_id" not in params
                    and len(params)==len(params.multi_items()))
        if key=="ads/focus-target-days":
            return (independent() and bool(parent or child) and params.get("ad_type")=="SP"
                    and all(params.get(k) for k in ("campaign_id","ad_group_id","target_id","settings_evidence_id"))
                    and params.get("kind") in ("keyword","target") and "group_id" not in params)
        if key=="ads/focus-settings":
            return (independent() and bool(parent or child) and params.get("ad_type")=="SP"
                    and bool(params.get("campaign_id")) and "group_id" not in params)
        if key=="ads/campaign-budget-days":
            return (independent() and bool(parent or child) and params.get("ad_type")=="SP"
                    and all(params.get(k) for k in ("store_id","release_id","campaign_id","profile_id",
                                                    "start_date","end_date","window","page"))
                    and not ({"group_id","ad_group_id"} & set(params))
                    and len(params)==len(params.multi_items()))
        if key in _PRODUCT_APIS:
            return bool(parent or child) and params.get("ad_type","SP") in ("ALL","SP")
        if key=="ads/negative-days":
            return (independent() and params.get("ad_type")=="SP" and "group_id" not in params
                    and all(params.get(k) for k in ("store_id","release_id","campaign_id","ad_group_id","profile_id")))
        if key in _GROUP_APIS:
            return bool(params.get("ad_type")=="SP" and params.get("campaign_id")
                        and (params.get("group_id") or params.get("ad_group_id")))
        return key in _V2
    return False


class BusinessScope:
    def __init__(self,app):
        self.app=app

    async def __call__(self,scope,receive,send):
        if scope["type"]=="http" and active():
            from starlette.datastructures import QueryParams
            from starlette.responses import JSONResponse
            if not permits(scope["path"],QueryParams(scope.get("query_string",b""))):
                # The strict allowlist can run outside authentication. Audit the rejection
                # in exactly one independent transaction even when no handler is called.
                state=scope.setdefault("state",{})
                if (independent() and getattr(getattr(scope.get("app"),"state",None),"w3_enabled",False)
                        and not state.get("gateway_active")):
                    from starlette.requests import Request
                    from w3_auth import authentication
                    state["focus_denied"]=True
                    reply=await authentication(Request(scope),None)
                    return await reply(scope,receive,send)
                detail={"detail":"当前仅开放四个试点父体及其已核验的子体。"}
                if scope["path"].startswith("/api/v2/admin/"):
                    from w3_policy import registered
                    code=registered(scope["method"],scope["path"])[1] or "audit:read"
                    detail=dict(detail="该管理接口或查询条件未获授权。",permission=code,missing_permission=code)
                reply=JSONResponse(detail,
                                   status_code=403,headers={"Cache-Control":"no-store"})
                return await reply(scope,receive,send)
        return await self.app(scope,receive,send)
