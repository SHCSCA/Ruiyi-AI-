"""Pacific midnight cutover. Only the existing hourly service may advance the permanent calendar."""
from contextlib import ExitStack
from datetime import timedelta
import time

import v6_focus as focus
import v6_focus_capture as capture
import v6_focus_job as hourly
import v6_focus_openapi as api
import v6_focus_release as publication
import v6_primary as primary
from v6_focus_recheck import _guard,_new_manifest
from v6_metrics import PT,PERFORMANCE,bounds
from v6_release import days,require
from w5_publish import capacity
from w5_signal import published
from w11_archive import pending
from w11_slot import amounts

DAY=timedelta(days=1)


def plan(prior,today):
    # The bootstrap at the right edge is required by the existing sealed
    # calendar. After it, no hourly or 15-minute copies enter permanent PG.
    last=prior["last"]
    require(last in prior["batches"] and prior["closed_through"]==last-DAY and
            0<=(today-last).days<=365,"focus_backfill_required")
    return days(last,today) if last<today else []


def _seal(db,scope,ctx,day,stamp,rows):
    require(day<ctx["last"] and day<stamp.astimezone(PT).date() and
            stamp<=ctx["published"],"stale_focus_close")
    key=ctx["batches"][day]
    calculated=amounts(rows)
    confirmed=db.execute("""SELECT sum(amount),sum(spend),sum(ad_sales_amount),sum(order_items),sum(volume)
           FROM v6.focus_product_daily WHERE store_id=%s AND sid=%s AND scope_id=%s
             AND batch_id=%s AND report_date=%s AND captured_at=%s AND currency_code='USD' AND source_scope='asin'
           HAVING count(*)=28 AND count(DISTINCT child_asin)=28 AND count(DISTINCT parent_asin)=4""",
           (*scope[:2],ctx["scope_id"],key,day,stamp)).fetchone()
    require(confirmed==calculated,"close_amount_difference")
    tail=db.execute("""SELECT batch_id,member_count FROM w5.intraday_head
            WHERE store_id=%s AND sid=%s AND pacific_date=%s""",(*scope[:2],day)).fetchone()
    # Business cutoff and supplier observation are deliberately separate instants.
    minute=bounds(day)[1]-timedelta(minutes=1)
    record=(scope[0],day,ctx["release_id"],key,minute,stamp,*(tail or (None,0)))
    db.execute("""INSERT INTO v6.focus_day_close(store_id,report_date,release_id,final_batch,
            close_minute,observed_at,last_member,member_count) VALUES(%s,%s,%s,%s,%s,%s,%s,%s)
            ON CONFLICT DO NOTHING""",record)
    require(db.execute("""SELECT store_id,report_date,release_id,final_batch,close_minute,observed_at,
            last_member,member_count FROM v6.focus_day_close WHERE store_id=%s AND report_date=%s""",
            (scope[0],day)).fetchone()==record,"close_marker_difference")


def commit(db,scope,legacy,prior,today,observed):
    """Run in one transaction. No lookups or writes to an upstream inside it."""
    selected=plan(prior,today)
    require(selected and list(observed)==selected and prior["scope_id"]==focus.data_scope(scope[1])
            and scope[:2]==(prior["store_id"],prior["sid"]),"incomplete_focus_round")
    mapping=prior["batches"].copy()
    projected={}
    for day,(stamp,raw) in observed.items():
        require(prior["published"]<stamp and stamp.astimezone(PT).date()==today,"stale_focus_close")
        _,rows=api.decode(scope,day,api.query(scope[1],day),raw)
        amounts(rows)
        attrs=capture._attrs(scope,day,legacy,stamp,None,origin=capture.OPENAPI_ORIGIN)
        key,created=capture.receipt(db,scope[0],capture.OPENAPI_ORIGIN,PERFORMANCE,stamp,raw,attrs)
        require(created and capture._latest(db,scope,day)==(key,stamp),"focus_receipt_not_unique")
        mapping[day]=key
        projected[day]=rows
        publication._store_rows(db,scope,day,key,prior["scope_id"],stamp,rows)
    version=_new_manifest(db,dict(prior,last=today,product_received_at=observed[today][0]),mapping)
    ctx=publication.head(db,legacy,version)
    require(ctx["batches"]==mapping and ctx["closed_through"]==today-DAY,"focus_publication_difference")
    publication._verify_dates(db,ctx,prior["last"],today)
    for day in selected[:-1]:
        _seal(db,scope,ctx,day,observed[day][0],projected[day])
    published(db)
    return version


def roll(db):
    capture._service(db)
    focus.require_private_roster()
    require(not focus.independent(),"dedicated_focus_writer_required")
    with _guard(db,hourly.LOCK),ExitStack() as stack:
        capacity(db)
        scope=hourly.bound(db)
        archived=pending(db,scope)
        legacy=capture._context(db,scope)
        prior=publication.head(db,legacy)
        start=capture._clock(db)
        today=start.astimezone(PT).date()
        selected=plan(prior,today)
        if not selected:
            return dict(status="preserved",release_id=prior["release_id"],indexed=archived)
        with primary.session():
            reader=primary.current_primary()
            require(reader is not None,"missing_explicit_connector")
            reader.single_attempt=True
            budget=hourly._Round(db,scope,start,time.sleep,time.monotonic())
            observed={}
            for day in selected:
                stack.enter_context(_guard(db,f"ruiyi:focus-product:{scope[0]}:{day}"))
                budget.ready()
                params,raw=reader.read(scope[1],day,sorted(focus.CHILDREN),budget._before_rpc)
                stamp=budget._clock()
                api.decode(scope,day,params,raw)
                observed[day]=(stamp,raw)
        capture._service(db)
        with _guard(db,publication.LOCK),db.transaction():
            db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
            require(db.execute("SELECT pg_try_advisory_xact_lock(hashtextextended(%s,0))",
                    ("v6:preview-daemon:"+scope[0],)).fetchone()==(True,),"focus_publisher_busy")
            capacity(db)
            require(hourly.bound(db)==scope and capture._context(db,scope)==legacy
                    and publication.head(db,legacy)==prior,"focus_input_changed")
            budget._clock()
            version=commit(db,scope,legacy,prior,today,observed)
            capacity(db)
            budget._clock()
        archived+=pending(db,scope)
        return dict(status="published",release_id=version,closed=len(selected)-1,indexed=archived)
