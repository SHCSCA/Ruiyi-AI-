"""Shared local notification primitives. No provider identities or message bodies in PG."""
from datetime import datetime,timedelta,timezone,time
from zoneinfo import ZoneInfo
from hashlib import sha256
import json
from psycopg.rows import dict_row

STORE="GOTONOVO-US"
BJ=ZoneInfo("Asia/Shanghai")
PT=ZoneInfo("America/Los_Angeles")
UTC=timezone.utc
DAY=timedelta(days=1)
M=timedelta(minutes=1)
S=timedelta(seconds=1)
MODES=("OFF","SELF","TEAM_DM","GROUP")
OPEN=("queued","deferred","retry_wait","leased","bundled")
READY=("queued","deferred","retry_wait")
KINDS={"test":"测试单聊","brief":"每日晨报","p0":"紧急提醒","digest":"夜间汇总"}
STATUS={"queued":"等待发送","deferred":"延后发送","leased":"准备发送","dispatching":"发送中",
        "retry_wait":"等待重试","unknown":"发送结果待确认","accepted":"已提交钉钉",
        "confirmed":"本人已确认","failed":"发送失败","suppressed":"已跳过","cancelled":"已取消",
        "bundled":"已并入摘要"}
REASONS={
 "queued":"已加入发送计划","buffer":"等待站内状态确认","quiet":"夜间静默延后","expired":"信息已过时",
 "changed":"已在站内处理取消或权限已变化","switch":"切换通道已取消","lease":"已领取任务",
 "quota":"已达每日上限","test_limit":"已达测试次数或冷却中","request":"正在向钉钉提交",
 "accepted":"平台已受理，尚未核实送达","timeout":"发送超时待确认","lost":"发送中断，结果待确认",
 "invalid":"收件人不可用","config":"通道配置需核对","rate":"钉钉限流","connect":"暂时无法连接钉钉",
 "uncertain":"未获得明确回执","rejected":"平台拒绝了消息","silent":"无异常，按设置静音",
 "incomplete":"正在等待数据更新","merged":"已并入夜间摘要","cooldown":"近期已提醒同一对象",
 "stale":"数据尚未更新，已暂缓判断","capacity":"可用空间不足，已暂停发送",
 "resumed":"发送前中断，已重新排队","disabled":"当前策略已关闭","retry":"等待下次尝试",
 "empty":"已无待提醒内容","late":"已错过晨报时间","identity":"收件范围已变化",
 "already":"已提交过本次提醒","blocked":"发送服务未就绪","planned":"已安排晨报",
 "trial":"本次仅允许本人测试","token":"暂时无法取得发送授权","confirmed":"本人已确认收到",
}


def rows(db,query,args=()):
    with db.cursor(row_factory=dict_row) as c:
        c.execute(query,args)
        return c.fetchall()


def one(db,query,args=()):
    data=rows(db,query,args)
    return data[0] if data else None


def now(db):
    return db.execute("SELECT clock_timestamp()").fetchone()[0]


def day(t):
    return t.astimezone(BJ).date()


def at(date,hm):
    return datetime.combine(date,time.fromisoformat(hm) if isinstance(hm,str) else hm,BJ)


def quiet_until(t,ranges):
    """Walk the union of crossing/overlapping half-open windows. Fail closed on a full day."""
    candidate=t
    for _ in range(2*len(ranges)+2):
        previous=candidate
        for start,end in ranges:
            low=at(day(candidate),start)
            high=at(day(candidate),end)
            if low==high:
                return t+DAY
            if low>high:
                if candidate<high:
                    low-=DAY
                else:
                    high+=DAY
            if low<=candidate<high:
                candidate=high
        if candidate==previous:
            return candidate
        if candidate>=t+DAY:
            return t+DAY
    return t+DAY


def channel(db,lock=False):
    return one(db,"SELECT * FROM alerting.notify_channel WHERE store_id=%s"+(" FOR UPDATE" if lock else ""),
               (STORE,))


def live(ch,t):
    return bool(ch and ch["host_ready"] and ch["host_mode"] in MODES[1:] and ch["heartbeat"]
                and -5*S<=t-ch["heartbeat"]<=3*M and ch["capacity_state"]<2)


def active(ch,t):
    return live(ch,t) and ch["mode"]==ch["host_mode"]


def capacity_state(db):
    size,total,disk=db.execute("""SELECT coalesce(sum(pg_total_relation_size(c.oid))
        FILTER(WHERE left(relname,7)='notify_'),0),sum(pg_total_relation_size(c.oid)),
        pg_database_size(current_database()) FROM pg_class c
        WHERE relnamespace='alerting'::regnamespace AND relkind IN ('r','m')""").fetchone()
    if size>=14*2**20 or total>=224*2**20 or disk>=(23054-16)*2**20:
        return 2
    return int(size>=12*2**20)


def digest(value):
    return sha256(json.dumps(value,sort_keys=True,separators=(",",":"),default=str).encode()).hexdigest()


def authorize(db,key):
    return db.execute("SELECT alerting.notify_digest(%s)",(key,)).fetchone()[0]


def document(db,key,pid):
    return db.execute("SELECT alerting.notify_recheck(%s,%s)",(key,pid)).fetchone()[0]


def quiet(ch,data,t):
    return quiet_until(t,[(ch["quiet_start"],ch["quiet_end"]),*data["quiet"]])


def log(db,item,reason=None,receipt=None):
    db.execute("""INSERT INTO alerting.notify_event(store_id,job_id,status,reason,attempt,at,receipt_hash)
           VALUES(%s,%s,%s,%s,%s,%s,%s)""",
           (STORE,item["id"],item["status"],reason or item["reason"],item["attempt"],item["updated_at"],receipt))


def change(db,job,status,reason,t,*,due=None,receipt=None,parent=None):
    item=one(db,"""UPDATE alerting.notify_job SET status=%s,reason=%s,updated_at=%s,
        next_at=coalesce(%s,next_at),leased_until=NULL,lease=NULL,parent_job_id=coalesce(%s,parent_job_id)
        WHERE store_id=%s AND id=%s AND status=%s AND lease IS NOT DISTINCT FROM %s
          AND attempt=%s RETURNING *""",
        (status,reason,t,due,parent,STORE,job["id"],job["status"],job["lease"],job["attempt"]))
    if item:
        log(db,item,receipt=receipt)
    return item


def enqueue(db,ch,key,kind,unique,t,due,expiry,*,case=None,status="queued",reason="queued",bj_day=None):
    case=case or {}
    row=one(db,"""INSERT INTO alerting.notify_job
       (store_id,epoch,target,kind,dedupe,status,created_at,next_at,expires_at,reason,updated_at,business_day,
        public_id,first_rev,series) VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
       ON CONFLICT DO NOTHING RETURNING *""",
       (STORE,ch["epoch"],key,kind,unique,status,t,due,expiry,reason,t,bj_day or day(t),
        case.get("pid"),case.get("rev"),case.get("series")))
    if row:
        log(db,row)
    return row
