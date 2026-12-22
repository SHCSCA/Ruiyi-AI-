# 商品年度历史补齐

在 `pilot` 目录使用已配置的 V6 PostgreSQL 环境。指定店铺、当前通道及日期，不需要领星凭据。命令不访问领星，不启动消费进程，不变更授权或自动复查窗口。预览与正式通道需独立数据库，预览通道仅限测试库。日期按美西时间计算。

## 先预演

```bash
python v6_product_history.py --first 2025-12-15 --storage-path "$DATA_MOUNT" --max-db-mib "$DB_LIMIT_MIB"
```

省略动作等于 `plan`。在只读快照核对最新发布版本的连续日期、每日回执和核验时序。`closed_sources` 按闭日统计原始回执 `response`、提取件 `extracted` 和迁移来源 `legacy`，不计盘中日。正式版本仅接受原始回执。工具只向更早日期扩展，不替换已有提取件。

`missing_first`、`missing_last` 和 `missing_days` 描述从指定起始日至已有闭日之前的日历缺口。按日历相减，可跨闰日，不推断上游保留期。`candidate_day` 是最近的一个缺口日。`missing_days=0` 时无须提交。审阅 `blockers`、`existing`、`release_id` 和 `plan_sha256`，仅在 `can_enqueue=true` 时提交。

## 每次只入队一天

```bash
python v6_product_history.py enqueue --first 2025-12-15 --release-id "$RELEASE_ID" --plan-sha256 "$PLAN_SHA256" --storage-path "$DATA_MOUNT" --max-db-mib "$DB_LIMIT_MIB"
```

预演与入队使用相同日期、存储路径和容量参数。默认预留 2800 MiB，最低 2048 MiB。路径必须能反映目标磁盘，异机 PostgreSQL 应另设数据库容量上限，并分别监控服务器可用空间和 WAL。命令返回 0 表示预演完成或已入队，2 表示提交遭拒或核验失败，3 表示预演遇到容量限制。

- 仅从截至美西昨天连续已闭日、且最早闭日的前一天已超出最近 60 天的版本开始。近 60 天交给既有自动调度。先处理缺失日结与 `automatic_window`，不跨越缺口。
- 同店同范围存在多个发布通道、候选日有任何队列记录或已领取标记、接口暂停或限流时不新增任务。保留原重试、失败及证据。已有失败任务按 `v6_schedule.py recover` 的规则处理。
- 入队重新绑定店铺、最新版本、当天日期、清单摘要和资源设置。先尝试取得发布锁，最终检查和插入期间短暂锁住队列、领取标记和限流表，锁冲突即退出。遇到 `publication_busy`、`queue_busy`、`replan_required` 或跨日，重新预演并复核。确认摘要不授予权限。
- `enqueued` 只表示一个 `manual` 任务已写入 PostgreSQL。槽位固定为候选闭日结束后 1 秒，仅用于去重，与真实取数时间分开。`v6_schedule.product_once` 优先处理日结与当天刷新，然后消费历史任务。既有工作进程独立取两次同日报表，核验一致后才能发布。若上游无可核数据，保留缺口。
- 以新版本的 `closed_first` 向前移动一天且新增原始回执通过核验作为完成依据。再做下一次预演。工具不自行循环，不重复领令牌。仅运行 `v6_preview_daemon` 不会消费这类历史任务。

## 离线和隔离验收

用 `python -B -m unittest discover -s tests -p test_v6_product_history.py` 运行合成用例。独立测试库可先在空闲连接调用 `plan(db, first, policy)`，随后在 `with db.transaction(force_rollback=True)` 内调用 `enqueue(db, first, release_id=..., plan_sha256=..., policy=policy)` 并立即核对后回滚。入队使用 READ COMMITTED，事务持锁期间不要停留。回滚后再次预演，检查没有新任务。
