"""Narrow evidence for rejected SP operation requests. Never substitute for a receipt."""
from datetime import datetime,timedelta,timezone

from lx_collect_routes import Job,PATHS
from v6_deployment import DATABASE,STORE
from v6_log_response_note import _REASONS,_SOURCES,_REQUEST_ID
from v6_metrics import PT
from v6_queue import Task
from v6_store import canonical,digest,scope_of


_SAVE="""INSERT INTO lx_source.sp_log_rejection
    (store_id,scope_id,report_day,variant,task_key,run_id,attempt,slot,rejected_at,
     page_no,page_offset,provider_code,reason,source_field,request_id)
    SELECT c.store_id,c.scope_id,c.report_date,%(variant)s,c.task_key,c.run_id,c.attempt,c.slot,
           c.updated_at,c.page_no+1,c.next_offset,102,%(reason)s,%(field)s,%(request)s
      FROM v6.sys_capture_checkpoint c
     WHERE c.store_id=%(store)s AND c.task_key=%(key)s AND c.run_id=%(run)s AND c.attempt=%(attempt)s
       AND c.scope_id=%(scope)s AND c.report_date=%(day)s AND c.slot=%(slot)s
       AND c.phase=%(phase)s AND c.endpoint=%(path)s AND c.last_error='upstream'
       AND c.status IN ('retry','failed') AND c.lease_id IS NULL AND c.last_batch IS NULL
       AND c.next_offset=%(offset)s AND (c.page_no=0)=(c.next_offset=0)
       AND (c.expected_rows IS NULL OR c.next_offset<c.expected_rows)
    ON CONFLICT DO NOTHING"""
_QUERY="""SELECT report_day,variant,scope_id,task_key,slot,rejected_at,recorded_at,page_no,
                 provider_code,reason,source_field
            FROM lx_source.sp_log_rejection
           WHERE store_id=%s AND report_day=ANY(%s::date[])
             AND rejected_at<=%s AND recorded_at<=%s
           ORDER BY rejected_at DESC,recorded_at DESC"""


def _valid_note(reason,field):
    return (type(reason) is str and type(field) is str and reason in _REASONS and field in _SOURCES
            and (reason=="unclassified")==(field=="none")
            and (reason!="conflicting" or field=="multiple"))


def _scope(job):
    return digest(canonical(dict(scope_of(job.path,job.filters),profile_id=job.profile_id)))


def record(db,lease,job,exc,info):
    """Called only after the normal queue failure has been committed.

    Page and cursor come from the committed checkpoint, never the lease
    acquired before pagination. A diagnostic failure cannot change retries.
    """
    try:
        offset=getattr(exc,"log_request_offset",None)
        note=info.get("log_note")
        if (type(job) is not Job or job.endpoint_id!=1 or job.sponsored_type!="sp"
                or info.get("provider_status")!="provider_102" or info.get("reason")!="upstream"
                or not isinstance(note,dict) or not _valid_note(note.get("reason"),note.get("source"))
                or type(offset) is not int or not 0<=offset<2**63
                or db.info.dbname!=DATABASE or not db.autocommit
                or lease.store_id.lower()!=STORE or job.path!=lease.endpoint
                or job.report_date!=str(lease.report_date) or _scope(job)!=lease.scope_id):
            return
        ident=getattr(exc,"log_request_id",None)
        if type(ident) is not str or not _REQUEST_ID.fullmatch(ident):
            ident=None
        with db.transaction():
            db.execute("SET LOCAL statement_timeout='2s'")
            db.execute(_SAVE,dict(store=lease.store_id,key=lease.task_key,run=lease.run_id,attempt=lease.attempt,
                       slot=lease.slot,phase=lease.phase,scope=lease.scope_id,path=job.path,day=lease.report_date,
                       offset=offset,variant=job.operate_type,reason=note["reason"],field=note["source"],request=ident))
    except Exception:
        # Never propagate a rejected INSERT's fields into the collector journal.
        return


def _stamp(v):
    return isinstance(v,datetime) and v.utcoffset() is not None


def _received(value,day,last):
    """The receipt calendar has datetimes; the budget ledger has Pacific ISO seconds."""
    if isinstance(value,str):
        try:
            at=datetime.fromisoformat(value)
            if not _stamp(at) or at.astimezone(PT).isoformat(timespec="seconds")!=value:
                return None
            value=at
        except (ValueError,OverflowError):
            return None
    if not _stamp(value):
        return None
    at=value.astimezone(timezone.utc)
    local=at.astimezone(PT).date()
    if day<=local<=last and (day==last)==(local==day):
        return at
    return None


def _matches(ctx,profile,day,variant,scope,key,slot):
    from v6_ad_routes import LOG,VARIANTS
    if variant not in VARIANTS[LOG]:
        return False
    job=Job(1,ctx["sid"],str(day),profile,sponsored_type="sp",operate_type=variant)
    if _scope(job)!=scope:
        return False
    age=(slot.astimezone(PT).date()-day).days
    # A later closed day needs a post-close attempt. Do not recycle a
    # previous intraday error as the reason for missing closed evidence.
    if not 0<=age<=2 or (age==0)!=(day==ctx["last"]):
        return False
    utc=slot.astimezone(timezone.utc)
    if utc.minute or utc.second!=3+age or utc.microsecond or age and slot.astimezone(PT).hour!=0:
        return False
    task=Task(ctx["store_id"],PATHS[1],scope,day,"manual" if age else "intraday",slot)
    return key==task.task_key


def describe(parts):
    """Classify only witnessed cases. Missing evidence is never a successful empty reply."""
    for part in parts.values():
        part.pop("receipt_state",None)
        part.pop("refresh_state",None)
        accepted=part["status"] in ("captured","received","empty") and part.get("received_at") is not None
        if not accepted:
            if (part["status"] in ("missing","needs_close","unverified")
                    and part.get("rejection",{}).get("code")==102):
                part["receipt_state"]="temporary_rejection"
            continue
        if part.get("recovered_after_rejection",{}).get("code")==102:
            part["receipt_state"]="recovered_after_rejection"
        elif part["status"]=="empty":
            part["receipt_state"]="normal_empty"
        if part.get("latest_failed_refresh",{}).get("code")==102:
            part["refresh_state"]="temporary_rejection"


def attach(db,ctx,profile,parts,*,include_recovery=False):
    """Separate a later rejected refresh from a verified receipt after a rejection."""
    try:
        if (db.info.dbname!=DATABASE or ctx["store_id"].lower()!=STORE or ctx["release_kind"]!="focus"
                or not _stamp(ctx["published"])):
            return
        cutoff=ctx["published"].astimezone(timezone.utc)
        needed={}
        received={}
        for key,part in parts.items():
            # Diagnostics belong only to this read. Re-grading a recovered
            # part must not carry a warning from an earlier publication.
            part.pop("rejection",None)
            part.pop("latest_failed_refresh",None)
            part.pop("recovered_after_rejection",None)
            if part["status"] in ("missing","unverified","needs_close"):
                needed[key]=part
            elif part["status"] in ("captured","received","empty"):
                stamp=_received(part.get("received_at"),key[0],ctx["last"])
                if stamp is not None and stamp<=cutoff:
                    needed[key]=part
                    received[key]=stamp
        if not needed:
            return
        with db.transaction():
            if db.execute("SELECT to_regclass('lx_source.sp_log_rejection') IS NOT NULL").fetchone()!=(True,):
                return
            dates=sorted({d for d,_ in needed})
            rows=db.execute(_QUERY,(ctx["store_id"],dates,cutoff,cutoff)).fetchall()
        graded={}
        for day,variant,scope,key,slot,at,saved,page,code,reason,field in rows:
            pair=day,variant
            if pair not in needed or not all(_stamp(v) for v in (slot,at,saved)):
                continue
            if not _matches(ctx,profile,day,variant,scope,key,slot):
                continue
            # Compare instants, never Pacific wall times: on the November
            # transition the second 01:xx may look earlier than the first.
            start,failed,recorded=(v.astimezone(timezone.utc) for v in (slot,at,saved))
            if pair in graded:
                if graded[pair] and failed==graded[pair]["at"]:
                    graded[pair]=None
                continue
            graded[pair]=None
            # D0 has an hourly key. D+1 and D+2 each have a single fixed
            # local-midnight key reused by all later attempts on that PT day.
            if (code==102 and type(page) is int and 0<page<=1000000 and _valid_note(reason,field)
                    and start<=failed<=recorded<=cutoff
                    and failed.astimezone(PT).date()==start.astimezone(PT).date()
                    and (day!=ctx["last"] or failed-start<timedelta(hours=1))):
                graded[pair]=dict(code=102,reason=reason,at=failed,page=page)
        for k,value in graded.items():
            if not value:
                continue
            if k not in received:
                needed[k]["rejection"]=value
            # Both screens display whole seconds. An equal second cannot
            # establish whether the refresh failed after the visible receipt.
            elif value["at"].replace(microsecond=0)>received[k].replace(microsecond=0):
                needed[k]["latest_failed_refresh"]=value
            elif include_recovery and value["at"].replace(microsecond=0)<received[k].replace(microsecond=0):
                # This records order, not a claim that this was the first
                # success or that the provider has a fixed daily outage.
                needed[k]["recovered_after_rejection"]=value
    except Exception:
        # The receipt status is authoritative even before this optional
        # relation is installed or when its evidence cannot be verified.
        return
