"""Serialize only the two targeted historical readers. No live collector uses this key."""
from contextlib import contextmanager
from copy import deepcopy
from datetime import date
import time

from psycopg.pq import TransactionStatus

from v6_focus_capture import _clock
from v6_lingxing_pg import bound
from v6_lingxing_read import AD_PRODUCT, TERM
from v6_mcp_product import _recovery_time
from v6_metrics import InvalidEvidence, PT
from v6_release import require
from v6_store import canonical


LOCK="ruiyi:gotonovo-us:targeted-history-reader-v1"
_WAIT=0.5
_ATTEMPTS=61
_INTERVAL=1.5
# PostgreSQL session locks are reentrant. Refuse a nested call on this
# very connection instead of granting a second permit to its current owner.
_TRY="""SELECT CASE WHEN EXISTS (
          SELECT 1 FROM pg_catalog.pg_locks WHERE locktype='advisory' AND granted
            AND pid=pg_backend_pid() AND objsubid=1
            AND classid::bigint=((k>>32)&4294967295) AND objid::bigint=(k&4294967295)
        ) THEN NULL ELSE pg_try_advisory_lock(k) END
        FROM (SELECT hashtextextended(%s,0) AS k) AS requested"""
_RELEASE="SELECT pg_advisory_unlock(hashtextextended(%s,0))"


def _idle(db):
    require(not db.closed and db.autocommit and db.info.transaction_status==TransactionStatus.IDLE,
            "history_idle_required")


def _action(name,body):
    """Accept only the existing three query constructors, never a wider retry."""
    reason="invalid_history_action"
    require(name=="action" and isinstance(body,dict) and set(body)=={"toolId","params"}
            and body["toolId"] in (AD_PRODUCT,TERM) and isinstance(body["params"],dict),reason)
    query=body["params"]
    try:
        day=date.fromisoformat(query["report_date"][:10])
        page=query["page"]
        if body["toolId"]==AD_PRODUCT:
            profile=str(query["profile_id"])
            if "search_text" in query:
                from v6_focus_sp import parameters
                expected=parameters(profile,day,page,query["search_text"])
            else:
                from v6_group_roster import parameters
                expected=parameters(profile,day,page,query["campaign_id"],query["ad_group_id"])
        else:
            from v6_group_words import parameters
            profile=query["profile_ids"][0]
            expected=parameters(profile,day,page,query["campaign_id"],query["ad_group_id"])
        require(all(type(query.get(k)) is type(v) for k,v in expected.items())
                and canonical(query)==canonical(expected),reason)
    except (TypeError,ValueError,KeyError,IndexError,AttributeError,RecursionError):
        raise InvalidEvidence(reason) from None
    return profile,day


class SerialReader:
    """A short, bounded session-level permit for one read on an idle connection."""

    def __init__(self,db,factory,pause=time.sleep,*,gate=None):
        self.db,self.factory,self.pause,self.gate=db,factory,pause,gate
        self._reader=None
        self._schemas={}

    @contextmanager
    def _permit(self,profile=None,day=None):
        db=self.db
        _idle(db)
        before=_clock(db)
        if day is not None:
            _recovery_time(day,before)
        for attempt in range(_ATTEMPTS):
            _idle(db)
            held=db.execute(_TRY,(LOCK,)).fetchone()
            if held==(True,):
                break
            require(held==(False,),"history_gate_busy")
            require(attempt+1<_ATTEMPTS,"history_gate_busy")
            _idle(db)
            self.pause(_WAIT)
        try:
            # Wait at the beginning so callers can timestamp the returned
            # bytes immediately. A waiter never holds a DB transaction.
            _idle(db)
            self.pause(_INTERVAL)
            _idle(db)
            scope=bound(db)
            require(profile is None or profile==scope[2],"history_profile_mismatch")
            if self.gate is not None:
                allowed=self.gate()
                require(allowed is None or allowed is True,"history_slot_changed")
            _idle(db)
            stamp=_clock(db)
            require(stamp>=before and stamp.astimezone(PT).date()==before.astimezone(PT).date(),
                    "business_day_changed")
            if day is not None:
                _recovery_time(day,stamp)
            yield
        finally:
            if not db.closed:
                require(db.execute(_RELEASE,(LOCK,)).fetchone()==(True,),"history_gate_lock_lost")

    def _open(self,profile=None,day=None):
        if self._reader is None:
            # Reader construction performs an MCP handshake. Release the
            # permit afterwards and recheck priority before the actual call.
            with self._permit(profile,day):
                self._reader=self.factory()

    def schema(self,tool):
        require(tool in (AD_PRODUCT,TERM),"invalid_history_action")
        if tool not in self._schemas:
            self._open()
            with self._permit():
                self._schemas[tool]=self._reader.schema(tool)
        return deepcopy(self._schemas[tool])

    def _tool(self,name,params):
        profile,day=_action(name,params)
        original=canonical(params)
        self._open(profile,day)
        with self._permit(profile,day):
            # Re-validate after waiting: do not forward mutated broad arguments.
            require(_action(name,params)==(profile,day) and canonical(params)==original,"invalid_history_action")
            return self._reader._tool(name,params)
