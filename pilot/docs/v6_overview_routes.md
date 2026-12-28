# V5 经营入口与 V6 发布版本

## 接入

在 `RUIYI_STORAGE_BACKEND=v6_pg` 时将 `v6_overview_routes.router` 注册到 FastAPI。路由自带 `/api/v1` 前缀，应在旧 API 之前注册或仅保留旧页面的静态入口。沿用应用原有登录、权限和防缓存设置。需要 `v6_store`、`v6_release` 和 `v6_profiles.sql`，由部署程序安装。入口不执行建表或旧库回退。

每个请求用 `v6_context.current` 验证服务端绑定的店铺、发布阶段和版本。可传 `store_id`、`release_id`，跨店返回 403。省略版本时锁定请求开始时的已发布版本。页面并行请求需要携带同一个 `release_id`，以免正好跨越一次发布。服务端的 `RUIYI_V6_STAGE` 不能由查询参数改写。`preview` 仅限隔离测试库，页面应显示预览标识。`ready` 仅说明请求读到了该版本。

| GET 路径，省略 `/api/v1` | 用途 |
| --- | --- |
| `/overview/summary-cards` | 数卡、前期、每日趋势、三率依据。V5 工作台传 `paired=true`，同时返回 orders 和 units。旧独立页面可用 volume 及 metric_mode。 |
| `/overview/trend` | `metrics` 逗号分隔，`compare_mode=metric` 最多四项，`time` 取首项。 |
| `/overview/today` | 只读已发布美西当天的盘中版本。无记录返回 `awaiting_realtime`，日累计不拆小时、不给 SP 活动臆造样本或到期时间。 |
| `/overview/category-contribution` | 按父体当前配置分组。未分配父体和已分配但未分类的父体均计入 unclassified。 |
| `/overview/parent-contribution` | 父体分页，`page` 从 1 开始，`page_size` 最大 500。未关联父体的子体保留独立 group_key。 |
| `/daily/period-logs` | `granularity=day/week/month`，按期倒序。`compare_base=t2/avg7` 返回最新一期卡片。`export=csv` 导出同口径流水。 |
| `/daily/snapshot` | 默认发布版本的最近闭合日，也支持 `report_date`。返回闭合日报与明细摘要。 |
| `/daily/export` | `report_date` 加 `revision` 校验明细 CSV 的 SHA-256。内容或发布版本变更返回 409。 |
| `/overview/action-center`、`/daily/anomalies` | 缺少绑定同版本的规则检测结果时返回 `awaiting_rule_evidence`、`coverage=null` 和空 items。不得显示“0 条”或“全部正常”。 |

## 统计边界

- 总览支持明确起止日期，以及当天、昨天、近 7/30 个闭合日、本月、上月、本年和已发布区间。自定义日期须成对传入。日历为 `America/Los_Angeles`，周从周一开始，首尾不足一周或一月时只统计选中日期。选择超出发布边界的区间返回 `range_unavailable`。流水无日期时默认取最近 14 日、6 周或 6 月，明确日期时不自动改成默认区间。传 `limit` 可限制返回期数，`truncated` 标明是否截短。
- `category`、`parent_asin`、`child_asin` 取交集。父子关系以版本中每个业务日的事实行确定。父体品类来自请求启动时的 `v6.dim_parent_categories`，`category_revisions` 记录当次配置版本。分类变更可以影响再次查询历史期间的分组。品类汇总按父体过滤，同一子体换父体后可跨组出现，组间子体数不能直接相加。
- 金额、订单、件数、广告和三率均取同一版本的 `v6_read.overview` 或 `v6_read.products`。统一范围为 `sales_scope=ad_scope=lingxing_asin`。订单取 `order_items`，件数取 `volume`，广告花费取 `spend`，广告销售取 `ad_sales_amount`，总销售取 `amount`。金额为十进制字符串，订单和件数为整数。
- ACOS 与 TACOS 展示百分数，ROAS 展示倍数。优先沿用新服务的同粒度领星原值或已匹配期间参考，其他聚合取同范围分子合计除以分母合计。`sources` 与 `ratio_evidence` 记录来源、原始比值、展示值、分子、分母、字段名和缺失原因。同粒度直返遇到零分母仍保留领星原值并标注 `direct_zero_denominator`。若三个字段直返 1、1、0，则展示 100%、100%、0 倍。跨行汇总分母为零、负数或记录覆盖不完整时，计算值为空。
- `receipts` 逐日校验并返回发布版本的业务日、采集时刻、源端更新时间、批次、盘中状态及子体数。`ad_costs` 提供 SP、SD、SB 分摊及 SBV 分摊，展示时不得在领星 `spend` 上再次加总。
- 每日或周期有缺失时，`covered_days` 保留输入字段覆盖天数。按完整天数展示数卡。每天记录的子体范围可以变化，覆盖天数指对应筛选范围当日有输入记录，不代表每个子体每天都返回。自然单占比只使用 `nature_order_items`，不从订单减广告单反推。没有利润、预提、规则或小时来源时保留空值。
- 对比基准为同版本前一等长期间，`avg7` 将前七日可加指标按当前期长度折算，转化率等按基期总量取比。缺少完整基期或当前期含盘中数据时不提供变化率。`is_intraday`、`meta.captured_at`、`meta.source_updated_at`、`meta.published_at` 分开表示盘中状态、本地采集、源端更新时间、发布时间。没有真实来源更新时间就显示空值。
- V5 旧脚本有“试点子体”“盘中无广告”以及按 TTL 重试的展示逻辑。PG 页面应识别 `lingxing_asin`，盘中广告展示 `ad_totals` 和卡片，只有 `expires_in_seconds` 为正数才安排过期重读。导出明细按子体实际数据分页读取。CSV 含店铺、发布版本、阶段、币种、筛选范围、覆盖及三率来源。

## 集中验收

`tests/test_v6_overview_routes.py` 通过 FastAPI 测试入口和新服务的实际指标映射检查范围、前期、缺失、月周边界、盘中、父体分页、未分类、导出及故障关闭。该文件使用模拟只读连接。还需在集中验收环境对照真实 PG 已发布版本和浏览器请求，重点核对日期、店铺、发布阶段及前端标签。
