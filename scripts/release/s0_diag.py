"""W18 -> W19 only. Exact offline package pins and a shared PG18 diagnostic receipt."""
from hashlib import sha256
import json

TAG = "v2.0.3-m1"
PRIOR = "v2.0.2-m1"
PRIOR_COMMIT = "dcc7d59cbba6061e53c2257d0b3ec009a5b32650"
PRIOR_INDEX = "1a7cbbdab313482bff19d4c75adc789585f864176df241b61ccf6d662d4ae8d6"
COMMON = {
    "w8_rank_backfill.py":"63352fc0efbedf30ad9bca025c491089fb8c1fdd5c1cef445c8ad40f97fc2972",
    "w4_xiyou_client.py":"79a0d17982ec4ceba5616ce3a8ffd301afb07b955f384cff8b749b0f534a2873",
}
BEFORE = {
    **COMMON,
    "w4_cache_job.py":"519a7b74cce962360c1ef0b6e814fe4f425ed8e5eb1ab98ee4af89e74baac886",
    "xiyou_rank_history.py":"dff7fb0b8233a31fc87dea5f22c6c97a6099833f107011bffee24ea3c0575a0b",
}
AFTER = {
    **COMMON,
    "w4_cache_job.py":"3e77b832f0b5c5b8d9df25e354b78dc54dea21ff38ea21e34abc515d913932fe",
    "xiyou_rank_history.py":"438be53ba4b75f1b2b946891c0be06b561f8aecf6b961e5748917fa94d7327fe",
    "w4_rank_diag.py":"1c72247d77f9aff61a2c9ab5163cf288a8b4bc25761f37ff2140cfabcefd7b44",
    "w4_rank_diag.sql":"9053c0e2801abfcfd96b73435f99037a8042db7bb9c3430d11724044cce0571c",
}
BUDGET = 4 * 1024**2
TABLE = "w4.xiyou_daily_diag"
LIMIT_BODY = "12a156152b96773db7033c4a5da0348f00018f74db5b9d200502c9bda61226d2"
COLUMNS = """store_id:text marketplace:text slot:timestamptz ordinal:int4 operation:text
report_day:date combo:bytea parser_version:int2 period_match:bool total:int8 page_len:int4
truncated:bool exact_match:bool rank_count:int4 naive_count:int4 offset_hits:int4
pacific_hits:int4 offset_only:int4 pacific_only:int4 page_pairs:int4 offset_pairs:int4
pacific_pairs:int4 invalid_times:int4 reason:text recorded_at:timestamptz""".split()


def check(ok, reason):
    if not ok:
        raise RuntimeError(reason)


def _asset(path, pin=None):
    check(path.resolve(strict=True)==path and path.is_file() and path.stat().st_uid==0
          and not path.stat().st_mode&0o022, "untrusted diagnostic source")
    data=path.read_bytes()
    check(pin is None or sha256(data).hexdigest()==pin, "rank source drift "+path.name)
    return data


def rank_pair(old, new):
    """Refuse changed scripts even if a mutable manifest claims the change was intended."""
    check((old.name,new.name)==(PRIOR,TAG), "diagnostic release pair")
    for root,pins in ((old,BEFORE),(new,AFTER)):
        meta=json.loads(_asset(root/"release.json",PRIOR_INDEX if root==old else None))
        check(meta["version"]==root.name and
              (meta["commit"] if root==old else meta["base"])==PRIOR_COMMIT,"diagnostic lineage")
        for file,pin in pins.items():
            check(meta["files"].get(file)==pin,"rank manifest drift "+file)
            _asset(root/file,pin)
    roster="v6_focus_members.private.json"
    check(_asset(old/roster)==_asset(new/roster),"pilot rank baseline mismatch")


def _parents(db):
    result=db.execute("""SELECT current_user,session_user,
        (SELECT nspowner=current_user::regrole FROM pg_namespace WHERE nspname='w4'),
        has_schema_privilege('ruiyi_pc_app','w4','USAGE'),
        NOT has_schema_privilege('ruiyi_pc_app','w4','CREATE'),
        NOT has_schema_privilege('ruiyi_web_reader','w4','CREATE'),
        has_table_privilege('w4.xiyou_cost','REFERENCES'),
        count(*),bool_and(c.relowner=current_user::regrole AND c.relkind='r'
            AND has_table_privilege('ruiyi_pc_app',c.oid,'SELECT'))
        FROM pg_class c WHERE c.relnamespace='w4'::regnamespace AND c.relname IN
        ('xiyou_keyword_rank_cache','xiyou_cost','xiyou_rank_backfill')""").fetchone()
    check(result[0]==result[1] and result[0] in ("postgres","ruiyi") and
          result[2:]==(True,True,True,True,True,3,True),"diagnostic dependencies")
    return result[0]


def _permissions(db):
    table=db.execute("""SELECT c.relkind='r' AND c.relpersistence='p' AND NOT c.relispartition
            AND NOT c.relhasrules AND NOT c.relhassubclass, c.relowner=current_user::regrole,
            c.relrowsecurity AND c.relforcerowsecurity,
            has_table_privilege('ruiyi_pc_app',c.oid,'INSERT'),
            NOT has_table_privilege('ruiyi_pc_app',c.oid,
                'SELECT,UPDATE,DELETE,TRUNCATE,REFERENCES,TRIGGER,MAINTAIN'),
            NOT has_table_privilege('ruiyi_web_reader',c.oid,
                'SELECT,INSERT,UPDATE,DELETE,TRUNCATE,REFERENCES,TRIGGER,MAINTAIN'),
            NOT EXISTS (SELECT FROM pg_attribute a WHERE a.attrelid=c.oid AND
                        (a.attisdropped OR a.attacl IS NOT NULL)),
            NOT EXISTS (SELECT FROM pg_inherits i WHERE i.inhrelid=c.oid),
            pg_total_relation_size(c.oid)
          FROM pg_class c WHERE c.oid='w4.xiyou_daily_diag'::regclass""").fetchone()
    check(table and table[:-1]==(True,)*8 and 0<table[-1]<=BUDGET, "diagnostic scope or capacity")
    grants=db.execute("""SELECT a.grantee='ruiyi_pc_app'::regrole,a.privilege_type,
            a.grantor=c.relowner, a.is_grantable
          FROM pg_class c CROSS JOIN LATERAL aclexplode(c.relacl) a
          WHERE c.oid='w4.xiyou_daily_diag'::regclass AND a.grantee<>c.relowner""").fetchall()
    check(grants==[(True,"INSERT",True,False)],"diagnostic table grants")
    return table[-1]


def _schema(db):
    cols=db.execute("""SELECT a.attname,t.typname,a.attnotnull,
               pg_get_expr(d.adbin,d.adrelid)
            FROM pg_attribute a JOIN pg_type t ON t.oid=a.atttypid
              LEFT JOIN pg_attrdef d ON d.adrelid=a.attrelid AND d.adnum=a.attnum
            WHERE a.attrelid='w4.xiyou_daily_diag'::regclass AND a.attnum>0
              AND NOT a.attisdropped AND t.typnamespace='pg_catalog'::regnamespace
            ORDER BY a.attnum""").fetchall()
    check([n+":"+t for n,t,_,_ in cols]==COLUMNS
          and [n for n,t,required,d in cols if not required]==["total","page_len","truncated"]
          and [n for n,t,required,d in cols if d is not None]==["operation","recorded_at"],
          "diagnostic columns")
    constraints=db.execute("""SELECT contype,pg_get_constraintdef(oid),
            convalidated AND conenforced AND NOT condeferrable
            FROM pg_constraint WHERE conrelid='w4.xiyou_daily_diag'::regclass
            AND contype<>'n'""").fetchall()
    check(sorted(k for k,_,_ in constraints)==["c"]*22+["f","p"]
          and all(valid for k,d,valid in constraints),"diagnostic constraints")
    keys=db.execute("""SELECT count(*),bool_and(indisprimary AND indisvalid AND indisready)
                 FROM pg_index WHERE indrelid='w4.xiyou_daily_diag'::regclass""").fetchone()
    check(keys==(1,True),"diagnostic index")
    return cols,sorted(constraints)


def _security(db):
    rules=db.execute("""SELECT p.polname,p.polcmd,p.polpermissive,
            p.polroles=ARRAY[CASE WHEN p.polcmd='r' THEN c.relowner ELSE 'ruiyi_pc_app'::regrole::oid END],
            pg_get_expr(p.polqual,p.polrelid),pg_get_expr(p.polwithcheck,p.polrelid)
          FROM pg_policy p JOIN pg_class c ON c.oid=p.polrelid
          WHERE p.polrelid='w4.xiyou_daily_diag'::regclass ORDER BY p.polname COLLATE "C" """).fetchall()
    check([r[:4] for r in rules]==[("diag_history_append","a",True,True),
          ("diag_owner_read","r",True,True)] and rules[0][4] is None and rules[0][5]
          and rules[1][4] and rules[1][5] is None,"diagnostic policies")
    triggers=db.execute("""SELECT t.tgname,t.tgtype,t.tgenabled,t.tgnargs,
             t.tgqual IS NULL AND t.tgfoid='w4.limit_daily_diag()'::regprocedure
          FROM pg_trigger t WHERE t.tgrelid='w4.xiyou_daily_diag'::regclass AND NOT t.tgisinternal""").fetchall()
    check(triggers==[("rank_diag_limit",7,"O",0,True)],"diagnostic trigger")
    func=db.execute("""SELECT p.proowner=current_user::regrole,NOT p.prosecdef,NOT p.proleakproof,
            p.proconfig=ARRAY['search_path=pg_catalog'],l.lanname='plpgsql',
            p.prorettype='trigger'::regtype AND p.prokind='f' AND p.provolatile='v',
            NOT EXISTS (SELECT FROM aclexplode(COALESCE(p.proacl,acldefault('f',p.proowner))) a
                        WHERE a.grantee<>p.proowner),p.prosrc
          FROM pg_proc p JOIN pg_language l ON l.oid=p.prolang
          WHERE p.oid='w4.limit_daily_diag()'::regprocedure""").fetchone()
    check(func and func[:-1]==(True,)*7 and sha256(func[-1].replace("\r\n","\n").encode()).hexdigest()==LIMIT_BODY,
          "diagnostic size guard")
    return rules


def verify(db):
    """Read catalog only. Signature omits database-local OIDs, owner names and current data size."""
    identity=_parents(db)
    size=_permissions(db)
    cols,constraints=_schema(db)
    policies=_security(db)
    canonical=json.dumps([cols,constraints,policies,LIMIT_BODY],separators=(",",":")).encode()
    return dict(table=TABLE,owner=identity,force_rls=True,acl="ruiyi_pc_app:INSERT",budget_bytes=BUDGET,
                bytes=size,signature=sha256(canonical).hexdigest())


def checked(db, signature):
    result=verify(db)
    check(result["owner"]=="ruiyi" and result["signature"]==signature,"diagnostic catalog mismatch")
    return result


def provision(db, new, signature):
    """Inside the caller's transaction. A retry can verify an exact installation, never overwrite one."""
    check(new.name==TAG and _parents(db)=="ruiyi","diagnostic installation owner")
    ddl=_asset(new/"w4_rank_diag.sql",AFTER["w4_rank_diag.sql"])
    exists=db.execute("""SELECT to_regclass('w4.xiyou_daily_diag') IS NOT NULL,
              to_regprocedure('w4.limit_daily_diag()') IS NOT NULL""").fetchone()
    check(exists in ((False,False),(True,True)),"diagnostic name collision")
    if not exists[0]:
        db.execute(ddl.decode("utf8"))
    return checked(db,signature)
