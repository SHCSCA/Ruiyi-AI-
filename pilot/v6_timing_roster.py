"""Reverse index of witnessed template bindings. Never infer an account template library."""
from datetime import timedelta

from fastapi import APIRouter,HTTPException,Request
from psycopg import Error as DatabaseError

import v6_campaigns as campaigns
import v6_focus as focus
import v6_focus_negative_roster as proof
import v6_focus_timing as timing
from v6_context import current
from v6_data_routes import response
from v6_deployment import STORE,DATABASE
from v6_group_sources import _verified
from v6_lingxing_pg import bound
from v6_metrics import PT,InvalidEvidence
from v6_release import require,days
from v6_store import connect


router=APIRouter()
_TEMPLATE=("name","start_date","end_date","timezone","template_type","status","is_valid")
_FIELDS=("campaign_name","daily_budget","base_budget","observed_at","serving_status","phase")
_LATEST="""SELECT max(c.first_day) FROM lx_source.ad_capture c
    WHERE c.store_id=%(store)s AND c.sid=%(sid)s AND c.profile_id=%(profile)s
      AND c.tool_id='ad_campaign_report' AND c.first_day=c.last_day
      AND c.first_day BETWEEN %(first)s AND %(last)s AND c.first_seen<=c.last_seen
      AND c.last_seen<=c.reviewed_at AND c.reviewed_at<=%(cutoff)s
      AND c.filters->'ads_strategy'='["TimingTactics"]'::jsonb AND NOT (c.filters ? 'campaign_id')
      AND (EXISTS (SELECT FROM lx_source.timing_run t JOIN lx_source.timing_member r USING(store_id,run_id)
                    WHERE r.store_id=c.store_id AND r.capture_id=c.capture_id AND r.ordinal=1
                      AND t.sid=c.sid AND t.profile_id=c.profile_id AND t.report_day=c.first_day
                      AND t.phase IN ('hour','refresh') AND t.error_code IS NULL
                      AND (t.started_at AT TIME ZONE 'America/Los_Angeles')::date=c.first_day
                      AND (t.finished_at AT TIME ZONE 'America/Los_Angeles')::date=c.first_day
                      AND t.started_at<=c.first_seen AND c.last_seen<=t.received_at AND c.reviewed_at<=t.finished_at
                      AND t.received_at<=t.finished_at AND t.finished_at<=%(cutoff)s)
           {supplement})"""
_SUPPLEMENT="""OR EXISTS (
    SELECT FROM lx_source.mcp_timing_supplement s JOIN v6.focus_manifest m
      ON m.store_id=s.store_id AND m.sid=s.sid AND m.scope_id=%(scope)s AND m.release_id=s.release_id
         AND m.last_day=s.report_day AND m.published_at<=c.first_seen
    WHERE s.store_id=c.store_id AND s.sid=c.sid AND s.profile_id=c.profile_id AND s.capture_id=c.capture_id
      AND s.report_day=c.first_day AND s.release_id<%(version)s
      AND (s.verified_at AT TIME ZONE 'America/Los_Angeles')::date=c.first_day
      AND c.reviewed_at<=s.verified_at AND s.verified_at<=%(cutoff)s
      AND NOT EXISTS(SELECT FROM lx_source.timing_member r
                     WHERE r.store_id=s.store_id AND r.capture_id=s.capture_id))"""


def _check(ok):
    require(ok,"invalid_timing_roster")


def _group(bindings,members):
    # A display name may change or be duplicated. The provider identity,
    # already scoped and hashed by the receipt reader, determines membership.
    parents={child:p for p in focus.PARENTS for child in focus.members(p)}
    groups={}
    for cid,b in sorted(bindings.items()):
        _check(cid in members and members[cid] and campaigns.ID.fullmatch(cid))
        children={a for _,_,a in members[cid]}
        _check(children<=focus.CHILDREN)
        key=b["template_key"]
        facts={k:b[k] for k in _TEMPLATE}
        prior=groups.setdefault(key,dict(template_key=key,campaigns=[],**facts))
        # Do not combine different definitions under the same ID.
        _check(all(prior[k]==v for k,v in facts.items()))
        prior["campaigns"].append(dict(campaign_id=cid,parents=sorted({parents[a] for a in children}),
                                    children=sorted(children),**{k:b[k] for k in _FIELDS}))
    return sorted(groups.values(),key=lambda t:(-len(t["campaigns"]),t["name"] or "",t["template_key"]))


def confirmed(db,ctx,scope,day):
    """Same three-day proof as the collector. Restrict configuration to the actual observation day."""
    sources=proof._settings(db,ctx,scope[2],day,observed_day=day)
    if not sources:
        return {}
    members=proof._members(db,ctx,scope[2],sources)
    if not members:
        return {}
    dates=days(max(ctx["first"],day-timedelta(days=2)),day)
    active,_=proof._reports(db,ctx,scope[2],dates,members)
    _check(active.keys()<=members.keys())
    return {cid:members[cid] for cid in active}


def read(db,ctx):
    scope=bound(db)
    _verified(ctx)
    day=ctx["last"]
    _check(db.info.dbname==DATABASE and ctx["store_id"].lower()==STORE and
          scope[:2]==(ctx["store_id"],ctx["sid"]) and ctx["scope_id"]==focus.data_scope(scope[1])
          and ctx["published"].astimezone(PT).date()==day and day in ctx["batches"]
          and focus.MIN_RELEASE<=ctx["release_id"]<=focus.MAX_RELEASE)
    result=dict(store_id=ctx["store_id"],release_id=ctx["release_id"],stage="preview",
                published_at=ctx["published"],day=day,timezone=PT.key,currency="USD",
                basis="observed_bindings",rule_definition=None,status="unavailable",templates=[])
    # Use the same complete configuration + dated promotion evidence as the
    # manual supplement. A sealed campaign is not permission to list siblings.
    # A first page arriving before publication is insufficient. Require the
    # completed source association too, even to choose an observation date.
    extra=_SUPPLEMENT if db.execute(timing._INSTALLED).fetchone()==(True,) else ""
    latest,=db.execute(_LATEST.format(supplement=extra),dict(store=scope[0],sid=scope[1],profile=scope[2],
                       first=ctx["first"],last=day,scope=ctx["scope_id"],version=ctx["release_id"],
                       cutoff=ctx["published"])).fetchone()
    if latest is None:
        return result
    _check(ctx["first"]<=latest<=day and latest in ctx["batches"])
    members=confirmed(db,ctx,scope,latest)
    if not members:
        return result
    ids=sorted(members)
    bindings={}
    for n in range(0,len(ids),200):
        page=set(ids[n:n+200])
        found=timing.directory_bindings(db,ctx,scope,latest,page)
        _check(found.keys()<=page)
        bindings.update(found)
    if bindings:
        result.update(status="ready",observed_day=latest,templates=_group(bindings,members))
    return campaigns.focus_public(result)


@router.get("/api/v2/ads/timing-roster")
def roster(request:Request,store_id:str,release_id:int):
    params=request.query_params
    if (set(params)!={"store_id","release_id"} or len(params.multi_items())!=2
            or params["release_id"]!=str(release_id)):
        raise HTTPException(422,"请核对店铺和发布版本。")
    if not focus.independent() or store_id.lower()!=STORE or not focus.MIN_RELEASE<=release_id<=focus.MAX_RELEASE:
        raise HTTPException(403,"仅开放本店试点范围。")
    try:
        with connect() as db,db.transaction():
            db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
            ctx=current(db,store_id,release_id=release_id)
            _check(ctx["release_id"]==release_id)
            return response(read(db,ctx))
    except InvalidEvidence as exc:
        if str(exc)=="focus_release_unavailable":
            raise HTTPException(409,"此发布版本不可用。") from None
        if str(exc)=="store_not_authorized":
            raise HTTPException(403,"无法核实店铺授权。") from None
    except (DatabaseError,KeyError,ValueError,TypeError,ArithmeticError):
        pass
    raise HTTPException(503,"本版分时策略暂时无法核实。")
