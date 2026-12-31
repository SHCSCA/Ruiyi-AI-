"""Local administrative opt-in for the two historical W4 stages. This command makes no API calls."""
import argparse
from datetime import timedelta
import sys

import v6_focus as focus
from w3_identity import STORE
from w4_rank_attempt import worker_lock
from w4_rank_repair import DATES,LIMIT,SCOPE_PIN,_gates,completed,portfolio,require


def approve(db,phase):
    require(phase in LIMIT)
    with worker_lock(db) as held:
        require(held)
        with db.transaction():
            db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
            require(db.execute("""SELECT session_user=current_user AND relowner=current_user::regrole
                     AND relforcerowsecurity AND relrowsecurity FROM pg_class
                     WHERE oid='w4.xiyou_rank_repair_gate'::regclass""").fetchone()==(True,))
            gates=_gates(db)
            watch,target,closed=portfolio(db)
            require(DATES[-1]<=closed<=DATES[0]+timedelta(days=29))
            done=completed(db,watch,target)
            if phase=="expand":
                require("verify" in gates and all((target[0],d) in done for d in DATES))
            if phase in gates:
                return "already_approved"
            db.execute("""INSERT INTO w4.xiyou_rank_repair_gate(store_id,marketplace,phase,roster_digest)
                        VALUES (%s,'US',%s,%s)""",(STORE,phase,SCOPE_PIN))
            return "approved"


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--phase",required=True,choices=tuple(LIMIT))
    parser.add_argument("--confirm-cap",type=int,required=True)
    args=parser.parse_args()
    try:
        from v6_store import connect
        require(sys.platform.startswith("linux") and args.confirm_cap==LIMIT[args.phase])
        focus.require_private_roster()
        focus.enable(independent=True)
        with connect("host=/tmp port=5432 dbname=ruiyi user=ruiyi connect_timeout=6 "
                     "application_name=ruiyi-rank-approval") as db:
            require(db.execute("""SELECT current_database()='ruiyi' AND current_user='ruiyi'
                     AND session_user=current_user AND NOT pg_is_in_recovery()
                     AND current_setting('server_version_num')::integer/10000=18
                     AND current_setting('port')='5432' AND inet_server_addr() IS NULL
                     AND inet_client_addr() IS NULL AND
                     (SELECT count(*) FROM v6.deployment_binding WHERE store_id=%s
                       AND deployment='gotonovo-us-test' AND stage='preview')=1""",(STORE,)).fetchone()==(True,))
            result=approve(db,args.phase)
        print(result,args.phase,args.confirm_cap)
    except Exception:
        print("approval_refused")
        return 1
    return 0


if __name__=="__main__":
    raise SystemExit(main())
