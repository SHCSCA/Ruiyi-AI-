"""Only a reconciled parent-grain Lingxing observation can supply parent traffic.

The existing DWS table can also contain internally calculated rollups. A
matched reconciliation must explicitly bind a direct parent receipt, exact
daily child batch, membership and projected fields. A rollup by itself is
not evidence of parent visits. Never query or modify an ODS row here.
"""
from datetime import timedelta
from decimal import Decimal, localcontext

from lx_contract import strict_loads
import v6_focus as focus
from v6_metrics import PERFORMANCE, PT, InvalidEvidence, decimal
from v6_release import require, manifest_hash
from v6_store import canonical, digest, scope_of
from v6_traffic_fields import number


# Some older test deployments lack this read grant or even the parent
# projection. Respect those boundaries without attempting a wider login.
_AVAILABLE = """
SELECT coalesce(bool_and(allowed),false) FROM (
 SELECT coalesce(has_table_privilege(to_regclass(n),'SELECT'),false) AS allowed
 FROM unnest(ARRAY['v6.sys_reconciliation','v6.sys_batch','v6.dws_parent_performance_daily']) a(n)
) acl
"""
_PARENT = """
WITH wanted AS (
    SELECT * FROM jsonb_to_recordset(%(days)s::jsonb) AS r(day date, daily jsonb)
), ranked AS (
    SELECT w.day,c.inputs,c.results,c.outcome,c.checked_at,
           row_number() OVER (PARTITION BY w.day ORDER BY c.checked_at DESC,c.check_id DESC) AS seq
    FROM wanted w JOIN v6.sys_reconciliation c ON c.first_day=w.day AND c.last_day=w.day
      AND c.inputs->'daily'=w.daily AND c.store_id=%(store)s AND c.scope_id=%(scope)s
      AND c.kind='parent_traffic_v1' AND c.inputs->>'stage'=%(stage)s
      AND c.checked_at<=%(cutoff)s
)
SELECT p.report_date,p.parent_asin,p.child_count,p.sessions_total,p.page_views_total,
       p.order_items,p.volume,p.amount,p.spend,p.ad_sales_amount
  FROM ranked k JOIN v6.sys_batch b ON b.batch_id=k.inputs->>'reference'
    AND b.store_id=%(store)s AND b.sid=%(sid)s AND b.endpoint=%(path)s
    AND b.first_day=k.day AND b.last_day=k.day AND b.currency='USD'
    AND b.source_kind='response' AND b.state='checked' AND b.received_rows=b.expected_rows
    AND b.received_rows>0 AND b.issues->'blocking'='[]'::jsonb
    AND b.scope->>'zone'=%(zone)s AND b.scope#>>'{filters,summary_field}'='parent_asin'
    AND b.scope#>>'{filters,sid}'=%(sid_text)s AND b.received_at<=b.verified_at
    AND b.verified_at<=k.checked_at
  JOIN v6.dws_parent_performance_daily p ON p.store_id=b.store_id AND p.scope_id=b.scope_id
    AND p.batch_id=b.batch_id AND p.report_date=k.day AND p.updated_at<=k.checked_at
    AND p.parent_asin=ANY(%(parents)s::text[])
 WHERE k.seq=1 AND k.outcome='matched' AND k.results->>'difference_count'='0'
   AND k.results->'fields' @> '["sessions_total","page_views_total"]'::jsonb
   AND (k.inputs->'members'->p.parent_asin)=(%(families)s::jsonb->p.parent_asin)
   AND k.inputs->>'source_sha256' ~ '^[0-9a-f]{64}$'
   AND k.results->'traffic'->p.parent_asin=jsonb_build_array(p.sessions_total,p.page_views_total)
"""


def prepare(ctx, day, receipt, children, checked_at):
    """Offline staging adapter for a single original page and verified child day.

    Caller supplies the immutable sys_batch header plus request, body and its
    independently stored digest. Return the exact reconciliation and DWS rows
    to the authorized ingestion worker. This function has no I/O or DB writes.
    """
    try:
        with localcontext() as precision:
            precision.prec=96
            return _prepare(ctx,day,receipt,children,checked_at)
    except (ValueError,TypeError,KeyError,AttributeError,IndexError,ArithmeticError) as exc:
        raise InvalidEvidence("unverified_parent_performance") from exc


def _prepare(ctx, day, receipt, children, checked_at):
    store,sid,scope = ctx["store_id"],ctx["sid"],ctx["scope_id"]
    require(ctx["release_kind"]=="focus" and ctx["stage"]=="preview" and scope==focus.data_scope(sid)
            and ctx["manifest_sha256"]==manifest_hash(ctx["stage"],store,scope,ctx["batches"])
            and ctx["first"]<=day<=ctx["last"],"invalid_focus_day")
    q,raw,sha=receipt["request"],receipt["body"],receipt["body_sha256"]
    expected_scope=scope_of(PERFORMANCE,q)
    reference=receipt["batch_id"]
    require(receipt["store_id"]==store and receipt["sid"]==sid and receipt["endpoint"]==PERFORMANCE
            and receipt["source_kind"]=="response" and receipt["state"]=="checked"
            and receipt["first_day"]==day==receipt["last_day"] and receipt["currency"]=="USD"
            and receipt["page_count"]==1 and receipt["issues"]["blocking"]==[]
            and receipt["received_at"]<=receipt["verified_at"]<=checked_at<=ctx["published"]
            and receipt["scope"]==expected_scope and receipt["scope_id"]==digest(canonical(expected_scope))
            and type(raw) is bytes and digest(raw)==sha and 0<len(raw)<16*1024**2
            and reference==digest(canonical([store,PERFORMANCE,receipt["scope_id"],receipt["contract_version"],
                [[q,receipt["received_at"].isoformat(),sha,receipt["expected_rows"],receipt.get("capture_state")]]])),
            "invalid_parent_receipt")
    require(q["summary_field"]==q["search_field"]=="parent_asin" and str(q["sid"])==str(sid)
            and q["start_date"]==q["end_date"]==str(day) and q["currency_code"]=="USD"
            and q["offset"]==0 and q["length"]>=len(focus.PARENTS)
            and sorted(q["search_value"])==sorted(focus.PARENTS)
            and q["stat_scope"]=="ALL" and q["is_recently_enum"] is False,"invalid_parent_scope")
    doc=strict_loads(raw)
    data=doc["data"]
    require(type(doc["code"]) in (str,int) and doc["code"] in (0,"0")
            and not data.get("has_more") and not data.get("next_token")
            and receipt["expected_rows"]==receipt["received_rows"]==data["total"]==len(data["list"])
            ==len(focus.PARENTS),"incomplete_parent_receipt")
    fields=("order_items","volume","amount","spend","ad_sales_amount")
    base=ctx["batches"][day]
    roster={p:sorted(focus.members(p)) for p in focus.PARENTS}
    facts={}
    for child in children:
        asin=child["child_asin"]
        require(child["sid"]==sid and child["store_id"]==store and child["scope_id"]==scope
                and child["report_date"]==day and child["batch_id"]==base
                and asin in focus.members(child["parent_asin"]) and asin not in facts,"invalid_child_scope")
        facts[asin]=child
    require(facts.keys()==focus.CHILDREN,"incomplete_focus_products")
    traffic,rows={},[]
    for row in data["list"]:
        identity,=row["parent_asins"]
        parent=identity["parent_asin"]
        require(parent in roster and parent not in traffic and str(identity["sid"])==str(sid)
                and list(map(str,row["sids"]))==[str(sid)] and row["currency_code"]=="USD"
                and row.get("report_date",str(day))==str(day) and row.get("parent_asin") in (None,parent)
                and sorted(c["asin"] for c in row["asins"] if str(c["sid"])==str(sid))==roster[parent]
                and len(row["asins"])==len(roster[parent]),"parent_membership_mismatch")
        totals={k:sum((decimal(facts[c][k],k) for c in roster[parent]),Decimal(0)) for k in fields}
        require(all(totals[k]==decimal(row[k],k) for k in fields),"parent_control_difference")
        s,v=(number(row[k],k,count=True) for k in ("sessions_total","page_views_total"))
        require(s is not None and v is not None,"missing_parent_traffic")
        traffic[parent]=[s,v]
        rows.append(dict(store_id=store,scope_id=receipt["scope_id"],batch_id=reference,report_date=day,
                         parent_asin=parent,child_count=len(roster[parent]),sessions_total=s,page_views_total=v,
                         updated_at=checked_at,**totals))
    inputs=dict(reference=reference,source_sha256=sha,daily={str(day):base},stage=ctx["stage"],members=roster)
    results=dict(fields=["sessions_total","page_views_total",*fields],difference_count=0,traffic=traffic)
    kind="parent_traffic_v1"
    check=dict(check_id=digest(canonical([kind,store,scope,inputs,results])),store_id=store,scope_id=scope,
               kind=kind,first_day=day,last_day=day,inputs=inputs,results=results,outcome="matched",checked_at=checked_at)
    return dict(reconciliation=check,rows=rows)


def read(db, ctx, start, end, parents):
    if not parents or db.execute(_AVAILABLE).fetchone() != (True,):
        return {}
    require(set(parents) <= focus.PARENTS, "invalid_parent_selection")
    calendar = [start+timedelta(days=i) for i in range((end-start).days+1)]
    args = dict(store=ctx["store_id"], sid=ctx["sid"], sid_text=str(ctx["sid"]), scope=ctx["scope_id"],
                stage=ctx["stage"], cutoff=ctx["published"], zone=PT.key, path=PERFORMANCE,
                parents=sorted(parents), families=canonical({p:sorted(focus.members(p)) for p in parents}),
                days=canonical([dict(day=str(d), daily={str(d):ctx["batches"][d]}) for d in calendar]))
    found = {}
    for day, parent, count, sessions, views, *values in db.execute(_PARENT, args):
        require(parent in parents and start <= day <= end and (parent,day) not in found,
                "invalid_parent_traffic_day")
        found[parent,day] = (count, sessions, views, tuple(values))
    return found


def totals(parent, expected, verified):
    """Double-check same-day additive totals before exposing native parent figures."""
    sessions, views = [], []
    for day, facts in expected.items():
        row = verified.get((parent,day))
        if row is None:
            return None, None, "缺父体流量原件"
        count, s, v, control = row
        if count != len(focus.members(parent)) or control != facts:
            return None, None, "父体原件与商品范围不一致"
        sessions.append(number(s, "sessions_total", count=True))
        views.append(number(v, "page_views_total", count=True))
    return (None if None in sessions else sum(sessions),
            None if None in views else sum(views),
            "父体原件缺字段" if None in sessions or None in views else None)
