"""Explicit single-store preview on the designated ruiyi test service.

The marker is installed by the deployment owner after restoring the V6
schema. Runtime identities have SELECT only. No connection, grant, automatic
bootstrap, or verified fallback occurs here.
"""
from __future__ import annotations

import os

from v6_metrics import InvalidEvidence, PT


ENV = "RUIYI_V6_DEPLOYMENT"
DEPLOYMENT = "gotonovo-us-test"
DATABASE = "ruiyi"
STORE = "gotonovo-us"

# Application limits on the same preview database (MiB). Reserve 50 MiB
# for product publication and another 1 GiB for regular reports. The data
# filesystem guard remains independent of the database-size thresholds.
PRODUCT_LIMIT_MIB = 24_192
REPORT_LIMIT_MIB = PRODUCT_LIMIT_MIB - 50
HISTORY_LIMIT_MIB = REPORT_LIMIT_MIB - 1_024
DATA_RESERVE_MIB = 4_500

# Intake that feeds a W5 publication must leave the same write headroom.
PROJECTION_LIMIT_MIB = HISTORY_LIMIT_MIB - 64
PROJECTION_RESERVE_MIB = DATA_RESERVE_MIB + 128
# Policy.guard accepts equality in whole MiB, while the projector requires >.
PROJECTION_MIN_FREE_MIB = PROJECTION_RESERVE_MIB + 1

BINDING_DDL = """
CREATE TABLE v6.deployment_binding (
    deployment text PRIMARY KEY CHECK (deployment='gotonovo-us-test'),
    database_name text NOT NULL CHECK (database_name='ruiyi'),
    store_id text NOT NULL REFERENCES v6.dim_stores(store_id) CHECK (lower(store_id)='gotonovo-us'),
    sid bigint NOT NULL CHECK (sid>0),
    stage text NOT NULL CHECK (stage='preview')
);
REVOKE ALL ON v6.deployment_binding FROM PUBLIC;
"""

BINDING_INSERT = """
INSERT INTO v6.deployment_binding(deployment,database_name,store_id,sid,stage)
SELECT 'gotonovo-us-test',current_database(),store_id,sid,'preview'
FROM v6.dim_stores
WHERE lower(store_id)='gotonovo-us' AND status=1
  AND marketplace='US' AND country_code='US'
  AND currency_code='USD' AND timezone='America/Los_Angeles'
  AND current_database()='ruiyi' AND current_setting('port')='5432'
  AND (SELECT count(*) FROM v6.dim_stores)=1
  AND NOT EXISTS (SELECT FROM v6.sys_release_proof WHERE stage IS DISTINCT FROM 'preview');
"""

# Check the physical server rather than trusting a forwarded client port. For a
# Unix socket PG returns NULL for both network peers and the listener port.
_BINDING = """
SELECT d.store_id,d.sid
FROM v6.deployment_binding b JOIN v6.dim_stores d USING (store_id,sid)
WHERE current_database()='ruiyi' AND b.database_name=current_database()::text
  AND current_setting('port')='5432'
  AND (inet_server_port()=5432 OR
       (%s AND inet_server_port() IS NULL AND inet_server_addr() IS NULL AND inet_client_addr() IS NULL))
  AND b.deployment=%s AND b.stage='preview'
  AND lower(d.store_id)=%s AND d.sid>0 AND d.status=1
  AND d.marketplace='US' AND d.country_code='US' AND d.currency_code='USD' AND d.timezone=%s
  AND (SELECT count(*) FROM v6.dim_stores)=1
  AND (SELECT count(*) FROM v6.deployment_binding)=1
  AND NOT EXISTS (SELECT FROM v6.sys_release_proof WHERE stage IS DISTINCT FROM 'preview')
  AND EXISTS (SELECT FROM pg_catalog.pg_class c
              WHERE c.oid='v6.deployment_binding'::regclass AND c.relkind='r' AND NOT c.relrowsecurity)
"""


def designated_store(db, configured, requested, stage):
    """Return the physical store key, or None for an unrelated unnamed deployment."""
    name = os.environ.get(ENV, "")
    if not name and db.info.dbname != DATABASE:
        return None
    if name != DEPLOYMENT or db.info.dbname != DATABASE or stage != "preview":
        raise InvalidEvidence("invalid_read_stage")
    if (configured.lower() != STORE or
            requested is not None and (not isinstance(requested,str) or requested.lower() != STORE)):
        raise InvalidEvidence("store_not_authorized")
    local = isinstance(db.info.host,str) and db.info.host.startswith("/")
    try:
        rows = db.execute(_BINDING,(local,DEPLOYMENT,STORE,PT.key)).fetchall()
    except Exception as exc:
        if getattr(exc,"sqlstate",None) in {"3F000","42P01","42703","42501"}:
            raise InvalidEvidence("missing_deployment_binding") from None
        raise
    if (len(rows)!=1 or not isinstance(rows[0][0],str) or rows[0][0].lower()!=STORE
            or type(rows[0][1]) is not int or rows[0][1]<=0):
        raise InvalidEvidence("invalid_deployment_binding")
    return rows[0]
