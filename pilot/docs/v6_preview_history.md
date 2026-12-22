# 预览库商品历史扩充与回执重放

在 `pilot/` 目录运行 `v6_preview_history.py`。观察库负责领星当日采集和美西日结。恢复出的目标预览库复用观察库的原始回执。默认按相邻日期向前补齐第 60 天之前的缺口。也可选择在同一进程内优先复查已发布的闭日。两种采集都需独立取数两次再对账。工具不采集广告，也不向观察库或正式通道发布。

## 运行条件

- 使用两个独立的本机 PostgreSQL 测试集群。都通过 Unix 域套接字连接，套接字目录与端口的组合须不同，库名须不同且以 `test_` 开头或以 `_test` 结尾。目标库不能有 `verified` 发布记录。
- 使用已配置的服务环境。`RUIYI_STORAGE_BACKEND=v6_pg`、`RUIYI_V6_STAGE=preview`，`RUIYI_V6_DSN` 指向目标，`RUIYI_V6_SOURCE_DSN` 指向只读观察库。两库须为同一 `RUIYI_V6_STORE`、SID、USD、美西时区及商品统计范围。运行期间保留观察库的小时任务，目标库不并行启动其他调度器。
- `DATA_PARENT` 指向目标库 `SHOW data_directory` 所得目录的直接父目录。数据盘与工作目录须位于不同设备。数据盘至少保留 20480 MiB，工作目录所在盘至少保留 2800 MiB。目标库当前大小须低于指定上限，上限为 1 至 14336 MiB。另行监控 WAL 和磁盘增长。

- 在升级后的隔离副本验证 `v6_queue.install` 的增量迁移。写入前需要四张表上的 `guard_product_queue_write` 触发器。普通写操作共享事务锁，相邻日补采和滚动复查在入队前短暂独占同一把锁。该函数使用调用者权限。若检测到缺失、禁用或函数体不符，停止入队。无需给采集角色增加全表更新权限。旧服务仍运行时，勿在其库内直接换代码或执行迁移。

## 只读核验与预演

首次启动和每次重启都要核对**目标预览库**最新版本及其清单。下列命令只输出版本、清单摘要和日期范围。核对后将前两项分别设为 `TARGET_RELEASE` 和 `TARGET_MANIFEST`。摘要为 64 位小写十六进制，不能拿观察库版本号、历史计划摘要或单页摘要代替。

```bash
python - <<'PY'
from v6_context import current
from v6_release import manifest_hash
from v6_store import connect
try:
    with connect() as db, db.transaction():
        db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        c = current(db)
        if c["stage"] != "preview":
            raise ValueError()
        sha = manifest_hash(c["stage"], c["store_id"], c["scope_id"], c["batches"])
        print(c["release_id"], sha, c["first"], c["last"], c["closed_through"])
except Exception:
    raise SystemExit("目标预览版本核验失败") from None
PY
```

`--first` 是希望覆盖的最早美西业务日，须早于今天。以下日期和预算仅作示例。`--max-days` 限制本次向前新增的历史天数，取 1 至 366。`--hours` 是包括等候时间在内的运行预算，取 1 至 12。

```bash
python v6_preview_history.py plan \
  --release-id "$TARGET_RELEASE" --manifest "$TARGET_MANIFEST" \
  --first 2025-12-15 --max-days 3 --hours 2 \
  --storage-path "$DATA_PARENT" --min-free-mib 20480 --max-db-mib 14336
```

`plan` 只读，不入队，不访问领星。根据输出中的 `readiness` 判断下一步。

| 结果 | 处置 |
|---|---|
| `complete` | 已覆盖起始日，无须补采。 |
| `observer_window_required` | `next` 是候选日。运行时还须通过当小时回执、时间窗和版本复核。 |
| `waiting_for_close` | 退出码 2，`next=null`。仅当唯一阻断为 `close_previous_day_first` 时，已获授权的 `run` 可等待观察库日结。 |
| `state=blocked` | 退出码 2。先排查原因，不能直接转入运行。 |

## 执行与跨日

沿用已核验的版本和参数。运行服务须已配置领星访问权限和 `RUIYI_LX_EGRESS`。仅支持中转。由受限启动器把中转配置通过私有标准输入一次性传入，输入结束后关闭写端。不要将凭据写入命令行、终端历史、日志或文档。

```bash
python v6_preview_history.py run \
  --release-id "$TARGET_RELEASE" --manifest "$TARGET_MANIFEST" \
  --first 2025-12-15 --max-days 3 --hours 2 \
  --storage-path "$DATA_PARENT" --min-free-mib 20480 --max-db-mib 14336 \
  --connector relay --relay-stdin
```

1. 每轮先通过 `v6_preview_replay.advance` 读取观察库的一致性快照。按日期顺序补入至多 7 个缺失闭日，再附当天盘中回执。闭日可独立发布。两批回执所有页都须在该业务日结束后取得，观测区间不能重叠。观察版本发布前该批次的最后一次日对账必须匹配，原始页与压缩摘要、目标端复核均须通过。
2. `observer_copy` 表示目标已发布重放版本。`observer_window` 表示仍在等待，约每 30 秒检查一次。美西午夜后先等昨天闭日，再等当天盘中，不沿用昨天的盘中回执。
3. 只有在美西每小时第 04 分起至第 54 分前、当小时回执已满 180 秒时，才可启动历史补采。以绝对小时区分秋季夏令时结束时的两个 01 时。入队提交前和中转连接后授权前均复查时间。小时内沿用正常授权续期策略。
4. `checked` 表示历史起始日向前推进一天，原有日期的批次保持不变。`end` 和退出码 0 表示本轮正常结束，可能已耗尽预算。对照 `added`、`first` 和再次预演的 `remaining` 判断覆盖情况，仅发生重放时 `added` 可为 0。

## 近 14 / 60 天复查

- 在 `plan` 和 `run` 使用相同的 `--recheck-days 14` 或 `--recheck-days 60`。不传时保持原补采行为。昨天的首版继续由观察库日结生成。第 2–14 天从美西零点后 2 分钟开始，按 2 分钟间隔依次到期。第 15–60 天从零点后 1 小时开始，按 28 分钟间隔依次到期。时槽表示可开始的时间，实际取数还要等观察库、限流和授权窗口。
- `--max-days` 限制本次向源端执行的总日任务数，包括向前补采和滚动复查。每次只取一个已到期任务，未到期时可继续向前补采。`rolling_remaining` 包括未到时槽的日期，只统计已有版本覆盖的日期。`remaining` 是向前补采缺口。若目标日期均已入库且仍有复查未到时，等待至下一时槽或本轮时限。
- 滚动任务与相邻日任务共用进程、授权和小时窗口。不能用另一条 CLI 同时补跑。跨库手动刷新尚需另行协调授权。滚动发布需要完整的 18 项双原包证据及本时槽对应的版本和批次。已发布的其他日期必须逐一保持相同引用。完成回执为 `rechecked`，新增日期为 `checked`。原有手动补采、旧版 12 项证明、当日已收回执的天数都不能代替滚动任务的完成证据。
- 现有 `v6_preview_replay.advance` 只接入观察库新增日结与最新盘中版。已发布闭日的重查由目标进程在自己的版本链上执行。正式调度与该预览流程分开，详见 [复核证据与工作台](v6_recheck_calendar.md)。

## 停止与重启

- `stopped`、`review_required=true` 或 `blocked` 时保留脱敏状态与时间。入队提交前跨窗会回滚。中转连接后才跨窗时，任务可能已入队且处于 `retry`，程序停止，不自动重试。核查目标库商品队列、领取标记、暂停及冷却状态，不删记录或绕过限流。
- 遇到版本变动、锁冲突、时钟跨日、摘要损坏、双回执不一致或缺失闭日超过 7 天，先核对两库时钟、发布清单和逐日证据。超过 7 天须单独评估恢复范围。保留已发布版本，不能手工改批次或将对账改为通过。
- 重启前确认旧进程已退出，磁盘、授权与队列恢复正常。重读目标最新版本及清单，核对已完成天数和剩余缺口，重新执行 `plan`。沿用原目标日期，按剩余预算设置本次上限。观察库和目标库独立编号，不能照抄上次启动参数。
