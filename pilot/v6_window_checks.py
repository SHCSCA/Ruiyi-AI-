"""Release-pinned sync badges. Only the three current windows, in a single snapshot."""
from datetime import datetime, timedelta

from v6_metrics import ADDITIVE, PERFORMANCE, PT
from v6_readiness import _proof_matches, _totals_ok
from v6_reconcile import DAILY_COMPARISON, daily_result_fields_valid
from v6_store import canonical, digest


# Filter the stage and the exact daily selection BEFORE ordering, but do not
# filter the outcome or the evidence until AFTER picking the latest check.
# An older match must never hide a newer disagreement or a broken receipt.
_SQL = """
WITH windows AS (
    SELECT * FROM jsonb_to_recordset(%(windows)s::jsonb)
         w(n int,lo date,hi date,daily jsonb,kind text)
), latest AS MATERIALIZED (
    SELECT w.n,w.lo,w.hi,w.daily,c.*
    FROM windows w CROSS JOIN LATERAL (
        SELECT * FROM v6.sys_reconciliation c
        WHERE c.store_id=%(store)s AND c.scope_id=%(scope)s AND c.kind=w.kind
          AND c.first_day=w.lo AND c.last_day=w.hi AND c.checked_at<=%(published)s
          AND (c.inputs->>'stage' IS NULL OR c.inputs->>'stage'=%(stage)s)
          AND (CASE WHEN w.n=1 THEN w.daily->>w.hi::text IN (c.inputs->>'left',c.inputs->>'right')
                    ELSE c.inputs->'daily'=w.daily END)
        ORDER BY c.checked_at DESC,c.check_id DESC LIMIT 1
    ) c
)
SELECT c.n,c.check_id,c.checked_at,c.outcome,c.inputs,c.results-'differences',
       CASE WHEN jsonb_typeof(c.results->'differences')='array'
            THEN jsonb_array_length(c.results->'differences') END,
       proof.seen,proof.left_rows,proof.right_rows,proof.distinct_times,
       CASE WHEN c.n=1 THEN true ELSE (
         SELECT count(*)=c.n FROM v6.sys_release_day d
           JOIN v6.sys_batch b USING(store_id,scope_id,batch_id)
          WHERE d.release_id=%(release)s AND d.store_id=c.store_id AND d.scope_id=c.scope_id
            AND d.report_date BETWEEN c.lo AND c.hi AND d.batch_id=c.daily->>d.report_date::text
            AND b.first_day=d.report_date AND b.last_day=d.report_date AND b.sid=%(sid)s
            AND b.currency='USD' AND b.endpoint=%(endpoint)s AND b.state='checked'
            AND b.source_kind='response' AND b.issues->'blocking'='[]'::jsonb
            AND b.received_rows=b.expected_rows AND b.received_rows>0 AND b.page_count>0
            AND b.received_at>=((b.last_day+1)::timestamp AT TIME ZONE 'America/Los_Angeles')
            AND b.received_at<=b.verified_at AND b.verified_at<=coalesce(origin.published_at,c.checked_at)
            AND (origin.release_id IS NULL OR EXISTS (
                SELECT FROM v6.sys_release_day old WHERE old.release_id=origin.release_id
                  AND old.report_date=d.report_date AND old.batch_id=d.batch_id))
       ) END
FROM latest c
LEFT JOIN v6.sys_release origin ON origin.release_id::text=c.inputs->>'release_id'
    AND origin.store_id=c.store_id AND origin.scope_id=c.scope_id AND origin.release_id<=%(release)s
    AND EXISTS(SELECT FROM v6.sys_release_proof p WHERE p.release_id=origin.release_id
               AND p.stage=%(stage)s AND p.last_closed>=c.hi)
CROSS JOIN LATERAL (
    SELECT count(*) AS seen,
           max(b.received_rows) FILTER (WHERE b.batch_id=c.inputs->>'left') AS left_rows,
           max(b.received_rows) FILTER (WHERE b.batch_id=coalesce(c.inputs->>'right',c.inputs->>'reference')) AS right_rows,
           max(pg.earliest)>min(b.received_at) AS distinct_times
    FROM v6.sys_batch b CROSS JOIN LATERAL (
        SELECT count(*) AS pages,max(page_no) AS last_page,sum(row_count) AS rows_seen,
               min(observed_at) AS earliest,max(observed_at) AS latest,
               bool_and(total IS NOT DISTINCT FROM b.received_rows) AS complete
        FROM v6.ods_response WHERE batch_id=b.batch_id
    ) pg
    WHERE b.batch_id=ANY(CASE WHEN c.n=1 THEN ARRAY[c.inputs->>'left',c.inputs->>'right']
                              ELSE ARRAY[c.inputs->>'reference'] END)
      AND b.store_id=c.store_id AND b.scope_id=c.scope_id AND b.sid=%(sid)s
      AND b.first_day=c.lo AND b.last_day=c.hi AND b.endpoint=%(endpoint)s AND b.currency='USD'
      AND b.state='checked' AND b.source_kind='response' AND b.issues->'blocking'='[]'::jsonb
      AND b.received_rows=b.expected_rows AND b.received_rows>0 AND b.page_count>0
      AND pg.pages=b.page_count AND pg.last_page=pg.pages AND pg.rows_seen=b.received_rows
      AND pg.complete AND pg.latest=b.received_at AND b.received_at<=b.verified_at AND b.verified_at<=c.checked_at
      AND pg.earliest>=((c.hi+1)::timestamp AT TIME ZONE 'America/Los_Angeles')
      AND (NOT (c.inputs ? 'release_id') OR pg.earliest>origin.published_at)
) proof
"""


def _evaluate(ctx, spec, row):
    n,key,at,outcome,inputs,result,size,seen,left,right,distinct,daily_ok=row
    if (not isinstance(inputs,dict) or not isinstance(result,dict)
            or not isinstance(at,datetime) or at.tzinfo is None or at>ctx['published']
            or inputs.get('stage') not in (None,ctx['stage']) or daily_ok is not True
            or outcome not in ('matched','different') or type(size) is not int
            or type(result.get('difference_count')) is not int or result['difference_count']!=size
            or (outcome=='matched')!=(size==0) or type(result.get('rows')) is not int
            or result['rows']<1 or not _totals_ok(result.get('control_totals'))):
        return None
    kind=spec['kind']
    identity=[ctx['store_id'],ctx['scope_id'],kind,spec['lo'],spec['hi'],inputs]
    if n==1:
        pair=(inputs.get('left'),inputs.get('right'))
        if (seen!=2 or not distinct or not all(pair) or pair[0]==pair[1]
                or ctx['batches'][ctx['closed_through']] not in pair
                or not daily_result_fields_valid(result,allow_legacy=True,require_original=True)):
            return None
        if 'comparison_version' in result:
            identity.append(DAILY_COMPARISON)
            placeholders=result['placeholder_rows']
            if (left!=result['rows']+placeholders['left'] or not right or right<=placeholders['right']):
                return None
        if not size and left!=right:
            return None
    elif (seen!=1 or inputs.get('daily')!=spec['daily'] or not inputs.get('reference')
          or inputs['reference'] in spec['daily'].values() or result.get('days')!=n
          or not isinstance(result.get('fields'),list) or not set(ADDITIVE)<=set(result['fields'])
          or right!=result['rows'] or not _totals_ok(result.get('daily_totals'))):
        return None
    if key!=digest(canonical(identity)):
        return None
    if not size and not _proof_matches(ctx,ctx['closed_through']-timedelta(days=n-1),
                                       ctx['closed_through'],kind,inputs,dict(result,differences=[])):
        return None
    return dict(status=outcome,check_id=key,difference_count=size,checked_at=at.astimezone(PT).replace(microsecond=0))


def window_checks(db,ctx):
    """Expose the selected proof's safe identity only for validated match or difference."""
    end=ctx['closed_through']
    results={}
    specs={}
    for n in (1,7,30):
        start=end-timedelta(days=n-1) if end else None
        item=results[n]=dict(days=n,first=start,last=end,status='outside',check_id=None,
                             difference_count=None,checked_at=None)
        if not end or start<ctx['first']:
            continue
        daily={str(start+timedelta(days=i)):ctx['batches'].get(start+timedelta(days=i)) for i in range(n)}
        if not all(daily.values()) or len(set(daily.values()))!=n:
            item['status']='invalid'
            continue
        item['status']='pending'
        specs[n]=dict(n=n,lo=str(start),hi=str(end),daily=daily,
                      kind='daily_recheck_v1' if n==1 else 'period_v1')
    if specs:
        params=dict(store=ctx['store_id'],scope=ctx['scope_id'],sid=ctx['sid'],endpoint=PERFORMANCE,
                    stage=ctx['stage'],release=ctx['release_id'],published=ctx['published'],
                    windows=canonical(list(specs.values())))
        for row in db.execute(_SQL,params):
            n=row[0]
            try:
                checked=_evaluate(ctx,specs[n],row)
            except (ValueError,KeyError,TypeError,ArithmeticError):
                checked=None
            results[n].update(checked or dict(status='invalid'))
    return list(results.values())
