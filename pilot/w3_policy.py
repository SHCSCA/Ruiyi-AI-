"""Single explicit registry for new endpoints, shared with the original focus gate."""
import re

AUTH = "/api/v2/auth/"
AUDIT = "/api/v2/admin/audit/"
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
}


def registered(method, path):
    if (method, path) in ROUTES:
        return True, ROUTES[method, path]
    stem = AUDIT + "product-review/"
    if path.startswith(stem):
        key = path[len(stem):]
        if (method == "GET" and re.fullmatch("active/[A-Z0-9]{10}|[0-9a-f]{64}", key)
                or method == "POST" and re.fullmatch("[0-9a-f]{64}/(confirm|cancel)", key)):
            return True, REVIEW
    return False, None


def permits(path, query):
    if not any(registered(method,path)[0] for method in ("GET","POST","PUT")):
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
