"""Read-only current capacity for the bound US preview's administrators.

The deployment receipt records previously checked settings. A measurement
does not change them and cannot certify that an individual job is running.
"""
from datetime import datetime
import json
import os
from pathlib import Path
import re
import shutil

from fastapi import APIRouter, HTTPException, Request

from v6_context import binding
from v6_data_routes import response
from v6_deployment import DATABASE, DEPLOYMENT, ENV, STORE
from v6_sampler_identity import SAMPLER_INSTANCE, SAMPLER_NAME
from v6_metrics import PT
from v6_store import connect

router = APIRouter()
MIB = 1024**2
NOTICE = 1024*MIB
BASELINE = Path(__file__).with_name("v6_capacity_observation.json")
VOLUME = Path("/data")


def _settings(now, postmaster):
    """Fail closed for missing or malformed observations and replacement clusters."""
    try:
        if BASELINE.is_symlink() or not BASELINE.is_file() or BASELINE.stat().st_size > 4096:
            return None
        item = json.loads(BASELINE.read_text(encoding="utf-8"))
        when = datetime.fromisoformat(item["verified_at"])
        # The first observation format predates process-name tracking.
        sampler = item.get("sampler_name","ruiyi-pg-live33")
        if (item["deployment"] != DEPLOYMENT or item["database"] != DATABASE
                or not (re.fullmatch(SAMPLER_NAME,sampler) or re.fullmatch(SAMPLER_INSTANCE,sampler))
                or datetime.fromisoformat(item["cluster_started_at"]) != postmaster
                or not postmaster <= when <= now
                or not all(type(item[k]) is int and 0 < item[k] < 2**32 for k in
                           ("backend_pid","product_limit_mib","terms_limit_mib","reserve_mib"))):
            return None
        return {**item,"verified_at":when,"sampler_name":sampler}
    except (KeyError,OSError,ValueError,TypeError,OverflowError):
        return None


def _disk(hosted):
    if not hosted or os.name!="posix":
        return None,None
    try:
        if (VOLUME.resolve()!=VOLUME or not os.path.ismount(VOLUME) or
                VOLUME.stat().st_dev != (VOLUME/"PgSQL"/"data").stat().st_dev):
            return None,None
        measured=shutil.disk_usage(VOLUME)
        if 0<=measured.free<=measured.total and measured.total>0:
            return measured.total,measured.free
    except OSError:
        pass
    return None,None


def _state(remaining,*,disk=False):
    if remaining is None:
        return "unknown"
    # The filesystem floor accepts equality. Both database thresholds do not.
    if remaining<0 or (not disk and remaining==0):
        return "blocked"
    return "near" if remaining<=NOTICE else "ok"


def _db_limit(size,maximum):
    remaining=None if maximum is None else maximum*MIB-size
    return dict(limit_mib=maximum,remaining_bytes=remaining,state=_state(remaining))


def _measure(db,store,hosted):
    now,size,postmaster=db.execute("""SELECT clock_timestamp(),pg_database_size(current_database()),
                                      pg_postmaster_start_time()""").fetchone()
    if type(size) is not int or size<=0:
        raise HTTPException(503,"本次未取得数据库容量。")
    baseline=_settings(now,postmaster)
    product=terms=reserve=verified=None
    if baseline:
        verified=baseline["verified_at"]
        terms=baseline["terms_limit_mib"]
        # The product sampler holds its advisory lock for its whole lifetime.
        # Do not attribute a past process's thresholds to a replacement.
        # Retain the timestamp check whenever PG exposes it. A masked time
        # requires an exact per-launch label in addition to PID and store lock.
        unique_instance=bool(re.fullmatch(SAMPLER_INSTANCE,baseline["sampler_name"]))
        live=db.execute("""SELECT EXISTS(
                SELECT FROM pg_stat_activity a JOIN pg_locks l USING (pid)
                WHERE a.pid=%s AND a.datname=current_database()
                  AND a.application_name=%s
                  AND (a.backend_start<=%s OR (a.backend_start IS NULL AND %s))
                  AND l.locktype='advisory'
                  AND l.granted AND l.database=(SELECT oid FROM pg_database WHERE datname=current_database())
                  AND l.objsubid=1 AND l.classid::bigint=((hashtextextended(%s,0)>>32)&4294967295)
                  AND l.objid::bigint=(hashtextextended(%s,0)&4294967295))""",
                (baseline["backend_pid"],baseline["sampler_name"],verified,unique_instance,
                 "v6:preview-daemon:"+store,"v6:preview-daemon:"+store)).fetchone()
        if live==(True,):
            product=baseline["product_limit_mib"]
            reserve=baseline["reserve_mib"]
    total,free=_disk(hosted)
    remaining=free-reserve*MIB if free is not None and reserve is not None else None
    return dict(store_id=store,timezone=PT.key,observed_at=now,database_bytes=size,
                product=_db_limit(size,product),terms=_db_limit(size,terms),
                product_source="snapshot" if product else "unknown",
                terms_source="snapshot" if terms else "unknown",verified_at=verified,
                disk=dict(total_bytes=total,free_bytes=free,reserve_mib=reserve,
                          remaining_bytes=remaining,state=_state(remaining,disk=True)))


@router.get("/api/v2/sync/capacity", include_in_schema=False)
def capacity(request:Request, store_id:str):
    if getattr(getattr(request.state,"principal",None),"role",None)!="admin":
        raise HTTPException(403,"仅管理员可查看采集容量。")
    if set(request.query_params)!={"store_id"} or len(request.query_params.multi_items())!=1:
        raise HTTPException(422,"容量只按当前数据库读取。")
    if store_id.lower()!=STORE or os.environ.get(ENV)!=DEPLOYMENT:
        raise HTTPException(403,"无权查看该店铺容量。")
    with connect() as db,db.transaction():
        db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        db.execute("SET LOCAL statement_timeout='5s'")
        ctx=binding(db,store_id)
        if db.info.dbname!=DATABASE or ctx["stage"]!="preview" or ctx["store_id"].lower()!=STORE:
            raise HTTPException(403,"仅适用于指定的测试库。")
        hosted=getattr(request.app.state,"pc_on_pg_host",False) is True
        return response(_measure(db,ctx["store_id"],hosted))
