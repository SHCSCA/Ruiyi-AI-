# 领星广告 66 项验收矩阵

`lx_coverage.py` 独立读取广告采集回执和运行日志，按美西日期、接口、请求对象和统计维度整理核验证据。它不调用领星，不打开响应正文，不写数据库或改变采集断点。JSON 供机器回读，CSV 的一行对应一个目录项。

## 生成报告

在 `pilot` 目录执行。以下 PowerShell 示例假定 `$archive` 指向本次单店私有采集根目录，`$store` 和 `$sid` 来自同一份授权范围，输出路径在归档目录外。日期包含首尾两天。

```powershell
python -B lx_coverage.py --root "$archive" --store "$store" --sid "$sid" --start 2026-12-12 --end 2026-12-13 --json .\review\coverage.json --csv .\review\coverage.csv
```

如需核对 PostgreSQL，使用已有只读数据库环境变量 `RUIYI_V6_DSN`，在命令中加 `--pg`。可用多次 `--root` 包含独立的续采或补采目录。下面的示例同时固定新鲜度评估时刻，便于复核历史结果。

```powershell
python -B lx_coverage.py --root "$archive" --root "$additional" --store "$store" --sid "$sid" --start 2026-12-12 --end 2026-12-13 --as-of 2026-12-13T23:59:59-08:00 --max-age-hours 24 --pg --json .\review\coverage-pg.json --csv .\review\coverage-pg.csv
```

不加 `--pg` 时，PG 指标为 null，合同显示 `not_checked`。加上后在同一只读可重复读事务中读取 `v6.sys_contract` 与指定店铺、SID、日期窗口内的 `v6.sys_batch`。只向标准输出打印去敏汇总和扫描告警。退出码 0 表示矩阵已生成，仍需核对 `scan_warnings`、`gaps` 和逐批异常。连接或输出失败时返回 2，不输出原始异常。

## 如何核对

1. `local` 按目录比对 `manifest.json`、逐页 `*.receipt.json`、终态 `receipt.json`，检查连续页、累计行数、总数、结束标志和同一查询范围。#2 单页 total 单独处理。待确认页、无终态回执、混合范围或各副本矛盾都会阻断。只有终态回执的独立留档仍可审查。历史抽样如果缺页码、来源或合同等证据，会标为待核实。采集仍在写入时可能看到暂时缺口，应在批次结束后复查。
2. `ledger_unscoped` 记录该目录运行日志中的跳过、失败和完成次数。当前运行日志没有完整业务日期和 SID，不能归入指定日期，也不参与批次或行数累计。401/403 按认证或授权线索、400/422 按请求或参数线索、429 和领星 3001008 按限流记录。未有对应接口明确定义的业务错误码保留如 `rejected_provider_102` 或 `rejected_provider_500`，不推断已授权、未开通或无数据。未知错误文本仅输出分类。
3. `expected_scope_periods` 按天和固定枚举维度计算。#1 拆开 25 个渠道与日志对象组合，#10、15、53 分关键词及商品投放，#40 分 hourly 和 weekly。#38、47–64 只以实际观察的美西日记配置快照，不能反推之前的配置。#66 按周日归周，文件描述单独记录，不能充当报表明细。跨多日汇总不填补单日缺口。
4. `variants` 列出各维度 `missing_or_blocked` 和 `empty` 期间。首尾用 `..` 连接，周报按连续周日压缩。`known_objects_not_checked` 以窗口内本地和 PG 见过的请求对象并集作参照，按日期列出仍缺的对象数量。活动按广告账号区分，不输出 ID。它只能发现已见请求间的差异，不能证明授权活动、广告主、商品、国家和账号清单全量，也不能证明每个请求对象都返回业务行。
5. `closed_scope_periods` 仅计有分页闭合证据的维度与日期，含空回执。`nonempty_scope_periods` 仅计见到非空样本的维度与日期。重复观测只计一次维度期数，但批次和回执行数保留不同观测，不能用于汇总业务指标。空回执不代表零表现，任何分页状态都不触发发布。所有 `full_coverage` 保持 false。
6. `pg_contract_versions` 比较已注册的各版端点、合同定义及 SHA-256。主合同展示已注册的最新支持版本。按数据库中的实际 `contract_version` 逐一重建与 `v6_store.ingest` 一致的批次 ID。若同一回执有多个版本，只计最新版本，旧版计入 `pg_superseded_batches`。最新版本为 partial、quarantine、缺回读或字典不一致时仍阻断。匹配数、缺失数和匹配后阻断数分别列出。未形成闭合回执的批次只进入异常统计。该比对不能替代原文摘要复算、ODS 行级回读或报表对账。
7. `observed` 表示最近采集时间，`source_updated` 表示有证据的最近上游更新时间。两者按 UTC 差值计秒，展示时间使用 America/Los_Angeles。缺少上游更新时间时保留 unknown。`--as-of` 必须带时区，默认当前时刻。`--max-age-hours` 默认 24，仅用于标注时效，不能推定领星按秒刷新。历史归档超过阈值不代表数据错误。

导出不包含店铺、账号、原始查询、游标、文件路径、业务对象 ID、搜索词、请求 ID、响应内容或原始错误信息。目录名称、采集业务范围和连接配置应按私有资料管理。
