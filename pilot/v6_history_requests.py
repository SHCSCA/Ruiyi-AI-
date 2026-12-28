"""Shared transport for two bounded historical readers on the test host.

After a retry the acquisition starts from PostgreSQL, never from an in-memory
page number. The caller validates the full scope again before any write.
"""
from v6_metrics import InvalidEvidence, PT
from v6_release import require


class ConnectionExhausted(InvalidEvidence):
    """Only repeated connection failures exhausted this operation's retry budget."""


def _transport(db,scope,today,pause,factory):
    from v6_history_gate import SerialReader
    from v6_focus_capture import _clock
    from v6_report_gaps import _capacity
    from v6_history_worker import _reserved
    def gate():
        now=_clock(db)
        local=now.astimezone(PT)
        require(local.date()==today,"business_day_changed")
        _capacity(db)
        reason=_reserved(db,dict(scope=scope,now=now))
        require(reason in (None,"collector_busy","hourly_priority","timing_priority"),
                "focus_sp_service_not_ready")
        return reason is None and not (19<=local.minute<26 or local.minute>=54)
    return SerialReader(db,factory,pause,gate=gate)


class Requests:
    def __init__(self,db,scope,today,pause,factory,emit):
        self.inputs=db,scope,today,pause,factory
        self.pause=pause
        self.emit=emit
        self.reader=None

    def call(self,operation,available):
        delayed=busy=disconnects=0
        while True:
            available()
            try:
                if self.reader is None:
                    self.reader=_transport(*self.inputs)
                return operation(self.reader)
            except InvalidEvidence as exc:
                reason=str(exc)
                if reason in ("history_slot_changed","history_gate_busy") and busy<3:
                    busy+=1
                    seconds=15
                elif reason in ("mcp_connection_failed","mcp_tool_unavailable"):
                    # Never hand a failed session to a later group. A mixed
                    # tool/transport failure still stops the pass as before.
                    self.reader=None
                    disconnects+=int(reason=="mcp_connection_failed")
                    if delayed>=2:
                        if disconnects==3:
                            raise ConnectionExhausted(reason) from None
                        raise
                    seconds=(45,180)[delayed]
                    delayed+=1
                else:
                    raise
                self.emit(dict(status="retry",reason=reason,seconds=seconds))
                self.pause(seconds)
