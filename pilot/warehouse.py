"""Apply validated LingXing batches and freeze daily attribution snapshots in PostgreSQL."""
import argparse
from datetime import timedelta
import json
import os
from pathlib import Path
import sqlite3
import sys

from assemble_reconciliation import read_json
from campaign_evidence import CampaignEvidence
from campaign_workbench import merge_report
from core import MONEY_SCALE, StorageError
from lingxing_openapi_probe import ProbeError
from postgres_bootstrap import validate_test_database
from promoted_products import save_group_days
import parent_sales
from reconcile_30d import Scope, ScopeError, parse_day
from search_terms import replace_lingxing_days, store
from warehouse_capture import capture_window, scope_fingerprint

DSN_ENV = "RUIYI_WAREHOUSE_DSN"
SCOPE_ENV = "RUIYI_WAREHOUSE_SCOPE_FILE"
LISTING_ENV = "RUIYI_WAREHOUSE_LISTING_FILE"
ASSIGNMENTS_ENV = "RUIYI_WAREHOUSE_ASSIGNMENTS_FILE"
SEARCH_DB_ENV = "RUIYI_SEARCH_TERM_DB"
SCHEMA = Path(__file__).with_name("warehouse.sql")
ADS = ("dwd_ads_daily", 6, ("store_id", "report_date", "ad_type", "campaign_id", "ad_group_id", "child_asin",
                             "parent_asin", "impressions", "clicks", "spend", "ad_orders", "ad_units", "ad_sales", "is_provisional"))
CAMPAIGNS = ("dwd_campaign_daily", 5, ("store_id", "report_date", "ad_type", "profile_id", "campaign_id", "spend",
                                        "ad_sales", "ad_orders", "daily_budget", "budget_observed_at"))
SEARCH = ("dwd_search_term_daily", 3, ("store_id", "report_date", "term_id", "campaign_id", "ad_group_id", "child_asin",
                                      "parent_asin", "category", "match_type", "keyword", "clicks", "ad_orders", "ad_units", "spend", "ad_sales"))


class WarehouseUnavailable(RuntimeError):
    pass


class WorkbenchUnavailable(RuntimeError):
    pass


def connect(dsn):
    try:
        import psycopg
        from psycopg.conninfo import conninfo_to_dict
        database = validate_test_database(conninfo_to_dict(dsn).get("dbname"))
        db = psycopg.connect(dsn, connect_timeout=4, options="-c search_path=pg_catalog -c statement_timeout=45000 -c lock_timeout=12000")
    except ImportError as exc:
        raise WarehouseUnavailable("PostgreSQL 数仓驱动未就绪") from exc
    except (psycopg.Error, ValueError) as exc:
        raise WarehouseUnavailable("无法连接指定的试点数仓") from exc
    if db.info.dbname != database:
        db.close()
        raise WarehouseUnavailable("数仓会话与指定的试点库不同")
    return db


def initialize(db):
    with db.transaction():
        db.execute("SELECT pg_advisory_xact_lock(hashtextextended('ruiyi:warehouse-schema', 0))")
        db.execute(SCHEMA.read_text(encoding="utf-8"))


def lock_store(db, store_id):
    db.execute("SELECT pg_advisory_xact_lock(hashtextextended('ruiyi:warehouse:' || %s, 0))", (store_id,))


def check_scope_and_freshness(db, batch):
    lock_store(db, batch.store_id)
    bound = db.execute("SELECT store_id,sid,scope_sha256 FROM public.dwd_store_scope WHERE store_id=%s OR sid=%s",
                       (batch.store_id, batch.sid)).fetchall()
    identity = (batch.store_id, batch.sid, batch.scope_sha256)
    if bound and bound != [identity]:
        raise ScopeError("试点店铺、sid 或已核验父子体范围与数仓绑定不同")
    db.execute("INSERT INTO public.dwd_store_scope VALUES (%s,%s,%s) ON CONFLICT (store_id) DO NOTHING", identity)
    previous = db.execute("""SELECT report_date,source_sha256,captured_to FROM public.dwd_load_day
                             WHERE store_id=%s AND report_date=ANY(%s::date[])""", (batch.store_id, list(batch.days))).fetchall()
    for day, digest, ended in previous:
        new_digest, started, finished, *_ = batch.days[day]
        if finished < ended or (digest != new_digest and started <= ended):
            raise ScopeError(f"{day} 的采集时间早于或重叠于数仓已接受证据")


def replace_rows(db, layout, rows, store, dates, *, blocked=None):
    from psycopg import sql

    name, key_count, fields = layout
    target, staging = sql.Identifier("public", name), sql.Identifier("temp_" + name)
    keys, values = fields[:key_count], fields[key_count:]
    columns = sql.SQL(", ").join(map(sql.Identifier, fields))
    with db.cursor() as cursor:
        cursor.execute(sql.SQL("CREATE TEMP TABLE {} (LIKE {}) ON COMMIT DROP").format(staging, target))
        with cursor.copy(sql.SQL("COPY {} ({}) FROM STDIN").format(staging, columns)) as stream:
            for row in rows:
                stream.write_row(row)
        matched = sql.SQL(" AND ").join(sql.SQL("t.{0}=s.{0}").format(sql.Identifier(key)) for key in keys)
        restrictions = sql.SQL("")
        args = [store, dates]
        if blocked is not None:
            restrictions = sql.SQL(" AND NOT (t.ad_type='SB' AND t.report_date=ANY(%s::date[]))"
                                   " AND NOT (t.ad_type='SBV' AND t.report_date=ANY(%s::date[]))")
            args.extend(blocked)
        cursor.execute(sql.SQL("""DELETE FROM {} AS t WHERE t.store_id=%s AND t.report_date=ANY(%s::date[]){}
                                  AND NOT EXISTS (SELECT 1 FROM {} AS s WHERE {})""")
                       .format(target, restrictions, staging, matched), args)
        removed = cursor.rowcount
        assignments = sql.SQL(", ").join(sql.SQL("{0}=EXCLUDED.{0}").format(sql.Identifier(value)) for value in values)
        before = sql.SQL(", ").join(sql.SQL("t.{}").format(sql.Identifier(value)) for value in values)
        after = sql.SQL(", ").join(sql.SQL("EXCLUDED.{}").format(sql.Identifier(value)) for value in values)
        cursor.execute(sql.SQL("""INSERT INTO {} AS t ({}) SELECT {} FROM {}
                                  ON CONFLICT ({}) DO UPDATE SET {}
                                  WHERE ({}) IS DISTINCT FROM ({})""")
                       .format(target, columns, columns, staging, sql.SQL(", ").join(map(sql.Identifier, keys)),
                               assignments, before, after))
        changed = cursor.rowcount
    return {"changed": changed, "unchanged": len(rows)-changed, "removed": removed}


def make_snapshot(db, batch):
    latest = batch.as_of - timedelta(days=1)
    first = latest - timedelta(days=13)
    if len(batch.days) != 14 or min(batch.days) != first or max(batch.days) != latest:
        return {"status": "window_not_due"}
    provenance = json.dumps({str(day): summary[0] for day, summary in sorted(batch.days.items())})
    header = db.execute("""INSERT INTO public.dwd_ads_snapshot_manifest(store_id,snapshot_date,start_date,end_date,day_sources)
                             VALUES(%s,%s,%s,%s,%s::jsonb) ON CONFLICT DO NOTHING RETURNING snapshot_date""",
                        (batch.store_id, batch.as_of, first, latest, provenance)).fetchone()
    if header is None:
        return {"status": "already_saved", "snapshot_date": str(batch.as_of)}
    cursor = db.execute("""INSERT INTO public.dwd_ads_snapshot
                             SELECT store_id,%s,report_date,ad_type,campaign_id,child_asin,
                                    sum(impressions),sum(clicks),sum(spend),
                                    CASE WHEN count(ad_orders)=count(*) THEN sum(ad_orders) END,sum(ad_units),sum(ad_sales)
                             FROM public.dwd_ads_daily WHERE store_id=%s AND report_date BETWEEN %s AND %s
                             GROUP BY store_id,report_date,ad_type,campaign_id,child_asin
                             ON CONFLICT DO NOTHING""", (batch.as_of, batch.store_id, first, latest))
    return {"status": "saved", "snapshot_date": str(batch.as_of), "rows": cursor.rowcount}


def link_scheduled_snapshot(db, store_id, snapshot_date, job_id, *, day_sources=None):
    source_json = json.dumps(day_sources) if day_sources is not None else None
    if db.execute("""UPDATE public.dwd_ads_snapshot_manifest
                      SET scheduled_job_id=%s WHERE store_id=%s AND snapshot_date=%s
                      AND (scheduled_job_id IS NULL OR scheduled_job_id=%s)
                      AND (%s::jsonb IS NULL OR day_sources=%s::jsonb) RETURNING snapshot_date""",
                  (job_id,store_id,snapshot_date,job_id,source_json,source_json)).fetchone() is None:
        raise WarehouseUnavailable("定时回刷与快照的关联无法确认")


def publish(db, batch):
    dates = list(batch.days)
    with db.transaction():
        check_scope_and_freshness(db, batch)
        save_group_days(db, batch.store_id, batch.promoted_groups)
        parent_sales.save(db, batch.store_id, batch.child_sales, batch.sales_listing)
        changes = {"ads": replace_rows(db, ADS, batch.ads, batch.store_id, dates),
                   "campaigns": replace_rows(db, CAMPAIGNS, batch.campaigns, batch.store_id, dates,
                                             blocked=([day for day, row in batch.days.items() if row[-2]],
                                                      [day for day, row in batch.days.items() if row[-1]])),
                   "search_terms": replace_rows(db, SEARCH, batch.search_terms, batch.store_id, dates)}
        db.execute("""UPDATE public.dwd_ads_daily SET is_provisional=(report_date >= %s)
                      WHERE store_id=%s AND is_provisional IS DISTINCT FROM (report_date >= %s)""",
                   (batch.as_of - timedelta(days=3), batch.store_id, batch.as_of - timedelta(days=3)))
        with db.cursor() as cursor:
            cursor.executemany("""INSERT INTO public.dwd_store_sales_daily AS s VALUES (%s,%s,%s,%s,%s)
                                  ON CONFLICT (store_id,report_date) DO UPDATE SET total_sales=EXCLUDED.total_sales,
                                    total_orders=EXCLUDED.total_orders,captured_to=EXCLUDED.captured_to
                                  WHERE EXCLUDED.captured_to > s.captured_to""", batch.store_sales)
            cursor.executemany("""INSERT INTO public.dwd_load_day AS d VALUES (%s,%s,%s,%s,%s,%s,%s)
                                ON CONFLICT (store_id,report_date) DO UPDATE SET source_sha256=EXCLUDED.source_sha256,
                                  captured_from=EXCLUDED.captured_from,captured_to=EXCLUDED.captured_to,
                                  sb_unqualified_rows=EXCLUDED.sb_unqualified_rows,sbv_unclassified_rows=EXCLUDED.sbv_unclassified_rows
                                WHERE EXCLUDED.captured_to > d.captured_to OR (
                                  EXCLUDED.captured_to = d.captured_to AND
                                  (EXCLUDED.sb_unqualified_rows, EXCLUDED.sbv_unclassified_rows)
                                    IS DISTINCT FROM (d.sb_unqualified_rows, d.sbv_unclassified_rows))""",
                               [(batch.store_id, day, *summary) for day, summary in batch.days.items()])
        snapshot = make_snapshot(db, batch)
        previous = db.execute("SELECT evidence FROM public.dwd_campaign_workbench WHERE store_id=%s",
                              (batch.store_id,)).fetchone()
        report = merge_report(CampaignEvidence.model_validate(previous[0]) if previous else None, batch.campaign_workbench)
        db.execute("""INSERT INTO public.dwd_campaign_workbench AS workbench (store_id,start_date,end_date,evidence)
                      VALUES (%s,%s,%s,%s::jsonb) ON CONFLICT (store_id) DO UPDATE SET start_date=EXCLUDED.start_date,
                          end_date=EXCLUDED.end_date,evidence=EXCLUDED.evidence,updated_at=now()
                      WHERE workbench.evidence IS DISTINCT FROM EXCLUDED.evidence""",
                   (batch.store_id,report.start_date,report.end_date,report.model_dump_json()))
    return {"status": "published", "store_id":batch.store_id, "days": len(dates), "facts": changes, "snapshot": snapshot}


def warehouse_inputs(env):
    scope, listing = (env.get(key) for key in (SCOPE_ENV, LISTING_ENV))
    if not scope or not listing or not Path(scope).is_file() or not Path(listing).is_file():
        return None
    assignments = env.get(ASSIGNMENTS_ENV)
    return Path(scope), Path(listing), Path(assignments) if assignments else None


def store_identity(spec):
    scope = Scope.from_json(spec)
    sid = spec.get("lingxing_sid")
    if type(sid) is not int or not 1 <= sid <= 2**63-1:
        raise ScopeError("数仓缺少有效的领星店铺 sid")
    return store(scope.store), sid, scope_fingerprint(scope)


def configured_store(inputs):
    return store_identity(read_json(inputs[0]))


def publish_captures(dsn, inputs, directory, first, last, *, expected_sid=None, business_dir=None):
    spec, listing, assignments = inputs
    scope = read_json(spec)
    if expected_sid is not None and (not isinstance(scope, dict) or scope.get("lingxing_sid") != expected_sid):
        raise ScopeError("回刷工作进程与已核验试点店铺 sid 不一致")
    batch = capture_window(scope, read_json(listing), directory, first, last, assignments_path=assignments, business_dir=business_dir)
    try:
        import psycopg
    except ImportError as exc:
        raise WarehouseUnavailable("PostgreSQL 数仓驱动未就绪") from exc

    try:
        with connect(dsn) as db:
            return publish(db, batch)
    except psycopg.Error as exc:
        raise WarehouseUnavailable("数仓事务失败，整批未提交") from exc


def campaign_workbench(env, *, evidence=False):
    dsn = env.get(DSN_ENV)
    inputs = warehouse_inputs(env)
    if not dsn or not inputs:
        return None
    try:
        import psycopg
    except ImportError as exc:
        raise WarehouseUnavailable("PostgreSQL 数仓驱动未就绪") from exc
    try:
        identity = configured_store(inputs)
        with connect(dsn) as db:
            if evidence:
                row = db.execute("""SELECT w.evidence FROM public.dwd_campaign_workbench w
                                   JOIN public.dwd_store_scope s USING (store_id)
                                   WHERE w.store_id=%s AND s.sid=%s AND s.scope_sha256=%s""", identity).fetchone()
                return CampaignEvidence.model_validate(row[0]) if row else None
            row = db.execute("""SELECT w.store_id,w.start_date,w.end_date FROM public.dwd_campaign_workbench w
                                 JOIN public.dwd_store_scope s USING (store_id)
                                 WHERE w.store_id=%s AND s.sid=%s AND s.scope_sha256=%s""", identity).fetchone()
            return {"store_id":row[0],"start_date":str(row[1]),"end_date":str(row[2])} if row else None
    except (psycopg.Error, OSError, KeyError, TypeError, ValueError) as exc:
        raise WarehouseUnavailable("活动工作台的数仓版本暂不可读") from exc


def project_search_terms(dsn, path, store_id, sid, first, end):
    try:
        import psycopg
    except ImportError as exc:
        raise WorkbenchUnavailable("PostgreSQL 数仓驱动未就绪") from exc
    try:
        with connect(dsn) as db:
            lock_store(db, store_id)
            if db.execute("SELECT sid FROM public.dwd_store_scope WHERE store_id=%s", (store_id,)).fetchone() != (sid,):
                raise ScopeError("搜索词数仓店铺绑定不一致")
            days = {str(day):{} for day, in db.execute("""SELECT report_date FROM public.dwd_load_day
                    WHERE store_id=%s AND report_date BETWEEN %s AND %s ORDER BY report_date""", (store_id, first, end))}
            if len(days) != (end-first).days+1:
                raise ScopeError("搜索词投影区间有未入仓日包")
            rows = db.execute("""SELECT report_date,term_id,campaign_id,ad_group_id,child_asin,category,match_type,
                                        keyword,clicks,ad_orders,ad_units,spend,ad_sales
                                 FROM public.dwd_search_term_daily
                                 WHERE store_id=%s AND report_date BETWEEN %s AND %s ORDER BY report_date,term_id""",
                              (store_id, first, end))
            for day, term, campaign, group, child, category, match, word, clicks, orders, units, spend, sales in rows:
                day = str(day)
                days[day][term] = (store_id,day,term,campaign,group,child or "",category or "",match,word,
                                   clicks,orders,units,int(spend*MONEY_SCALE),int(sales*MONEY_SCALE))
            return replace_lingxing_days(Path(path), store_id, sid, days)
    except (WarehouseUnavailable, StorageError, psycopg.Error, sqlite3.Error, OSError, ValueError) as exc:
        raise WorkbenchUnavailable("搜索词工作台暂时无法发布已入仓日包") from exc


def warehouse_status(env):
    dsn = env.get(DSN_ENV)
    if not dsn:
        return {"status": "pending_configuration", "snapshot_days": None}
    try:
        import psycopg
    except ImportError:
        return {"status": "warehouse_unavailable", "snapshot_days": None}
    try:
        with connect(dsn) as db:
            count, last = db.execute("SELECT count(DISTINCT snapshot_date),max(snapshot_date) FROM public.dwd_ads_snapshot_manifest").fetchone()
            days, last_loaded, gaps = db.execute("""SELECT count(DISTINCT report_date),max(report_date),
                        count(DISTINCT report_date) FILTER (WHERE sb_unqualified_rows>0 OR sbv_unclassified_rows>0)
                        FROM public.dwd_load_day""").fetchone()
    except (WarehouseUnavailable, psycopg.Error):
        return {"status": "warehouse_unavailable", "snapshot_days": None}
    return {"status": "ready" if warehouse_inputs(env) else "awaiting_scope", "snapshot_days": count,
            "last_snapshot_date": str(last) if last else None, "loaded_days": days, "last_loaded_date": str(last_loaded) if last_loaded else None,
            "partial_campaign_days": gaps}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("init")
    load = commands.add_parser("load")
    load.add_argument("--captures", type=Path, required=True)
    load.add_argument("--start-date", required=True)
    load.add_argument("--end-date", required=True)
    load.add_argument("--search-workbench", type=Path)
    args = parser.parse_args(argv)
    try:
        import psycopg
    except ImportError:
        print("PostgreSQL 数仓驱动未就绪", file=sys.stderr)
        return 2
    try:
        dsn = os.environ.get(DSN_ENV)
        if not dsn:
            raise WarehouseUnavailable("缺少试点数仓连接配置")
        if args.command == "init":
            with connect(dsn) as db:
                initialize(db)
            result = {"status": "initialized"}
        else:
            inputs = warehouse_inputs(os.environ)
            if inputs is None:
                raise WarehouseUnavailable("等待已核验的试点范围和 Listing 证据")
            first, end = parse_day(args.start_date, "开始日期"), parse_day(args.end_date, "结束日期")
            result = publish_captures(dsn, inputs, args.captures, first, end)
            if search_db := args.search_workbench or os.environ.get(SEARCH_DB_ENV):
                sid = read_json(inputs[0])["lingxing_sid"]
                result["search_workbench"] = project_search_terms(dsn, search_db, result["store_id"], sid, first, end)
    except WorkbenchUnavailable:
        print("数仓已提交，搜索词工作台发布失败。请核对工作台数据库并重试。", file=sys.stderr)
        return 2
    except (OSError, ValueError, ProbeError, WarehouseUnavailable, psycopg.Error):
        print("试点数仓事务未提交，请核对范围、证据和连接配置。", file=sys.stderr)
        return 2
    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
