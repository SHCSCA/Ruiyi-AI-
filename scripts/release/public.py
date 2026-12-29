"""One public pass over HTTPS. A confirmed accounting or authorization error closes the gate first."""
import csv
from datetime import datetime, timezone
from decimal import Decimal, ROUND_HALF_UP
import io
import json
from pathlib import Path
import re
from types import SimpleNamespace

import httpx

import browser
from browser import PUBLIC
from control import HostError
from outlets import check_public
from promote import ROOT, need


def connect():
    return httpx.Client(base_url=PUBLIC,headers={"Origin":PUBLIC},timeout=55,trust_env=False,
                        follow_redirects=False)


def safe_error(exc):
    import traceback
    return dict(kind=type(exc).__name__,frames=[(Path(f.filename).name,f.lineno)
                for f in traceback.extract_tb(exc.__traceback__)[-6:]])


AUTH = "/api/v2/auth/"
PROBES = ("/api/v2/admin/audit/receipts", "/api/v2/admin/rbac/users", "/admin/audit", "/admin/rbac")
FOREIGN = "/api/v2/products/parents/B999999999/core-keywords"


def now():
    return datetime.now(timezone.utc).isoformat()


def number(value):
    return None if value is None or value == "" else Decimal(str(value))


class Protected(Exception):
    pass


class Incomplete(Exception):
    """No conclusive failure; leave no success receipt."""


class AuditClient:
    """Authenticated read-only adapter. No navigation, cookies, CSRF or response data in logs."""
    base_url = PUBLIC

    def __init__(self, gate, api, ref):
        self.gate, self.api, self.reference = gate, api, ref
        self.outputs = []
        self.versions = 0
        self.received = False

    def get(self, url, params=None, follow_redirects=False, timeout=40):
        paths = ("auth/me", "operations/context", "overview/trend", "daily/summary", "matrix")
        need(not follow_redirects and url in {PUBLIC+"/api/v2/"+p for p in paths}, "audit request")
        path = url.removeprefix(PUBLIC)
        self.received = False
        self.gate.step = "audit "+path+(" CSV" if (params or {}).get("export") else "")
        r = self.api.get(url, params=params or {}, max_redirects=0, timeout=timeout*1000)
        try:
            self.gate.status(path, r.status, r.headers, 200, scope="audit")
            data = SimpleNamespace(content=r.body(), headers=r.headers, status_code=r.status,
                                   url=r.url, history=[])
        finally:
            r.dispose()
        self.received = True
        if "application/json" in data.headers.get("content-type", "") and path != AUTH+"me":
            # A promotion in flight is distinct from a mismatch inside a pinned version.
            observed = json.loads(data.content, parse_float=Decimal).get("release_id")
            if observed is not None and observed != self.reference["head"]["release_id"]:
                self.gate.issue("version_drift", response_release=observed, path=path)
                raise Incomplete()
        if path == "/api/v2/overview/trend" and params:
            target=("2026-11-01","2026-11-30") if self.gate.control.cfg.get("november") else ("2026-12-01","2026-12-28")
            if (params["start_date"],params["end_date"])==target:
                self.latest = json.loads(data.content, parse_float=Decimal)["summary"]
        self.versions += 1
        if path == "/api/v2/matrix" and params and params.get("view") == "parent":
            self.traffic(params, data.content)
        return data

    def traffic(self, params, raw):
        # W8 visit comparison, reusing the public parent JSON and CSV reads. Never
        # add a fourth download or treat aligned missing receipts as observed rows.
        spec = next(i for i in self.reference["ranges"] if (i["start"],i["end"]) ==
                    (params["start_date"], params["end_date"]))
        if params.get("export"):
            src = csv.DictReader(io.StringIO(raw.decode("utf-8-sig"), newline=""), strict=True)
            rows = [(r["父 ASIN"], [number(r["Sessions"]), number(r["Page Views"])])
                    for r in src if not r["子 ASIN"]]
        else:
            src = json.loads(raw, parse_float=Decimal)["items"]
            rows = [(r["parent_asin"], [number(r["metrics"]["sessions"]), number(r["metrics"]["page_views"])])
                    for r in src]
        expected = spec["traffic"]
        if len(rows) != len(expected) or set(dict(rows)) != set(expected):
            self.gate.protect("parent_traffic_membership", period=spec["label"])
        pairs = [(a,b) for p, values in rows for a,b in zip(values, expected[p], strict=True)]
        item = dict(label=spec["label"], kind="csv" if params.get("export") else "matrix",
                    unequal=sum(a != b for a,b in pairs), both_missing=sum(a is None and b is None for a,b in pairs))
        self.outputs.append(item)
        if item["unequal"]:
            self.gate.protect("parent_traffic_mismatch", **item)


class PublicGate:
    def __init__(self, control):
        self.control = control
        self.version = control.p.tag
        self.out = control.out/"public-live"
        self.step = "public_gate"
        self.roles = {}
        self.audit_started = False
        self.failed_safe = None
        self.result = dict(passed=False, version=self.version, started=now(), roles=self.roles, failures=[],
                           protected=False, reconciled=False, ui_passed=False)

    def issue(self, reason, **details):
        event = dict(step=self.step, reason=reason, **details)
        self.result["failures"].append(event)
        self.control.log(dict(event="public_issue", **event))

    def fault(self, error):
        details = safe_error(error)
        if isinstance(error, HostError):
            details.update(host=error.info)
        match = re.search(r"net::ERR_[A-Z_]+", str(error))
        if match:
            details.update(network=match[0])
        self.issue("verification_incomplete", **details)

    def protect(self, reason, **evidence):
        # Fail safe before writing evidence. Never wait for git, a second login or a second audit.
        if self.failed_safe is None:
            self.failed_safe = dict(step=self.step, reason=reason, evidence=evidence, at=now())
            self.result["safety_response"] = self.failed_safe
            try:
                result = self.control.host("protect")
                self.failed_safe["confirmation"] = result
                self.result["protected"] = True
            except Exception as exc:
                self.failed_safe["protection_error"] = safe_error(exc)
            self.issue("confirmed_service_failure", details=self.failed_safe)
        raise Protected()

    def status(self, path, code, headers, expected, scope):
        tag = headers.get("x-ruiyi-release")
        if code != expected:
            if code in (408,409,425,429,502,504):
                self.issue("http_inconclusive", path=path, code=code, expected=expected)
                raise RuntimeError("timeout, version change, or throttling")
            confirmed = (expected == 403 and 200 <= code < 300 or
                         expected == 401 and 200 <= code < 300 or
                         expected == 200 and code in (401,403) or
                         scope in ("login","logout") and code >= 400)
            if tag == self.version and confirmed:
                self.protect(scope+"_status", path=path, received=code, expected=expected)
            self.issue("unexpected_http", path=path, code=code, expected=expected, tag_verified=tag == self.version)
            raise RuntimeError("HTTP response from unconfirmed release")
        if tag != self.version:
            self.issue("release_header_mismatch", path=path, code=code)
            raise RuntimeError("unconfirmed release")

    def bundle(self, client, response):
        paths = re.findall(r'(?:src|href)="(/w3-assets/assets/[\w.-]+-[a-f0-9]{16}\.(?:js|css))"', response.text)
        need({Path(v).suffix for v in paths} == {".js",".css"}, "entry assets")
        summary = {}
        for asset in dict.fromkeys(paths):
            self.step = "admin.entry_asset"
            r = client.get(asset, headers={"Accept-Encoding":"gzip"})
            same = (ROOT/"pilot/frontend/dist/assets"/Path(asset).name).read_bytes() == r.content
            cache = r.headers.get("cache-control", "")
            ok = (r.status_code == 200 and r.headers.get("x-ruiyi-release") == self.version and same
                  and "max-age=31536000" in cache and "immutable" in cache and r.headers.get("content-encoding") == "gzip")
            summary[Path(asset).name] = dict(http=r.status_code, identical=same, passed=ok)
            if not ok:
                self.issue("static_asset", asset=Path(asset).name, http=r.status_code, identical=same)
        return summary

    def role(self, name, password):
        role = name
        self.step = name+".login"
        result = self.roles[name] = dict(checks={})
        with connect() as client:
            reply = client.post(AUTH+"login", json=dict(username=name,password=password))
            result["login"] = reply.status_code
            self.status(AUTH+"login", reply.status_code, reply.headers, 200, "login")
            who = reply.json()
            user = who.get("user") or {}
            if (user.get("username"), user.get("role")) != (name, role):
                self.protect("login_identity", expected_role=role)
            if not (who.get("csrf_token") and any(
                    c.secure and c.name == "ruiyi_w3_hosted" for c in client.cookies.jar)):
                self.protect("invalid_session_protection")
            client.headers["X-CSRF-Token"] = who["csrf_token"]
            try:
                for path in ("/workbench-next", AUTH+"me", "/api/v2/operations/context", *PROBES, FOREIGN):
                    self.step = name+" "+path
                    expected = 403 if path == FOREIGN or (role == "operator" and path in PROBES) else 200
                    page = client.get(path)
                    result["checks"][path] = page.status_code
                    self.status(path, page.status_code, page.headers, expected, "permission")
                    if path == AUTH+"me":
                        identity = page.json()["user"]
                        if (identity["username"], identity["role"]) != (name,role):
                            self.protect("session_identity", expected_role=role)
                    if path == "/workbench-next" and role == "admin":
                        try:
                            result["assets"] = self.bundle(client, page)
                        except Exception as exc:
                            self.fault(exc)
            finally:
                if self.failed_safe is None:
                    previous = self.step
                    self.step = name+".logout"
                    response = client.post(AUTH+"logout")
                    result["logout"] = response.status_code
                    self.status(AUTH+"logout", response.status_code, response.headers, 200, "logout")
                    me = client.get(AUTH+"me")
                    result["after_logout"] = me.status_code
                    self.status(AUTH+"me", me.status_code, me.headers, 401, "session_revocation")
                    self.step = previous
        self.control.log(dict(event="public_role", role=role, login=result["login"], logout=result["logout"],
                 verified=len(result["checks"])))

    def save(self, name, data):
        with (self.out/name).open("x",encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)

    def audit(self, context, snapshot):
        self.step = "four-outlet-reference"
        need(not self.audit_started, "one reconciliation only")
        self.audit_started = True
        self.save("public-reconcile-once.json",dict(version=self.version,release=snapshot,at=now()))
        ref = self.reference
        if ref["head"]["release_id"]!=snapshot or ref["unclosed_gap_days"]:
            self.issue("publication_changed_before_audit", observed=snapshot)
            raise Incomplete()
        signed = AuditClient(self,context.request,ref)
        try:
            report = check_public(signed,ref)
        except RuntimeError as exc:
            reason = str(exc)
            if reason.startswith("reconciliation: ") and not reason.endswith("public head changed"):
                self.protect("outlet_contract",check=reason[:95])
            raise
        except (KeyError,json.JSONDecodeError,csv.Error,ArithmeticError,UnicodeDecodeError) as exc:
            if signed.received:
                self.protect("invalid_outlet_payload",kind=type(exc).__name__)
            raise
        report.update(traffic=ref["traffic"],public_traffic=signed.outputs,version=self.version,
                      version_checks=signed.versions)
        ranges = len(ref["ranges"])
        passed = (report["ok"] and report["unequal_cells"]==0 and report["csv_count"]==3*ranges
                  and len(report["ranges"])==ranges and len(signed.outputs)==2*ranges
                  and all(row["unequal"]==0 for row in signed.outputs))
        evidence = dict(ok=passed,release=snapshot,day=ref["as_of"],unequal_cells=report["unequal_cells"],
                        catalog_id=ref["head"]["catalog_id"],source=ref["head"]["source_release_id"],
                        csv_count=report["csv_count"],ranges=ranges,traffic=ref["traffic"],versions=signed.versions)
        self.result["audit"] = evidence
        try:
            if not passed:
                self.protect("outlet_difference",**evidence)
            november=self.control.cfg.get("november")
            if self.control.cfg["december"] or november:
                expected = self.control.p.read("alignment.json")
                delta = {}
                actual = {}
                metrics=[("sales","amount"),("units","volume"),("spend","spend"),("ad_sales","ad_sales_amount")]
                if november:
                    metrics.append(("orders","order_items"))
                for k,src in metrics:
                    value = number(signed.latest[k])
                    if k not in ("units","orders"):
                        # The independent period control reports cents. Four-outlet checks above retain full precision.
                        value = value.quantize(Decimal(".01"),rounding=ROUND_HALF_UP)
                    actual[k] = format(value,"f")
                    delta[k] = format(value-number(expected["lingxing"][src]),"f")
                label="november" if november else "december"
                report[label] = evidence[label] = dict(
                    date_range=["2026-11-01","2026-11-30"] if november else ["2026-12-01","2026-12-28"],
                    source="Lingxing OpenAPI product performance",
                    source_totals=expected["lingxing"], public_totals=actual, public_minus_source=delta)
                if expected["release_id"]!=evidence["source"] or any(Decimal(v) for v in delta.values()):
                    self.protect("alignment_difference",**evidence[label])
        finally:
            self.save("public-reconciliation.json", report)
        self.result["reconciled"] = True
        self.control.log(dict(event="public_reconciliation",**evidence))
        return ref["head"]["ad_cutoff"]

    def read_reference(self):
        try:
            ref = self.control.host("reference")
        except HostError as exc:
            reason = exc.info.get("hint","")
            if reason.startswith("reconciliation: ") and not reason.endswith(("unpublished period",
                    "source publication and W5 differ","unexpected auditor identity","dedicated idle connection required")):
                self.protect("source_verification",check=reason)
            raise
        if not all(v["ok"] and v["unequal_cells"]==0 for v in ref["source_checks"].values()):
            self.protect("projected_source_mismatch",checks=ref["source_checks"])
        need(ref["source_checks"] and ref["unclosed_gap_days"]==0,"unclosed calendar")
        return ref

    def browser(self, password):
        self.step = "shc"
        result = browser.run(PUBLIC,self.out,"shc",password,version=self.version,audit=self.audit)
        self.result["ui_passed"] = result["passed"]
        if self.failed_safe:
            raise Protected()
        if result.get("identity_ok") is False:
            self.protect("shc_identity")
        for step, status in result["http"].items():
            expected = 401 if step=="signed_out" else 200
            code = status["status"]
            if code==expected or not status["tag_ok"] or code in (408,409,425,429,502,504):
                continue
            if code in (401,403) or step=="signed_out" and 200<=code<300 or step in ("login","logout") and code>=400:
                self.protect("shc_response",endpoint=step,expected=expected,received=code)
        if not result["passed"]:
            self.issue("browser_incomplete",errors=result["errors"],blocked=result["blocked"],
                       screenshots=len(result["screens"]))

    def run(self, accounts):
        need(all(accounts.get(k) for k in ("admin","operator","shc")), "missing account")
        meta = self.control.p.read("release-info.json")
        state = self.control.host("state")
        need(state["tag"]==self.version and state["gate"]=="writable" and state["https"] and state["socket"],
             "unexpected public lane")
        if self.control.cfg["december"] or self.control.cfg.get("november"):
            self.control.p.read("alignment.json")
        self.out.mkdir(parents=True,exist_ok=True)
        with self.control.pinned():
            self.save("public-once.json",dict(version=self.version,commit=meta["commit"],started=now()))
            try:
                self.reference = self.read_reference()
                for name in ("admin","operator"):
                    try:
                        self.role(name,accounts[name])
                    except Protected:
                        raise
                    except Exception as exc:
                        self.fault(exc)
                self.browser(accounts["shc"])
            except Protected:
                pass
            except Exception as exc:
                self.fault(exc)
            finally:
                self.result["finished"] = now()
                self.result["passed"] = bool(self.result["reconciled"] and self.result["ui_passed"] and
                        not self.failed_safe and not self.result["failures"] and
                        all(self.roles.get(k,{}).get("after_logout")==401 for k in ("operator","admin")))
                self.save("public-result.json",self.result)
                self.control.log(dict(event="public_summary",passed=self.result["passed"],
                    protected=self.result["protected"],audited=self.result["reconciled"],
                    browser=self.result["ui_passed"]))
        return self.result
