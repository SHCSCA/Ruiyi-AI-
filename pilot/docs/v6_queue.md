# M2 领星只读采集队列

## 版本和部署

先用 `v6_store.install` 初始化测试库。随后在同一库单独执行 `pilot/v6_queue.sql`，或从应用内调用 `v6_queue.install(db)`。脚本可重复执行，不改变 M1 脚本及其版本摘要。旧的无 `scope_id` 记录原样保留，调度器不会领取。

调度器和工作进程使用 `v6_store.connect()` 提供的自动提交连接，保持 PostgreSQL 默认的 READ COMMITTED 隔离级别。按进程或线程单独建连接。排队、领取、续租和请求配额各自使用短事务。外部请求与等待放在事务外，最终发布使用一笔显式事务。

## 生成计划

任务唯一键基于店铺、接口路径、范围摘要、美西业务日期及计划时刻。接口必须是无查询参数的相对路径。范围摘要用与入库相同的规范化请求计算，保留站点、币种、广告账号、过滤条件及归因设置。日期和分页游标不参与范围摘要。

```python
import v6_queue as jobs
from v6_store import canonical, digest, scope_of

scope_id = digest(canonical(scope_of(endpoint, request)))
now = db.execute("SELECT clock_timestamp()").fetchone()[0]
tasks = jobs.plan(store_id, endpoint, scope_id, now, interval_seconds=30, history_days=60)
keys = jobs.enqueue_many(db, tasks)
jobs.retire(db, store_id)
```

- `intraday` 使用实际经过秒数分窗，默认 30 秒。重复手动请求与定时采集合并。已有未完成任务时跨窗加入同一任务，避免每个窗口都堆积请求。同窗已完成则返回同一个任务键，可用 `jobs.status(db, store_id, key)` 读取批次。单独刷新今日可传 `history_days=0`。
- `close` 以业务日次日美西零点作为首版任务时刻。停机后可传 `first_unclosed=date(...)` 补排缺口至昨天，沿用原首版任务键。首版任务唯一，业务发布层仍需对该店铺、范围与业务日执行首版唯一检查。
- `rolling14` 为前 2–14 日，每天从零点过 2 分钟开始，间隔 2 分钟各排一次。昨天由首版覆盖。默认 `rolling60` 为前 15–60 日，从零点后 1 小时起，每隔 28 分钟排一日，覆盖到第 60 日。使用经过时长保证夏令时的 23 小时和 25 小时日均在当日内排完。短周期接口可设置 `history_days=14` 或 `30`，仅历史接口传 `include_today=False`。
- `manual` 用于经授权的历史异常重查。传入 `Task(store_id, endpoint, scope_id, day, "manual", now.replace(microsecond=0))`，调用 `enqueue(db, task)`。所有时刻都必须带时区。队列通过数据库时钟判断是否到期。
- 建议每日生成历史计划，盘中定时只提交今日任务。若重启时无法确认当日计划是否已生成，整批再次入队即可。计划生成函数不会自行开启常驻服务，也不会访问上游。

## 领取、限流和断点

```python
lease = jobs.claim(db, worker_id, store_id=store_id, endpoint=endpoint,
                   scope_id=scope_id, lease_seconds=180)
if lease:
    lease = jobs.renew(db, lease, lease_seconds=180)
    wait = jobs.reserve(db, lease, store_limit=store_quota,
                        endpoint_limit=route_quota, window_seconds=60)
```

`claim` 支持按 `store_id`、`endpoint`、`scope_id`、`phase`、`task_key` 筛选，无任务时返回 `None`。同一任务使用行锁和跳过已锁行的领取方式。租约过期可重新领取，每次更换持有令牌。租约含 `task_key`、`report_date`、`phase`、`slot`、`run_id`、`attempt`、`lease_until`、`page`、`offset`、`total` 等字段。工作进程标识只存摘要。

每次真实发请求前均调用 `reserve`，包括翻页和 SDK 内部重试。所有进程应使用相同的店铺总额度、接口额度和窗口配置。该函数对同一店铺加事务锁，按滑动窗口同时核对两项额度。返回 0 时已经扣除一次，可立即发送。返回正整数时尚未扣额，应在事务外等待该秒数并重新预约。长等待和多页任务应在到期前分段续租。不得将扣额和外部请求包在同一可回滚事务里。

原始页安全落盘或在同一事务落库后，调用下列接口。下一偏移量为累计已落页的记录数。摘要为原始响应正文的 SHA-256 小写十六进制值。

```python
lease = jobs.checkpoint(db, lease, page=page_no, offset=next_offset,
                        total=expected_rows, page_sha256=body_digest)
```

页号从 1 开始，连续递增。重复提交同页、同偏移、同总数和同摘要可幂等返回。普通故障重试保留 `run_id` 和已落页进度。上游未提供固定快照时，重启需从第一页重读，逐页核对原回执，并由采集器复核唯一业务键。总数、键集合或正文变化时按 `pagination_drift` 失败，下一次领取创建新运行批号，原页回执保留。暂存正文应按运行批号和内容摘要分开保存，不允许失效工作进程覆盖新回执。对于只产出完整批次的采集器，可跳过逐页断点并由完整批次入库流程自行校验。

## 校验、发布与失败处理

```python
with db.transaction():
    jobs.assert_owner(db, lease)
    # 此处在当前连接内核对批次、发布范围、首版唯一性和当前读版本。
    # 写入业务发布记录后，最后一步必须重新核租并完成队列任务。
    jobs.finish(db, lease, batch_id)
```

`assert_owner` 只能在显式事务内使用。它会锁定任务和该日的最新领取记录，并在等待锁后再次读取数据库时钟。较新时段已被领取、租约过期、同任务已被其他工作进程接手或跨过盘中业务日，均会抛出 `LeaseLost`。应让异常穿过整个发布事务边界，回滚所有发布写入，不再用旧租约写失败状态。采集任务可能对应不同业务日，范围发布层还需锁定当前版本并检查日清单，防止并发发布丢失其他日期。

`finish` 校验 `sys_batch` 的店铺、接口、范围、起止日期、验证时间、状态与记录数，已做逐页断点时还会对照 `ods_response` 逐页正文摘要。仅 `checked` 标为已核对，`captured` 和 `empty` 仅标为已采集。任务结束不代表对应数据已经达到业务发布门槛。缺页或隔离批次不得作为完整批次完成。

- 调用 `fail(db, lease, reason, retry_after=0, max_attempts=8)` 记录失败。普通失败从 5 秒开始指数退避，最长 30 分钟，并尊重更长的上游等待时间。达到上限后停止该任务的自动重试。
- 原因代码为 `timeout`、`network`、`rate_limit`、`auth`、`permission`、`pagination_drift`、`missing_page`、`validation`、`incomplete`、`upstream`、`storage`。其他输入一律归为 `unknown`。不记录异常全文、签名参数、凭据或原始游标。
- 限流在本店同接口共享冷却期。权限或认证失败暂停该接口，其余接口继续工作。修复后由受控管理入口调用 `resume(db, store_id, endpoint)`，不提前解除限流冷却。暂停中调用配额接口会抛出 `GatePaused`。
- `retire(db, store_id)` 可定期将跨日或被后续任务取代的未完成任务标记为失效。即使清理尚未执行，旧令牌也不能发布。

## 验收

`tests/test_v6_queue.py` 覆盖夏令时、跨日、同窗合并、历史缺口、续租与过期接手、旧时段回写、配额、分页漂移及发布事务回滚。数据库用例读取 `RUIYI_V6_INTEGRATION_DSN` 或 `RUIYI_WAREHOUSE_INTEGRATION_DSN`，仅在独立测试库运行并回滚。实际多进程抢占、工作进程重启、上游限流和完整美西业务日仍需在集成环境观察。
