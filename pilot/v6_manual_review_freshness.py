"""Reject a stale product correction, even if a later check kept the same batch."""
import re

import v6_focus as focus
from v6_release import require
from v6_store import canonical


_PARENTS = canonical({c: p for p, children in focus.PAIRS.items() for c in children})
_INSTALLED = "SELECT to_regclass('v6.focus_recheck') IS NOT NULL"
# Evaluate the same Pacific year boundary as store._window once per competing
# task, not once per proposed product-day. A live task may outlast midnight
# only when every aged day has a sealed no-change row. The day PK is unique.
_MANUAL = """
WITH boundary AS MATERIALIZED (
    SELECT stamp, (stamp AT TIME ZONE 'America/Los_Angeles')::date - 365 AS first_in_year
      FROM (SELECT statement_timestamp() AS stamp) t
), live AS MATERIALIZED (
    SELECT j.job_id
      FROM v6.product_review_job j CROSS JOIN boundary b
     WHERE j.store_id=%(store)s AND j.sid=%(sid)s AND j.scope_id=%(scope)s
       AND j.state IN ('preview','confirmed') AND j.expires_at>b.stamp
       AND (j.first_day>=b.first_in_year OR
           (SELECT count(*) FROM v6.product_review_day aged
             WHERE aged.job_id=j.job_id AND aged.report_date BETWEEN j.first_day AND j.last_day
               AND aged.report_date<b.first_in_year
               AND aged.receipt_id IS NULL AND aged.changes='{}'::jsonb)
           = least(j.last_day+1,b.first_in_year)-j.first_day)
), proposed AS (
    SELECT d.report_date, d.prior_batch_id, d.checked_at, c.child, c.delta
      FROM v6.product_review_day d
      CROSS JOIN LATERAL jsonb_each(d.changes) c(child,delta)
     WHERE d.job_id=%(job)s AND d.report_date<=%(closed)s AND d.receipt_id IS NOT NULL
), later AS (
    SELECT p.report_date, p.child, p.delta, x.checked_at, x.changes->p.child AS other
      FROM proposed p JOIN v6.product_review_day x
        ON x.report_date=p.report_date AND x.prior_batch_id=p.prior_batch_id
       AND x.checked_at>=p.checked_at AND x.job_id<>%(job)s
      JOIN v6.product_review_job j ON j.job_id=x.job_id
     WHERE j.store_id=%(store)s AND j.sid=%(sid)s AND j.scope_id=%(scope)s
       AND (j.child_asin=p.child OR j.parent_asin=(%(parents)s::jsonb->>p.child))
       AND (j.state IN ('unchanged','applied') OR j.job_id IN (SELECT job_id FROM live))
"""
# An unchanged automatic check covers all 28 children, with no new manifest.
_AUTOMATIC = """
    UNION ALL
    SELECT p.report_date, p.child, p.delta, r.checked_at, NULL::jsonb
      FROM proposed p JOIN v6.focus_recheck r
        ON r.report_date=p.report_date AND r.prior_batch_id=p.prior_batch_id
       AND r.batch_id=p.prior_batch_id AND r.checked_at>=p.checked_at
     WHERE r.store_id=%(store)s AND r.sid=%(sid)s AND r.scope_id=%(scope)s
"""
# If the latest observation agrees again, an intervening difference is obsolete.
# A tie is safe only if *all* equally recent checks agree.
_LATEST = """
), ranked AS (
    SELECT delta, other, rank() OVER (
        PARTITION BY report_date, child ORDER BY checked_at DESC
    ) AS freshness FROM later
)
SELECT delta, other FROM ranked WHERE freshness=1 AND delta IS DISTINCT FROM other
"""


def _different(delta, other):
    if other is None or delta.keys() != other.keys():
        return True
    for name, values in delta.items():
        if name == "seller_skus":
            # The projection compares MSKUs as sets, independent of display order.
            if any(set(a) != set(b) for a, b in zip(values, other[name], strict=True)):
                return True
        elif values != other[name]:
            return True
    return False


def conflicts(db, item, closed):
    """One snapshot per preview or approval. Never return another user's data."""
    installed = db.execute(_INSTALLED).fetchone()
    require(installed == (True,) or installed == (False,) and
            re.fullmatch(r"test_[a-z0-9_]+", db.info.dbname or ""), "manual_review_changed")
    query = _MANUAL + (_AUTOMATIC if installed[0] else "") + _LATEST
    params = dict(job=item["job_id"], closed=closed, store=item["store_id"],
                  sid=item["sid"], scope=item["scope_id"], parents=_PARENTS)
    return any(_different(delta, other) for delta, other in db.execute(query, params))
