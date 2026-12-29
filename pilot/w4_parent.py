"""Controlled parent-native visits, independent of child-grain V6 publication.

No Web requests and no mutation at read time. Owners append an independently
observed proof for a frozen child batch. Never sum children or borrow other days.
"""
from base64 import b64decode
from datetime import date, datetime
from decimal import Decimal, localcontext
import re

from lx_contract import strict_loads
from psycopg import sql
import v6_focus as focus
from v6_deployment import STORE
from v6_focus_openapi import query
from v6_metrics import PERFORMANCE, PT, InvalidEvidence, decimal
from v6_release import require
from v6_store import canonical, digest
from v6_traffic_fields import number

FIELDS = ("order_items", "volume", "amount", "spend", "ad_sales_amount")
LABELS = dict(order_items="订单量",volume="销量",amount="销售额",spend="广告花费",
              ad_sales_amount="广告销售额",sessions_total="会话数",page_views_total="页面浏览量")
_HEX = re.compile("[0-9a-f]{64}")


def _members(parent):
    return digest(canonical(sorted(focus.members(parent))))


def _project(meta):
    day = date.fromisoformat(meta["date"])
    sid = meta["sid"]
    expected = query(sid, day)
    expected.update(length=len(focus.PARENTS), search_field="parent_asin",
                    summary_field="parent_asin", search_value=sorted(focus.PARENTS))
    received = datetime.fromisoformat(meta["received_at"])
    require(meta["store_id"] == STORE.upper() and meta["scope_id"] == focus.data_scope(sid)
            and meta["endpoint"] == PERFORMANCE and meta["requests"] == 1 and meta["http"] == 200
            and type(meta["release_id"]) is int and focus.MIN_RELEASE <= meta["release_id"] <= focus.MAX_RELEASE
            and _HEX.fullmatch(meta["child_batch"]) and received.utcoffset() is not None
            and day < received.astimezone(PT).date()
            and canonical(meta["request"]) == canonical(expected), "parent_request_mismatch")
    raw = b64decode(meta["body64"], validate=True)
    require(0 < len(raw) == meta["body_bytes"] < 16*1024**2 and digest(raw) == meta["body_sha256"],
            "parent_receipt_mismatch")
    doc = strict_loads(raw)
    data = doc["data"]
    require(type(doc["code"]) in (int,str) and doc["code"] in (0,"0")
            and data.get("stat_scope","ALL") == "ALL"
            and data["total"] == len(data["list"]) == len(focus.PARENTS)
            and all(not d.get("has_more") and not d.get("next_token") for d in (doc,data)),
            "parent_receipt_incomplete")
    children = {}
    for item in meta["children"]:
        asin = item["child_asin"]
        require(item["store_id"] == meta["store_id"] and item["scope_id"] == meta["scope_id"]
                and item["sid"] == sid and item["report_date"] == str(day)
                and item["batch_id"] == meta["child_batch"] and asin not in children
                and asin in focus.members(item["parent_asin"]), "parent_child_scope_mismatch")
        children[asin] = item
    require(set(children) == focus.CHILDREN, "parent_child_incomplete")
    output, differences, missing = {}, [], []
    for row in data["list"]:
        label, = row["parent_asins"]
        parent = label["parent_asin"]
        require(parent in focus.PARENTS and parent not in output and str(label["sid"]) == str(sid)
                and list(map(str,row["sids"])) == [str(sid)] and row["currency_code"] == "USD"
                and row.get("parent_asin") in (None,parent) and row.get("report_date",str(day)) == str(day)
                and all(str(c["sid"]) == str(sid) for c in row["asins"])
                and sorted(c["asin"] for c in row["asins"]) == sorted(focus.members(parent)),
                "parent_membership_mismatch")
        controls = {k:decimal(row[k],k) for k in FIELDS}
        family = dict(family=_members(parent), family_no=sorted(focus.PARENTS).index(parent)+1)
        for k,v in controls.items():
            expected = sum((decimal(children[c][k],k) for c in focus.members(parent)),Decimal(0))
            if v != expected:
                differences.append(dict(**family, field=k, label=LABELS[k], children=str(expected),
                                        native=str(v), delta=str(v-expected)))
        visits = {k:number(row.get(k),k,count=True) for k in ("sessions_total","page_views_total")}
        missing.extend(dict(**family,field=k,label=LABELS[k],delta=None) for k,v in visits.items() if v is None)
        output[parent] = dict(parent_asin=parent, members=sorted(focus.members(parent)),
                              member_sha256=_members(parent), **controls, **visits)
    if differences or missing:
        error = InvalidEvidence("parent_control_difference" if differences else "parent_traffic_missing")
        error.differences = differences + missing
        raise error
    return [output[p] for p in sorted(output)]


def project(meta):
    with localcontext() as ctx:
        ctx.prec = 96
        return _project(meta)


# This statement always matches the same W2 batch under the selected release.
# The date join is intentionally lateral, mirroring the release-day reader.
_INSERT = """
WITH approved AS (
  SELECT {}::text AS store_id,{}::bigint AS sid,{}::text AS scope_id,{}::date AS report_date,
         {}::text AS child_batch,{}::bigint AS anchor_release,{}::text AS source_sha256,
         {}::text AS request_sha256,{}::timestamptz AS received_at,{}::int AS parent_count,
         {}::int AS child_count
), observed AS (
  SELECT * FROM jsonb_to_recordset({}::jsonb)
   x(parent_asin text,members text[],member_sha256 text,sessions_total bigint,page_views_total bigint,
     order_items bigint,volume bigint,amount numeric,spend numeric,ad_sales_amount numeric)
), controls AS MATERIALIZED (
  SELECT d.parent_asin,array_agg(d.child_asin ORDER BY d.child_asin COLLATE "C") AS members,
         sum(d.order_items) AS order_items,sum(d.volume) AS volume,sum(d.amount) AS amount,
         sum(d.spend) AS spend,sum(d.ad_sales_amount) AS ad_sales_amount,
         bool_and(d.order_items IS NOT NULL AND d.volume IS NOT NULL AND d.amount IS NOT NULL
                  AND d.spend IS NOT NULL AND d.ad_sales_amount IS NOT NULL) AS complete
  FROM approved a
  JOIN v6.focus_manifest m ON m.release_id=a.anchor_release AND m.store_id=a.store_id
    AND m.scope_id=a.scope_id AND m.sid=a.sid AND m.batches->>a.report_date::text=a.child_batch
    AND m.published_at<=a.received_at
  CROSS JOIN LATERAL (
    SELECT f.* FROM v6.focus_product_daily f WHERE f.store_id=a.store_id AND f.sid=a.sid
      AND f.scope_id=a.scope_id AND f.batch_id=a.child_batch AND f.report_date=a.report_date
      AND f.currency_code='USD' AND f.source_scope='asin' OFFSET 0
  ) d GROUP BY d.parent_asin
), matched AS MATERIALIZED (
  SELECT o.* FROM observed o JOIN controls c
    USING(parent_asin,members,order_items,volume,amount,spend,ad_sales_amount)
  WHERE c.complete
), header AS (
  INSERT INTO w4.parent_receipt
    (store_id,sid,scope_id,report_date,child_batch,anchor_release,source_sha256,
     request_sha256,received_at,parent_count,child_count)
  SELECT a.* FROM approved a
  WHERE a.parent_count=(SELECT count(*) FROM matched)
    AND a.child_count=(SELECT sum(cardinality(members)) FROM matched)
    AND a.parent_count=(SELECT count(*) FROM controls)
  ON CONFLICT DO NOTHING RETURNING *
), written AS (
  INSERT INTO w4.parent_traffic_day
    (store_id,sid,scope_id,report_date,child_batch,anchor_release,source_sha256,parent_asin,
     child_count,member_sha256,sessions_total,page_views_total,order_items,volume,amount,spend,ad_sales_amount)
  SELECT a.store_id,a.sid,a.scope_id,a.report_date,a.child_batch,a.anchor_release,a.source_sha256,
         m.parent_asin,cardinality(m.members),m.member_sha256,m.sessions_total,m.page_views_total,
         m.order_items,m.volume,m.amount,m.spend,m.ad_sales_amount
    FROM header a CROSS JOIN matched m RETURNING parent_asin
), prior AS (
  SELECT p.parent_asin FROM w4.parent_traffic_day p JOIN approved a
    USING(store_id,sid,scope_id,report_date,child_batch,anchor_release,source_sha256)
  JOIN matched m USING(parent_asin,member_sha256,sessions_total,page_views_total,
                       order_items,volume,amount,spend,ad_sales_amount)
  WHERE cardinality(m.members)=p.child_count
)
SELECT 1 / (((SELECT count(*) FROM written)+(SELECT count(*) FROM prior)=a.parent_count)::int)
   AS all_parent_controls_required FROM approved a;
"""


def import_sql(path):
    """Generate owner-only DML on the original PC. No response payload enters SQL."""
    from v6_pc_direct import windows_blob
    focus.require_private_roster()
    meta = strict_loads(windows_blob(path.read_bytes(),encode=False))
    observed = project(meta)
    args = (meta["store_id"],meta["sid"],meta["scope_id"],meta["date"],meta["child_batch"],
            meta["release_id"],meta["body_sha256"],digest(canonical(meta["request"])),meta["received_at"],
            len(observed),len(meta["children"]),canonical(observed))
    return sql.SQL(_INSERT).format(*(sql.Literal(a) for a in args)).as_string()


_READ = """
SELECT p.parent_asin,p.report_date,p.child_count,p.sessions_total,p.page_views_total,
       p.order_items,p.volume,p.amount,p.spend,p.ad_sales_amount,p.member_sha256
FROM w4.parent_traffic_day p
JOIN unnest(%s::date[],%s::text[]) q(day,batch)
  ON p.report_date=q.day AND p.child_batch=q.batch
WHERE p.store_id=%s AND p.sid=%s AND p.scope_id=%s
  AND p.parent_asin=ANY(%s::text[]) AND p.anchor_release<=%s
"""


def read(db,ctx,start,end,parents):
    """Only call with intersected, authorized full families, inside the caller's read transaction."""
    allowed = frozenset(parents)
    if not allowed:
        return {}
    require(allowed <= focus.PARENTS and ctx["store_id"]==STORE.upper()
            and ctx["scope_id"]==focus.data_scope(ctx["sid"])
            and ctx["release_kind"]=="focus" and ctx["stage"]=="preview",
            "invalid_parent_selection")
    days = sorted(day for day in ctx["batches"] if start<=day<=end)
    if not days:
        return {}
    db.execute("SELECT set_config('w4.traffic_store',%s,true),set_config('w4.traffic_allowed',%s,true)",
               (ctx["store_id"],",".join(sorted(allowed))))
    args = (days,[ctx["batches"][day] for day in days],ctx["store_id"],ctx["sid"],
            ctx["scope_id"],sorted(allowed),ctx["release_id"])
    results = {}
    for parent,day,count,s,v,*fields in db.execute(_READ,args):
        members = fields.pop()
        require(parent in allowed and (parent,day) not in results and count==len(focus.members(parent))
                and members==_members(parent), "invalid_parent_proof")
        results[parent,day] = count,s,v,tuple(fields)
    return results
