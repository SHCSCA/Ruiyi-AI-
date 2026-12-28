"""One operator-authorized timing-template observation. No timer, retries or fallback."""
from dataclasses import dataclass
from datetime import date
import os
import sys

import v6_ad_host as host
import v6_focus as focus
import v6_focus_negative_roster as evidence
import v6_lingxing_read as wire
import v6_mcp_cooldown as gate
from v6_ad_pulse import clock
from v6_context import current
from v6_lingxing_pg import bound
from v6_metrics import InvalidEvidence, PT
from v6_pc_capture import _LOCK
from v6_read import snapshot
from v6_release import require
from v6_settings_reuse import sql as settings_read
from v6_store import canonical, digest


@dataclass(frozen=True)
class Gap:
    scope: tuple
    day: date
    release: int
    proof: str
    campaigns: frozenset

    def summary(self):
        # The proof contains no credential and cannot authorize a call by itself.
        return dict(status="gap",day=str(self.day),release_id=self.release,proof=self.proof,
                    campaigns=len(self.campaigns),kind="timing_templates")


_ALREADY="""SELECT EXISTS (
    SELECT FROM lx_source.ad_capture
    WHERE store_id=%s AND sid=%s AND profile_id=%s AND tool_id='ad_campaign_report'
      AND first_day=%s AND last_day=%s AND filters->'ads_strategy'='["TimingTactics"]'::jsonb
      AND status IN ('checked','empty')
)"""
_FIELDS="""SELECT raw_payload->>'campaign_id',
    raw_payload ?| ARRAY['applied_templates','appliedTemplates','timing_base_value','timingBaseValue']
    FROM v6.ods_record WHERE batch_id=%s AND raw_payload->>'campaign_id'=ANY(%s::text[])"""


def _pin(db,scope):
    today=clock(db).astimezone(PT).date()
    ctx=current(db)
    require(focus.independent() and ctx["release_kind"]=="focus" and ctx["stage"]=="preview"
            and scope[:2]==(ctx["store_id"],ctx["sid"]) and ctx["last"]==today,
            "supplement_wait_for_publication")
    return ctx,today


def plan(db):
    """The enrollment proof binds today's OpenAPI observations, not just a store."""
    with snapshot(db):
        scope=bound(db)
        ctx,day=_pin(db,scope)
        if db.execute(_ALREADY,(*scope,day,day)).fetchone()==(True,):
            return None
        # Use the same whole-campaign ownership checks as the SP negative collector.
        members=evidence.roster(db,ctx,scope[2],clock(db))
        if not members:
            return None
        sources=evidence._settings(db,ctx,scope[2],day)
        require(sources is not None,"supplement_missing_configuration")
        rows=db.execute(settings_read(db,_FIELDS),(sources[48].batch,sorted(members))).fetchall()
        require(len(rows)==len(members) and {cid for cid,_ in rows}==members.keys()
                and all(type(has_fields) is bool for _,has_fields in rows),"supplement_configuration_scope")
        # The provider only accepts a shared template report. A changed OpenAPI
        # schema requires review before that report may be requested again.
        if any(has_fields for _,has_fields in rows):
            return None
        proof=digest(canonical(["timing-template-gap/1",*scope,str(day),ctx["release_id"],
                                ctx["manifest_sha256"],sources[48].batch,sorted(members.items())]))
        return Gap(scope,day,ctx["release_id"],proof,frozenset(members))


def _check_now(db,gap):
    host._capacity(db)
    require(bound(db)==gap.scope,"supplement_binding_changed")
    ctx,today=_pin(db,gap.scope)
    require(gap.release==ctx["release_id"] and today==gap.day,"supplement_version_changed")


def _validate(gap,received):
    _,pages,total=received
    require(1<=len(pages)<=2 and 0<=total<=400 and sum(len(p[-1]) for p in pages)==total,
            "supplement_incomplete")
    matched=set()
    for _,stamp,_,rows in pages:
        require(stamp.astimezone(PT).date()==gap.day,"supplement_version_changed")
        for _,key,cid,_,item in rows:
            require(item.get("is_apply_time") is True and key==digest(canonical([cid]))
                    and str(item.get("sponsored_type")).lower() in ("sp","hsa","sd"),
                    "supplement_invalid_template")
            if cid in gap.campaigns and str(item["sponsored_type"]).lower()=="sp":
                matched.add(cid)
    return matched


def collect(db,gap,*,authorize=None):
    """Pay for each RPC separately. No database transaction is open over the network."""
    require(db.autocommit and isinstance(gap,Gap),"supplement_missing_gap")
    def preflight():
        _check_now(db,gap)
        if authorize is not None:
            authorize()
    preflight()
    with gate.timing_ticket(gap.proof,gap.scope[2],gap.day),wire.checked_requests(preflight):
        result=wire.receive_pages(gap.scope,wire.Reader(),wire.CAMPAIGN,gap.day,gap.day,
            ads_strategy=["TimingTactics"],max_pages=2,receipt_clock=lambda:clock(db))
    matched=_validate(gap,result)
    with db.transaction():
        require(db.execute(_LOCK).fetchone()==(True,),"capture_busy")
        preflight()
        require(db.execute(_ALREADY,(*gap.scope,gap.day,gap.day)).fetchone()==(False,),
                "supplement_already_received")
        saved=wire.store_pages(db,gap.scope,wire.CAMPAIGN,gap.day,gap.day,result,include_capture_id=True)
        require(saved["rows"]==result[2] and saved["pages"]==len(result[1]),"supplement_incomplete")
        db.execute("""INSERT INTO lx_source.mcp_timing_supplement
              (store_id,sid,profile_id,report_day,capture_id,release_id) VALUES (%s,%s,%s,%s,%s,%s)""",
              (*gap.scope,gap.day,saved["capture_id"],gap.release))
        preflight()
    return dict(status="observed" if matched else "empty_for_pilot",day=str(gap.day),
                matched_campaigns=len(matched),pages=saved["pages"],base_release_id=gap.release)


def main(argv=None):
    args=sys.argv[1:] if argv is None else argv
    if args not in (["--plan"],["--collect"]):
        return 2
    try:
        focus.require_private_roster()
        focus.enable(independent=True)
        if args==["--plan"]:
            # Planning needs only the PostgreSQL credential.
            os.environ["RUIYI_FOCUS_OPENAPI"]="relay"
        with host.host_connection("history") as db:
            gap=plan(db)
            if gap is None:
                out=dict(status="no_verified_gap")
            elif args==["--plan"]:
                out=gap.summary()
            else:
                out=collect(db,gap)
        print(canonical(out))
        return 0
    except Exception as exc:
        safe={"mcp_rate_limited","mcp_supplement_denied","mcp_supplement_required",
              "supplement_wait_for_publication","report_limit_reached","supplement_version_changed"}
        reason=str(exc) if isinstance(exc,InvalidEvidence) and str(exc) in safe else "unavailable"
        print(canonical(dict(status="stopped",reason=reason)))
        return 3


if __name__=="__main__":
    raise SystemExit(main())
