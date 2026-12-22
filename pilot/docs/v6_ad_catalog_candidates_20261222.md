# 领星广告目录补查记录

2026 年 12 月 22 日，GOTONOVO-US 美国站。对应字段合同 `lx-ads/3.0.0` 中 11 个目录项。

**使用边界**　11 项均已找到两份公开资料记载的候选路径。下表接口名链接至公开文档副本，路径链接至轻易云的接口资料。它们均为第三方资料。未取得这些接口的官方完整参数页和本账号的成功回包。用公开文档地址直接核对 18、25、28 号时返回 HTTP 401，这仅说明文档读取受限。不能据此认定接口未授权。没有修改现行接口合同、采集白名单和定时任务。

| 编号 | 公开副本 | 轻易云记载的候选 POST 路径 | 业务核验重点 |
|---:|---|---|---|
| 18 | [SB关键词-广告位报告](https://github.com/lpj2026/one2/blob/main/领星接口API文档/新广告/报告/SB关键词-广告位报告.md) | [`/pb/openapi/newad/listHsaKeywordPlacementReport`](https://www.qeasy.cloud/en/api/e16e60e1-3861-59a8-9a27-8f428fce9b51) | 按关键词与广告位核对，游标与偏移分页分开处理 |
| 25 | [SP广告活动小时数据](https://github.com/lpj2026/one2/blob/main/领星接口API文档/新广告/报告/SP广告活动小时数据.md) | [`/pb/openapi/newad/spCampaignHourData`](https://www.qliang.cloud/api/f4f10b6f-5f20-5dd5-b9b7-7eb738cb2e8e) | 活动和小时，核对点击、花费和归因金额 |
| 28 | [SP广告小时数据](https://github.com/lpj2026/one2/blob/main/领星接口API文档/新广告/报告/SP广告小时数据.md) | [`/pb/openapi/newad/spAdvertiseHourData`](https://qliang.cloud/api/c3ac703c-1703-5fc2-8e71-61593641b159) | 广告或广告加投放两个维度分别取数，不叠加 |
| 30 | [SB广告活动小时数据](https://github.com/lpj2026/one2/blob/main/领星接口API文档/新广告/报告/SB广告活动小时数据.md) | [`/pb/openapi/newad/sbCampaignHourData`](https://qliang.cloud/en/api/1975a7f5-4556-5942-9a54-cfc6b867e574) | 按活动和小时，不能直接拆分到商品 |
| 31 | [SB广告组小时数据](https://github.com/lpj2026/one2/blob/main/领星接口API文档/新广告/报告/SB广告组小时数据.md) | [`/pb/openapi/newad/sbAdGroupHourData`](https://qliang.cloud/en/api/271e0051-4386-57a5-88a0-bcc5200fb024) | 核对组与活动的关联 |
| 32 | [SB投放小时数据](https://github.com/lpj2026/one2/blob/main/领星接口API文档/新广告/报告/SB投放小时数据.md) | [`/pb/openapi/newad/sbTargetHourData`](https://qliang.cloud/en/api/63fc74f6-27cd-59b2-89ff-503d5d0b7a3c) | 投放维度，复核投放标识与组 |
| 33 | [SB广告位小时数据](https://github.com/lpj2026/one2/blob/main/领星接口API文档/新广告/报告/SB广告位小时数据.md) | [`/pb/openapi/newad/sbAdPlacementHourData`](https://qliang.cloud/en/api/ced16bcf-676c-501a-9faa-998b26f6ec76) | 按广告位和小时对照，不能与活动总额相加 |
| 35 | [SD广告组小时数据](https://github.com/lpj2026/one2/blob/main/领星接口API文档/新广告/报告/SD广告组小时数据.md) | [`/pb/openapi/newad/sdAdGroupHourData`](https://qliang.cloud/api/5f546daf-d57f-5227-98af-48ac8157014a) | 按组和小时保留，核对活动及账号 |
| 36 | [SD广告小时数据](https://github.com/lpj2026/one2/blob/main/领星接口API文档/新广告/报告/SD广告小时数据.md) | [`/pb/openapi/newad/sdAdvertiseHourData`](https://www.qeasy.cloud/en/api/8d07f153-bf34-594a-91a1-0d22eaa43612) | 广告维度或广告加投放，缺少 ASIN 时不归给某一款 |
| 37 | [SD投放小时数据](https://github.com/lpj2026/one2/blob/main/领星接口API文档/新广告/报告/SD投放小时数据.md) | [`/pb/openapi/newad/sdTargetHourData`](https://qliang.cloud/api/698062c9-405d-5080-9d0e-9bc34a98e8ab) | 投放或广告加投放维度，不从空目标推算归属 |
| 65 | [查询广告账号列表](https://github.com/lpj2026/one2/blob/main/领星接口API文档/新广告/基础数据/查询广告账号列表.md) | [`/basicOpen/baseData/account/list`](https://www.qliang.cloud/en/api/fe9ace54-491a-563a-aa25-59420138232c) | 无单店筛选依据，试点保持关闭，不新增多店权限要求 |

## 接入前要区分的口径

- **9 项小时报表**　25、28、30、31、32、33、35、36、37。两份资料均提到按日期和活动请求，查询范围为近 60 天。公开副本只列单个 `campaign_id`，轻易云又列出最多 50 个的 `campaign_ids`。资料不能证明二者是互斥、替代还是同时传入。按实际文档和回包确认，不沿用相邻接口的请求约定。小时的原始值、所属日期、时区偏移需分别核对，夏令时回拨不能猜顺序。
- **聚合维度**　28、36 号出现 `ad` 与 `both_ad_target`，32 号出现 `target`，37 号出现 `target` 与 `both_ad_target`。相同活动下广告和投放数据会重叠。核验时保留维度，整店金额不能重复相加。
- **18 号关键词广告位**　账号、日期、广告类型与投放类型要按现有美国站绑定。公开副本中广告类型列为 `ALL`，投放类型列为 `keyword`。轻易云还记录 `next_token` 游标。核实分页终止条件和去重键后再计算金额。
- **65 号广告账号**　候选资料中按 `type` 获取列表，包含不同账号类型，未证明能仅返回指定单店。沿用测试服已有的 GOTONOVO-US 绑定，无需亚马逊店铺列表权限。
- **实际投放与规则**　[领星的分时策略说明](https://www.lingxing.com/help/article/timingTactics-1)区分模板基准、时间格、调整与回调。[活动策略页](https://www.lingxing.com/help/article/Strategy)还能按对象查看策略和执行记录。小时报表提供表现数据，不能反推完整的分时模板或实际执行结果。

后续接入时，先对正式文档或已授权回包核准账号、活动、页数、日期和实际字段类型。只使用一个已核实的广告活动、允许的近期日期和既定出口。历史原件与新合同分版本保留，不能重写 V3 的证据摘要。候选接口目前不进入已采集数。
