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
_LATEST="""SELECT max(first_day) FROM lx_source.ad_capture
    WHERE store_id=%s AND sid=%s AND profile_id=%s AND tool_id='ad_campaign_report'
      AND first_day=last_day AND first_day BETWEEN %s AND %s
      AND first_seen<=%s AND filters->'ads_strategy'='["TimingTactics"]'::jsonb
      AND NOT (filters ? 'campaign_id')"""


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
    latest,=db.execute(_LATEST,(*scope,ctx["first"],day,ctx["published"])).fetchone()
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
