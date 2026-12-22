# 领星广告 66 项只读接口复核

复核日为 2026-12-14。字段依据是 [V3 字段合同](lx_contract_v3.json) 和 [采集允许列表](../lx_collect_routes.py)。覆盖依据是验收归档 `verified/m1-coverage.json`，统计至美西 2026-12-13 19:14:37，业务日从 11 月 30 日至 12 月 13 日。另核对了 `intake-01` 至 `intake-08` 的清单状态。只使用公开文档索引与既有脱敏记录，未向领星发送业务请求。直接打开官方页面时本次环境返回 HTTP 401，这只能说明文档正文未能实时读取，不能据此判断业务 API 权限。

| V3 证据 | 数量 | 结论 |
| --- | ---: | --- |
| 已有业务行 | 39 | 能核实出现过的字段。该版 PG 矩阵中 38 项至少有一段非空且分页闭合的范围。另 1 项为 #53，见下文。 |
| 仅成功空回执 | 13 | 已有路径且所测范围返回成功。业务字段、非空分页和其他账号仍待验证。 |
| 有文档但无成功业务回执 | 3 | #38、#39、#66。分别需要确认部门范围及路径、DSP 身份、周报文件获取权限及就绪状态。 |
| 仅目录或旁证，路径缺失 | 11 | #18、#25、#28、#30–33、#35–37、#65。V3 的路径保留为空，无新增可直接启用的接口。 |

66 项合同在该版矩阵中均与 PG 合同匹配，`full_coverage` 为真的项数为 0。合同匹配、一次采样和全期间验收是三个独立判断。下文所列动作是下一轮核验建议，均未在本次复核中执行。

## 11 项路径空缺

[领星开放平台广告目录](https://apidoc.lingxing.com/)列出了以下条目。表中的“旁证”来自更新日志或其他已公开接口的文字说明，没有取得该项独立的请求地址和完整参数表。每一项在 M1 台账中均有 4 条 `catalog_only` 记录，属于调度跳过。不能按相邻接口名称拼接路径，也不能把跳过记为拒绝授权。

| ID | 官方条目与依据 | 证据强度 | 仍缺的关键证据与最低核验动作 |
| ---: | --- | --- | --- |
| 18 | [SB 关键词广告位报告](https://apidoc.lingxing.com/) · [更新日志](https://apidoc.lingxing.com/api-docs/ApiUpdateLog/) | 目录和分页旁证 | 日志列明请求和响应都新增 `next_token`。取得独立接口文档后，选有关键词和广告位的业务日，核实词、广告位、日期组合及游标终止条件。不要用 #12 活动级报表代替。 |
| 25 | [SP 广告活动小时数据](https://apidoc.lingxing.com/) | 目录，另有小时范围旁证 | 缺活动级小时请求合同。取有投放活动的一天，逐小时核对来源时区和 #3 日花费。 |
| 28 | [SP 广告小时数据](https://apidoc.lingxing.com/) | 目录，另有小时范围旁证 | 缺广告 ID 粒度和商品关联方式。选择同一组内两条广告，核对各自小时记录与 #6 日报告。 |
| 30 | [SB 广告活动小时数据](https://apidoc.lingxing.com/) | 目录，另有小时范围旁证 | 缺活动标识、视频分类和归因口径。取一个活跃活动核对 #11 的同日花费，未知归因天数保留为空。 |
| 31 | [SB 广告组小时数据](https://apidoc.lingxing.com/) | 目录，另有小时范围旁证 | 缺组级请求与小时边界。核实同一活动下不同广告组的归属和 #13 的日合计。 |
| 32 | [SB 投放小时数据](https://apidoc.lingxing.com/) | 目录，另有小时范围旁证 | 缺投放类型和聚合选项。选有关键词和商品定位的组，分别核实目标身份、小时和 #14 同口径行。 |
| 33 | [SB 广告位小时数据](https://apidoc.lingxing.com/) | 目录，另有小时范围旁证 | 缺广告位编码、创意类型与时间粒度。挑多广告位活动，按活动及广告位与 #12 分别比较。 |
| 35 | [SD 广告组小时数据](https://apidoc.lingxing.com/) | 目录，另有小时范围旁证 | 缺组、活动及策略字段。先找到有 SD 投放的业务日，再和 #20 核实组级小时合计。 |
| 36 | [SD 广告小时数据](https://apidoc.lingxing.com/) | 目录，另有小时范围旁证 | 缺广告级请求和推广商品关联。核对同组多广告的小时唯一性及 #21 日报告。 |
| 37 | [SD 投放小时数据](https://apidoc.lingxing.com/) | 目录，另有小时范围旁证 | 缺目标类型、目标 ID 和小时字段。选实际投放目标与 #22 核对。#24 的匹配对象不能替代投放。 |
| 65 | [查询广告账号列表](https://apidoc.lingxing.com/) · [历史日志](https://apidoc.lingxing.com/api-docs/ApiUpdateLog_History/) · [DSP 订单引用](https://apidoc.lingxing.com/api-docs/newAd/report/dspReportOrderList/) | 目录和两个字段旁证 | 2025-04-03 的更新记录提到 `data.sid`，#39 提到来源为该列表的 `profile_id`。需要正式路径、授权边界、账号类型和完整分页，核实店铺到多个广告账号的映射。优先核此项。 |

[历史更新日志](https://apidoc.lingxing.com/api-docs/ApiUpdateLog_History/)在 2025-05-08 记录了 SP、SB、SD 小时数据当时可查近 60 天。该信息适合安排首轮采样，不能推定今天每个端点的保留期、参数或权限。已知 [#26 SP 广告位](https://apidoc.lingxing.com/api-docs/newAd/report/spAdPlacementHourData/)、[#27 SP 广告组](https://apidoc.lingxing.com/api-docs/newAd/report/spAdGroupHourData/)和 [#29 SP 投放](https://apidoc.lingxing.com/new/api-docs/newAd/report/spTargetHourData/)有样本，只能支持各自粒度。对照小时与日报前，先确认来源时区与同币种同归因范围，保留原小时、日期和 UTC 偏移，核查美西夏令时切换日的重复或缺失小时。

## 3 项有路径但未核实成功回执

| ID | 官方依据 | 证据强度及本地记录 | 最低核验动作 |
| ---: | --- | --- | --- |
| 38 | [DSP 广告主列表文档甲](https://apidoc.lingxing.com/new/api-docs/newAd/report/dspAdvertiserList/) · [文档乙](https://apidoc.lingxing.com/api-docs/newAd/report/dspAdvertiserList/) | 两份官方文档路径冲突。4 次 `department_scope_required`，没有实际请求回执。 | 先由领星或当前应用已授权的接口清单确认适用路径和版本，确认部门级读取范围后再采样。验证页码起点、连续页广告主 ID、报告总数与账号归属。 |
| 39 | [DSP 订单报告](https://apidoc.lingxing.com/api-docs/newAd/report/dspReportOrderList/) | 独立文档。4 次 `dsp_advertiser_required`，属于本地缺少对象。 | 用确认归属的 DSP 广告主 ID 和一个有订单的业务日。核对广告主、订单、币种、日期和页尾。不借用普通 SP 账号。 |
| 66 | [ABA 周搜索词报告](https://apidoc.lingxing.com/new/api-docs/newAd/reportDownload/abaReport/) | 独立文档。两次 `rejected_provider_500`，成功响应页为 0。尚不能判断权限或文件状态。 | 选择近 45 天内已结算周的周日和准确国家代码。先核实周报可用、国家权限及日期，再用一周做最小复采。若仍失败，按原请求追踪号向领星定位。 |

### 可交付给后续合同评审的字段线索

- **#38 存在冲突。** [文档甲](https://apidoc.lingxing.com/new/api-docs/newAd/report/dspAdvertiserList/)给出 `/newad/dspAdvertiserList`，与当前 V3 一致。[文档乙](https://apidoc.lingxing.com/api-docs/newAd/report/dspAdvertiserList/)给出 `/pb/openapi/newad/dspAdvertiserList`。两者都列出 HTTPS POST、令牌桶容量 10、`offset` 默认 0 按页码使用、`length` 默认 15。不能凭页面抓取先后判定哪条对本应用生效，禁止自动轮试。数据对象中 `advertiserId` 和 `status` 为整数，`accountId`、`currency`、`countryCode`、`name`、`timezone`、`region`、`advertiserCountry` 为字符串。`status` 的业务枚举未核实。文档甲中的 `nextToken` 属于响应外层，固定为空，不能当作第十个广告主业务字段或翻页依据。
- **#39 支持两种 DSP 身份。** [官方请求合同](https://apidoc.lingxing.com/api-docs/newAd/report/dspReportOrderList/)为 `/basicOpen/dspReport/order/list`。可用字符串形式的 DSP `profile_id` 或整数 `dsp_advertiser_id`，同时给出时后者优先。日期为双闭区间，最长 90 天。现有采集器只接受已核实的广告主 ID，且按该 ID 校验返回行。以后若增加 DSP 账号路径，需先核实该账号覆盖哪些广告主，另建查询范围和逐行授权校验。
- **#66 只有下载描述信息。** [官方请求合同](https://apidoc.lingxing.com/new/api-docs/newAd/reportDownload/abaReport/)为 `/pb/openapi/newad/abaReport`，请求字段为 `country`、`data_start_time`。采用正文的周日规则，示例日期与规则不一致。响应对象的 `url`、`country`、`report_period`、`data_start_time` 都是字符串。确认周期为 WEEK 后仍需另验 ZIP 内容、列名、行数和周范围。下载地址仅存私有证据，不进入公开日志。

## 13 项只有空回执

下表的证据强度均为“独立文档和指定范围的成功空回执”。日期为上述 PG 覆盖矩阵中的美西日期。只需先补一个有明确业务记录的最小范围，再决定是否扩大采集。样本为空不能当成零销售、零调整或账号缺权。

| ID | 官方文档 | 已见空回执 | 首次非空核验 |
| ---: | --- | --- | --- |
| 2 | [自动规则执行日志](https://apidoc.lingxing.com/api-docs/newAd/AutoRuleLogs/) | 12-12 | 选后台已知自动规则执行日，核对规则标识、目标、动作前后值与执行结果。执行日志不能还原未触发的完整排期。 |
| 19 | [SD 广告活动](https://apidoc.lingxing.com/api-docs/newAd/report/sdCampaignReports/) | 12-06、12-12 | 取确认有消耗的活动日，核对活动、币种、归因窗。 |
| 20 | [SD 广告组](https://apidoc.lingxing.com/api-docs/newAd/report/sdAdGroupReports/) | 12-06、12-12 | 核对活动到组的归属和同日合计。 |
| 21 | [SD 广告商品](https://apidoc.lingxing.com/new/api-docs/newAd/report/sdProductAdReports/) | 12-06、12-12 | 对照组、广告及商品标识，防止多 SKU 重计。 |
| 22 | [SD 商品定位](https://apidoc.lingxing.com/new/api-docs/newAd/report/sdTargetReports/) | 12-12 | 取有点击的目标并核对定位类型、账户和归因。 |
| 23 | [SD 已购买商品](https://apidoc.lingxing.com/api-docs/newAd/report/sdAsinReports/) | 12-12 | 找到有归因订单日期，区分推广商品与购买商品。 |
| 24 | [SD 匹配目标](https://apidoc.lingxing.com/new/api-docs/newAd/report/sdMatchTargetReports/) | 12-12 | 核对匹配目标层级。没有客户原词证据时不展示为原词。 |
| 34 | [SD 活动小时数据](https://apidoc.lingxing.com/api-docs/newAd/report/sdCampaignHourData/) | 12-12 | 指定有消耗活动，核对小时边界与 #19 同日消耗。 |
| 42 | [SP 受众](https://apidoc.lingxing.com/new/api-docs/newAd/report/spAudienceReports/) | 12-12 | 初次出现供应方 102，后有成功空回执。选存在受众曝光的 SP 活动复核。 |
| 43 | [SB 受众](https://apidoc.lingxing.com/new/api-docs/newAd/report/hsaAudienceReports/) | 12-12 | 同样先有 102 后有空回执。核对 SB 受众和活动范围。 |
| 44 | [ABA 热门搜索词](https://apidoc.lingxing.com/api-docs/MultiPlatform/AsinRankReportData/) | 12-12 | 选后台有报告的国家和日期，核对周期与排名字段。 |
| 59 | [SB 否定商品](https://apidoc.lingxing.com/new/api-docs/newAd/baseData/hsaNegativeTargets/) | 12-13 | 对有否定目标的广告组核对目标 ID、表达式和快照时点。 |
| 64 | [SD 否定商品](https://apidoc.lingxing.com/new/api-docs/newAd/baseData/sdNegativeTargets/) | 12-13 | 对有否定目标的广告组单独核对层级及状态，不能从 SB 或历史操作补写当前配置。 |

## 已有样本仍需保持的边界

V3 的 39 个已有样本项为 #1、#3–17、#26–27、#29、#40–41、#45–58、#60–63。其中 [#53 SP 否定投放](https://apidoc.lingxing.com/new/api-docs/newAd/baseData/spNegativeTargetsOrKeywords/) 在上述矩阵中有 4 个部分批次和 2 个已采集批次，按关键词、商品投放分开核对后，没有满足整个要求范围的闭合期。后续分片或批量存档需按各自的覆盖回执另行验收。其余项也需要逐账号、日期、对象与查询变体确认。不以单页、单次成功或跨批合计代替全量核验。

建议先确认 #65 的授权账号范围，再核对 #38、#39 的 DSP 身份是否适用于本店。同时索取 #18 和 9 项小时接口的正式独立合同。取得资料后按新版本保留来源、请求参数、字段类型、时区、原包与分页摘要，做 PG 回读和同口径对账后再用于发布。
