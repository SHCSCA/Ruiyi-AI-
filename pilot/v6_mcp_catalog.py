"""One operator-initiated, metadata-only Lingxing timing catalog inspection.

Planning is local and read-only. A plan proves a gap, never quota or permission.
Only the existing database gate can charge the four fixed requests. Nothing in
this module creates a ticket or persists the catalog response.
"""
from dataclasses import dataclass
from datetime import date
import os
import re
import sys

from lx_contract import strict_loads
import v6_ad_host as host
import v6_focus as focus
import v6_focus_negative_roster as evidence
import v6_lingxing_read as wire
import v6_mcp_cooldown as gate
import v6_mcp_supplement as timing
from v6_ad_pulse import clock
from v6_lingxing_pg import bound
from v6_metrics import InvalidEvidence
from v6_read import snapshot
from v6_release import require
from v6_settings_reuse import sql as settings_read
from v6_store import canonical, digest


_ALREADY = "SELECT EXISTS (SELECT FROM lx_source.mcp_timing_supplement WHERE report_day=%s)"
_PURPOSE = "timing-read-catalog/1"
_LIMIT = 50
_KNOWN = frozenset((wire.LOG, wire.CAMPAIGN, wire.GROUP, wire.KEYWORD, wire.TARGET, wire.TERM, wire.AD_PRODUCT))
_ID = re.compile("[A-Za-z][A-Za-z0-9]*(?:_[A-Za-z0-9]+)*")
_DOMAIN = frozenset("timing daypart dayparting timeshare timesharing hourly tactic tactics strategy strategies "
                    "schedule schedules scheduling rule rules".split())
_PRIVATE = re.compile("password|passwd|secret|credential|token|cookie|authorization|session|bearer|"
                      "apikey|mcpkey|accesskey|privatekey|auth|login|account|profile|merchant|username", re.I)
_MUTATIONS = frozenset("create delete set update edit add save pause enable disable remove apply bind unbind "
                       "modify insert write batchupdate reset execute start stop cancel submit".split())


@dataclass(frozen=True)
class Plan:
    day: date
    release_id: int
    proof: str

    def summary(self):
        return dict(status="gap", day=str(self.day), release_id=self.release_id, proof=self.proof)


def plan(db):
    """Bind the SP scope and today's missing timing fields without acquiring quota."""
    with snapshot(db):
        scope = bound(db)
        ctx, day = timing._pin(db, scope)
        prior = db.execute(_ALREADY, (day,)).fetchone()
        require(prior in ((True,), (False,)) and type(prior[0]) is bool, "catalog_unavailable")
        if prior[0]:
            # The shared daily gate has already been used by the budget
            # reader. This says nothing about the availability of a catalog.
            raise InvalidEvidence("catalog_day_already_used")
        members = evidence.roster(db, ctx, scope[2], clock(db))
        if not members:
            return None
        sources = evidence._settings(db, ctx, scope[2], day)
        require(sources is not None, "catalog_unavailable")
        batch = sources[48].batch
        rows = db.execute(settings_read(db, timing._FIELDS), (batch, sorted(members))).fetchall()
        require(len(rows) == len(members) and {cid for cid, _ in rows} == members.keys()
                and all(type(present) is bool for _, present in rows), "catalog_unavailable")
        if any(present for _, present in rows):
            return None
        proof = digest(canonical([_PURPOSE, "help", {"query": "分时", "limit": _LIMIT},
                                  *scope, str(day), ctx["release_id"], ctx["manifest_sha256"],
                                  batch, sorted(members.items()), sorted(rows)]))
        return Plan(day, ctx["release_id"], proof)


def _public_id(value):
    """Only short, recognizable read identifiers, never descriptions or parameters."""
    if not isinstance(value, str) or len(value) > 64 or not _ID.fullmatch(value):
        return False
    if value in _KNOWN:
        return True
    # Permit previously unseen timing tools in snake_case and camelCase.
    parts = re.sub(r"(?<=[a-z])(?=[A-Z])", "_", value).lower().split("_")
    if (len(parts) > 12 or not all(re.fullmatch("[a-z]{1,18}|v[1-9]", p) for p in parts)
            or _PRIVATE.search("".join(parts)) or _MUTATIONS.intersection(parts) or "key" in parts):
        return False
    return bool(_DOMAIN.intersection(parts) or "day_parting" in "_".join(parts)
                or "time_sharing" in "_".join(parts))


def _summary(raw, data):
    # The help response is not an authorization statement. Even a complete
    # result means only that this particular query returned its stated total.
    require(isinstance(raw, bytes) and 0 < len(raw) <= 2**20, "catalog_unavailable")
    doc = strict_loads(raw)
    require(isinstance(doc, dict) and doc.get("success") is True and type(doc.get("code")) is int
            and doc["code"] == 1 and isinstance(data, dict) and doc.get("data") == data,
            "catalog_unavailable")
    tools = data.get("tools")
    require(type(tools) is list and len(tools) <= _LIMIT, "catalog_unavailable")
    allowed, rejected = set(), set()
    for entry in tools:
        if not isinstance(entry, dict) or not _public_id(entry.get("toolId")):
            continue
        if entry.get("toolType") == "read":
            allowed.add(entry["toolId"])
        else:
            rejected.add(entry["toolId"])
    # A conflicting entry with the same ID cannot establish read-only status.
    ids = allowed - rejected
    # Do not infer completeness from fewer than 50 results or an empty page.
    totals = [data[k] for k in ("total", "totalCount", "total_count") if k in data]
    complete = None
    if len(ids) != len(tools) or any(data.get(k) for k in ("hasMore", "has_more", "nextCursor",
                                                          "next_cursor", "nextPage", "truncated")):
        complete = False
    elif totals and all(type(n) is int and n >= len(tools) for n in totals) and len(set(totals)) == 1:
        complete = totals[0] == len(tools)
    return dict(status="observed", read_tools=sorted(ids), count=len(ids), complete=complete)


def inspect(db, gap):
    require(db.autocommit is True and isinstance(gap, Plan), "catalog_unavailable")

    def recheck():
        # Short independent PG snapshots, never held over a network call.
        host._capacity(db)
        require(plan(db) == gap, "catalog_plan_changed")

    recheck()
    with gate.catalog_ticket(gap.proof), wire.checked_requests(recheck):
        result = wire.Reader().catalog_timing()
    recheck()
    return _summary(*result)


def main(argv=None):
    args = sys.argv[1:] if argv is None else argv
    if args not in (["--plan"], ["--inspect"]):
        return 2
    try:
        focus.require_private_roster()
        focus.enable(independent=True)
        if args == ["--plan"]:
            # The host's PostgreSQL-only mode never loads the MCP credential.
            os.environ["RUIYI_FOCUS_OPENAPI"] = "relay"
        with host.host_connection("history") as db:
            gap = plan(db)
            if gap is None:
                result = dict(status="no_verified_gap")
            elif args == ["--plan"]:
                result = gap.summary()
            else:
                result = inspect(db, gap)
        print(canonical(result))
        return 0
    except Exception as exc:
        if isinstance(exc,InvalidEvidence) and str(exc)=="catalog_day_already_used":
            print(canonical(dict(status="deferred",reason="timing_observation_already_received")))
            return 0
        safe = {"mcp_rate_limited", "mcp_supplement_denied", "mcp_supplement_required",
                "catalog_plan_changed", "supplement_wait_for_publication"}
        reason = str(exc) if isinstance(exc, InvalidEvidence) and str(exc) in safe else "unavailable"
        print(canonical(dict(status="stopped", reason=reason)))
        return 3


if __name__ == "__main__":
    raise SystemExit(main())
