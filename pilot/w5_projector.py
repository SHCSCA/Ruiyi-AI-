"""Separate, low-concurrency publication job. No upstream network access or replay of collection."""
import os
import sys
import time
import v6_focus as focus
from v6_store import connect
from w5_publish import publish,writer_turn


def run():
    focus.require_private_roster()
    focus.enable(independent=True)
    with connect(os.environ["RUIYI_W5_PROJECT_DSN"]) as db:
        db.execute("LISTEN ruiyi_w5_ready")
        while True:
            with writer_turn(db):
                current=publish(db)
            print("unchanged" if current.get("unchanged") else "promoted",current["release_id"],flush=True)
            if sys.argv[1:]==["--once"]:
                return
            # LISTEN runs outside the publication transaction.
            # On reconnect the first iteration always reconciles the latest accepted inputs.
            events=db.notifies(stop_after=1)
            try:
                next(events)
            finally:
                events.close()
            time.sleep(1)


if __name__=="__main__":
    if sys.argv[1:] not in ([],["--once"]):
        raise SystemExit(2)
    try:
        run()
    except Exception as exc:
        print("projection held",type(exc).__name__,file=sys.stderr)
        raise SystemExit(1)
