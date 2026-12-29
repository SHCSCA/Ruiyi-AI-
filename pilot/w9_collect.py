"""Read-only pilot intake. Return one verified candidate to the separate owner publisher."""
from datetime import timedelta
from decimal import localcontext
import os

from lx_contract import strict_loads
from v6_context import current
from v6_data_routes import public
from v6_deployment import STORE
import v6_focus as focus
from v6_lingxing_pg import bound
from v6_metrics import PT
from v6_read import snapshot
from v6_release import require
import v6_schedule as schedule
from v6_store import canonical,digest
from w4_ads_common import safe
from w9_ingest_catalog import BRANDS,CHANNELS,build,index,portfolio_scope
from w9_ingest_days import normalize
from w9_source_live import CONFIG,REPORTS,Relay,capacity
import w9_source_archive as archive

DAY=timedelta(days=1)


def _preflight(db):
    focus.require_private_roster()
    require(focus.independent() and db.autocommit and int(db.info.transaction_status)==0
            and db.info.host=="/tmp" and os.path.ismount("/data"),"invalid_ad_host")
    identity=db.execute("""SELECT current_database(),current_user,session_user,current_setting('port'),
        current_setting('server_version_num')::int/10000,inet_server_addr() IS NULL,pg_is_in_recovery()""").fetchone()
    require(identity==("ruiyi","ruiyi","ruiyi","5432",18,True,False),"ad_owner_required")
    capacity(db)


def _scope(db):
    scope=bound(db)
    ctx=current(db,STORE.upper())
    now=schedule._now(db)
    today=now.astimezone(PT).date()
    require(ctx["release_kind"]=="focus" and ctx["stage"]=="preview"
            and scope[:2]==(STORE.upper(),ctx["sid"]) and ctx["scope_id"]==focus.data_scope(scope[1])
            and schedule.ad_authorized(db,ctx,scope[2]) and ctx["closed_through"]==today-DAY
            and ctx["last"]==today,"invalid_ad_publication")
    pairs=db.execute("""SELECT r.parent_asin,r.child_asin FROM w5.sys_scope_rule r
        JOIN w5.publish_manifest m USING(store_id,sid,marketplace,scope_version)
        WHERE m.store_id=%s AND m.sid=%s AND m.marketplace='US' AND m.scope_id=%s AND m.head
          AND m.closed_through=%s AND r.active AND m.published_at<=transaction_timestamp()""",
        (*scope[:2],ctx["scope_id"],today-DAY)).fetchall()
    require(len(pairs)==28 and set(pairs)=={(p,a) for p in focus.PARENTS for a in focus.members(p)},
            "invalid_ad_roster")
    return scope,ctx,now,today


def _cached(prior,key,today):
    evidence=prior.get("evidence",{})
    return bool(evidence.get("scope")==key and evidence.get("settings_day")==str(today)
        and prior.get("through")==str(today) and evidence.get("portfolios"))


def _restore(directory,prior):
    for item in prior["campaigns"]:
        if item["ad_type"]=="SP":
            continue
        cid=item["campaign_id"]
        require(item["ad_type"] in CHANNELS and cid not in directory.campaigns
                and item["parents"] and set(item["parents"])<=focus.PARENTS
                and set(item["asins"])<=focus.CHILDREN
                and (item["ad_type"] not in BRANDS or not item["asins"] and not item["groups"]),
                "invalid_saved_campaign")
        directory.campaigns[cid]=item
    for cid,gid,aid,asin in prior["evidence"]["display_products"]:
        require(asin in directory.campaigns[cid]["asins"],"unverified_saved_ad")
        directory.sd[cid,gid,aid]=asin


def _directory(source,scope,today,mapping,settings,targets,prior,cached,evidence):
    previous=prior.get("evidence",{})
    wanted=(48,49,50) if cached else CONFIG
    # Do not keep pulling account-wide configuration when today's intake already succeeded.
    # Without a fresh local SP inventory a current mixed-portfolio total cannot be recomputed.
    require(not cached or set(wanted)<=settings.keys(),"awaiting_local_sp_inventory")
    for endpoint in wanted:
        if endpoint not in settings:
            settings[endpoint]=source.fetch(endpoint,today)
    if cached:
        evidence["portfolios"]=previous["portfolios"]
        evidence["receipts"].extend(r for r in previous["receipts"]
              if r["endpoint"] in set(CONFIG)-set(wanted))
        directory=build(settings,mapping,scope[2],targets,saved_portfolios=evidence["portfolios"])
        _restore(directory,prior)
    else:
        directory=build(settings,mapping,scope[2],targets)
        portfolios=index(settings[47].rows,"portfolio_id")
        evidence["portfolios"]={k:dict(name=safe(portfolios[k].get("name"),scope[2],
            {p}|focus.members(p))) for k,p in mapping.items()}
    evidence["receipts"].extend(s.evidence() for s in settings.values())
    evidence["display_products"]=[[*k,a] for k,a in sorted(directory.sd.items())]
    return directory


def _retained(prior,day,endpoint,kinds,directory,mapping):
    states={x["ad_type"]:x["status"] for x in prior.get("coverage",()) if x["day"]==day}
    if not all(states.get(k)=="complete" for k in kinds):
        return
    saved=next((s for s in prior["evidence"]["receipts"] if s["endpoint"]==endpoint and s["day"]==day),None)
    if not saved:
        return
    rows=[x for x in prior["days"] if x["day"]==day and x["ad_type"] in kinds]
    for row in rows:
        item=directory.campaigns.get(row["campaign_id"])
        if not item or item["ad_type"]!=row["ad_type"]:
            return
        if endpoint==21 and not any(g["group_id"]==row["group_id"] and row["child_asin"] in g["asins"]
                                    for g in item["groups"]):
            return
    sp=[p for p in prior["portfolio_sp"] if p["day"]==day] if endpoint==3 else []
    if endpoint==3 and (len(sp)!=4 or {p["portfolio_id"] for p in sp}!=mapping.keys()):
        return
    return rows,sp,saved


def _history(source,end,directory,mapping,by_day,backfill,prior,evidence):
    """Refresh only the hot window. w9_history.retain seals older dates once under the catalog lock."""
    facts,portfolios,coverage=[],[],[]
    for age in range(31):
        day=end-age*DAY
        for endpoint,channel in REPORTS.items():
            kinds=BRANDS if channel=="SB" else (channel,)
            receipt=by_day.get((endpoint,day))
            # A receipt observed before that day's close cannot serve as final evidence.
            replayable=not age or prior.get("through")!=str(day)
            saved=None if receipt or not replayable else _retained(prior,str(day),endpoint,kinds,directory,mapping)
            if not receipt and not saved and (backfill or age<3):
                receipt=source.fetch(endpoint,day)
            complete=False
            if receipt:
                control=by_day.get((19,day)) if endpoint==21 else None
                rows,sp,complete=normalize(receipt,directory,mapping,control)
                evidence["receipts"].append(receipt.evidence())
                if control:
                    evidence["receipts"].append(control.evidence())
            elif saved:
                rows,sp,proof=saved
                evidence["receipts"].append(proof)
                complete=True
            if complete:
                facts.extend(rows)
                portfolios.extend(sp)
            coverage.extend(dict(day=str(day),ad_type=k,status="complete" if complete else "missing")
                            for k in kinds)
    return facts,portfolios,coverage


def _collect(db,backfill):
    from w9_catalog import previous
    mapping=portfolio_scope(strict_loads(os.environ["RUIYI_W9_PORTFOLIOS"]))
    with snapshot(db):
        scope,ctx,now,today=_scope(db)
        key=digest(canonical([list(scope),ctx["scope_id"],mapping]))
        prior=previous(db) or {}
        if prior.get("evidence",{}).get("scope")!=key:
            prior={}
        cached=_cached(prior,key,today)
        view=dict(ctx,published=now)
        settings,targets,proofs=archive.settings(db,scope,view,today,cached=cached)
        by_day=archive.reports(db,scope,view,today-30*DAY,today)
    evidence=dict(scope=key,settings_day=str(today),closed_through=str(today-DAY),receipts=proofs)
    with Relay(db,scope,ctx,today) as source:
        directory=_directory(source,scope,today,mapping,settings,targets,prior,cached,evidence)
        campaigns=list(directory.campaigns.values())
        with snapshot(db):
            bindings=archive.templates(db,ctx,scope,today,campaigns)
        for cid,binding in bindings.items():
            item=directory.campaigns[cid]
            item["template"]=safe(binding.get("name"),scope[2],set(item["parents"]+item["asins"]))
            item["base_budget"]=binding.get("base_budget")
        days,sp,coverage=_history(source,today,directory,mapping,by_day,backfill,prior,evidence)
        evidence["requests"]=source.calls
    capacity(db)
    require(bound(db)==scope and schedule.ad_authorized(db,ctx,scope[2])
            and schedule._now(db).astimezone(PT).date()==today,"ad_scope_changed")
    evidence["receipts"].sort(key=lambda r:(r["endpoint"],r["day"]))
    return public(dict(through=str(today),campaigns=sorted(campaigns,key=lambda r:r["campaign_id"]),
            days=days,coverage=coverage,portfolio_sp=sp,evidence=evidence))


def collect(db,*,backfill:bool):
    """No PG writes. The caller validates and publishes a returned candidate atomically."""
    require(type(backfill) is bool,"invalid_ad_mode")
    _preflight(db)
    store=STORE.upper()
    schedule._lock(db,dict(store_id=store))
    try:
        with localcontext() as precision:
            precision.prec=96
            return _collect(db,backfill)
    finally:
        if not db.closed:
            require(db.execute("SELECT pg_advisory_unlock(hashtextextended(%s,0))",
                        ("v6:preview-daemon:"+store,)).fetchone()==(True,),"ad_lock_lost")
