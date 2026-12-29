"""Single-worker scheduling. The locked queue still grants every actual request."""
from contextlib import contextmanager
from contextvars import ContextVar
from time import perf_counter

import v6_queue as queue
from v6_release import require

_meter=ContextVar("ad_intake_timing",default=None)
STAGES=("preflight","quota_wait","network","validation","database")
CORE={6,10,4,3,5,48,49,50}


@contextmanager
def measured():
    seconds=dict.fromkeys(STAGES,0.0)
    seconds.update(rotations=0,staged=0)
    token=_meter.set(seconds)
    start=perf_counter()
    try:
        yield seconds
    finally:
        _meter.reset(token)
        seconds["elapsed"]=perf_counter()-start
        for name in (*STAGES,"elapsed"):
            seconds[name]=round(seconds[name],4)


@contextmanager
def stage(name):
    counters=_meter.get()
    start=perf_counter()
    try:
        yield
    finally:
        if counters is not None:
            counters[name]+=perf_counter()-start


def staged(item):
    return item.reason in ("resume_staged","resume_staged_timeout")


def preserve_timeout(db,task):
    """Append the original failure in the same fenced transaction as a permitted reopen."""
    row=db.execute("""INSERT INTO v6.ad_timeout_evidence
         (store_id,task_key,run_id,attempt,endpoint,report_date,slot,page_no,next_offset,expected_rows,
          failed_at,last_error)
         SELECT store_id,task_key,run_id,attempt,endpoint,report_date,slot,page_no,next_offset,expected_rows,
                updated_at,last_error FROM v6.sys_capture_checkpoint
         WHERE store_id=%s AND task_key=%s AND phase='manual' AND status='failed' AND last_error='timeout'
         RETURNING task_key""",(task.store_id,task.task_key)).fetchone()
    require(row==(task.task_key,),"timeout_evidence_missing")


def rank(pair):
    # Dispatch complete, retained responses without a request. The first closed
    # slots go to the expiring D-2 reports before the remaining daily inventory.
    index,item=pair
    if staged(item):
        return (0,-item.age,index)
    if item.age==0 and item.job.endpoint_id in CORE:
        return (1,0,index)
    if item.age==2:
        return (2,0,index)
    return (3,item.age,index)


def take(pending,held):
    # Prefer remaining endpoints to waiting on a single one. When all are
    # occupied, the ordinary permit path waits and revalidates authorization.
    first=pending[0][1]
    if staged(first) or first.job.path not in held:
        return pending.pop(0)
    for i,(_,item) in enumerate(pending[1:],1):
        if item.job.path not in held:
            meter=_meter.get()
            if meter is not None:
                meter["rotations"]+=1
            return pending.pop(i)
    return pending.pop(0)


def ordered(db,policy,items):
    pending=sorted(((n,item) for n,item in enumerate(items) if item.state=="due"),key=rank)
    while pending:
        first=pending[0][1]
        held=set()
        if len(pending)>1 and not staged(first) and len({i.job.path for _,i in pending})>1:
            held=queue.busy_endpoints(db,first.task.store_id,policy.endpoint_budget)
        yield take(pending,held)
