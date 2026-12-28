"""PG18 restored-cluster drill only. No credentials, login roles or membership changes."""
from __future__ import annotations

import argparse
from datetime import date
import hashlib
import hmac
import json
import os
from pathlib import Path
import re

import v6_restore as restore
from v6_restore import Refused, require

PARTITIONED = ("dwd_product_performance_daily", "dwd_ad_product_daily",
               "dwd_ad_search_term_daily", "dwd_ad_placement_daily", "dwd_ad_operation_timeline")
IDENT = re.compile(r"[a-z][a-z0-9_]{0,62}")
FUNCTION = "v6.ensure_month(text,date)"
BLOCKED = ["account_seed", "legacy_digests"]


def ident(value):
    require(isinstance(value, str) and IDENT.fullmatch(value), "invalid_identifier")
    return '"' + value + '"'


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def months(start, end):
    require(all(isinstance(x, str) and re.fullmatch(r"[1-9][0-9]{3}-(0[1-9]|1[0-2])", x)
                for x in (start, end)), "invalid_month")
    a, b = [int(x[:4])*12 + int(x[-2:])-1 for x in (start, end)]
    require(0 <= b-a < 24 and end < "9999-12", "invalid_partition_window")
    return [date(i//12, i%12+1, 1) for i in range(a, b+1)]


def matrix(*,settings_reuse=False):
    """Explicit table or column ACLs. No grants on partition children or future objects."""
    rules = {role: set() for role in ("app", "collect", "audit")}

    def allow(role, op, names, columns=""):
        for name in names.split():
            for col in columns.split() or [""]:
                rules[role].add((name, op, col))

    for role in rules:
        allow(role, "SELECT", "dim_stores", "store_id sid status marketplace country_code currency_code "
              "timezone advertising_authorized profile_ids")
        allow(role, "SELECT", "sys_contract sys_batch sys_release sys_release_day sys_release_proof "
              "sys_reconciliation sys_capture_checkpoint sys_capture_gate dwd_product_performance_daily")
    for role in ("app", "collect"):
        allow(role, "SELECT", "sys_capture_fence " + " ".join(PARTITIONED[1:]))
    allow("app", "SELECT", "sys_revision dim_asin_profiles dim_parent_categories sys_business_rules "
          "sys_daily_inspection legacy_pilot_inspection sys_user_preferences sys_term_seed term_current "
          "dwd_rank_observation dws_product_window dws_product_window_block negative_coverage "
          "negative_snapshot negative_index negative_terms_v1")
    allow("app", "SELECT", "sys_accounts", "username role salt password_hash active failures locked_until updated_at")
    allow("app", "SELECT", "sys_account_seed", "batch_id store_id source_id")
    allow("app", "SELECT", "sys_account_sessions", "session_id username kind expires_epoch")
    allow("app", "SELECT", "ods_response", "batch_id page_no request total row_count observed_at")
    allow("app", "SELECT", "ods_record", "batch_id page_no row_no raw_payload")
    if settings_reuse:
        allow("app", "SELECT", "ods_record_resolved", "batch_id page_no row_no raw_payload")
        for role in ("audit","collect"):
            allow(role, "SELECT", "ods_record_resolved ods_setting_reference")
        allow("collect","INSERT","ods_setting_reference")
    allow("app", "SELECT", "legacy_row", "source_id ordinal business_day raw_payload")
    allow("app", "SELECT", "legacy_source", "source_id store_id origin disposition")
    allow("app", "SELECT", "legacy_manifest", "source_id store_id origin batch_id")
    allow("app", "SELECT", "legacy_batch", "batch_id store_id sid verified_at")
    allow("app", "SELECT", "bulk_batch", "store_id sid scope state received_rows expected_rows page_count")
    allow("app", "UPDATE", "sys_accounts", "failures locked_until updated_at")
    allow("app", "INSERT", "sys_account_sessions", "session_id username kind expires_epoch")
    allow("app", "DELETE", "sys_account_sessions")
    allow("app", "INSERT", "sys_profile_history sys_daily_inspection sys_preference_revision "
          "sys_user_preferences dwd_term_change")
    for table, key, attrs in (
        ("dim_asin_profiles", "child_asin", "variant_role target_acos return_reserve_rate rank_keywords"),
        ("dim_parent_categories", "parent_asin", "category"),
        ("sys_business_rules", "marketplace_id", "settings"),
    ):
        cols = attrs + " revision updated_by updated_at"
        allow("app", "INSERT", table, "store_id " + key + " " + cols)
        allow("app", "UPDATE", table, cols)
    allow("app", "UPDATE", "sys_user_preferences", "pref_value revision updated_at")
    # The refresh endpoint uses SELECT FOR UPDATE to coalesce submitted intraday jobs.
    allow("app", "UPDATE", "sys_capture_checkpoint", "updated_at")
    allow("app", "INSERT", "sys_capture_checkpoint",
          "store_id task_key endpoint scope_id report_date phase slot not_before run_id status")

    allow("collect", "SELECT", "ods_response ods_record sys_capture_page sys_capture_request sys_product_inflight")
    allow("collect", "INSERT", "sys_batch ods_response ods_record sys_reconciliation sys_release "
          "sys_release_day sys_release_proof sys_revision sys_capture_checkpoint sys_capture_page "
          "sys_capture_request sys_capture_fence sys_capture_gate sys_product_inflight " + " ".join(PARTITIONED))
    allow("collect", "UPDATE", "sys_batch", "state verified_at")
    allow("collect", "UPDATE", "sys_capture_checkpoint",
          "status attempt lease_id lease_until worker_sha256 run_id page_no next_offset expected_rows "
          "updated_at completed_at last_batch last_error not_before")
    allow("collect", "UPDATE", "sys_capture_fence", "task_key slot")
    allow("collect", "UPDATE", "sys_capture_gate", "paused not_before reason")
    allow("collect", "DELETE", "sys_product_inflight")

    allow("audit", "SELECT", "ods_response ods_record legacy_batch legacy_manifest legacy_source "
          "legacy_quarantine negative_coverage")
    allow("audit", "SELECT", "sys_product_inflight", "store_id")
    allow("audit", "SELECT", "sys_profile_history sys_preference_revision", "store_id source_batch")
    allow("audit", "SELECT", "sys_term_seed", "store_id sid legacy_batch")
    allow("audit", "SELECT", "legacy_pilot_inspection", "store_id batch_id")
    return rules


def grants(role, acl):
    groups = {}
    for table, op, col in sorted(acl):
        require(op in {"SELECT", "INSERT", "UPDATE", "DELETE"}, "invalid_operation")
        groups.setdefault((table, op), []).append(col)
    for (table, op), cols in groups.items():
        suffix = "" if cols == [""] else " (" + ",".join(map(ident, cols)) + ")"
        yield f"GRANT {op}{suffix} ON TABLE v6.{ident(table)} TO {ident(role)}"


def _guard(db, database):
    require(restore.TEST_NAME.fullmatch(database) and db.info.dbname == database
            and db.info.server_version//10000 == 18, "isolated_pg18_test_database_required")
    ident(database)
    # This tool is only for an otherwise empty private cluster, never the running preview.
    system, oid, safe = db.execute("""
        SELECT (pg_control_system()).system_identifier::text,d.oid,
          current_user=session_user AND d.datdba=current_user::regrole AND NOT pg_is_in_recovery()
          AND inet_server_addr() IS NULL AND inet_client_addr() IS NULL
          AND (SELECT rolsuper FROM pg_roles WHERE rolname=current_user)
          AND NOT EXISTS (SELECT FROM pg_database WHERE datname NOT IN
                            ('template0','template1','postgres',current_database()))
          AND NOT EXISTS (SELECT FROM pg_stat_activity WHERE pid<>pg_backend_pid()
                          AND backend_type='client backend')
          AND NOT EXISTS (SELECT FROM pg_namespace WHERE nspname='v6' AND nspowner<>d.datdba)
          AND NOT EXISTS (SELECT FROM pg_class WHERE relnamespace=to_regnamespace('v6')
                          AND (relowner<>d.datdba OR relrowsecurity))
          AND NOT EXISTS (SELECT FROM pg_proc WHERE pronamespace=to_regnamespace('v6')
                          AND (proowner<>d.datdba OR prosecdef))
        FROM pg_database d WHERE d.datname=current_database()""").fetchone()
    require(safe is True, "exclusive_restored_cluster_required")
    restore.check_target(db, restored=True)
    revision = restore.check_managed(db)
    expected = Path(__file__).with_name("v6_pg_schema.sql").read_text("utf8").split(
        "CREATE OR REPLACE FUNCTION v6.ensure_month(tbl text, day date) RETURNS void")[1].split("$$")[1]
    # Never run an arbitrary restored function as the installer.
    source = db.execute("""SELECT prosrc,proconfig,prolang=(SELECT oid FROM pg_language WHERE lanname='plpgsql')
                           FROM pg_proc WHERE oid='v6.ensure_month(text,date)'::regprocedure"""
                        ).fetchone()
    require(source and source[0].replace("\r\n","\n") == expected and source[1] is None
            and source[2] is True, "unexpected_partition_function")
    fingerprint = digest([system, oid, database, revision])
    names = {role: "v6r_" + fingerprint[:14] + "_" + role for role in matrix()}
    return fingerprint, names


def _roles(db, names, mark):
    rows = db.execute("""SELECT rolname,
        NOT (rolsuper OR rolinherit OR rolcreaterole OR rolcreatedb OR rolcanlogin OR rolreplication OR rolbypassrls)
        AND rolconfig IS NULL AND shobj_description(oid,'pg_authid')=%s
        AND NOT EXISTS(SELECT FROM pg_auth_members m WHERE m.member=r.oid OR m.roleid=r.oid)
        AND NOT EXISTS(SELECT FROM pg_db_role_setting s WHERE s.setrole=r.oid)
        FROM pg_roles r WHERE rolname !~ '^pg_' AND rolname<>current_user""", (mark,)).fetchall()
    require(not rows or (set(names.values()) == {name for name,_ in rows}
            and all(valid for _,valid in rows)), "foreign_or_modified_role")
    return bool(rows)


def _catalog(db, rules, wanted):
    columns = {}
    for table,col in db.execute("""SELECT c.relname,a.attname FROM pg_class c
        JOIN pg_attribute a ON a.attrelid=c.oid AND a.attnum>0 AND NOT a.attisdropped
        WHERE c.relnamespace='v6'::regnamespace AND c.relkind IN ('r','v','p')
          AND NOT c.relispartition"""):
        columns.setdefault(table, set()).add(col)
    for acl in rules.values():
        for table,_,col in acl:
            require(table in columns and (not col or col in columns[table]), "missing_required_relation_or_column")
    actual = dict(db.execute("""SELECT child.relname,parent.relname FROM pg_inherits i
        JOIN pg_class child ON child.oid=i.inhrelid JOIN pg_class parent ON parent.oid=i.inhparent
        WHERE parent.relnamespace='v6'::regnamespace AND child.relispartition AND child.relkind='r'""").fetchall())
    return [(table, day) for table in PARTITIONED for day in wanted
            if actual.get(table + day.strftime("_p%Y%m")) != table]


def _acl(db, names, rules, installed):
    # Compare both table and column ACLs, including views, sequences and child partitions.
    rows = db.execute("""
        WITH raw AS (
          SELECT c.relname AS name,''::text AS att,c.relacl AS acl FROM pg_class c
            WHERE c.relnamespace='v6'::regnamespace
          UNION ALL
          SELECT c.relname,a.attname::text,a.attacl FROM pg_class c JOIN pg_attribute a ON a.attrelid=c.oid
            WHERE c.relnamespace='v6'::regnamespace AND a.attnum>0 AND NOT a.attisdropped)
        SELECT r.rolname,raw.name,x.privilege_type,raw.att,x.is_grantable FROM raw
        CROSS JOIN LATERAL aclexplode(raw.acl) x LEFT JOIN pg_roles r ON r.oid=x.grantee
        WHERE x.grantee=0 OR r.rolname<>current_user""")
    actual = set(rows.fetchall())
    expected = {(names[k], t, op, col, False) for k in rules for t,op,col in rules[k]} if installed else set()
    require(actual == expected, "relation_acl_drift")


def _verify(db, names, rules):
    _acl(db, names, rules, True)
    for lane, role in names.items():
        db.execute(f"SET LOCAL ROLE {ident(role)}")
        checks = db.execute("""SELECT current_user,
            has_schema_privilege('v6','USAGE') AND NOT has_schema_privilege('v6','CREATE')
            AND NOT has_schema_privilege('public','CREATE')
            AND NOT has_database_privilege(current_database(),'CREATE,TEMPORARY')
            AND NOT EXISTS (SELECT FROM pg_proc p WHERE p.pronamespace='v6'::regnamespace
                AND has_function_privilege(p.oid,'EXECUTE') <>
                       (%s AND p.oid='v6.ensure_month(text,date)'::regprocedure))
            AND NOT has_any_column_privilege('v6.sys_model_keys','SELECT')
            AND NOT has_any_column_privilege('v6.legacy_account','SELECT')
            AND NOT has_column_privilege('v6.dim_stores','advertising_authorized','UPDATE')
            AND NOT has_column_privilege('v6.sys_accounts','role','UPDATE')
            AND has_column_privilege('v6.sys_accounts','password_hash','SELECT')=%s
            AND has_column_privilege('v6.sys_account_sessions','session_id','SELECT')=%s""",
            (lane == "collect", lane == "app", lane == "app")).fetchone()
        require(checks == (role, True), "effective_privilege_mismatch")
        db.execute("SELECT store_id,sid,currency_code,timezone FROM v6.dim_stores LIMIT 0")
        db.execute("SELECT r.release_id,b.state FROM v6.sys_release_day r JOIN v6.sys_batch b "
                   "USING(store_id,scope_id,batch_id) LIMIT 0")
        if lane == "app":
            db.execute("SELECT username,role,salt,password_hash,active,failures,locked_until,updated_at "
                       "FROM v6.sys_accounts LIMIT 0")
            db.execute("SELECT session_id,username,kind,expires_epoch FROM v6.sys_account_sessions LIMIT 0")
            db.execute("SELECT batch_id,store_id,source_id FROM v6.sys_account_seed LIMIT 0")
        db.execute("RESET ROLE")


def _apply(db, database, names, mark, rules, installed, missing):
    if not installed:
        db.execute(f"REVOKE TEMPORARY ON DATABASE {ident(database)} FROM PUBLIC")
        db.execute("REVOKE ALL ON SCHEMA v6 FROM PUBLIC")
        db.execute("REVOKE EXECUTE ON ALL FUNCTIONS IN SCHEMA v6 FROM PUBLIC")
        for lane, name in names.items():
            role = ident(name)
            db.execute(f"CREATE ROLE {role} NOLOGIN NOINHERIT NOSUPERUSER NOCREATEDB NOCREATEROLE "
                       "NOREPLICATION NOBYPASSRLS")
            require(re.fullmatch(r"v6r:[0-9a-f]{64}", mark), "invalid_marker")
            db.execute(f"COMMENT ON ROLE {role} IS '{mark}'")
            db.execute(f"GRANT USAGE ON SCHEMA v6 TO {role}")
            for statement in grants(name, rules[lane]):
                db.execute(statement)
        db.execute(f"GRANT EXECUTE ON FUNCTION {FUNCTION} TO {ident(names['collect'])}")
    for table, day in missing:
        db.execute("SELECT v6.ensure_month(%s,%s)", (table,day))


def run(db, action, *, database, first_month, last_month, isolated_cluster=False, plan_sha256=None):
    require(action in ("plan","apply","verify"), "invalid_action")
    writing = action == "apply"
    require(not writing or (isolated_cluster is True and isinstance(plan_sha256, str)
            and re.fullmatch("[0-9a-f]{64}", plan_sha256)), "isolated_approval_required")
    wanted, rules = months(first_month, last_month), matrix()
    with db.transaction():
        if not writing:
            db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        db.execute("SET LOCAL search_path=pg_catalog")
        db.execute("SET LOCAL lock_timeout='2s'")
        db.execute("SET LOCAL statement_timeout='30s'")
        if writing:
            require(db.execute("SELECT pg_try_advisory_xact_lock(hashtextextended('v6:roles:1',0))")
                    .fetchone() == (True,), "installer_busy")
        fingerprint, names = _guard(db, database)
        from v6_settings_reuse import installed as has_settings_reuse
        if has_settings_reuse(db):
            rules=matrix(settings_reuse=True)
        if db.execute("SELECT to_regclass('v6.ad_field_census') IS NOT NULL").fetchone()==(True,):
            for role in rules:
                rules[role].add(("ad_field_census","SELECT",""))
            rules["collect"].add(("ad_field_census","INSERT",""))
        mark = "v6r:" + fingerprint
        installed = _roles(db, names, mark)
        missing = _catalog(db, rules, wanted)
        if installed:
            _verify(db, names, rules)
        else:
            _acl(db, names, rules, False)
        stamp = digest(["roles-v1", fingerprint, names, installed, first_month, last_month,
                        [(t,str(d)) for t,d in missing], {k:sorted(v) for k,v in rules.items()}])
        if writing:
            require(hmac.compare_digest(stamp, plan_sha256), "replan_required")
            _apply(db, database, names, mark, rules, installed, missing)
            require(_roles(db, names, mark), "role_readback_failed")
            _verify(db, names, rules)
            require(not _catalog(db, rules, wanted), "partition_readback_failed")
        if action == "verify":
            require(installed and not missing, "incomplete_installation")
        return dict(status=action, read_only=not writing, role_names=names,
                    installed=installed or writing, first_month=first_month, last_month=last_month,
                    partitions_missing=0 if writing else len(missing),
                    partitions_prepared=len(missing) if writing else 0,
                    acl_entries={k:len(v) for k,v in rules.items()},
                    plan_sha256=stamp if action=="plan" else None,
                    readiness_blocked_without_separate_attestation=BLOCKED, cutover=False)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("action", nargs="?", default="plan", choices=["plan","apply","verify"])
    parser.add_argument("--database", required=True)
    parser.add_argument("--first-month", required=True)
    parser.add_argument("--last-month", required=True)
    parser.add_argument("--isolated-cluster", action="store_true")
    parser.add_argument("--plan-sha256")
    args = parser.parse_args(argv)
    try:
        import psycopg
        params = restore.settings(restore.TARGET)
        require(params["dbname"]==args.database and restore.TEST_NAME.fullmatch(args.database),
                "test_name_mismatch")
        ident(args.database)
        # Refuse even a test-named remote database. Connect only to a dedicated local Unix socket.
        host = params.get("host","")
        require(host.startswith("/") and "," not in host and not params.get("hostaddr")
                and not os.environ.get("PGHOSTADDR") and not os.environ.get("PGSERVICE"),
                "private_socket_required")
        with psycopg.connect(**params, autocommit=True,
                              options="-c search_path=pg_catalog -c timezone=UTC") as db:
            result = run(db, **vars(args))
    except Exception as exc:
        reason = str(exc) if isinstance(exc, Refused) else "isolated_database_error"
        print(json.dumps({"status":"blocked","reason":reason}))
        return 2
    print(json.dumps(result,sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
