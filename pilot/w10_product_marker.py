"""Proof of a D0-only publication. A marker cannot legitimise a different day or receipt."""
from psycopg import Connection

import v6_focus as focus
from v6_ad_pulse import _hour
from v6_metrics import PT
from v6_release import require

W10_DDL="""
CREATE TABLE IF NOT EXISTS v6.focus_intraday_update (
    store_id text NOT NULL CHECK(store_id='GOTONOVO-US'),
    sid bigint NOT NULL CHECK(sid>0),
    report_date date NOT NULL,
    receipt_id text NOT NULL REFERENCES v6.focus_origin(batch_id),
    release_id bigint NOT NULL UNIQUE REFERENCES v6.focus_manifest(release_id),
    received_at timestamptz NOT NULL,
    PRIMARY KEY(store_id,receipt_id),
    UNIQUE(store_id,sid,report_date,received_at),
    FOREIGN KEY(store_id,receipt_id) REFERENCES lx_source.receipt(store_id,receipt_id),
    CHECK((received_at AT TIME ZONE 'America/Los_Angeles')::date=report_date)
);
REVOKE ALL ON v6.focus_intraday_update FROM PUBLIC,ruiyi_pc_app,ruiyi_web_reader;
GRANT SELECT ON v6.focus_intraday_update TO ruiyi_pc_app;
DO $w10$
BEGIN
    IF NOT EXISTS (SELECT FROM pg_catalog.pg_trigger
            WHERE tgrelid='v6.focus_intraday_update'::regclass AND tgname='focus_immutable') THEN
        CREATE TRIGGER focus_immutable BEFORE UPDATE OR DELETE OR TRUNCATE ON v6.focus_intraday_update
             FOR EACH STATEMENT EXECUTE FUNCTION v6.focus_immutable();
    END IF;
END; $w10$;
"""

_PROOFS="""
SELECT u.release_id,u.receipt_id,u.report_date,u.received_at,
       u.store_id=%(store)s AND u.sid=%(sid)s
       AND m.scope_id=%(scope)s AND m.last_day=u.report_date
       AND m.product_received_at=u.received_at AND m.published_at>=u.received_at
       AND m.batches->>u.report_date::text=u.receipt_id
       AND m.previous_id<m.release_id AND p.last_day=m.last_day
       AND p.product_received_at<u.received_at AND p.published_at<=u.received_at
       AND p.batches->>u.report_date::text<>u.receipt_id
       AND (p.batches-u.report_date::text)=(m.batches-u.report_date::text)
       AND o.received_at=u.received_at AND o.verified_at<=m.published_at
       AND t.acquired_at=u.received_at AND t.received_at<=m.published_at
       AND t.origin='lingxing-openapi' AND t.object_name='/bd/productPerformance/openApi/asinList'
       AND t.attrs->>'kind'='focus_product_capture_v1' AND t.attrs->>'source_kind'='response'
       AND t.attrs->>'day'=u.report_date::text AND t.attrs->'original'='null'::jsonb
FROM v6.focus_intraday_update u
LEFT JOIN v6.focus_manifest m ON m.release_id=u.release_id AND m.store_id=u.store_id AND m.sid=u.sid
LEFT JOIN v6.focus_manifest p ON p.release_id=m.previous_id AND p.store_id=u.store_id
                              AND p.sid=u.sid AND p.scope_id=m.scope_id
LEFT JOIN v6.focus_origin o ON o.store_id=u.store_id AND o.scope_id=m.scope_id AND o.sid=u.sid
                     AND o.report_date=u.report_date AND o.batch_id=u.receipt_id AND o.receipt_id=u.receipt_id
LEFT JOIN lx_source.receipt t ON t.store_id=u.store_id AND t.receipt_id=u.receipt_id
"""


def installed(db):
    # Deployments and read-only archive copies predating W10 keep the original hourly rule.
    return issubclass(type(db),Connection) and db.execute(
        "SELECT to_regclass('v6.focus_intraday_update') IS NOT NULL").fetchone()==(True,)


def markers(db,scope,*,versions=None,receipts=None):
    require((versions is None)!=(receipts is None),"invalid_intraday_selection")
    if not installed(db):
        return {}
    where=(" WHERE u.release_id=ANY(%(ids)s::bigint[])" if versions is not None else
           " WHERE u.store_id=%(store)s AND u.receipt_id=ANY(%(ids)s::text[])")
    args=dict(store=scope[0],sid=scope[1],scope=focus.data_scope(scope[1]),
              ids=list(versions if versions is not None else receipts))
    result={}
    for version,bid,day,at,valid in db.execute(_PROOFS+where,args):
        require(valid is True and version not in result and at.astimezone(PT).date()==day,
                "invalid_intraday_marker")
        result[version]=(bid,day,at)
    return result


def ordered(rows,proofs,day):
    """Newest first. At most one ordinary receipt, strictly before all registered intraday ones."""
    if len(rows)<2:
        return False
    valid={(bid,at) for bid,d,at in proofs.values() if d==day}
    for i,(key,clock,origin) in enumerate(rows):
        if (origin!="lingxing-openapi" or clock.astimezone(PT).date()!=day
                or i and clock>=rows[i-1][1] or i<len(rows)-1 and (key,clock) not in valid):
            return False
    return True


def same_hour(db,scope,day,latest):
    if not installed(db) or latest[1].astimezone(PT).date()!=day:
        return False
    rows=db.execute("""SELECT receipt_id,acquired_at,origin FROM lx_source.receipt
           WHERE store_id=%s AND attrs->>'kind'='focus_product_capture_v1'
             AND (attrs->>'day'=%s OR attrs#>>'{query,start_date}'=%s)
             AND acquired_at>=%s ORDER BY acquired_at DESC,receipt_id DESC""",
             (scope[0],str(day),str(day),_hour(latest[1]))).fetchall()
    if not rows or rows[0][:2]!=latest:
        return False
    proofs=markers(db,scope,receipts=[r[0] for r in rows])
    if not ordered(rows,proofs,day):
        return False
    if len(proofs)==len(rows):
        return True
    # The only unmarked candidate must already have been the committed D0 batch
    # immediately before the first registered update. Never accept a stray write.
    previous=db.execute("""SELECT p.batches->>(%s::date)::text,p.product_received_at
          FROM v6.focus_manifest m JOIN v6.focus_manifest p ON p.release_id=m.previous_id
          WHERE m.store_id=%s AND m.sid=%s AND m.release_id=%s""",
          (day,*scope[:2],min(proofs))).fetchone()
    return previous==rows[-1][:2]


def register(db,scope,day,bid,version,at):
    db.execute("""INSERT INTO v6.focus_intraday_update
         (store_id,sid,report_date,receipt_id,release_id,received_at) VALUES (%s,%s,%s,%s,%s,%s)""",
         (*scope[:2],day,bid,version,at))
    require(markers(db,scope,versions=[version])=={version:(bid,day,at)},"intraday_marker_readback")
