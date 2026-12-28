# 商品目录投影

`v6_read.products` 可为测试库的 preview 发布读取已核验的排序结果。开关默认关闭。按窗口预先计算父体和子体两份数据，保留原始金额精度、计数、缺失值、期间对照、SKU 和标签。动态类别及三率仍在每次请求时走既有代码。

## 执行顺序

从 `pilot` 目录执行，用户需具备目标测试库内建表、读源数据和写投影表的权限。`install` 只创建 `v6.dws_product_window`、`v6.dws_product_window_block` 和索引，`build` 只写这两张表。不会切换发布版本、改采集状态、删除业务数据或更改数据库权限。请先确保目标有完整的 V6 商品、发布和档案结构。

对已有 PG18 测试库使用当前进程的 `RUIYI_V6_DSN`，其中 `dbname` 要与 `--database` 完全一致。仅接收 `test_*` 或 `*_test`。先在当前进程内明确指定店铺、后端与发布通道。以下示例的店铺、库名、发布日期和发布号要换成对应测试库的实际值。不要把带密码的 DSN 写入命令或日志。

```powershell
$env:RUIYI_STORAGE_BACKEND = "v6_pg"
$env:RUIYI_V6_STORE = "<已登记店铺>"
$env:RUIYI_V6_STAGE = "preview"
python v6_acceleration.py install --database existing_test
python v6_acceleration.py build --database existing_test --release-id 15
python v6_acceleration.py build --database existing_test --release-id 15 --start 2026-11-30 --end 2026-12-06
$env:RUIYI_V6_PRODUCT_ACCELERATION = "1"
```

`build` 必须绑定明确的 release_id。起止日期均不传时取最后闭日至多 30 个美西业务日，显式传入时须在同一发布版本范围内。跨夏令时按日历日处理。一次构建在同一个 REPEATABLE READ 事务完成，父体与子体均全量回读、逐块比对后才提交。单层超过 50,000 个目录键时停止构建，仍由原查询服务。相同参数再次构建只更新相同投影，新的发布版本与旧版并存。脚本不自动为每个日内版本重复建表或清理历史。

对 [隔离压测专用库](v6_benchmark.md) 使用 `RUIYI_V6_BENCHMARK_DSN`，脚本自行在此次命令内选中合成店铺与 preview。以下假设 seed 输出的发布号为 1。

```powershell
$env:RUIYI_V6_PRODUCT_ACCELERATION = "0"
python v6_benchmark.py run --database v6_benchmark_test --release-id 1
python v6_acceleration.py install --database v6_benchmark_test
python v6_acceleration.py build --database v6_benchmark_test --release-id 1
$env:RUIYI_V6_PRODUCT_ACCELERATION = "1"
python v6_benchmark.py run --database v6_benchmark_test --release-id 1
```

对照前后 `pagination.parent.ordered_sha256` 和 `pagination.child.ordered_sha256`。同一版本、类别配置和范围的摘要必须完全相同。检查两层的 `latency.*.first_wave.projection_hits`、`latency.*.warm.projection_hits` 与各自 `requests` 是否相等。检查每一轮 P95 与错误统计。开关用于读取进程，终端临时环境变量不会改变正在运行的服务。回退时清除开关或置为 `0` 即可，原表无需恢复。

## 精度、范围与失效条件

- 只加速无搜索词、无父子或 SKU 限定、无未归属限定、类别为 ALL 或空并按销售额降序的目录。页长仍支持 1 到 500，缺省排序的同额项继续按 `group_key COLLATE "C"` 升序。不同排序、品类筛选、自由检索和 verified 读取直接执行原查询。
- `_release` 先核对店铺、币种、PT 日期、发布清单、每日已校验批次及时间范围。`_references` 仍检查发布时间之前、确切每日批次完全一致的期间对照。无效发布直接拒绝访问。投影键含完整发布清单摘要、所选日与批次映射、店铺及 sid、范围、版本、父子层级、实际对照批次、字典版本和布局版本，不能跨窗口或跨版本借用。排序、标签或原始聚合实现改变时需升级 `LAYOUT` 并重新构建。
- 预计算复用 `_page`、`_labels`，并在建表时验证 `_metrics`。每块保存 50 行按精确数字序列化的聚合输入和对应标签，查询只读所需块，沿用原 `_metrics` 和实时品类映射输出。不会把 SKU 数乘入销售额，也不会平均已有 ACOS、TACOS 或 ROAS。单子单日或合格期间直返值即使分母为零也会保留，跨子体汇总遇零分母则保持空值。
- 读时比对头部字段、批次版本、总数、各块摘要组成的根摘要、目标块内容与连续位置。未建表、没有完全匹配、缺块、损坏或权限不足时在只读保存点内退出，整页回退同一快照的原查询。底层连接异常、超时与原始凭据校验错误不会被伪装成空结果。实际命中通过 `v6_read.product_projection_hit()` 在当前请求上下文读取，不改业务 API。
- 投影依赖已发布 DWD 和 ODS 的不可变约定。采集纠错必须形成新批次和新发布。批次行版本 `xmin` 或行数改变会使旧投影失效，备份恢复后应重新构建。脚本没有在业务表安装触发器，不能检测绕过采集流程、在保留同一批次元数据的情况下直接手工改写 DWD 或 ODS 的操作。离线维护前先关闭开关，完成事实及原始数据核验后按受影响范围重建，再核对两次压测的目录摘要。
