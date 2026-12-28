"""Day-only operation evidence is never an ordered account event.

The normal reader verifies the projected ODS positions. For a campaign
receipt with unprojected rows, the only other acceptable positions are
immutable day references for a genuinely repeated Pacific wall time.
The campaign veto is evaluated only after business authorization.
"""
from datetime import date, datetime, timezone
from dataclasses import replace
import re

from v6_ad_facts import LOG, Conflict, _pacific
from v6_metrics import PT, InvalidEvidence, bounds
from v6_store import canonical, digest

REASON="ambiguous_pacific_time"
_ID=re.compile(r"[1-9][0-9]{0,30}")
_PROOF=re.compile(r"[0-9a-f]{64}")
_RECORDS="""
 SELECT w.page_no,w.row_no,w.report_date,w.campaign_id,w.wall_time,w.proof_sha256,w.row_sha256,
        r.raw_payload,o.observed_at,o.row_count,
        NOT EXISTS(SELECT FROM v6.dwd_ad_operation_timeline d
           WHERE d.store_id=%s AND d.scope_id=%s AND d.batch_id=w.batch_id
             AND split_part(d.event_id,':',2)=w.page_no::text
             AND split_part(d.event_id,':',3)=w.row_no::text)
 FROM v6.sp_log_wall_clock w
 LEFT JOIN v6.ods_record r USING(batch_id,page_no,row_no)
 LEFT JOIN v6.ods_response o USING(batch_id,page_no)
 WHERE w.batch_id=%s ORDER BY w.page_no,w.row_no
"""


def _valid_clock(stamp,wall,day,observed):
    if not isinstance(stamp,str) or not isinstance(wall,datetime) or wall.tzinfo is not None:
        return False
    try:
        _pacific(stamp)
    except Conflict as exc:
        if str(exc)!="ambiguous_pacific_time":
            return False
    else:
        return False
    if wall!=datetime.fromisoformat(stamp) or wall.date()!=day:
        return False
    # Both possible instants must belong to this day and predate receipt.
    left,right=bounds(day)
    options={wall.replace(tzinfo=PT,fold=k).astimezone(timezone.utc) for k in (0,1)}
    return len(options)==2 and all(left<=at<right and at<=observed for at in options)


def reviewed_window(entry):
    b,first,last=entry
    return (b.endpoint==LOG and b.filters.get("operate_type")=="campaigns"
            and (first,last)==(date(2026,10,26),date(2026,11,1))
            and (b.source,b.pages,b.received)==("response",8,7719))


def account_days(db,ctx,profile,entry,projected,valid):
    candidate,first,last=entry
    if (not reviewed_window(entry) or candidate.state!="captured" or not valid or
            projected!=7713 or candidate.profile!=profile or
            db.execute("SELECT to_regclass('v6.sp_log_wall_clock') IS NOT NULL").fetchone()!=(True,)):
        return frozenset()
    rows=db.execute(_RECORDS,(ctx["store_id"],candidate.scope_id,candidate.batch_id)).fetchall()
    if len(rows)!=6 or len(rows)+projected!=candidate.received:
        return frozenset()
    positions=set()
    dates=set()
    proofs=set()
    for no,ordinal,day,cid,wall,proof,sha,raw,at,n,disjoint in rows:
        if not (day==last and isinstance(raw,dict) and disjoint is True
                and _ID.fullmatch(cid or "") and _PROOF.fullmatch(proof or "")
                and no==7 and n==1000 and 1<=ordinal<=n
                and at<=candidate.received_at and digest(canonical(raw))==sha
                and str(raw.get("profile_id"))==profile and str(raw.get("sid",ctx["sid"]))==str(ctx["sid"])
                and raw.get("sponsored_type")=="sp" and raw.get("operate_type")=="campaigns"
                and str(raw.get("profileId",profile))==profile and raw.get("currency_code") in (None,"USD")
                and str(raw.get("campaign_id"))==str(raw.get("object_id"))==cid
                and "ad_group_id" in raw and raw["ad_group_id"] is None
                and "ad_group_name" in raw and raw["ad_group_name"] is None
                and raw.get("report_date") in (None,str(day))
                and _valid_clock(raw.get("operate_time"),wall,day,at)):
            return frozenset()
        positions.add((no,ordinal))
        dates.add(day)
        proofs.add(proof)
    if len(positions)!=len(rows) or len(proofs)!=1:
        return frozenset()
    return frozenset(dates)


_UNORDERED = """SELECT page_no,row_no,wall_time FROM v6.sp_log_wall_clock
    WHERE batch_id=%s AND report_date=%s AND campaign_id=%s ORDER BY page_no,row_no"""


def _wall_records(db,ref,campaign):
    """Return only the granted campaign. Page order is not chronological."""
    result=[]
    for page,row,wall in db.execute(_UNORDERED,(ref.batch_id,ref.day,campaign)):
        if not (isinstance(wall,datetime) and _valid_clock(wall.isoformat(),wall,ref.day,ref.received_at)
                and type(page) is int and type(row) is int and page>0 and row>0):
            raise InvalidEvidence("invalid_day_only_evidence")
        result.append(dict(day=str(ref.day),local_time=wall.isoformat(sep=" "),occurred_at=None,
                           event_id=digest(canonical(["openapi/sp-log/1",ref.batch_id,page,row])),
                           dst_ambiguous=True,page=page,row=row))
    if not 1<=len(result)<=6 or len({r["event_id"] for r in result})!=len(result):
        raise InvalidEvidence("invalid_day_only_evidence")
    return result


def scoped(db,refs,campaign,*,unsequenced=None):
    """Only handle a validated day from select_batches, in its same snapshot.

    Never expose the affected campaign list. Missing registry evidence is
    not a negative match. A single hit withholds that day for this campaign.
    """
    if not _ID.fullmatch(campaign or ""):
        return refs
    result=None
    for key,r in refs.items():
        if r.state!="unprojected" or r.reason!=REASON:
            continue
        if (key!=(r.day,LOG,"campaigns") or r.endpoint!=LOG or r.variant!="campaigns" or
                r.source!="response" or not r.first_received_at or not r.received_at or
                not bounds(r.day)[1]<=r.first_received_at<=r.received_at):
            raise InvalidEvidence("invalid_day_only_evidence")
        allowed=db.execute("""SELECT count(*)>0 AND bool_and(campaign_id<>%s)
          FROM v6.sp_log_wall_clock WHERE batch_id=%s AND report_date=%s""",
          (campaign,r.batch_id,r.day)).fetchone()
        if allowed==(True,):
            if result is None:result=dict(refs)
            result[key]=replace(r,state="captured",reason=None)
        elif unsequenced is not None and allowed==(False,):
            unsequenced[r.day]=_wall_records(db,r,campaign)
    return result if result is not None else refs
