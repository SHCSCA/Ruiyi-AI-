"""Test-host only, dedicated OpenAPI ad collector; no discovery or mutation APIs."""
from contextlib import contextmanager
import os
from pathlib import Path
import sys
import json
import re
import stat
from psycopg.conninfo import make_conninfo
from v6_ad_host import _runtime, _host
from v6_lingxing_read import systemd_file
from v6_deployment import DATABASE,STORE,ENV,DEPLOYMENT
from v6_store import connect
from v6_release import require
from v6_metrics import InvalidEvidence
from v6_lingxing_pg import bound
import v6_focus as focus
import v6_focus_api_ads as ads
import v6_openapi_ad_binding as registration
import v6_primary as primary

LOGIN="ruiyi_api_collector"


def _rolling_seconds(now):
    """At the first PT-day pass there can be 101 tasks instead of 37."""
    stamp=now.astimezone(ads.PT)
    # Reserve 70 s of the 850 s service timeout, and finish dispatching
    # before :20 even when the systemd start drifts slightly past :06.
    if stamp.hour==0 and stamp.minute==6:
        return 780-stamp.second
    return 660

@contextmanager
def connection():
    uid=_runtime()
    focus.require_private_roster()
    host=_host()
    folder=Path(os.environ["CREDENTIALS_DIRECTORY"])
    base=folder.lstat()
    require(folder.is_absolute() and folder.resolve()==folder and stat.S_ISDIR(base.st_mode)
            and base.st_uid in (uid,0) and not base.st_mode&0o022,"unsafe_configuration")
    fd=os.open(folder/"pg_api_password",os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
    with os.fdopen(fd,"rb") as handle:
        require(systemd_file(os.fstat(fd),uid),"unsafe_configuration")
        secret=handle.read(4097)
        require(0<len(secret)<=4096 and not any(c in secret for c in (b"\n",b"\r",b"\0")),"unsafe_configuration")
    dsn=make_conninfo(host=host,hostaddr=host,port=5432,dbname=DATABASE,user=LOGIN,
        require_auth="scram-sha-256",password=secret.decode("utf8"),connect_timeout=6,
        sslmode="disable",application_name="ruiyi-openapi-ads")
    os.environ.update(RUIYI_STORAGE_BACKEND="v6_pg",RUIYI_V6_STAGE="preview",RUIYI_V6_STORE=STORE.upper())
    os.environ[ENV]=DEPLOYMENT
    focus.enable(independent=True)
    with connect(dsn) as db:
        require(db.execute("""SELECT current_database()=%s AND current_user=%s AND session_user=current_user
                 AND NOT rolsuper AND NOT rolcreatedb AND NOT rolcreaterole AND NOT rolbypassrls
                 AND inet_server_addr()=inet_client_addr() AND inet_server_port()=5432
                 AND NOT has_any_column_privilege(current_user,'v6.dim_stores','UPDATE')
                 AND current_setting('search_path')='pg_catalog' FROM pg_roles WHERE rolname=current_user""",
                 (DATABASE,LOGIN)).fetchone()==(True,),"invalid_collector")
        scope=bound(db)
        require(scope[0].lower()==STORE and str(scope[1])==os.environ['LINGXING_OPENAPI_SID'],"invalid_api_account")
        yield db,scope


def execute(mode):
    with connection() as (db,scope):
        if mode=="--plan":
            return ads.plan(db,ids=ads.IDS+ads.REPORTS)
        if mode=="--reports-plan":
            return ads.plan(db,ids=ads.REPORTS)
        if mode=="--proof":
            with primary.connect(scope[1]) as api:
                return registration.capture(db,api)
        require(mode in ("--today-sp","--rolling","--channel-reports"),"invalid_work")
        selection=dict(ids=(6,),ages=(0,),max_jobs=1,max_seconds=300) if mode=="--today-sp" else dict(max_seconds=660)
        if mode=="--channel-reports":
            selection.update(ids=ads.REPORTS,max_jobs=57)
        if mode=="--rolling":
            selection.update(ids=ads.IDS+ads.REPORTS,max_jobs=101,max_seconds=_rolling_seconds(ads.live._now(db)))
        with primary.connect(scope[1]) as api:
            return ads.run(db,api,**selection)


def main(args):
    if len(args)!=1 or args[0] not in ("--plan","--proof","--today-sp","--rolling","--reports-plan","--channel-reports"):
        return 2
    try:
        result=execute(args[0])
        print(json.dumps(result,ensure_ascii=True,sort_keys=True,default=str))
        return 0 if result["status"] in ("eligible","planned","complete","pass_finished") else 3
    except Exception as exc:
        code=str(exc) if isinstance(exc,InvalidEvidence) and re.fullmatch("[a-z_]{1,55}",str(exc)) else "unavailable"
        print(json.dumps(dict(status="withheld",reason=code)))
        return 3


if __name__=="__main__":
    raise SystemExit(main(sys.argv[1:]))
