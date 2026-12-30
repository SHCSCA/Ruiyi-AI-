"""Single explicit registry for new endpoints, shared with the original focus gate."""
import re

AUTH = "/api/v2/auth/"
AUDIT = "/api/v2/admin/audit/"
RBAC = "/api/v2/admin/rbac/"
MANAGE = "rbac:manage"
READ = "audit:read"
REVIEW = "audit:recheck"
CONFIG = "model:config"
SUPPLEMENT = "audit:supplement"
ROUTES = {
    ("POST", AUTH+"login"): None,
    ("GET", AUTH+"me"): None,
    ("POST", AUTH+"logout"): None,
    ("PUT", AUTH+"password"): None,
    ("GET", AUDIT+"receipts"): READ,
    ("GET", AUDIT+"capacity"): READ,
    ("POST", AUDIT+"supplement"): SUPPLEMENT,
    ("GET", AUDIT+"reviews"): READ,
    ("POST", AUDIT+"product-review"): REVIEW,
    ("GET", AUDIT+"evidence"): READ,
    ("GET", AUDIT+"evidence/groups"): READ,
    ("GET", AUDIT+"evidence/reports"): READ,
    ("GET", AUDIT+"evidence/snapshots"): READ,
    ("POST", AUDIT+"evidence/excel"): READ,
    ("GET", AUDIT+"settings"): CONFIG,
    ("PUT", AUDIT+"settings"): CONFIG,
    ("POST", AUDIT+"settings/check"): CONFIG,
    ("GET", RBAC+"parents"): MANAGE,
    ("POST", RBAC+"users/preview"): MANAGE,
    ("GET", RBAC+"audit-logs"): MANAGE,
    **{(method,RBAC+section):MANAGE for method in ("GET","POST","PUT")
       for section in ("users","roles")},
}


def registered(method, path):
    if (method, path) in ROUTES:
        return True, ROUTES[method, path]
    if path.startswith(RBAC):
        key=path[len(RBAC):]
        user=r"users/[a-z0-9][a-z0-9_.-]{2,63}"
        if (method in {"PUT","DELETE"} and re.fullmatch(user+r"|roles/[a-z][a-z0-9_]{1,31}",key)
            or method=="PUT" and re.fullmatch(user+"/scope",key)
            or method=="POST" and re.fullmatch(user+"/reset-password",key)):
            return True,MANAGE
        return False,MANAGE
    stem = AUDIT + "product-review/"
    if path.startswith(stem):
        key = path[len(stem):]
        if (method == "GET" and re.fullmatch("active/[A-Z0-9]{10}|[0-9a-f]{64}", key)
                or method == "POST" and re.fullmatch("[0-9a-f]{64}/(confirm|cancel)", key)):
            return True, REVIEW
    return False, None


def permits(path, query):
    if path.startswith("/api/v2/admin/alerts/"):
        from m1_policy import accepts
        return accepts(path,query)
    if not any(registered(method,path)[0] for method in ("GET","POST","PUT","DELETE")):
        return False
    if path.startswith((AUTH, AUDIT+"product-review", AUDIT+"settings")):
        return not query
    return len(query) == len(query.multi_items())


def legacy_code(method, path, query):
    if path.startswith("/api/v2/product-review"):
        return REVIEW
    if path == "/api/v2/ads/timing-supplement":
        return SUPPLEMENT
    if path.startswith(("/api/v2/sync", "/api/v2/audit")):
        return READ
    if path == "/api/v1/ads/parent-categories":
        return "category:write"
    if method == "PATCH" and path.endswith("/profile"):
        return "profile:write"
    if "export" in query or path.endswith("/export"):
        return "export:csv"
    if "terms" in path:
        return "terms:read" if method=="GET" else "terms:tag"
    if "ads" in path:
        return "ads:read"
    if "asin" in path or "products" in path:
        return "matrix:read"
    return "overview:read"
