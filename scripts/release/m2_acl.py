"""Read-only PostgreSQL catalog assertions shared by isolated acceptance and deployment."""
from collections import defaultdict

SENDER = "ruiyi_alert_sender"
LOGIN = SENDER+"_login"
READER = "ruiyi_notify_reader"
WEB = "ruiyi_web_reader"
APP = "ruiyi_pc_app"
PROJECT = "ruiyi_alert_project"
EVAL = "ruiyi_alert_eval"
LEGACY = frozenset("""
role_capability user_pref rule_revision source_proof eval_cursor plan_revision plan_interval
plan_binding plan_check incident incident_event action_receipt change_log
""".split())
NEW = frozenset("notify_"+n for n in ("channel","route","job","event","day","brief"))
DIAG = "xiyou_daily_diag"
VIEW = "notify_scope"
FUNCTIONS = {
    ("notify_candidates","text, text, integer"), ("notify_recheck","text, text"), ("notify_digest","text")
}
SOURCE_COLUMNS = {
    "v6.sys_accounts":"username role active",
    "w3.sys_user":"username retired_at locked_until",
    "w3.sys_user_scope":"username store_id role_code scope_mode",
    "w3.sys_role":"code is_admin retired_at",
    "w3.sys_scope_item":"username store_id scope_key",
    "w3.sys_role_permission":"role_code permission",
    "v6.dim_parent_categories":"store_id parent_asin category",
    "w5.publish_manifest":"store_id sid marketplace head scope_version last_day closed_through",
    "w5.sys_scope_rule":"store_id sid marketplace scope_version active parent_asin child_asin",
}
MODE = {"mode","epoch","revision","enabled_at"}
UPDATES = {
    (APP,"role_capability"): {"enabled","revision"},
    (APP,"user_pref"): {"prefs","revision"},
    (APP,"incident"): {"workflow","followup_at","snooze_until","actor","updated_at","revision"},
    (APP,"notify_channel"): MODE | {"quiet_start","quiet_end","daily_limit","brief_time","brief_enabled",
                                    "send_empty","p0_enabled","detail"},
    (SENDER,"notify_channel"): MODE | {"host_mode","host_ready","heartbeat","host_targets","host_version",
                                      "self_actor","capacity_state"},
}


def require(cond, why):
    if not cond:
        raise RuntimeError(why)


def expected():
    matrix=defaultdict(set)

    def grant(role, tables, actions):
        for name in tables.split() if isinstance(tables,str) else tables:
            matrix[role,name].update(actions.split())

    for role in (APP,WEB):
        grant(role, LEGACY|NEW, "SELECT")
    grant(APP,"role_capability incident_event user_pref action_receipt plan_revision plan_interval "
              "plan_binding rule_revision change_log notify_route notify_job notify_event","INSERT")
    grant(APP, "notify_route notify_job","UPDATE")
    grant(APP, DIAG, "INSERT")
    grant(PROJECT,"source_proof","SELECT INSERT")
    grant(PROJECT,"eval_cursor","SELECT INSERT UPDATE")
    grant(EVAL,"eval_cursor plan_check incident","SELECT INSERT UPDATE")
    grant(EVAL,"rule_revision plan_revision plan_interval plan_binding source_proof","SELECT")
    grant(EVAL,"incident_event","SELECT INSERT")
    grant(SENDER,NEW,"SELECT")
    grant(SENDER,"notify_job notify_day notify_brief","INSERT UPDATE")
    grant(SENDER,"notify_event","INSERT")
    grant(READER,"incident incident_event user_pref role_capability eval_cursor notify_channel "
                 "notify_route notify_scope","SELECT")
    return matrix


def _roles(db):
    rows=db.execute("""SELECT rolname,rolcanlogin,rolinherit,rolconnlimit,
                rolsuper OR rolcreatedb OR rolcreaterole OR rolreplication OR rolbypassrls
          FROM pg_catalog.pg_roles WHERE rolname=ANY(%s::text[])""",([SENDER,LOGIN,READER],)).fetchall()
    require({r[0] for r in rows}=={SENDER,LOGIN,READER} and all(
        not unsafe and (login and not inherit and limit==2 if role==LOGIN else not login)
        for role,login,inherit,limit,unsafe in rows),"M2 role identity")
    memberships=db.execute("""SELECT roleid::regrole::text, member::regrole::text,
                    admin_option,inherit_option,set_option
           FROM pg_catalog.pg_auth_members
           WHERE roleid IN ('ruiyi_notify_reader'::regrole,'ruiyi_alert_sender'::regrole,
                            'ruiyi_alert_sender_login'::regrole)
              OR member IN ('ruiyi_notify_reader'::regrole,'ruiyi_alert_sender'::regrole,
                            'ruiyi_alert_sender_login'::regrole)""").fetchall()
    require(memberships==[(SENDER,LOGIN,False,False,True)],"M2 role membership")


def _functions(db):
    rows=db.execute("""SELECT p.proname, pg_catalog.oidvectortypes(p.proargtypes), p.prosecdef,
                p.proowner::regrole::text,p.provolatile,p.proconfig,
                ARRAY(SELECT g.grantee::regrole::text FROM pg_catalog.aclexplode(
                        coalesce(p.proacl,pg_catalog.acldefault('f',p.proowner))) g
                      WHERE g.grantee<>p.proowner AND g.privilege_type='EXECUTE'),
                EXISTS(SELECT FROM pg_catalog.aclexplode(p.proacl) g WHERE g.is_grantable)
           FROM pg_catalog.pg_proc p
           WHERE p.pronamespace='alerting'::regnamespace AND p.prokind='f'
              AND (p.prosecdef OR left(p.proname,7)='notify_')""").fetchall()
    require(len(rows)==3 and {(r[0],r[1]) for r in rows}==FUNCTIONS,"M2 reader function set")
    for _,_,security,owner,volatility,options,grants,grantable in rows:
        paths=[v.replace(" ","") for v in options or [] if v.startswith("search_path=")]
        require(security and owner==READER and volatility=="s" and len(paths)==1
                and paths[0] in {"search_path=pg_catalog","search_path=pg_catalog,pg_temp"}
                and grants==[SENDER] and not grantable,"M2 reader function isolation")


def _permissions(db,ids):
    matrix=expected()
    roles=[SENDER,READER,APP,WEB,PROJECT,EVAL,LOGIN]
    # Effective table privileges catch unexpected memberships as well as direct grants.
    rows=db.execute("""SELECT roles.r,c.relname,ARRAY(
                     SELECT x.p FROM unnest(ARRAY['SELECT','INSERT','UPDATE','DELETE','TRUNCATE',
                                                   'TRIGGER','REFERENCES']) x(p)
                      WHERE pg_catalog.has_table_privilege(roles.r::name,c.oid,x.p))
                  FROM pg_catalog.pg_class c CROSS JOIN unnest(%s::text[]) roles(r)
                  WHERE c.oid=ANY(%s::oid[])""",(roles,ids)).fetchall()
    require(len(rows)==len(roles)*len(ids),"M2 incomplete role matrix")
    for role,name,permissions in rows:
        require(set(permissions)==matrix.get((role,name),set()),"M2 unexpected rights "+role+" "+name)
    # No PUBLIC/extra principals/grant option, including individual columns.
    entries=db.execute("""SELECT c.relname,a.attname,g.grantee::regrole::text,
                     g.privilege_type,g.is_grantable
                  FROM pg_catalog.pg_class c
                  JOIN pg_catalog.pg_attribute a ON a.attrelid=c.oid AND a.attnum>0 AND NOT a.attisdropped
                  CROSS JOIN LATERAL pg_catalog.aclexplode(a.attacl) g
                  WHERE c.oid=ANY(%s::oid[]) AND g.grantee<>c.relowner""",(ids,)).fetchall()
    columns=defaultdict(set)
    for name,col,role,action,grantable in entries:
        require(not grantable and action=="UPDATE","M2 unexpected column ACL")
        columns[role,name].add(col)
    require(columns==UPDATES,"M2 writable column drift")
    direct=db.execute("""SELECT c.relname,g.grantee::regrole::text,g.privilege_type,g.is_grantable
                  FROM pg_catalog.pg_class c CROSS JOIN LATERAL pg_catalog.aclexplode(c.relacl) g
                  WHERE c.oid=ANY(%s::oid[]) AND g.grantee<>c.relowner""",(ids,)).fetchall()
    require(all(not grantable and privilege in matrix.get((role,name),set())
                for name,role,privilege,grantable in direct),"M2 direct grant drift")


def _scope_columns(db):
    rows=db.execute("""SELECT n.nspname,c.relname,a.attname,g.grantee::regrole::text,
                  g.privilege_type,g.is_grantable
              FROM pg_catalog.pg_class c JOIN pg_catalog.pg_namespace n ON c.relnamespace=n.oid
              JOIN pg_catalog.pg_attribute a ON a.attrelid=c.oid AND a.attnum>0 AND NOT a.attisdropped
              CROSS JOIN LATERAL pg_catalog.aclexplode(a.attacl) g
              WHERE n.nspname IN ('w3','w4','w5','v6','lx_source') AND
                   g.grantee IN ('ruiyi_notify_reader'::regrole,'ruiyi_alert_sender'::regrole,
                                'ruiyi_alert_sender_login'::regrole)""").fetchall()
    columns=defaultdict(set)
    for schema,table,column,role,action,grant in rows:
        require(role==READER and action=="SELECT" and not grant,"M2 source privilege drift")
        columns[schema+"."+table].add(column)
    require(columns=={k:set(v.split()) for k,v in SOURCE_COLUMNS.items()},"M2 source column drift")
    require(db.execute("""SELECT NOT EXISTS(SELECT FROM pg_catalog.pg_class c
                JOIN pg_catalog.pg_namespace n ON c.relnamespace=n.oid
                CROSS JOIN LATERAL pg_catalog.aclexplode(c.relacl) g
                WHERE n.nspname IN ('w3','w4','w5','v6','lx_source') AND
                   g.grantee IN ('ruiyi_notify_reader'::regrole,'ruiyi_alert_sender'::regrole,
                                'ruiyi_alert_sender_login'::regrole))""").fetchone()==(True,),
            "M2 role has direct source table access")


def verify(db):
    _roles(db)
    _functions(db)
    _scope_columns(db)
    rows=db.execute("""SELECT c.oid,c.relname,c.relkind,c.relrowsecurity AND c.relforcerowsecurity,
                CASE WHEN c.relkind='r' THEN pg_catalog.pg_total_relation_size(c.oid) ELSE 0 END,
                coalesce(c.reloptions,ARRAY[]::text[]), c.relowner=current_user::regrole
           FROM pg_catalog.pg_class c JOIN pg_catalog.pg_namespace n ON c.relnamespace=n.oid
           WHERE (n.nspname='alerting' AND c.relkind IN ('r','p','m','v','f'))
              OR (n.nspname='w4' AND c.relname='xiyou_daily_diag')""").fetchall()
    require(len(rows)==21 and {r[1] for r in rows}==LEGACY|NEW|{DIAG,VIEW},"M2 relation inventory")
    sizes={}
    for _,name,kind,secured,size,options,owned in rows:
        if name==VIEW:
            require(kind=="v" and "security_invoker=true" in options,"M2 scope projection identity")
            continue
        require(kind=="r" and secured and owned,"M2 ownership or forced RLS "+name)
        sizes[name]=size
    _permissions(db,[r[0] for r in rows])
    notify=sum(sizes[n] for n in NEW)
    require(notify<=16*2**20 and sizes[DIAG]<=4*2**20,"M2 storage budget exceeded")
    return dict(alert_tables=19,forced_rls=19,diagnostic_rls=True,functions=3,acl=True,
                sender_legacy=0,notify_bytes=notify,diag_bytes=sizes[DIAG])
