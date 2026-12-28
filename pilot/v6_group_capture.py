"""One bounded historical SP group review on the test server. No ad writes."""
from datetime import date

from v6_ad_host import host_connection
from v6_campaigns import Options
from v6_context import current
import v6_focus as focus
from v6_focus_capture import _service
from v6_focus_sp_job import _available
from v6_focus_sp_receipt import _moment,_PriorityReader,supplement
import v6_group_archive as archive
from v6_lingxing_read import Reader
from v6_mcp_product_routes import _members,_selected
from v6_mcp_terms import _period
from v6_metrics import PT
from v6_product_terms import focus_links
from v6_read import snapshot
from v6_release import require
from v6_store import canonical,digest
import time

LOCK="ruiyi:gotonovo-us:exact-group-history-v1"


def _pin(db,release,key,seed_child):
    day,cid,gid=key
    ctx=current(db,release_id=release)
    scope=archive._scope(db,ctx)
    latest=current(db)
    require(ctx["release_id"]==release and day in ctx["batches"] and day<=ctx["closed_through"]
            and ctx["batches"][day]==latest["batches"].get(day) and ctx["scope_id"]==latest["scope_id"],
            "group_archive_changed")
    opts=Options(profile_id=scope[2],ad_type="SP",campaign_id=cid,ad_group_id=gid)
    links,refs,extra=focus_links(db,ctx,scope[2],[day],opts)
    full=_period(db,scope,[day])
    require(day not in full,"group_words_already_covered")
    prior=archive._read(db,ctx,archive.ROSTER,[day],cid,gid).get(key)
    product=None
    if key in links:
        require(prior is None and seed_child is None,"group_already_covered")
        members,active=links[key]
        require(active and set(active)<=set(members)<=focus.CHILDREN,"invalid_group_source")
        source=extra[day]["capture_id"] if day in extra else refs[day].batch_id
        # A dated full-scope SP source is already present. Do not query the
        # product report a second time merely to obtain search terms.
        if day in extra:
            clicks=db.execute("""SELECT EXISTS(SELECT FROM lx_source.product_day_item i
                JOIN lx_source.product_day_batch b USING(store_id,capture_id)
                WHERE i.store_id=%s AND b.sid=%s AND b.profile_id=%s AND b.report_day=%s
                AND i.campaign_id=%s AND i.group_id=%s AND i.ad_type='SP' AND i.child_asin=ANY(%s::text[])
                AND i.clicks>0 AND i.capture_id=%s)""",(*scope,day,cid,gid,list(active),source)).fetchone()
        else:
            clicks=db.execute("""SELECT EXISTS(SELECT FROM v6.dwd_ad_product_daily
                WHERE store_id=%s AND sid=%s AND profile_id=%s AND report_date=%s
                  AND campaign_id=%s AND ad_group_id=%s AND child_asin=ANY(%s::text[])
                  AND ad_type='SP' AND source_report='SP_PRODUCT_AD' AND clicks>0
                  AND batch_id=%s AND scope_id=%s)""",(*scope,day,cid,gid,list(active),source,refs[day].scope_id)).fetchone()
        require(source and clicks==(True,),"no_group_clicks")
        signature=["account",source,sorted(members),sorted(active)]
    else:
        require(seed_child in focus.CHILDREN and refs[day].state=="missing"
                and refs[day].reason!="empty_profile_unproven" and day not in extra
                and not _selected(db,ctx,scope[2],day,day),"group_roster_not_eligible")
        options=Options(profile_id=scope[2],ad_type="SP",child_asin=seed_child)
        members,prices=_members(db,ctx,options,day,day)
        target=supplement(db,ctx,scope[2],{},members,prices).get((day,seed_child))
        require(bool(target),"missing_group_child_proof")
        seeds=archive.seeds(target[0],cid,gid)
        require(any(row[10]>0 for row in seeds),"no_group_clicks")
        if prior is not None:
            # Another child may have been ingested after the first proof.
            # An existing group key is not evidence that the new ad belongs.
            archive.roster.replay(scope,day,[p[:3] for p in prior.pages],cid,gid,seeds)
        product=seed_child,target
        signature=["targeted",seed_child,target[2],prior.ids if prior else None]
    saved=archive._read(db,ctx,archive.WORDS,[day],cid,gid).get(key)
    require(not saved or key in links or prior is not None,"missing_group_archive")
    return ctx,scope,digest(canonical([scope,ctx["batches"][day],key[1:],signature])),product,prior,saved


def _summary(day,cid,gid,roster,record,created):
    result=dict(day=str(day),campaign=cid,group=gid,created=created,
        roster="exact_group" if roster else "existing_account",
        children=len({r[4] for r in roster.rows}) if roster else None,
        roster_rows=len(roster.rows) if roster else None,term_rows=len(record.rows),
        clicks=record.totals["clicks"],spend=record.totals["spends"],sales=record.totals["sales"],
        received=record.seen.astimezone(PT).isoformat(),proof=record.ids)
    if result["term_rows"]==0:
        require(len(record.pages)==len(record.ids)==1 and record.totals==dict.fromkeys(archive.words.FIELDS),
                "invalid_empty_group_receipt")
        result["empty"]=True
    return result


def capture(db,release,day,cid,gid,seed_child=None,*,reader=None,pause=time.sleep):
    _service(db)
    require(focus.independent() and type(release) is int and focus.MIN_RELEASE<=release<=focus.MAX_RELEASE
            and type(day) is date and all(type(x) is str and archive._ID.fullmatch(x) for x in (cid,gid))
            and (seed_child is None or seed_child in focus.CHILDREN),"invalid_group_history_scope")
    require(db.execute("SELECT pg_try_advisory_lock(hashtextextended(%s,0))",(LOCK,)).fetchone()==(True,),
            "group_history_busy")
    key=day,cid,gid
    try:
        today=_moment(db,day).astimezone(PT).date()
        with snapshot(db):
            ctx,scope,pin,child,prior,saved=_pin(db,release,key,seed_child)
        if saved:
            return _summary(*key,prior,saved,False)
        def ready():
            _available(db,scope,today,pause)
            return _moment(db,day)
        def clock():
            return _moment(db,day)
        ready()
        transport=_PriorityReader(Reader() if reader is None else reader,ready)
        roster_pages=None
        if child and prior is None:
            roster_pages,roster_head=archive.roster.collect(transport,scope,day,clock,cid,gid,
                                                   archive.seeds(child[1][0],cid,gid))
            all_children={r[4] for p in roster_pages for r in p[3]}
            with snapshot(db):
                members,prices=_members(db,ctx,Options(ad_type="SP"),day,day)
                require(all(c in focus.members(members.get((day,c))) for c in all_children),
                        "group_roster_not_exclusive")
                known=supplement(db,ctx,scope[2],{},members,prices)
                witnesses=[r for prior_pages,_,_ in known.values() for r in archive.seeds(prior_pages,cid,gid)]
                archive.roster.replay(scope,day,[p[:3] for p in roster_pages],cid,gid,witnesses)
            pause(1.5)
        # No raw user queries may be read until all sibling ASINs have been
        # checked against the paired product day.
        pages,head=archive.words.collect(transport,scope,day,clock,cid,gid)
        require(clock().astimezone(PT).date()==today,"business_day_changed")
        with db.transaction():
            # Serialize just the write/recheck with the account history lanes.
            # No database transaction stays open while Lingxing responds.
            for feed in ("sp","terms"):
                lock=f"ruiyi:ad-recovery:{scope[0]}:{scope[2]}:{feed}:{day}"
                require(db.execute("SELECT pg_try_advisory_xact_lock(hashtextextended(%s,0))",
                                   (lock,)).fetchone()==(True,),"group_recovery_busy")
            ctx2,scope2,again,_,_,old=_pin(db,release,key,seed_child)
            require(scope2==scope and pin==again and not old,"group_archive_changed")
            if roster_pages:
                ids=archive.persist(db,ctx2,archive.ROSTER,key,roster_pages,child)
                prior=archive._read(db,ctx2,archive.ROSTER,[day],cid,gid)[key]
                require((prior.pages,prior.totals,prior.ids)==(roster_pages,roster_head,ids),
                        "group_roster_readback")
            ids=archive.persist(db,ctx2,archive.WORDS,key,pages)
            saved=archive._read(db,ctx2,archive.WORDS,[day],cid,gid)[key]
            require((saved.pages,saved.totals,saved.ids)==(pages,head,ids),"group_words_readback")
        with snapshot(db):
            require(archive._read(db,ctx,archive.WORDS,[day],cid,gid).get(key)==saved and
                    archive._read(db,ctx,archive.ROSTER,[day],cid,gid).get(key)==prior,"group_commit_readback")
        return _summary(*key,prior,saved,True)
    finally:
        if not db.closed:
            require(db.execute("SELECT pg_advisory_unlock(hashtextextended(%s,0))",(LOCK,)).fetchone()==(True,),
                    "group_history_lock_lost")
