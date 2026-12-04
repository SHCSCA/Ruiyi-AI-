"""Use the existing backfill queue for evidence collected by the allowlisted host."""
from contextlib import contextmanager
from pathlib import Path
import re

from lingxing_backfill_queue import DB_ENV, claim, heartbeat, lookup_job, state
from lingxing_schedule import latest_due_day, schedule_tick, scheduled_at
from reconcile_30d import ScopeError
from verify_lingxing_rolling import capture_times


def queue_path(env):
    if not env.get(DB_ENV):
        raise ScopeError("测试服本机回刷队列尚未配置")
    return Path(env[DB_ENV])


def active_job(path):
    return next((job for job in state(path)["jobs"] if job["status"] in ("queued", "running")), None)


def next_local_job(env, now):
    path = queue_path(env)
    heartbeat(path, "ready")
    job = active_job(path)
    if job and job.get("scheduled_for") and job["scheduled_for"] < str(now.date()):
        claim(path, schedule_day=now.date(), scheduled_allowed=False, expected_job_id=job["id"])
    status = schedule_tick(path, "ready", now)
    job = active_job(path)
    if job is None:
        return {"status": status}
    return {"status": "job_ready", "job": {key: job.get(key) for key in
                                           ("id", "start_date", "end_date", "scheduled_for", "attempts")}}


@contextmanager
def receive_job(inbox, env, job_id, first, end, now):
    # The receiver runs on the Linux test host. Serialize competing SSH retries
    # without holding a database transaction during publication.
    import fcntl

    path = queue_path(env)
    if not isinstance(job_id, str) or not re.fullmatch("[0-9a-f]{32}", job_id):
        raise ScopeError("本机回刷任务编号无效")
    with (inbox / ".job-lock").open("ab") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        job = lookup_job(path, job_id)
        if job is None or (job["start_date"], job["end_date"]) != (str(first), str(end)):
            raise ScopeError("本机采集区间与当前回刷任务不同")
        if job["status"] != "complete":
            if job["scheduled_for"] and (
                job["scheduled_for"] != str(now.date()) or latest_due_day(now) != now.date()
            ):
                raise ScopeError("定时回刷已超出对应的美西快照时间")
            job = claim(path, schedule_day=now.date(), expected_job_id=job_id)
            if job is None:
                raise ScopeError("没有可接收该采集包的回刷任务")
        yield path, job


def verify_scheduled_capture(schedule, reports, now):
    earliest = scheduled_at(now.date())
    for day, names in schedule.items():
        for name in names:
            started, ended = capture_times(reports[day]["sources"][name], day, name)
            if started < earliest or ended > now:
                raise ScopeError("定时回刷证据须在当日计划时间后实际采集")
