"""The PC can enqueue a check, inspect its sealed preview and approve that preview."""
from datetime import datetime, timedelta, timezone
import hmac
import secrets

import v6_focus as focus
from v6_focus_release import LOCK,head
from v6_metrics import PT
from v6_release import days,require
from v6_store import canonical,digest

DAY=timedelta(days=1)
JOB_FIELDS="job_id store_id sid scope_id username parent_asin child_asin first_day last_day base_release_id state created_at expires_at token result_release_id reason".split()
FIELDS=",".join(JOB_FIELDS)
EDITABLE=("queued","running","preview","confirmed")


def _time(db):
    return db.execute("SELECT clock_timestamp()").fetchone()[0]


def members(item):
    parent,child=item["parent_asin"],item["child_asin"]
    require((parent is None)!=(child is None) and
            (parent in focus.PARENTS if parent else child in focus.CHILDREN),"manual_review_changed")
    return focus.members(parent) if parent else {child}


def _load(db,ctx,username,key,*,lock=False):
    row=db.execute("SELECT "+FIELDS+""" FROM v6.product_review_job
          WHERE store_id=%s AND sid=%s AND scope_id=%s AND username=%s AND job_id=%s"""
          +(" FOR UPDATE" if lock else ""),(ctx["store_id"],ctx["sid"],ctx["scope_id"],username,key)).fetchone()
    require(row,"manual_review_missing")
    item=dict(zip(JOB_FIELDS,row,strict=True))
    members(item)
    return item


def _dates(db,key):
    return db.execute("""SELECT report_date,prior_batch_id,source_sha256,receipt_id,changes,checked_at
         FROM v6.product_review_day WHERE job_id=%s ORDER BY report_date""",(key,)).fetchall()


def signature(item,records):
    require([r[0] for r in records]==days(item["first_day"],item["last_day"]),"manual_review_changed")
    return digest(canonical(["manual-preview/1",item["job_id"],item["username"],item["scope_id"],
                 item["base_release_id"],sorted(members(item)),
                 [[str(day),old,sha,receipt,fields,stamp.isoformat()] for day,old,sha,receipt,fields,stamp in records]]))


def _still_current(ctx,base,day,prior,changed,today):
    # Hourly versions may move the rolling tail. The reviewed closed days,
    # including those reported unchanged, must still be the sealed snapshot.
    if ctx["release_id"] < base["release_id"]:
        return False
    if day>base["last"]-3*DAY:
        return True
    if day<max(ctx["last"],today)-365*DAY:
        return not changed
    return ctx["batches"].get(day)==prior


def _window(db,item,now):
    """Only an already checked, unchanged leading day can age out safely."""
    expires=item["expires_at"]
    first,last=item["first_day"],item["last_day"]
    minimum=now.astimezone(PT).date()-365*DAY
    # The deadline can span a Pacific clock change. Advance calendar days
    # locally, comparing actual instants in UTC. Inspect only the few dates
    # that could leave the rolling year before the ordinary 48-hour expiry.
    edge=min(last,expires.astimezone(PT).date()-366*DAY)
    if first>edge:
        return expires,0
    clear={row[0] for row in db.execute("""SELECT report_date FROM v6.product_review_day
        WHERE job_id=%s AND report_date BETWEEN %s AND %s
          AND receipt_id IS NULL AND changes='{}'::jsonb""",(item["job_id"],first,edge))}
    d=first
    while d<=edge and d in clear:
        d+=DAY
    if d<=edge:
        midnight=datetime.combine(d+366*DAY,datetime.min.time(),tzinfo=PT)
        expires=min(expires.astimezone(timezone.utc),midnight.astimezone(timezone.utc))
    return expires,max(0,(min(d,minimum)-first).days)


def _describe(db,ctx,item):
    state=item["state"]
    now=_time(db)
    if state in EDITABLE and now>=item["expires_at"]:
        state="expired"
    data={k:item[k] for k in ("job_id","parent_asin","child_asin","first_day","last_day",
                             "base_release_id","result_release_id","reason")}
    data.update(state=state,checked_days=0,total_days=(item["last_day"]-item["first_day"]).days+1,
                changes=[],token=None)
    if state in EDITABLE:
        deadline,clear=_window(db,item,now)
        if now>=deadline:
            state="expired"
            data.update(state=state,reason="manual_review_window")
        else:
            data.update(prior_unchanged_days=clear,
                        valid_until_pt=deadline.astimezone(PT).strftime("%Y-%m-%d %H:%M:%S"))
    if state in ("queued","running","unchanged","failed","expired","cancelled"):
        data["checked_days"]=db.execute("SELECT count(*) FROM v6.product_review_day WHERE job_id=%s",
                                       (item["job_id"],)).fetchone()[0]
        return data
    base=head(db,ctx,item["base_release_id"])
    records=_dates(db,item["job_id"])
    require(hmac.compare_digest(item["token"],signature(item,records)),"manual_review_changed")
    data["checked_days"]=len(records)
    def stale(reason):
        data.pop("prior_unchanged_days",None)
        data.pop("valid_until_pt",None)
        return dict(data,state="expired",reason=reason,changes=[],token=None)
    if state=="preview":
        from v6_manual_review_freshness import conflicts
        if conflicts(db,item,base["last"]-3*DAY):
            return stale("manual_review_superseded")
    selected=members(item)
    for day,prior,sha,receipt,changes,stamp in records:
        require(prior==base["batches"].get(day) and set(changes)<=selected and bool(receipt)==bool(changes),
                "manual_review_changed")
        if state=="preview" and not _still_current(ctx,base,day,prior,changes,now.astimezone(PT).date()):
            # Reads stay read-only. Do not give a stale tab a token or any
            # subset of differences that the operator can no longer approve.
            return stale("manual_review_changed")
        for child,fields in sorted(changes.items()):
            data["changes"].append(dict(day=str(day),child_asin=child,fields=fields,checked_at=stamp,
                                        can_apply=day<=base["last"]-3*DAY))
    if state=="preview":
        data["token"]=item["token"]
    return data


def get(db,ctx,username,job_id):
    return _describe(db,ctx,_load(db,ctx,username,job_id))


def _active_key(db,ctx,username,parent,child,*,lock=False):
    members(dict(parent_asin=parent,child_asin=child))
    return db.execute("""SELECT job_id,first_day,last_day,base_release_id FROM v6.product_review_job
        WHERE store_id=%s AND sid=%s AND scope_id=%s AND username=%s AND state=ANY(%s::text[])
          AND expires_at>clock_timestamp() AND parent_asin IS NOT DISTINCT FROM %s
          AND child_asin IS NOT DISTINCT FROM %s ORDER BY created_at DESC LIMIT 1"""
        +(" FOR UPDATE" if lock else ""),
        (ctx["store_id"],ctx["sid"],ctx["scope_id"],username,list(EDITABLE),parent,child)).fetchone()


def active(db,ctx,username,asin):
    require(type(asin) is str and asin in focus.PARENTS|focus.CHILDREN,"manual_review_missing")
    found=_active_key(db,ctx,username,asin if asin in focus.PARENTS else None,
                      asin if asin in focus.CHILDREN else None)
    return get(db,ctx,username,found[0]) if found else {"state":"none"}


def _lock(db,ctx):
    require(db.execute("SELECT pg_try_advisory_xact_lock(hashtextextended(%s,0))",
                       (LOCK,)).fetchone()==(True,),"manual_review_busy")
    require(head(db,ctx)["release_id"]==ctx["release_id"],"manual_review_changed")


def create(db,ctx,username,*,parent,child,first,last):
    _lock(db,ctx)
    today=_time(db).astimezone(PT).date()
    require(ctx["last"]==today and max(today-365*DAY,ctx["first"])<=first<=last<today,"manual_review_changed")
    members(dict(parent_asin=parent,child_asin=child))
    # Coalesce a double click or reopening the exact same preview.
    found=_active_key(db,ctx,username,parent,child,lock=True)
    if found:
        status=get(db,ctx,username,found[0])
        if status["state"]=="expired" and status.get("reason") in (
                "manual_review_changed","manual_review_window","manual_review_superseded"):
            require(db.execute("""UPDATE v6.product_review_job
                SET state='expired',reason=%s,updated_at=clock_timestamp()
                WHERE job_id=%s AND username=%s AND state=ANY(%s::text[])""",
                (status["reason"],found[0],username,list(EDITABLE))).rowcount==1,
                "manual_review_changed")
        else:
            require(found[1:]==(first,last,ctx["release_id"]),"manual_review_busy")
            return status
    key=secrets.token_hex(32)
    db.execute("""INSERT INTO v6.product_review_job
        (job_id,store_id,sid,scope_id,username,parent_asin,child_asin,first_day,last_day,base_release_id)
        VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",(key,ctx["store_id"],ctx["sid"],ctx["scope_id"],
        username,parent,child,first,last,ctx["release_id"]))
    return get(db,ctx,username,key)


def confirm(db,ctx,username,job_id,token):
    _lock(db,ctx)
    item=_load(db,ctx,username,job_id,lock=True)
    require(item["state"]=="preview","manual_review_not_ready")
    require(_time(db)<item["expires_at"],"manual_review_expired")
    require(hmac.compare_digest(item["token"],token),"manual_review_changed")
    validate_approval(db,ctx,item)
    updated=db.execute("""UPDATE v6.product_review_job SET state='confirmed',updated_at=clock_timestamp()
                  WHERE job_id=%s AND state='preview' AND token=%s""",(job_id,token))
    require(updated.rowcount==1,"manual_review_changed")
    return get(db,ctx,username,job_id)


def validate_approval(db,ctx,item):
    from v6_manual_review_freshness import conflicts
    base=head(db,ctx,item["base_release_id"])
    records=_dates(db,item["job_id"])
    require(hmac.compare_digest(item["token"],signature(item,records)),"manual_review_changed")
    selected=members(item)
    today=_time(db).astimezone(PT).date()
    todo=[]
    for entry in records:
        d,old,sha,rid,differences,observed=entry
        require(old==base["batches"].get(d) and set(differences)<=selected
                and bool(rid)==bool(differences),"manual_review_changed")
        require(_still_current(ctx,base,d,old,differences,today),"manual_review_changed")
        if d>base["last"]-3*DAY or not differences:
            continue
        todo.append(entry)
    require(todo,"manual_review_not_ready")
    require(not conflicts(db,item,base["last"]-3*DAY),"manual_review_changed")
    return todo


def cancel(db,ctx,username,job_id):
    item=_load(db,ctx,username,job_id,lock=True)
    require(item["state"] in ("queued","running","preview"),"manual_review_not_ready")
    require(_time(db)<item["expires_at"],"manual_review_expired")
    db.execute("""UPDATE v6.product_review_job SET state='cancelled',updated_at=clock_timestamp()
                  WHERE job_id=%s""",(job_id,))
    return get(db,ctx,username,job_id)
