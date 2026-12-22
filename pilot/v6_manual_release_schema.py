"""Read projections for approved single-product reviews in the pilot.

These views share the existing manifests, day origins and original receipts.
A preview never grants visibility. Approvals are inherited only along the
unchanged chain of the approved business day.
"""
import re

from psycopg import sql

from v6_deployment import DATABASE
import v6_focus_schema as base
from v6_metrics import PERFORMANCE
from v6_pc_direct import LOGIN
from v6_release import require


_HISTORY = f"""
CREATE VIEW v6.focus_review_history AS
    SELECT store_id,sid,scope_id,report_date,checkpoint,run_day,checked_at,
           prior_release_id,release_id,prior_batch_id,batch_id,source_sha256,changes
      FROM v6.focus_recheck
    UNION ALL
    SELECT j.store_id,j.sid,j.scope_id,d.report_date,(-1)::int AS checkpoint,
           m.last_day AS run_day,d.checked_at,p.release_id AS prior_release_id,m.release_id,
           d.prior_batch_id,d.receipt_id AS batch_id,d.source_sha256,
           (SELECT jsonb_object_agg(c.child,
                   (SELECT jsonb_agg(k ORDER BY k COLLATE "C") FROM jsonb_object_keys(c.fields) f(k)))
              FROM jsonb_each(d.changes) c(child,fields)) AS changes
      FROM v6.product_review_job j JOIN v6.product_review_day d USING(job_id)
      JOIN v6.focus_manifest b ON b.release_id=j.base_release_id
      JOIN v6.focus_manifest m ON m.release_id=j.result_release_id
      JOIN v6.focus_manifest p ON p.release_id=m.previous_id
      JOIN v6.focus_origin o ON o.batch_id=d.receipt_id AND o.receipt_id=d.receipt_id
      JOIN lx_source.receipt t ON t.store_id=o.store_id AND t.receipt_id=o.receipt_id
     WHERE j.state='applied' AND j.token IS NOT NULL AND d.changes<>'{{}}'::jsonb
       AND d.receipt_id<>d.prior_batch_id
       AND (j.store_id,j.sid,j.scope_id)=(b.store_id,b.sid,b.scope_id)
       AND (j.store_id,j.sid,j.scope_id)=(p.store_id,p.sid,p.scope_id)
       AND (j.store_id,j.sid,j.scope_id)=(m.store_id,m.sid,m.scope_id)
       AND (j.store_id,j.sid,j.scope_id)=(o.store_id,o.sid,o.scope_id)
       AND (b.first_day,b.effective_day,b.legacy_release_id)=(m.first_day,m.effective_day,m.legacy_release_id)
       AND (p.first_day,p.effective_day,p.legacy_release_id)=(m.first_day,m.effective_day,m.legacy_release_id)
       AND b.release_id<=p.release_id AND p.release_id<m.release_id
       AND b.last_day<=p.last_day AND p.last_day<=m.last_day
       AND b.published_at<=j.created_at AND j.created_at<=d.checked_at
       AND b.published_at<=p.published_at AND p.published_at<=m.published_at
       AND d.report_date BETWEEN j.first_day AND j.last_day
       AND d.report_date BETWEEN greatest(b.first_day,b.last_day-365) AND b.last_day-3
       AND b.batches->>d.report_date::text=d.prior_batch_id
       AND p.batches->>d.report_date::text=d.prior_batch_id
       AND m.batches->>d.report_date::text=d.receipt_id
       AND o.report_date=d.report_date AND o.received_at=d.checked_at AND o.verified_at<=m.published_at
       AND t.origin='lingxing-openapi' AND t.object_name='{PERFORMANCE}'
       AND t.acquired_at=d.checked_at AND t.byte_sha256=d.source_sha256
       AND t.attrs->>'kind'='focus_manual_product_v1' AND t.attrs->>'day'=d.report_date::text
       AND t.attrs->>'job_id'=j.job_id AND t.attrs->>'prior_batch_id'=d.prior_batch_id
       -- Reject the whole promotion if another changed historical day no
       -- longer matches the administrator's preview at publication.
       AND NOT EXISTS (
           SELECT FROM v6.product_review_day x
           WHERE x.job_id=j.job_id AND x.receipt_id IS NOT NULL AND x.report_date<=b.last_day-3
             AND (b.batches->>x.report_date::text IS DISTINCT FROM x.prior_batch_id
               OR p.batches->>x.report_date::text IS DISTINCT FROM x.prior_batch_id
               OR m.batches->>x.report_date::text IS DISTINCT FROM x.receipt_id)
       )
       -- A newer publication can intervene while a preview is being read.
       -- Each intervening version must descend from the selected base and
       -- preserve the original batch for this date.
       AND EXISTS (
           WITH RECURSIVE previous(id,prev,stamp,tail) AS (
             SELECT p.release_id,p.previous_id,p.published_at,p.last_day
             UNION ALL
             SELECT r.release_id,r.previous_id,r.published_at,r.last_day
             FROM previous q JOIN v6.focus_manifest r ON r.release_id=q.prev
             WHERE r.release_id<q.id AND r.release_id>=b.release_id AND r.published_at<=q.stamp
               AND r.last_day<=q.tail AND r.first_day=b.first_day AND r.effective_day=b.effective_day
               AND r.legacy_release_id=b.legacy_release_id
               AND (r.store_id,r.sid,r.scope_id)=(b.store_id,b.sid,b.scope_id)
               AND r.batches->>d.report_date::text=d.prior_batch_id
           )
           SELECT FROM previous WHERE id=b.release_id
       );
REVOKE ALL ON v6.focus_review_history FROM PUBLIC;
"""


_DAYS = """
CREATE OR REPLACE VIEW v6.focus_release_day AS
  SELECT m.store_id,m.scope_id,m.release_id,o.report_date,o.batch_id
  FROM v6.focus_manifest m JOIN v6.focus_origin o
    ON o.store_id=m.store_id AND o.scope_id=m.scope_id AND o.sid=m.sid
       AND o.report_date BETWEEN m.first_day AND m.last_day
       AND m.batches->>o.report_date::text=o.batch_id
       AND ((o.report_date<m.effective_day AND o.legacy_release_id=m.legacy_release_id)
            OR (o.report_date>=m.effective_day AND o.receipt_id IS NOT NULL AND EXISTS (
                SELECT FROM lx_source.receipt t WHERE t.store_id=o.store_id AND t.receipt_id=o.receipt_id
                  AND t.origin IN ('lingxing-mcp','lingxing-openapi')
                  AND t.attrs->>'kind'='focus_product_capture_v1'
                  AND t.attrs->>'day'=o.report_date::text AND t.acquired_at=o.received_at
            ))
            OR (o.receipt_id=o.batch_id AND EXISTS (
                SELECT FROM v6.focus_review_history k
                WHERE k.store_id=m.store_id AND k.sid=m.sid AND k.scope_id=m.scope_id
                  AND k.report_date=o.report_date AND k.batch_id=o.batch_id
                  AND (o.report_date<m.effective_day OR k.checkpoint=-1)
                  AND k.prior_batch_id<>k.batch_id AND k.release_id<=m.release_id
                  AND k.checked_at=o.received_at AND o.verified_at<=m.published_at
                  AND EXISTS (
                    WITH RECURSIVE lineage(id,prev,stamp,last_day) AS (
                      SELECT m.release_id,m.previous_id,m.published_at,m.last_day
                      UNION ALL
                      SELECT p.release_id,p.previous_id,p.published_at,p.last_day
                      FROM lineage a JOIN v6.focus_manifest p ON p.release_id=a.prev
                      WHERE p.release_id<a.id AND p.release_id>=k.release_id
                        AND p.store_id=m.store_id AND p.sid=m.sid AND p.scope_id=m.scope_id
                        AND p.legacy_release_id=m.legacy_release_id AND p.first_day=m.first_day
                        AND p.effective_day=m.effective_day AND p.last_day<=a.last_day
                        AND p.published_at<=a.stamp AND p.batches->>o.report_date::text=o.batch_id
                    )
                    SELECT FROM lineage WHERE id=k.release_id AND prev=k.prior_release_id
                         AND last_day=k.run_day AND stamp>=o.verified_at
                  )
            )));
"""


def schema():
    # Retain the exact legacy and regular-collector projections. Add only a
    # third, disjoint branch with a committed manual-review approval.
    _, prefix, rest = base.schema().partition("CREATE VIEW v6.focus_batch AS")
    original, suffix, _ = rest.partition(";")
    require(prefix and suffix and original.count("UNION ALL")==1
            and "focus_product_capture_v1" in original, "unexpected_focus_batch")
    return _HISTORY + _DAYS + "CREATE OR REPLACE VIEW v6.focus_batch AS" + original + f"""
 UNION ALL
 SELECT o.store_id,o.sid,o.scope_id,o.batch_id,o.report_date,o.report_date,
        '{PERFORMANCE}'::text,'lingxing_openapi'::text,'checked'::text,'{{"blocking":[]}}'::jsonb,
        'USD'::text,o.received_at,NULL::timestamptz,o.verified_at,28,28
   FROM v6.focus_origin o
   WHERE o.receipt_id=o.batch_id AND EXISTS (
       SELECT FROM v6.focus_review_history h
       WHERE h.checkpoint=-1 AND h.store_id=o.store_id AND h.sid=o.sid AND h.scope_id=o.scope_id
         AND h.report_date=o.report_date AND h.batch_id=o.batch_id AND h.checked_at=o.received_at
   );
"""


def install(db, role=LOGIN):
    """Install after the automatic review ledger and product-specific queue."""
    isolated = bool(re.fullmatch("test_[a-z0-9_]+", db.info.dbname or ""))
    require(isolated or db.info.dbname == DATABASE, "invalid_review_database")
    require(role == "ruiyi_pc_app" or isolated and (role is None or
            isinstance(role,str) and re.fullmatch("test_[a-z0-9_]{1,58}",role)), "invalid_application_role")
    with db.transaction():
        db.execute("SET LOCAL lock_timeout='2s'")
        require(db.execute("SELECT pg_try_advisory_xact_lock(hashtextextended("
                           "'ruiyi:gotonovo-us:focus-publication/1',0))").fetchone() == (True,),
                "focus_publisher_busy")
        require(db.execute("""SELECT to_regclass('v6.focus_review_history') IS NULL
                  AND to_regclass('v6.focus_recheck') IS NOT NULL
                  AND to_regclass('v6.product_review_job') IS NOT NULL
                  AND to_regclass('v6.product_review_day') IS NOT NULL
                  AND to_regclass('v6.focus_release_day') IS NOT NULL
                  AND to_regclass('v6.focus_batch') IS NOT NULL""").fetchone() == (True,),
                "unexpected_manual_release_schema")
        db.execute(schema())
        if role is not None:
            db.execute(sql.SQL("GRANT SELECT ON v6.focus_review_history TO {}").format(sql.Identifier(role)))
            rights = db.execute("""
                SELECT has_table_privilege(%s,'v6.focus_review_history','SELECT'),
                       has_table_privilege(%s,'v6.focus_review_history','INSERT,UPDATE,DELETE,TRUNCATE')
                """, (role,role)).fetchone()
            require(rights==(True,False),"invalid_review_grants")
    return {"status":"installed"}
