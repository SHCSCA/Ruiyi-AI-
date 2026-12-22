"""Validate a historical intraday observation *inside* a closed group read.

Never grants group access or substitutes a historical roster for a closed
business day. The caller has already proved the complete post-close product
set. The observed release must independently prove the same complete ASINs
with at least one active pilot product. No publication or provider changes.
"""
from datetime import date
import re

import v6_ad_routes as ads
import v6_focus as focus
import v6_focus_release as publication
import v6_native_group_window as native
from v6_deployment import DATABASE
from v6_group_archive import _scope
from v6_group_sources import _verified
from v6_metrics import PT
from v6_release import require


def _check(ok):
    require(ok,"unverified_group_observation")


# No product predicate before enumerating the whole original group. Include
# zero-activity and archived ads. A missing or unknown child vetoes the day.
_CHILDREN="""
    SELECT DISTINCT CASE WHEN coalesce(raw_payload->>'currency','USD')='USD'
                         THEN raw_payload->>'asin' END FROM v6.ods_record
     WHERE batch_id=%s AND raw_payload->>'campaign_id'=%s AND raw_payload->>'ad_group_id'=%s
"""
_DAILY="""
    SELECT d.child_asin,d.parent_asin
      FROM v6.focus_product_daily d JOIN v6.focus_batch b
        ON b.store_id=d.store_id AND b.scope_id=d.scope_id AND b.batch_id=d.batch_id AND b.sid=d.sid
     WHERE d.store_id=%s AND d.scope_id=%s AND d.sid=%s AND d.report_date=%s AND d.batch_id=%s
       AND d.source_scope='asin' AND d.currency_code='USD' AND d.captured_at=b.received_at
"""
# A separately sealed observation of this same group cannot grant access.
# Even a conflicting inactive sibling must block historical comparison.
_CONFLICT="""
    SELECT EXISTS (
      SELECT FROM lx_source.product_day_batch b
      JOIN lx_source.product_day_item p USING(store_id,capture_id)
       WHERE b.store_id=%s AND b.sid=%s AND b.profile_id=%s AND b.report_day=%s AND b.sealed_at<=%s
         AND p.campaign_id=%s AND p.group_id=%s AND p.ad_type='SP'
         AND (p.child_asin IS NULL OR NOT(p.child_asin=ANY(%s::text[]))))
"""


def read_links(db,prev_ctx,q,day,approved_children):
    _verified(prev_ctx)
    scope=_scope(db,prev_ctx)
    cid,gid=q.campaign_id,q.ad_group_id
    _check(db.info.dbname==DATABASE and (q.store_id,q.profile_id)==(scope[0],scope[2])
           and q.release_id==prev_ctx["release_id"] and focus.MIN_RELEASE<=q.release_id<=focus.MAX_RELEASE
           and type(day) is date and q.start==day==q.end==prev_ctx["last"]
           and prev_ctx["published"].astimezone(PT).date()==day and prev_ctx.get("intraday") is True
           and day in prev_ctx["batches"] and prev_ctx["closed_through"]<day
           and q.ad_type=="SP" and all(type(s) is str and re.fullmatch(ads.ID,s) for s in (cid,gid))
           and scope[2] not in (cid,gid) and type(approved_children) in (frozenset,set)
           and approved_children and approved_children<=focus.CHILDREN)
    publication._verify_dates(db,prev_ctx,day,day)
    daily=db.execute(_DAILY,(scope[0],prev_ctx["scope_id"],scope[1],day,prev_ctx["batches"][day])).fetchall()
    _check(len(daily)==len(focus.CHILDREN)==28 and {c for c,_ in daily}==focus.CHILDREN
           and all(c in focus.members(p) for c,p in daily))
    key=day,ads.PRODUCT,""
    ref=ads.select_batches(db,prev_ctx,day,day,scope[2],[ads.PRODUCT])[key]
    _check(native._batch(prev_ctx,key,ref)=="ok" and ref.state=="captured"
           and ref.reason=="intraday_as_of_release" and ref.rows>0)
    children={a for a, in db.execute(_CHILDREN,(ref.batch_id,cid,gid))}
    _check(children==approved_children)
    conflict=db.execute(_CONFLICT,(*scope,day,prev_ctx["published"],cid,gid,sorted(children))).fetchone()
    _check(conflict==(False,))
    # Reconcile original and projected positions and amounts in both
    # directions, using the complete verified ASIN set, before returning.
    members=sorted(children)
    rows,_=native._rows(db,scope,cid,gid,native._columns(q.window),{ref.batch_id:ref},{day:(members,members)})
    _check(any(any(v is not None and v>0 for v in row[:3]) for row in rows.get(ref.batch_id,())))
    return {(day,cid,gid):(members,members)}
