"""为广告日报创建 PostgreSQL 测试库并核验读写。连接参数由 libpq 提供。"""

import argparse
import json
import os
import re
import subprocess
import sys
import uuid


DEFAULT_DATABASE = "ruiyi_ads_test"
TABLE = "public.pilot_ads_daily"
PRIMARY_KEY = "store_id, report_date, ad_type, campaign_id, ad_group_id, child_asin"
CREATED = "RUIYI_TEST_DATABASE_CREATED"
REUSED = "RUIYI_TEST_DATABASE_REUSED"
VERIFIED = "RUIYI_TEST_SCHEMA_AND_ROLLBACK_VERIFIED"


class BootstrapError(RuntimeError):
    """可向调用方显示的错误，不转发 psql 的原始消息。"""


class ConnectionFailure(BootstrapError):
    pass


def validate_test_database(name, *, existing_only=False):
    if existing_only and name == "ruiyi":
        return name
    if (not isinstance(name, str) or not re.fullmatch(r"[a-z][a-z0-9_]{0,62}", name)
            or not (name.startswith("test_") or name.endswith("_test"))
            or name in {"test_", "_test"}):
        raise ValueError("测试库名需为小写标识符，使用 test_ 前缀或 _test 后缀，最长 63 字符")
    return name


# Both sessions check the server's actual database name before any DDL or DML.
GUARD = r"""
SET search_path = pg_catalog;
SET statement_timeout = '25s';
SELECT current_database() = :'expected_db' AS connected_to_expected \gset
\if :connected_to_expected
\else
    DO $$ BEGIN RAISE EXCEPTION 'database mismatch'; END $$;
\endif
"""

CREATE_DATABASE = GUARD + rf"""
SELECT pg_advisory_lock(hashtextextended('ruiyi-pilot:create:' || :'target_db', 0)) AS locked \gset
SELECT EXISTS (SELECT FROM pg_database WHERE datname = :'target_db') AS exists_db \gset
\if :exists_db
    \echo {REUSED}
\else
    SELECT format('CREATE DATABASE %I TEMPLATE template0', :'target_db') \gexec
    \echo {CREATED}
\endif
"""

VERIFY_TABLE = GUARD + rf"""
BEGIN;
SELECT pg_advisory_xact_lock(hashtextextended('ruiyi-pilot:schema', 0)) AS locked \gset
CREATE TABLE IF NOT EXISTS {TABLE} (
    store_id TEXT NOT NULL,
    report_date DATE NOT NULL,
    ad_type TEXT NOT NULL CHECK (ad_type IN ('SP', 'SB', 'SBV', 'SD')),
    campaign_id TEXT NOT NULL,
    ad_group_id TEXT NOT NULL,
    child_asin TEXT NOT NULL,
    impressions BIGINT NOT NULL CHECK (impressions >= 0),
    clicks BIGINT NOT NULL CHECK (clicks >= 0),
    spend NUMERIC(14,4) NOT NULL CHECK (spend >= 0),
    ad_orders BIGINT CHECK (ad_orders >= 0),
    ad_units BIGINT NOT NULL CHECK (ad_units >= 0),
    ad_sales NUMERIC(14,4) NOT NULL CHECK (ad_sales >= 0),
    PRIMARY KEY ({PRIMARY_KEY})
);
SAVEPOINT probe_start;
INSERT INTO {TABLE}
    ({PRIMARY_KEY}, impressions, clicks, spend, ad_orders, ad_units, ad_sales)
VALUES (:'probe_id', DATE '2000-01-01', 'SP', 'probe', 'probe', 'probe', 2, 1, 1.2345, NULL, 0, 0.0001)
ON CONFLICT ({PRIMARY_KEY}) DO NOTHING;
SELECT count(*) = 1 AS probe_read_ok FROM {TABLE}
WHERE store_id = :'probe_id' AND impressions = 2 AND clicks = 1
    AND spend = 1.2345 AND ad_orders IS NULL AND ad_units = 0 AND ad_sales = 0.0001 \gset
\if :probe_read_ok
\else
    DO $$ BEGIN RAISE EXCEPTION 'test row not read back exactly'; END $$;
\endif
ROLLBACK TO SAVEPOINT probe_start;
SELECT NOT EXISTS (SELECT FROM {TABLE} WHERE store_id = :'probe_id') AS probe_rolled_back \gset
\if :probe_rolled_back
\else
    DO $$ BEGIN RAISE EXCEPTION 'rollback verification failed'; END $$;
\endif
COMMIT;
\echo {VERIFIED}
"""


def _psql(database, sql, variables):
    args = ["psql", "-X", "--no-password", "--quiet", "--tuples-only", "--no-align",
            "--set=ON_ERROR_STOP=1", f"--dbname={database}", f"--set=expected_db={database}"]
    args.extend(f"--set={k}={v}" for k, v in variables.items())
    try:
        result = subprocess.run(args, input=sql, capture_output=True, text=True,
                                encoding="utf-8", errors="replace", timeout=45)
    except FileNotFoundError:
        raise BootstrapError("找不到 psql。请安装 PostgreSQL 客户端并将其加入 PATH") from None
    except subprocess.TimeoutExpired:
        raise BootstrapError("PostgreSQL 连接或语句超时") from None
    except OSError:
        raise BootstrapError("无法启动 psql，请检查客户端是否可执行") from None
    if result.returncode == 2:
        raise ConnectionFailure("无法连接 PostgreSQL，请核对服务和当前账户的连接设置")
    if result.returncode != 0:
        if database == "postgres":
            raise BootstrapError("测试库创建失败，请检查连接库名和账户的 CREATEDB 权限")
        raise BootstrapError("测试表创建或回滚核验失败，请检查连接库名、表结构及账户权限")
    return set(result.stdout.splitlines())


def bootstrap(database=DEFAULT_DATABASE, *, existing_only=False):
    """可直接重用测试库；只有目标无法连接时才使用 postgres 维护库检查并创建。"""
    database = validate_test_database(database, existing_only=existing_only)
    probe = {"probe_id": "ruiyi_probe_" + uuid.uuid4().hex}
    created = False
    try:
        verification = _psql(database, VERIFY_TABLE, probe)
    except ConnectionFailure:
        if existing_only:
            raise
        markers = _psql("postgres", CREATE_DATABASE, {"target_db": database})
        if len(markers & {CREATED, REUSED}) != 1:
            raise BootstrapError("未收到 PostgreSQL 测试库就绪的确认")
        created = CREATED in markers
        verification = _psql(database, VERIFY_TABLE, probe)
    if VERIFIED not in verification:
        raise BootstrapError("未收到 PostgreSQL 表结构和回滚的确认")
    return {"database": database, "created": created, "table": TABLE,
            "schema_verified": True, "rollback_verified": True}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", default=os.environ.get("RUIYI_TEST_DATABASE", DEFAULT_DATABASE),
                        help="测试库名，默认 RUIYI_TEST_DATABASE 或 ruiyi_ads_test")
    parser.add_argument("--existing-only", action="store_true",
                        help="仅连接已存在的库，不尝试创建数据库。允许显式选择 ruiyi")
    args = parser.parse_args()
    try:
        result = bootstrap(args.database, existing_only=args.existing_only)
    except (ValueError, BootstrapError) as exc:
        print(str(exc), file=sys.stderr)
        return 1
    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
