"""Isolated-only evidence. No executable service receives the owner DSN."""
import importlib
import os
from pathlib import Path
import traceback

from v6_store import connect
from v6_release import require
from cluster import emit

CASES=("parent","ads","catalog")


def drills(root,identity):
    sock,boot=identity
    require(os.environ.get("W6_ISOLATED")=="1" and root.resolve()==root and
            root.parent==Path("/dev/shm") and sock==root/"socket","private PG required")
    for name in CASES:
        report={"passed":False}
        try:
            module=importlib.import_module(name+"_drill")
            database="test_"+name
            with connect(f"host={sock} port=58917 dbname={database} user=ruiyi") as db, \
                 connect("host=/tmp port=5432 user=ruiyi dbname=ruiyi application_name=pilot-read-archive") as src:
                require(Path(db.info.host)==sock and db.execute("""SELECT current_database(),current_user,
                    current_setting('port'),pg_postmaster_start_time(),inet_server_addr() IS NULL,
                    current_setting('listen_addresses')=''""").fetchone()==
                    (database,"ruiyi","58917",boot,True,True),"test database required")
                src.execute("SET default_transaction_read_only=on")
                with src.transaction():
                    src.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
                    src.execute("SET LOCAL statement_timeout='30s'")
                    require(src.execute("SHOW transaction_read_only").fetchone()==("on",),"source guard")
                    report=module.run(root,db,src)
                    require(isinstance(report,dict) and report.get("passed") is True,"missing drill proof")
        except Exception as exc:
            report=dict(passed=False,kind=type(exc).__name__,sqlstate=getattr(exc,"sqlstate",None),
                        frames=[(Path(f.filename).name,f.name,f.lineno)
                                for f in traceback.extract_tb(exc.__traceback__)[-9:]])
            from v6_metrics import InvalidEvidence
            if isinstance(exc,InvalidEvidence) and str(exc).replace("_","").isalnum() and len(str(exc))<60:
                report["code"]=str(exc)
        emit(name+"_drill",report)
