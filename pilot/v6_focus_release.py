"""An independent immutable daily manifest for the 28-child PC pilot.

The initial history references the published store version. A closed date
can move only through a separately audited, scoped OpenAPI recheck.
No receipt is collected by this module and no legacy table is modified.
"""
from datetime import date,datetime,timedelta
import re

from psycopg.pq import TransactionStatus
import v6_focus as focus
import v6_focus_capture as capture
from v6_ad_host import _product_capacity as _capacity
from v6_ad_pulse import _hour
from v6_focus_schema import COLUMNS
from v6_lingxing_pg import bound
from v6_metrics import InvalidEvidence, PT, PERFORMANCE
from v6_release import days,head as legacy_head,manifest_hash,product_scope,require
from v6_store import canonical,digest


DAY=timedelta(days=1)
ANCHOR_ID=564
ANCHOR_DAY=date(2026,12,15)
FIRST=ANCHOR_DAY-364*DAY
EFFECTIVE=ANCHOR_DAY-DAY
LOCK="ruiyi:gotonovo-us:focus-publication/1"
_HEX=re.compile("[a-f0-9]{64}")
_COLS=("row_no","child_asin","parent_asin","seller_skus","raw_payload",*COLUMNS)


def _window(mapping,first,last):
    require(type(first) is date and type(last) is date and first<=last and isinstance(mapping,dict)
            and (last-first).days+1==len(mapping)
            and len(set(mapping.values()))==len(mapping)
            and all(isinstance(k,str) and _HEX.fullmatch(k) for k in mapping.values())
            and set(mapping)==set(days(first,last)),"invalid_focus_calendar")


def _next(previous,first,today,changes,*,recovered=None):
    live=[today-2*DAY,today-DAY,today]
    require(set(changes)==set(live) and live[0]>=EFFECTIVE,"incomplete_focus_round")
    result=dict(previous)
    last=max(result,default=None)
    _window(result,first,last)
    recovered={} if recovered is None else recovered
    bootstrap=last==EFFECTIVE-DAY and today==EFFECTIVE+2*DAY
    # The only replaceable day to the left of the rolling window is the
    # previous publication's intraday tail. Require every intervening close.
    if last not in live and not bootstrap:
        require(EFFECTIVE<=last<live[0] and set(recovered)==set(days(last,live[0]-DAY)),
                "focus_backfill_required")
    else:
        require(not recovered,"invalid_focus_calendar")
    if last<today and not bootstrap:
        require(result[last] not in changes.values() and result[last] not in recovered.values(),
                "stale_focus_close")
    result.update(recovered)
    result.update(changes)
    _window(result,first,today)
    return dict(sorted(result.items()))


def _checked(ctx,record):
    (release,store,sid,scope,first,effective,last,observed,stamp,items,sha,anchor,previous)=record
    require(ctx["store_id"]==store and ctx["sid"]==sid and ctx["stage"]=="preview"
            and scope==focus.data_scope(sid) and anchor==ANCHOR_ID and first==FIRST and effective==EFFECTIVE
            and focus.MIN_RELEASE<=release<=focus.MAX_RELEASE and (previous is None or previous<release)
            and observed<=stamp and observed.astimezone(PT).date()==stamp.astimezone(PT).date()==last
            and isinstance(items,dict) and last>=effective+2*DAY,"invalid_focus_manifest")
    try:
        batches={date.fromisoformat(k):v for k,v in items.items() if type(k) is str and type(v) is str}
    except ValueError:
        raise InvalidEvidence("invalid_focus_calendar") from None
    require(len(batches)==len(items) and all(k.isoformat() in items for k in batches),"invalid_focus_calendar")
    _window(batches,first,last)
    require(sha==manifest_hash("preview",store,scope,batches),"invalid_focus_manifest")
    return dict(store_id=store,sid=sid,scope_id=scope,stage="preview",first=first,last=last,intraday=True,
                release_id=release,release_kind="focus",batches=dict(sorted(batches.items())),
                published=stamp,closed_through=last-DAY,local_closed_days=(),product_received_at=observed,
                effective_day=effective,legacy_release_id=anchor,manifest_sha256=sha)


def head(db,ctx,release_id=None,*,allow_empty=False):
    require(ctx["stage"]=="preview" and ctx["store_id"].lower()=="gotonovo-us"
            and (release_id is None or type(release_id) is int and focus.MIN_RELEASE<=release_id<=focus.MAX_RELEASE),
            "focus_release_unavailable")
    # Rank before validating time. A clock rollback must not silently select
    # the previous publication in place of an invalid or future head.
    row=db.execute("""SELECT CASE WHEN published_at<=statement_timestamp() THEN release_id END,
                 store_id,sid,scope_id,first_day,effective_day,last_day,
                 product_received_at,published_at,batches,manifest_sha256,legacy_release_id,previous_id
          FROM v6.focus_manifest WHERE store_id=%s AND sid=%s AND scope_id=%s
           AND (%s::bigint IS NULL OR release_id=%s)
          ORDER BY release_id DESC LIMIT 1""",
            (ctx["store_id"],ctx["sid"],focus.data_scope(ctx["sid"]),release_id,release_id)).fetchone()
    if not row and allow_empty and release_id is None:
        return None
    require(bool(row) and type(row[0]) is int and (release_id is None or row[0]==release_id),"focus_release_unavailable")
    return _checked(ctx,row)


def _seed(db,ctx,scope_id):
    store,sid=ctx['store_id'],ctx['sid']
    legacy=product_scope(sid)
    origin=legacy_head(db,store,legacy,"preview",ANCHOR_ID)
    require(origin and origin["release_id"]==ANCHOR_ID and origin["first"]<=FIRST
            and origin["closed_through"]==ANCHOR_DAY,"invalid_focus_anchor")
    calendar={d:origin["batches"][d] for d in days(FIRST,EFFECTIVE-DAY)}
    _window(calendar,FIRST,EFFECTIVE-DAY)
    require(not db.execute("SELECT EXISTS(SELECT FROM v6.focus_origin WHERE store_id=%s)",(store,)).fetchone()[0],
            "unexpected_focus_seed")
    inserted=db.execute("""INSERT INTO v6.focus_origin
          (store_id,sid,scope_id,batch_id,report_date,legacy_release_id,legacy_scope,received_at)
        SELECT r.store_id,b.sid,%s,r.batch_id,r.report_date,r.release_id,r.scope_id,b.received_at
        FROM v6.sys_release_day r JOIN v6.sys_batch b USING(store_id,scope_id,batch_id)
        WHERE r.store_id=%s AND r.scope_id=%s AND r.release_id=%s AND r.report_date BETWEEN %s AND %s
          AND b.first_day=r.report_date AND b.last_day=r.report_date AND b.sid=%s AND b.currency='USD'
          AND b.received_at<=b.verified_at AND b.verified_at<=%s AND b.endpoint=%s
          AND b.state='checked' AND b.issues->'blocking'='[]'::jsonb
          AND b.source_kind IN ('response','extracted') AND b.expected_rows=b.received_rows AND b.received_rows>=28
          AND (b.received_at AT TIME ZONE 'America/Los_Angeles')::date>r.report_date
        RETURNING report_date,batch_id""",(scope_id,store,legacy,ANCHOR_ID,FIRST,EFFECTIVE-DAY,
                                          sid,origin["published"],PERFORMANCE)).fetchall()
    require(len(inserted)==len(calendar) and dict(inserted)==calendar,"invalid_focus_seed")
    return calendar


def _close_days(previous,now):
    frozen=now.astimezone(PT).date()-3*DAY
    if previous is None or previous["last"]>frozen:
        return []
    first=previous["last"]
    require(previous["intraday"] and previous["closed_through"]==first-DAY
            and first>=EFFECTIVE and first in previous["batches"],"stale_focus_close")
    return days(first,frozen)


def missing_closes(db,scope,ctx,now):
    """Plan only an interrupted publication's tail, never an arbitrary date."""
    require(not focus.independent() and scope[:2]==(ctx["store_id"],ctx["sid"]),
            "invalid_focus_binding")
    previous=head(db,ctx,allow_empty=True)
    suffix=_close_days(previous,now)
    if not suffix:
        return {}
    first=suffix[0]
    # The published tail must itself be intact. Losing the original is not
    # authorization to replace a previously published fact.
    key=previous["batches"][first]
    at,_,_,_=capture._read(db,scope,first,key,now)
    require(at==previous["product_received_at"] and at.astimezone(PT).date()==first,
            "stale_focus_close")
    plan={}
    for day in suffix:
        latest=capture._latest(db,scope,day)
        if latest is None:
            require(day!=first,"stale_focus_close")
        else:
            rid,seen=latest
            # A damaged latest receipt is fatal, even when an older copy is
            # available. Reuse validated post-close bytes across restarts.
            stamp,_,_=capture.project_receipt(db,scope,day,rid,now)
            require(stamp==seen and (stamp>previous["published"] or
                    (day==first and rid==key)),"stale_focus_close")
            if seen.astimezone(PT).date()>day:
                continue
        require(3<=(now.astimezone(PT).date()-day).days<=365,"focus_backfill_required")
        plan[day]=(previous["release_id"],previous["manifest_sha256"],_hour(now),latest)
    return plan


def confirm_close(db,scope,ctx,day,now,planned):
    """Recheck the pinned publication under both session locks at either end of I/O."""
    from v6_focus_job import LOCK as job_lock, _OWNED
    previous=head(db,ctx)
    require(not focus.independent() and scope[:2]==(ctx["store_id"],ctx["sid"])
            and day in _close_days(previous,now) and 3<=(now.astimezone(PT).date()-day).days<=365
            and (previous["release_id"],previous["manifest_sha256"],_hour(now))==planned[:3],
            "focus_input_changed")
    locks=[job_lock,f"ruiyi:focus-product:{scope[0]}:{day}"]
    require(db.execute(_OWNED,(locks,)).fetchone()==(True,),"focus_lock_lost")


def _local_closes(db,scope,previous,now):
    """Find the exact missing suffix, without consulting a live reader."""
    suffix=_close_days(previous,now)
    if not suffix:
        return {}
    found={}
    for day in suffix:
        # Never promote an older original when the latest one is bad.
        latest=capture._latest(db,scope,day)
        require(latest is not None,"focus_backfill_required")
        key,at=latest
        require(isinstance(at,datetime) and at.utcoffset() is not None and isinstance(key,str)
                and _HEX.fullmatch(key) and previous["published"]<at<=now and at.astimezone(PT).date()>day
                and key!=previous["batches"].get(day),"stale_focus_close")
        found[day]=(key,at)
    timely=db.execute("""SELECT count(*),bool_and(acquired_at<=received_at AND received_at<=%s)
         FROM lx_source.receipt WHERE store_id=%s AND receipt_id=ANY(%s::text[])""",
         (now,scope[0],[key for key,_ in found.values()])).fetchone()
    require(timely==(len(found),True),"stale_focus_close")
    return found


def _materialize(db,scope,when,day,key,scope_id,*,closed_at=None,reviewed=False):
    at,rows,origin=capture.project_receipt(db,scope,day,key,when)
    require(origin in (capture.OPENAPI_ORIGIN,capture.MCP_ORIGIN),"invalid_focus_projection")
    if reviewed:
        require(origin==capture.OPENAPI_ORIGIN and closed_at==at and max(FIRST,at.astimezone(PT).date()-60*DAY)<=day
                and day<=at.astimezone(PT).date()-3*DAY and at<=when
                and at.astimezone(PT).date()==when.astimezone(PT).date() and len(rows)==28,
                "invalid_recheck_time")
    elif closed_at is None:
        require(at<=when and _hour(when)==_hour(at) and len(rows)==28,"stale_focus_round")
    else:
        require(EFFECTIVE<=day<=when.astimezone(PT).date()-3*DAY and day<at.astimezone(PT).date()
                and at==closed_at and at<=when and len(rows)==28,"stale_focus_close")
    return _store_rows(db,scope,day,key,scope_id,at,rows)


def _store_rows(db,scope,day,key,scope_id,at,rows):
    require(len(rows)==28 and [r["row_no"] for r in rows]==list(range(1,29))
            and {r["child_asin"] for r in rows}==focus.CHILDREN and
            all(r["child_asin"] in focus.members(r["parent_asin"]) for r in rows),
            "focus_members_incomplete")
    fact_key=digest(canonical([scope_id,str(day),rows]))
    cols=','.join(_COLS)
    args=','.join('%s::jsonb' if k=='raw_payload' else '%s' for k in _COLS)
    if db.execute("SELECT 1 FROM v6.focus_item WHERE fact_key=%s LIMIT 1",(fact_key,)).fetchone() is None:
        with db.cursor() as cur:
            cur.executemany(f"INSERT INTO v6.focus_item (fact_key,{cols}) VALUES(%s,{args})",
                [(fact_key,*(canonical(r[k]) if k=='raw_payload' else r[k] for k in _COLS)) for r in rows])
    stored=db.execute(f"SELECT {cols} FROM v6.focus_item WHERE fact_key=%s ORDER BY row_no",(fact_key,)).fetchall()
    require(len(stored)==28 and [dict(zip(_COLS,row,strict=True)) for row in stored]==rows,
            "focus_readback_difference")
    values=(scope[0],scope[1],scope_id,key,day,key,fact_key,at)
    db.execute("""INSERT INTO v6.focus_origin(store_id,sid,scope_id,batch_id,report_date,receipt_id,
                    fact_key,received_at) VALUES(%s,%s,%s,%s,%s,%s,%s,%s)
                 ON CONFLICT(batch_id) DO NOTHING""",values)
    require(db.execute("""SELECT store_id,sid,scope_id,batch_id,report_date,receipt_id,fact_key,received_at
                   FROM v6.focus_origin WHERE batch_id=%s""",(key,)).fetchone()==values,"focus_origin_difference")
    return at


def _verify_dates(db,ctx,start,end):
    store,scope,release=ctx["store_id"],ctx["scope_id"],ctx["release_id"]
    rows=db.execute("""SELECT r.report_date,r.batch_id,b.received_at,b.source_updated_at,b.source_kind,
          b.endpoint,b.sid,b.currency,b.state,b.verified_at,b.first_day,b.last_day,b.issues->'blocking'='[]'::jsonb,
          b.expected_rows,b.received_rows
       FROM v6.focus_release_day r JOIN v6.focus_batch b USING(store_id,scope_id,batch_id)
       WHERE r.release_id=%s AND r.store_id=%s AND r.scope_id=%s AND r.report_date BETWEEN %s AND %s
       ORDER BY r.report_date""",(release,store,scope,start,end)).fetchall()
    require([r[0] for r in rows]==days(start,end),"focus_day_gap")
    # The view only admits pre-boundary targeted rows backed by the
    # immutable recheck chain. Verify their release and source as well.
    revised={d:key for d,key,_,_,source,*_ in rows if d<EFFECTIVE and source=="lingxing_openapi"}
    if revised:
        history="v6.focus_review_history" if db.execute(
            "SELECT to_regclass('v6.focus_review_history') IS NOT NULL").fetchone()==(True,) else "v6.focus_recheck"
        checked=db.execute(f"""SELECT a.report_date,a.batch_id
                FROM {history} a JOIN lx_source.receipt t
                  ON t.store_id=a.store_id AND t.receipt_id=a.batch_id
                WHERE a.store_id=%s AND a.scope_id=%s AND a.sid=%s AND a.release_id<=%s
                  AND a.checked_at<=%s AND a.checked_at=t.acquired_at AND a.batch_id<>a.prior_batch_id
                  AND a.source_sha256=t.byte_sha256 AND t.origin='lingxing-openapi'
                  AND a.batch_id=ANY(%s::text[])""",
                (store,scope,ctx["sid"],release,ctx["published"],list(revised.values()))).fetchall()
        require(len(checked)==len(revised) and dict(checked)==revised,"unverified_recheck_day")
    for day,bid,at,_,source,endpoint,sid,currency,state,checked,first,last,clean,n,m in rows:
        require(ctx["batches"].get(day)==bid and first==last==day and sid==ctx["sid"] and currency=="USD"
                and checked and at<=checked<=ctx["published"] and state=="checked" and clean and n==m==28
                and ((day<EFFECTIVE and source in ("response","extracted") and endpoint==PERFORMANCE)
                     or (day>=EFFECTIVE and source=="lingxing_mcp" and endpoint==capture.PRODUCT_ASIN)
                     or ((day>=EFFECTIVE or revised.get(day)==bid)
                         and source=="lingxing_openapi" and endpoint==PERFORMANCE))
                and (at.astimezone(PT).date()==day if day==ctx["last"] else at.astimezone(PT).date()>day),
                "invalid_focus_day")
        if day==ctx["last"]:
            require(at==ctx["product_received_at"],"invalid_focus_latest")
    detail=db.execute("""SELECT r.report_date,count(*),count(DISTINCT d.child_asin),
                         bool_and(d.sid=%s AND d.currency_code='USD' AND d.source_scope='asin')
          FROM v6.focus_release_day r JOIN LATERAL
              (SELECT * FROM v6.focus_product_daily f WHERE f.store_id=r.store_id AND f.scope_id=r.scope_id
                AND f.batch_id=r.batch_id AND f.report_date=r.report_date OFFSET 0) d ON TRUE
          WHERE r.release_id=%s AND r.store_id=%s AND r.scope_id=%s AND r.report_date BETWEEN %s AND %s
            AND d.report_date BETWEEN %s AND %s GROUP BY 1 ORDER BY 1""",
          (ctx['sid'],release,store,scope,start,end,start,end)).fetchall()
    require(detail==[(d,28,28,True) for d in days(start,end)],"focus_members_incomplete")
    return rows


def publish(db):
    """Archive and publish are separate. Never substitute another date or an old round."""
    capture._service(db)
    require(not focus.independent() and db.info.transaction_status==TransactionStatus.IDLE,
            "dedicated_focus_writer_required")
    with db.transaction():
        db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
        require(db.execute("SELECT pg_try_advisory_xact_lock(hashtextextended(%s,0))",(LOCK,)).fetchone()==(True,),
                "focus_publisher_busy")
        _capacity(db)
        scope=bound(db)
        legacy=capture._context(db,scope)
        store,sid,_=scope
        scope_id=focus.data_scope(sid)
        now=capture._clock(db)
        today=now.astimezone(PT).date()
        previous=head(db,legacy,allow_empty=True)
        old=previous["batches"] if previous else _seed(db,legacy,scope_id)
        changes={}
        for day in days(today-2*DAY,today):
            latest=capture._latest(db,scope,day)
            require(latest is not None and latest[1]<=now and _hour(latest[1])==_hour(now),
                    "incomplete_focus_round")
            changes[day]=latest[0]
        local=_local_closes(db,scope,previous,now)
        mapping=_next(old,FIRST,today,changes,recovered={d:key for d,(key,_) in local.items()})
        if previous and mapping==old:
            _verify_dates(db,previous,today-2*DAY,today)
            return dict(status="preserved",release_id=previous["release_id"],recovered_days=0)
        if previous:
            require(previous["product_received_at"]<now and previous["last"]<=today,
                    "stale_focus_publication")
        for day,(key,stamp) in local.items():
            _materialize(db,scope,now,day,key,scope_id,closed_at=stamp)
        observed={day:_materialize(db,scope,now,day,key,scope_id) for day,key in changes.items()}
        require(_hour(capture._clock(db))==_hour(now),"focus_hour_changed")
        signature=manifest_hash("preview",store,scope_id,mapping)
        rid,=db.execute("""INSERT INTO v6.focus_manifest(store_id,sid,scope_id,previous_id,legacy_release_id,
                         first_day,effective_day,last_day,product_received_at,batches,manifest_sha256)
             VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s::jsonb,%s) RETURNING release_id""",
             (store,sid,scope_id,previous["release_id"] if previous else None,ANCHOR_ID,FIRST,EFFECTIVE,today,
              observed[today],canonical({str(d):v for d,v in mapping.items()}),signature)).fetchone()
        result=head(db,legacy,rid)
        require(result["batches"]==mapping,"focus_publication_difference")
        _verify_dates(db,result,FIRST if not previous else min(local,default=today-2*DAY),today)
        _capacity(db)
        finished=capture._clock(db)
        require(now<=result["published"]<=finished and _hour(finished)==_hour(now),"focus_hour_changed")
        from w5_signal import published
        published(db)
        return dict(status="published",release_id=rid,first=str(FIRST),last=str(today),
                    legacy_days=(EFFECTIVE-FIRST).days,targeted_days=(today-EFFECTIVE).days+1,
                    recovered_days=len(local),new_days=sum(key!=old.get(d) for d,key in changes.items()))
