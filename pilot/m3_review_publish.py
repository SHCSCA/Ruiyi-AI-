"""W5 owner-side proof of a real SP report reread, never inferred from the calendar."""
from collections import defaultdict
from datetime import timedelta
import re

from v6_ad_routes import Candidate, ID, OK, QUERY, Scope, _pages_ok, _scope_ok
from v6_lingxing_pg import bound
from v6_metrics import InvalidEvidence, PT, bounds
from v6_release import require

STORE="GOTONOVO-US"
DAY=timedelta(days=1)
_HASH=re.compile("[a-f0-9]{64}")
_INVALID=(InvalidEvidence,KeyError,TypeError,ValueError,AttributeError,OverflowError)


def _context(db,release_id,profile):
    require(db.info.transaction_status==2,"review_transaction_required")
    row=db.execute("""SELECT m.release_id,m.sid,m.last_day,m.closed_through,m.ad_cutoff,m.scope_version,
               n.nspowner=current_user::regrole AND current_setting('transaction_read_only')='off'
          FROM w5.publish_manifest m JOIN w5.term_release r USING(store_id,sid,marketplace,release_id)
          JOIN pg_namespace n ON n.nspname='w5'
         WHERE m.store_id=%s AND m.marketplace='US'
           AND m.published_at<=transaction_timestamp() AND m.ad_cutoff<=transaction_timestamp()
           AND (CASE WHEN %s::bigint IS NULL THEN m.head ELSE m.release_id=%s END)
         """,(STORE,release_id,release_id)).fetchone()
    require(row and row[-1] and row[2]==row[3]+DAY,"review_release_binding")
    version,sid,last,end,cut,scope,_=row
    if db.info.dbname=="ruiyi" or profile is None:
        identity=bound(db)
        require(identity[:2]==(STORE,sid) and profile in (identity[2],None),"review_store_binding")
        profile=identity[2]
        import v6_focus as focus
        owners=dict(db.execute("""SELECT child_asin,parent_asin FROM w5.sys_scope_rule
                  WHERE store_id=%s AND sid=%s AND marketplace='US' AND scope_version=%s AND active""",
                  (STORE,sid,scope)))
        require(len(owners)==28 and len(focus.PARENTS)==4 and
                owners=={a:p for p in focus.PARENTS for a in focus.members(p)},"review_scope")
    else:
        require(db.info.dbname.startswith("test_") and db.info.port not in (5432,55471) and
                db.info.host in ("127.0.0.1","localhost","::1"),"review_fixture_only")
    require(re.fullmatch(ID,profile or ""),"review_profile")
    return dict(store=STORE,store_id=STORE,sid=sid,profile=profile,release_id=version,
                published=cut,last=last,first=end-29*DAY,closed=end)


def _report(ctx,day,variant,state,batch,header,pages):
    """A W12 success is necessary. Recheck exact page identity and all observation times."""
    if not header or state not in OK or not _HASH.fullmatch(batch or "") or not pages:
        return None
    try:
        b=Candidate(*header[:-2])
        if (b.batch_id!=batch or b.endpoint!=QUERY or b.source!="response" or b.state!=state
                or not b.verified or b.blocking or b.expected!=b.received or (b.received==0)!=(state=="empty")
                or not b.version.strip() or header[-2:]!=(day,day)
                or b.filters.get("target_type")!=variant or not _scope_ok(b,ctx)
                or str(b.filters.get("sponsored_type","sp")).lower()!="sp"
                or b.profile not in (None,ctx["profile"]) or not b.profile and state=="empty"
                or not _pages_ok(b,day,day,pages)):
            return None
        stamps=[r[-1] for r in pages]
        earliest=min(stamps)
        if not (earliest<=b.received_at<=ctx["published"]
                and day<earliest.astimezone(PT).date()==b.received_at.astimezone(PT).date()):
            return None
        return earliest
    except _INVALID:
        return None


def _daily(day,closed,keyword,target):
    if not keyword or not target or day>closed:
        return False,False
    # Pacific midnight handles 23 h / 25 h days; the last page alone is insufficient.
    return True,day<=closed-7*DAY and min(keyword,target)>=bounds(day+8*DAY)[0]


def _headers(db,ctx,bids):
    if not bids:
        return {},{}
    params=dict(ctx,bids=sorted(bids),endpoint=QUERY)
    headers={r[0]:r for r in db.execute("""SELECT batch_id,endpoint,scope_id,scope,sid,currency,contract_version,
                   received_at,source_kind,state,verified_at>=received_at,expected_rows,received_rows,
                   page_count,issues->'blocking' IS DISTINCT FROM '[]'::jsonb,first_day,last_day
              FROM v6.sys_batch
             WHERE store_id=%(store)s AND sid=%(sid)s AND endpoint=%(endpoint)s AND batch_id=ANY(%(bids)s::text[])
               AND received_at<=%(published)s AND verified_at<=%(published)s""",params)}
    pages=defaultdict(list)
    for bid,*row in db.execute("""SELECT batch_id,page_no,request,total,row_count,observed_at
               FROM v6.ods_response WHERE batch_id=ANY(%s::text[]) ORDER BY batch_id,page_no""",(list(headers),)):
        pages[bid].append(row)
    return headers,pages


def _project_days(db,ctx):
    # Immutable day hashes are shared by regular projections and W10 product-only heads.
    days=db.execute("""SELECT p.pacific_date,p.batch_id,t.keyword_state,t.target_state,t.keyword_batch,t.target_batch
           FROM w5.publish_day p JOIN w5.term_receipt t USING(store_id,sid,marketplace,pacific_date,batch_id)
           LEFT JOIN w5.review_day r USING(store_id,sid,marketplace,pacific_date,batch_id)
          WHERE p.store_id=%(store)s AND p.sid=%(sid)s AND p.marketplace='US' AND p.domain='ads'
            AND p.release_id=%(release_id)s AND p.pacific_date BETWEEN %(first)s AND %(closed)s
            AND r.batch_id IS NULL ORDER BY p.pacific_date""",ctx).fetchall()
    if not days:
        return 0
    refs={bid for row in days for bid in row[-2:] if bid}
    headers,pages=_headers(db,ctx,refs)
    records=[]
    for day,key,ks,ts,kw,target in days:
        first=_report(ctx,day,"keyword",ks,kw,headers.get(kw),pages.get(kw))
        second=_report(ctx,day,"target",ts,target,headers.get(target),pages.get(target))
        complete,late=_daily(day,ctx["closed"],first,second)
        records.append((STORE,ctx["sid"],day,key,complete,late))
    with db.cursor() as cur:
        cur.executemany("""INSERT INTO w5.review_day
           (store_id,sid,marketplace,pacific_date,batch_id,complete,rechecked)
           VALUES(%s,%s,'US',%s,%s,%s,%s)""",records)
    return len(records)


def negative_time(day,refs,cutoff):
    """Both lists, including empty ones, must have an independent and verifiable timestamp."""
    if len(refs)!=2 or {r.variant for r in refs}!={"keyword","target"}:
        return None
    if (len({r.batch_id for r in refs})!=2 or any(r.state not in OK or not r.first_received_at
           or not r.received_at or r.day!=day or not _HASH.fullmatch(r.batch_id or "")
           or not r.first_received_at<=r.received_at<=cutoff
           or not r.first_received_at.astimezone(PT).date()==r.received_at.astimezone(PT).date()==day
           for r in refs)):
        return None
    return min(r.first_received_at for r in refs)


def _replay_negative(db,ctx,cids):
    """Install on an existing head. Reuse the original #53 source selector, never today's wall clock."""
    from v6_focus_negative_days import _calendar,_PATH
    day=ctx["last"]
    lo,hi=bounds(day)
    params=dict(ctx,lo=lo,hi=hi,endpoint=_PATH)
    # One store-wide read for all ordinary campaigns. A specific capture cannot
    # lend evidence to any other campaign, even if both lists happen to be empty.
    scoped={c for c, in db.execute("""SELECT DISTINCT scope#>>'{filters,campaign_id}'
           FROM v6.sys_batch WHERE store_id=%(store)s AND sid=%(sid)s AND endpoint=%(endpoint)s
            AND scope#>>'{filters,campaign_id}' IS NOT NULL
            AND received_at>=%(lo)s AND received_at<%(hi)s AND received_at<=%(published)s""",params)}
    if db.execute("SELECT to_regclass('v6.negative_coverage') IS NOT NULL").fetchone()==(True,):
        scoped.update(c for c, in db.execute("""SELECT DISTINCT campaign_id::text
             FROM v6.negative_coverage WHERE store_id=%(store)s AND sid=%(sid)s AND profile_id=%(profile)s
              AND campaign_id IS NOT NULL AND received_at>=%(lo)s AND received_at<%(hi)s
              AND received_at<=%(published)s""",params))
    known={}
    for cid in sorted(cids):
        key=cid if cid in scoped else None
        if key not in known:
            q=Scope(day,day,ctx["profile"],key,None,STORE,ctx["release_id"])
            try:
                refs=list(_calendar(db,ctx,q,[day])[day].values())
                known[key]=negative_time(day,refs,ctx["published"])
            except _INVALID:
                known[key]=None
        yield cid,known[key]


def _negatives(db,ctx,seen):
    groups=db.execute("""SELECT p.batch_id,g.campaign_id,g.group_id,g.campaign_parents,g.negative_complete
          FROM w5.publish_day p JOIN w5.dm_ad_group_daily g USING(store_id,sid,marketplace,pacific_date,batch_id)
          LEFT JOIN w5.review_negative n USING(store_id,sid,marketplace,pacific_date,batch_id,campaign_id,group_id)
         WHERE p.store_id=%(store)s AND p.sid=%(sid)s AND p.marketplace='US'
           AND p.release_id=%(release_id)s AND p.domain='ads' AND p.pacific_date=%(last)s
           AND n.group_id IS NULL AND cardinality(g.campaign_parents)>0
           AND g.parents<@g.campaign_parents""",ctx).fetchall()
    if not groups:
        return 0
    missing={cid for _,cid,_,_,complete in groups if complete and cid not in seen}
    if missing:
        seen={**seen,**dict(_replay_negative(db,ctx,missing))}
    values=[]
    for batch,cid,gid,parents,ok in groups:
        at=seen.get(cid) if ok else None
        values.append((STORE,ctx["sid"],ctx["last"],batch,cid,gid,sorted(parents),at is not None,at))
    with db.cursor() as cur:
        cur.executemany("""INSERT INTO w5.review_negative
           (store_id,sid,marketplace,pacific_date,batch_id,campaign_id,group_id,parents,complete,observed_at)
           VALUES(%s,%s,'US',%s,%s,%s,%s,%s,%s,%s)""",values)
    return len(values)


def project(db,release_id=None,*,profile=None,negative_times=None):
    """Called inside W5's publication transaction, or once on the current approved head after installation."""
    ctx=_context(db,release_id,profile)
    inserted=_project_days(db,ctx)
    negatives=_negatives(db,ctx,negative_times or {})
    rollup=None
    if db.execute("SELECT to_regclass('w5.review_window') IS NOT NULL").fetchone()==(True,):
        from m3_review_rollup import project as publish_terms
        rollup=publish_terms(db,ctx["release_id"])
    return dict(new_days=inserted,new_groups=negatives,rollup=rollup)
