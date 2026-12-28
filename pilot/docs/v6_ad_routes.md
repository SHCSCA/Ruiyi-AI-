# 广告组、操作和搜索词

由 PG 应用挂载 `v6_ad_routes.router`，沿用现有认证。本路由的 GET 接口均位于 `/api/v2/ads/`，返回直接 JSON，禁止缓存。只读事务统一使用 REPEATABLE READ，不访问上游接口和旧业务文件。

## 范围与证据

- 必填 `start_date`、`end_date`（美西自然日，含首尾，最多 366 天）和 `profile_id`。`terms` 和 `archive-plan` 可跨组，其余必填 `campaign_id`、`ad_group_id`。广告编号按字符串处理。默认 `ad_type=SP`，也可选 `SB` 或 `SD`，商品筛选请在活动和广告组列表完成。广告组及活动指标不可按商品等比分摊。
- 可选 `store_id`、`release_id`、`window=7`（1、7、14、30）。店铺、账号范围和发布通道由后端校验。未授权店铺返回 403，尚无发布版本返回 503，指定版本不可用、超出该版本日期范围或翻页证据变化返回 409，非法筛选返回 422。
- 每次请求由 `v6_context.current` 确认同店已发布版本。广告原始批次需同时满足接收、核验时间不晚于 `published_at`。每个美西日、接口及子类型独立选择最近的整批回执。同一接收时刻优先较新字段字典，同等级多个批次判冲突。校验日期、请求范围、分页、总数和 DWD 投影完整性。无法绑定广告账号的空回执标记缺失。多天日志按事件发生日选择一次，不叠加旧回执。同日广告事实是按发布时间回溯选择，尚无独立广告发布清单；投影使用原始观测时间，不能证明投影作业完成时刻。
- `status` 表示来源覆盖，取值 `ready`、`partial`、`empty` 或 `unavailable`。`coverage` 逐日列出可用与所需来源数，`evidence` 逐日列出接口、变体、批次、时间、合同版本及状态。原始状态为 `captured`、`empty`、`missing`、`conflict` 或 `unprojected`。空回执仅表示该范围没有返回记录，不能证明字段已覆盖。来源完整但当天没有所查对象时，日明细为 `no_record`，指标留空。
- 列表分页 `page=1&page_size=50`，每页最多 100 条，返回 `page`、`page_size`、`total` 和 `has_more`。后续页沿用首屏的 `release_id`、`evidence_id` 和筛选条件。变更条件、端点或每页条数时重新请求第一页。排序保留唯一分组键作为最终顺序。

## 接口

| 名称 | 筛选与返回 |
| --- | --- |
| `group` | `items` SP 按天汇总推广商品报表，含 `day`、`ad_count`、`source_rows`、`metrics`。另列活动层 `campaign_placements`，SP 每个日期和广告位仅一行，保留原始 `placement_code`。广告位不计入组汇总，也不跨组累计。 |
| `timeline` | 支持 `action_type`、`object_type`、`include_campaign=true`。按真实发生时间降序及事件编号排序，`level` 区分活动和组。一次操作可能改多个字段，逐字段保留 `event_id`、`before_value`、`after_value`、`field_changed` 和 `context_note`。无变化记录不作为改动。保留来源函数、执行渠道、疑似重复标识，疑似重复均展示。 |
| `daypart` | 仅 SP，整日汇总分开列活动和广告组。以最初的批次、页和行计数，无分页。详见[逐日复盘](v6_daypart.md)。 |
| `terms` | `search` 按原词不区分大小写查字面子串，`query` 精确搜索。可传 `target_type=keyword` 或 `target_type=target`、`target_id`。按活动、广告组及完整原词聚合，按花费降序和稳定键排序，返回 `query`、`term_id`、`target_count`、`observed_days`、`first_observed`、`last_observed` 及指标。 |
| `term-days` | 必填 `query`，由列表原词直接 URL 编码，不做去空格、大小写或 Unicode 归一化。可选目标筛选同上。返回 `items` 每个自然日的跨目标表现及 `targets` 原始日目标明细。分页和 `detail_date` 仅影响 `targets`。返回 [history](v6_term_history.md) 记录同原词相邻美西日变化。保留目标编号、原文、匹配方式、批次。 |

## 日结和配置证据

- 按发布时点划分美西盘中、闭日。历史日仅有盘中回执时标为 `intraday_only`，安排补采。跨午夜的多页回执以最早一页判断是否全部在闭日后取得，不采用末页代替。
- SP 时间轴启用 `include_configuration=true` 时，单独固定 `keyword_configuration`，不并入日志覆盖率。按同店铺、账号、活动、组或明确的活动层级、同一对象 ID、词面和类型查已选取的 #53 快照。最新快照没有命中时不回查旧记录。
- `configuration_evidence` 只补充独立快照依据。唯一可信匹配时，返回 `matched`、匹配类型、状态、观测时间、相对操作的先后和来源坐标。其他状态只返回原因。不得覆盖操作日志的 `negative_match_type`。后续快照也不能证明过去的匹配类型。
- SP 的 `cross_source_candidate` 仅标出可能属于同一次操作的另一条来源，保留两边的原始字段和时间。参见[跨来源候选](v6_log_pairs.md)。

## 展示与统计

- `metrics` 含 `impressions`、`clicks`、`cost`、`cpc` 和选定归因期下的 `orders`、`sales`、`units`、`same_*`、`acos`、`roas`。金额和比率用十进制文本。先按组或词合计，再计算 ACOS、ROAS、实际 CPC。ACOS 原始值为比率，`display.acos` 是百分数，`display.roas` 是倍数，均已按两位小数显示。组和词缺少全店商品销售分母，`tacos` 留空。实际 CPC 不代表配置出价。
- `metrics.windows` 以 `1`、`7`、`14`、`30` 为键。仅使用明确的归因字段。未提供的一天广告位销售和订单留空。分母为零或缺值不补零。词来源缺失时，相关汇总的 `metrics` 留空，`observed_metrics` 只展示已取得来源的小计，并标明缺口。
- 操作 `occurred_at` 为带时区偏移的美西时间。分时调整需有来源证据，预算、广告位或开关缺少已知时点就不推断。日志未说明否词匹配方式时，`negative_match_type` 和 `negative_details.match_type` 保持空值。当前配置、其他目标的匹配方式和当前预算不能回填历史。

## 品牌推广和展示型推广

同一路由使用 `ad_type=SB` 或 `ad_type=SD`。这部分按已核验原始回执在 PostgreSQL 内只读查询，不回填 SP 表。每个日期及请求变体独立选批，检查原始分页、页内行序、广告账号、日期和业务键。计数及金额先核对数值格式，避免字符串被错误转换。

| 范围 | 广告组 | 广告位 | 搜索词 | 操作 |
| --- | --- | --- | --- | --- |
| SP | #6 推广商品汇总 | #4 | #10 关键词和投放 | #1 同户同日已投影事件 |
| SB 家族 | #13 | #12 独立保留广告位及创意类型 | #15 关键词和投放 | #1 已核实 `sbCampaigns` 属于活动操作 |
| SD | #20 | 缺少可验证的日广告位报表 | `status=unsupported`，#24 是匹配对象 | #1 同户同日已核验原始日志 |

- #13 和 #15 的实证没有可核对的具体归因天数。因此品牌推广返回 `attribution=provider_default_unverified_days`，`metrics.provider_metrics` 单列原报表默认口径下的订单、销售额、ACOS、ROAS 等，`window_days=null`。指定 7 天时，明确的 7 天字段仍为空。#12 同样处理。品牌推广组和词报表未区分 SB 与 SBV，不能用当前活动配置补填历史创意分类。广告位若直接给出 `creative_type` 则照录。
- 展示型推广广告组使用 #20 明确归因字段。空回执不产生零销售额、零订单或零广告费，也不能证明字段已覆盖。
- `IN_BUDGET` 等状态变化按原字段和值展示，不能折算成预算金额变动。只使用来源具备时区依据的实际操作时间。缺少原始变更证据时不给出开关持续时长或默认否词匹配方式。

## 否词快照

`GET /api/v2/ads/negatives` 沿用公共参数，必填活动和广告组，可选 `include_campaign=true`、`search`、`page` 和 `page_size`。返回 `items` 的 `level`、`object_id`、`text`、`negative_type`、`match_type`、`state`、`batch_id`、`page_no`、`row_no` 和 `observed_at`。日期用于绑定发布版本，实际快照时间另见 `evidence.received_at` 和各行观测时间，不认定为该日生效历史。

SP 的 #53 同时支持常规 ODS 快照以及可选的 `v6.negative_coverage`、`v6.negative_snapshot` 只读视图。先选整店或本活动适用的最新完整、空快照，再查该组，避免新快照已移除对象时旧行重新出现。同级同刻冲突直接返回缺口。每个投放类型独立选择。只查询接收、核验时间都未穿越版本的已封存数据，在线接口不解压原始页。SB 使用 #58 和 #59，SD 使用 #64。

## 归档覆盖和建议采集计划

`GET /api/v2/ads/archive-plan` 必填日期、广告账号和可选广告类型。可传活动及广告组，以限定配置快照和分时操作条数。批次覆盖仍按全账号和各广告类型分别核对。返回只读建议，不写任务队列，不调用上游。

- `evidence` 列出逐日逐请求回执。除了前述业务报表，还核对 SP #3、#5、#7–9，SB #11、#14、#16–17，SD #19、#21–24 的原始归档。额外来源仅核验原始回执、同店日期、身份和原行去重，不与组报表相加。日范围覆盖不等价于全广告 API 目录的权限覆盖。
- `items` 对缺失回执建议 `collect`，对空回执建议 `verify_on_active_day`，对冲突建议 `inspect_receipts`，对完整原包缺少投影建议 `project_verified_batch`。任务标识取自同一只读 Job 合同，不能视为已发起采集。
- `configuration` 单列活动、组、否词快照的范围和完整性，`strategy_snapshot` 仅返回确实匹配的活动或组配置。快照中的预算、广告位调整、竞价策略和默认出价均以实际观测时间为准。
- `rules.daypart_occurrences` 按日期和操作对象统计 `TimingTactics` 原始记录，同一操作变更多个字段仍计一次。`rules.automatic_rule_log` 是账号级 #2 的采集证据。不能将自动规则日志等同分时计划定义。未核实计划定义读取接口前，`rules.schedule` 一律留空。
