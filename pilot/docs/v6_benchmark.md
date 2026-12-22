# 工作包 07　隔离 PostgreSQL 18 压测

目标来自 V6.2 测试服升级计划第 138 行。下面的规模和时延是验收条件，运行结果以脚本产生的 JSON 为准。脚本在 `pilot` 目录执行，使用该目录的 Python 依赖。禁止在业务数据库造数。

## 使用本机独立空库

由本机隔离集群的维护人先准备空库 `v6_benchmark_test` 和有权限的本机用户。连接串只从 `RUIYI_V6_BENCHMARK_DSN` 读取，使用受保护的 libpq 密码文件提供密码，脚本不会回退到服务 DSN。下面的端口和用户名按隔离集群实际配置填写。

```powershell
$env:RUIYI_V6_BENCHMARK_DSN = "host=127.0.0.1 port=5432 dbname=v6_benchmark_test user=bench"
python v6_benchmark.py seed --confirm-synthetic
python v6_benchmark.py run --database v6_benchmark_test
```

- `seed` 要求 PG18、专用库名、没有其他连接、非系统 schema 仅有空 public。仅限本机回环或私有 Unix 套接字。后者要求 DSN 显式指定规范化绝对目录及端口、目录与套接字均归运行用户且无组和其他用户权限、无 hostaddr 或 PGHOSTADDR 覆写。连接后再次检查双方无 TCP 地址、服务端关闭 TCP 监听、套接字目录和端口逐项一致。脚本不创建或删除数据库，不提升权限，不读领星、不调用任何外部接口。
- 合成数据仅在临时进程内绑定 `SYNTHETIC-V6-BENCHMARK` 和 `preview`。使用数据库的美西业务日向前取 30 个闭日，生成 500 个父体、2,000 个子体、60,000 条商品日事实和 2,000 条期间对照。包含同销售额、多 SKU、双销售为零且有花费的直返值。另生成 20 个 SP 活动、每活动一个组，覆盖组广告、广告位、关键词与商品投放，合计 12,000 条搜索词日事实和 1,200 条操作。此规模用于目录和时间轴基线，不能推断千万搜索词、百万否定规则或写入续传的容量。
- 合成响应经过 `Page.parse → ingest`，广告走 `v6_ad_facts.project`，商品走 `compare_period` 并匹配后才 `append` 到 preview。合成批次仅用于压测，不是领星实测。商品和广告数据分别生成，不用它们验证跨报表业务一致性。
- 规划空间要包括 ODS、事实、索引、临时排序、WAL 和投影。2026-12-14 在独立数据盘的专用集群完成上述规模构造，初次提交和对账后数据库占用 266,524,351 字节。此数不含外部 WAL、其他库与临时空间。若扩大到 10 万条搜索词日事实，单项按每条 3–5 KiB 粗估约 293–488 MiB，100 万条约 2.9–4.8 GiB。不要在原测试系统盘或旧业务实例造数。首次提交后才执行独立快照对账与发布，后两步失败会保留独立库供排查。再次 seed 会拒绝非空库，不做自动覆盖或清理。

## 使用已导入的测试数据

```powershell
$env:RUIYI_V6_BENCHMARK_DSN = "host=127.0.0.1 port=5432 dbname=existing_test user=bench_read"
$env:RUIYI_STORAGE_BACKEND = "v6_pg"
$env:RUIYI_V6_STORE = "<已登记店铺>"
$env:RUIYI_V6_STAGE = "preview"
python v6_benchmark.py run --database existing_test --release-id 15
```

这里只执行 `run`。每次建连先设置会话默认只读，核验 PG18、`current_database()` 与参数、`transaction_read_only` 后才查业务。允许 `test_*` 或 `*_test`，建议使用只读用户与专用隔离副本。未指定发布号时在开始时解析一次当前版本，其后所有请求固定该版本。真实样本仅输出统计、版本、日期、摘要和本地原因码，避免输出店铺、ASIN、搜索词、异常正文和连接凭据。

## 指标及验收

| 工作负载 | 入口使用的查询 | P95 目标 |
| --- | --- | --- |
| 父体、子体目录，各自统计 | `v6_read.products`，类别 ALL，销售额降序，每页 25 条 | ≤ 1,000 ms |
| 广告组日表现 | `v6_ad_routes._read("group")`，包含活动广告位 | ≤ 2,000 ms |
| 操作时间轴 | `_read("timeline")`，包含活动层操作 | ≤ 2,000 ms |
| 搜索词日表现 | `_read("term-days")`，含投放明细 | ≤ 2,000 ms |

- 依次对五条路径运行。默认 20 个并发线程，每轮在屏障处同时起跑。首轮同页，之后目录依次分散到各页，广告按已有回执挑选覆盖天数多的组。`first_wave` 单列 20 次，`warm` 单列后续 5 轮共 100 次。计时包括建连、测试库校验、版本读取、服务查询、事务、API 的 JSON 序列化和断连。网络 HTTP、认证和浏览器绘制未测。P95 取按耗时升序第 `ceil(0.95 × N)` 个样本，错误样本不剔除，出现错误即不通过。
- 首轮会受装载、目录元数据、挑选组和前序路径缓存影响，`cold_cache_verified=false`。脚本不会清 OS 缓存、停服务或重启数据库。需要实测冷缓存时，由维护人在可丢弃的同配置虚拟机上从同一磁盘快照冷启动，另记启动与预热过程、CPU、内存、PG 参数以及 OS 缓存状态。不要将首轮标作已证明的冷缓存。
- 翻页校验在计时之后进行。独立 SQL 读取绑定批次的子体、父体、销售额和行数，Python 重建键与排序。父体、子体正序与反序各遍历一遍，并检查末页之后的空页、每一键的金额、行数及整页摘要。未归属子体不计入 500 个父体。操作和词投放各选一个代表组，带 `evidence_id` 连续翻页两次，核对唯一键、计数与摘要。超出 10,000 条明细时明确阻断，以免校验意外造成持续高负载。
- `--clients 1 --rounds 1 --days 1` 可做诊断。未达 20 并发、30 个闭日、100 个热轮样本、500 个有效父体、2,000 个子体或广告覆盖不足时，不作通过结论。返回码 0 表示 seed 成功或本脚本覆盖的读模型达标，1 表示压测未通过，2 表示参数、环境或初始化阻断。
- 对照 [目录加速说明](v6_acceleration.md) 用同一发布号分别关闭和开启投影。比较 `pagination.parent.ordered_sha256`、`pagination.child.ordered_sha256`、相同规模下的 P95 以及热轮实际命中数。摘要变化时先停用投影并核查底层口径。

## 查询热点与后续取证

从当前 SQL 可以确定，`v6_read._page` 的 `grouped` 在每次翻页都会聚合全窗口事实，执行多列 SUM、COUNT DISTINCT、ARRAY_AGG DISTINCT、全组排序及行号。期间对照还会在分页前连接 `ods_record.raw_payload`。`_labels` 为本页重新扫描日期范围、构造表达式键并展开 SKU。`category` 筛选与标题模糊检索也会增加成本。这里是静态判断，耗时占比须通过实测确定。

优先加速同一发布版本、起止日和默认排序的无筛选查询。后续可在隔离库用 `EXPLAIN (ANALYZE, BUFFERS, SETTINGS)` 比较聚合、排序落盘、JSON 提取、标签扫描和 `_projection_counts` 的实际代价。可进一步按日期批次和子体建立精确标签映射，或在证据批次首次投影后保存与完整源绑定的计数证明。不要为提速跳过来源校验、提前展开 SKU，或把不同批次与不同日期的三率做算术平均。
