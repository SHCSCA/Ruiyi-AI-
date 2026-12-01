# 单店试点指标与算法

试点以领星同一报表、店铺、站点、币种、业务日期和广告归因口径为基准。领星 MCP 用于当前样本验证，正式批量数据接入须等领星 OpenAPI 应用授权及试点 `sid` 到位。技术和运营直接用领星报表对账，按用户确认的试点方案执行。

## 日报已实现的口径

领星的广告推广商品查询按广告 `profile_id` 与报表日期筛选。系统传入美国站太平洋时间 `America/Los_Angeles` 的业务日期。上游返回日期时，与请求和 CSV 的业务日核对。项目店铺标识、广告 `profile_id` 与 ERP 店铺 `sid` 各自记录。单店原始明细的唯一键为店铺、业务日、广告类型、活动 ID、广告组 ID、推广子 ASIN。上游汇总行单独用作对照，直接导入明细会使结果重复累计。

| 指标 | 领星返回字段 | 试点计算与展示 |
| --- | --- | --- |
| 曝光量 | `impressions` | 合计使用明细曝光数求和。 |
| 点击量 | `clicks` | 合计使用明细点击数求和。 |
| 广告花费 | `spends` | 映射为日报的 `spend`。美国站试点统一用美元，保存及导出保留 4 位小数，页面金额显示 2 位。 |
| 归因广告销售额 | `sales` | 映射为 `ad_sales`，按相同归因口径汇总，与站点总销售额分列。 |
| 广告订单数 | `orders` | 映射为 `ad_orders`。已确认无单存 0，字段未返回存空值。若汇总包含缺订单数的明细，汇总订单数及 CVR 显示待补充。 |
| 广告销量件数 | `ad_units` | 汇总广告归因的售出件数。一次订单购买多件时，分别保存实际订单数与实际件数。 |
| ACOS | `spends`、`sales` | 广告花费 ÷ 归因广告销售额 × 100%。当日合计使用花费总额 ÷ 归因广告销售总额。 |
| 广告 CVR | `orders`、`clicks` | 广告订单数 ÷ 点击数 × 100%。当日合计使用总订单数 ÷ 总点击数。 |

比例以原始精度先汇总再计算，末尾四舍五入。分母为 0 或相关字段缺失时显示待补充。相同业务键重传时覆盖更新，完全相同的记录计为未变更。

公式来源为领星的广告指标定义。5 条 MCP 推广商品明细的 ACOS 和 CVR 逐条重算均与领星返回值一致，其中 2 条的广告订单数和销量件数不同。[领星新版产品表现指标说明](https://www.lingxing.com/help/article/productExpressionNew)

OpenAPI 的 SP 推广商品报表分别返回 `cost`、`orders`、`units`、`sales`。一日探针按这四个基础字段生成试点日报，另记录 `orders_7d`、`units_7d`、`sales_7d` 的非空覆盖行数。正式回刷以真实响应核对所选归因窗口，直接成交数据使用另列的 `same_orders`、`same_units`、`same_sales`。[领星 SP 广告商品报表字段](https://apidoc.lingxing.com/new/api-docs/newAd/report/spProductAdReports/)

## 计划接入的运营指标

| 指标 | 计算公式与范围 | 验证要求 |
| --- | --- | --- |
| CTR | 点击量 ÷ 曝光量 × 100% | 使用同一广告归因范围的明细。 |
| CPC | 广告花费 ÷ 点击量 | 金额为报表币种。 |
| ROAS | 归因广告销售额 ÷ 广告花费 | 以倍数展示，例如 3.00 表示 3 倍。 |
| CPO | 广告花费 ÷ 广告订单数 | 分母取 `orders`。 |
| 广告客单价 | 归因广告销售额 ÷ 广告订单数 | 按订单统计，对照领星广告笔单价显示。 |
| 子体直接 ACOS | 该子体广告花费 ÷ 该子体直接成交广告销售额 × 100% | SP/SD 使用 `same_sales`。存在 SB/SBV 活动的日期，使用领星同口径核实的子体分摊字段 `direct_ad_sales`。任一天的任一适用来源缺该字段时，该子体的直接成交及直接 ACOS 留空。 |
| 父体汇总 ACOS | 有效子体花费之和 ÷ 相同子体的归因广告销售额之和 × 100% | 使用当日父子体映射并核对缺失、重复归属及共享广告分摊。 |
| TACOS | 广告花费合计 ÷ 全部销售额合计 × 100% | 总销售额取领星产品表现或已确认的业务报表，同店、同日、同币种。 |
| ACoAS | 广告花费 ÷ 净销售额 × 100% | 净销售额取同一领星报表口径，独立展示。 |
| FBA 可售天数 | 按 V5 规则计算 `floor(FBA 可售量 × 30 ÷ 近 30 个美西业务日的销量件数)` | 试点可生成子体和父体核验报告。销量或可售量不完整时留空，真实店铺的同口径对账待 OpenAPI 授权。 |

父子体页读取有指纹凭据的 30 天日明细。父体统筹 ACOS、TACOS 和广告客单价都先汇总子体的分子与分母，再计算比例。比例和客单价保留两位小数，分母为零或无法确认时留空。直接成交销售额与全部归因销售额分列。当天以前最近 3 个美西业务日若落入报表区间，在页面标为归因待稳定。 [领星 SP 商品报表](https://apidoc.lingxing.com/new/api-docs/newAd/report/spProductAdReports/) · [领星 SD 商品报表](https://apidoc.lingxing.com/new/api-docs/newAd/report/sdProductAdReports/)

产品表现和广告后台按各自报表粒度对账。领星产品表现对 SP、SD 与 SB、SBV 使用相应来源。SB、SBV 在商品维度优先按归因 ASIN 分摊，缺少归因 ASIN 时按创意 ASIN 分摊。对账记录须保存报表名称、日期范围、币种、筛选和分摊口径。[领星新版产品表现数据来源](https://www.lingxing.com/help/article/productExpressionNew) · [领星 SP 广告报表说明](https://www.lingxing.com/help/article/spadvertising)

## 广告活动与预算取证

| 指标或维度 | 来源与口径 |
| --- | --- |
| 活动日指标 | SP、SD 分别用活动日报，在同一广告账号、活动、业务日读取曝光、点击、花费、归因销售额、订单数和销量件数。基础字段和 SP 的 7 天、SD 的 14 天归因字段分开记录。字段覆盖率为对应字段非空明细数 ÷ 报表明细数。空报表的覆盖率留空。 |
| 当前活动预算 | SP 取设置的 `daily_budget`。SD、SB 记录 `budget` 与 `budget_type`，类型为 `daily` 时填入日预算，其他类型保留原预算及其类型。每次记录查询起止时间。 |
| 历史预算消耗率 | 定义为同一业务日的活动花费 ÷ 该日有来源可核实的日预算 × 100%。日预算为零或缺少历史证据时留空。已有取证提供当前快照，历史预算来源仍待核验。 |
| SB 与 SBV 创意分类 | 按 `profile_id`、`campaign_id`、`ad_group_id`、`ad_creative_id` 连接创意日报和配置。配置的 `creative.type` 为 `VIDEO` 时归入 SBV，为 `PRODUCT_COLLECTION` 时归入 SB。其他类型和匹配失败分开计数。活动级预算、创意级指标与购买 ASIN 的归因证据各自保留，子体分摊继续按领星商品表现核对。 |

[SP 活动预算](https://apidoc.lingxing.com/new/api-docs/newAd/baseData/spCampaigns/) · [SD 活动预算](https://apidoc.lingxing.com/new/api-docs/newAd/baseData/sdCampaigns/) · [SB 活动预算](https://apidoc.lingxing.com/new/api-docs/newAd/baseData/hsaCampaigns/) · [领星关于 SB 创意分类的说明](https://apidoc.lingxing.com/new/api-docs/newAd/report/hsaCampaignPlacementReports/)

## 产品表现流量与今日小时证据

| 指标 | 领星字段与验证口径 |
| --- | --- |
| 日销售、订单、销量 | 单店子 ASIN 的产品表现取 `amount`、`order_items`、`volume`。B2B 和促销分项单独保留，取消订单、站外促销与统计报表的实际差异待按真实明细核验。 |
| Sessions 与 PV | 总会话量和总浏览量分别取 `sessions_total`、`page_views_total`。父 ASIN 流量是领星单独取得的业务数据，父体页面需要独立核对。 |
| 销量转化率 | `volume ÷ sessions_total × 100%`，保留 4 位百分比小数，同存领星 `volume_cvr` 原值。分母为零或字段缺失时留空。 |
| TACOS 与自然订单 | `spend ÷ amount × 100%`。自然订单按领星的总订单减广告订单计算，自然订单占比再除以总订单并乘 100%。分母为零、输入缺失，或广告订单超过总订单时，相应比率留空。 |
| SB 与 SBV 商品分摊 | 采集 `shared_ads_sb_cost`、`shared_ads_sbv_cost` 和相应的销售额字段作为同店同日分摊证据。子 ASIN 的 SB/SBV 订单数和销量件数仍需按领星同口径基准核验。 |
| 今日实际更新 | ASIN360 小时销售保留订单、销量和金额，SP 小时样本记录已核实活动下的曝光、点击、花费、订单与件数。观察间隔为本次结束时点减上次结束时点，变动表示这段时间内看到了新值，最近有活动的小时仅用于查看记录分布。上游实际延迟等真实账号采样验证。 |

[领星产品表现字段](https://apidoc.lingxing.com/new/api-docs/Statistics/AsinListNew/) · [领星流量来源与转化率](https://www.lingxing.com/help/article/productExpressionNew) · [领星 SP 小时数据](https://apidoc.lingxing.com/new/api-docs/newAd/report/spTargetHourData/)

## 利润沿用领星报表

一期以领星对应报表返回的毛利润和毛利率为准。订单利润基于下单口径，结算利润按账号在领星选择的结算时间、含预结算或发货时间计算。两类利润各自保留数据日期、币种和报表来源。

- **毛利润**使用领星账号生效的毛利润公式。接入时记录收入、退款、广告费、平台费、履约费、商品成本及其他费用中实际启用的项目，并保留费用在来源报表中的正负号。领星支持配置公式和费用分摊，账号实际设置以接口或后台显示为准。
- **毛利率**以领星报表返回结果为准。领星帮助文档说明其分母随账号配置的平台收入项而变，可记录为毛利润 ÷ 已启用平台收入项合计 × 100%，并保留账号实际采用的分母清单。
- **广告费分摊**记录所选报表的广告费来源、分摊方法和核算时间。产品表现的广告归因与结算利润的实际费用来自不同报表，两套数据各自对应来源口径。
- **退货率**在领星新版利润报表按可售退货件数与不可售退货件数的合计，除以 FBA、FBM 与多渠道售出件数的合计。账户专用字段与公式设置待真实报表回读后标注。V5 原型的退货预提与贡献利润属于估算口径，若后续启用会作为独立指标列出。

父子体核验页显示结算报表的 `grossProfit`。子体金额取已核验的结算行毛利润之和，包含领星保留的正负号。父体金额在全部子体可用时相加。页面标注结算区间和交易状态，销量与库存各用自身的日期口径。库存快照归属或金额核对未通过时，结算毛利润待核验。 [领星新版 MSKU 利润报表](https://apidoc.lingxing.com/new/api-docs/Finance/bdMSKU/)

当前 MCP 账号的利润报表配置查询返回权限不足。账号实际启用的费用项目、各项分摊配置和计算时间口径仍待核验。

[领星利润报表及可配置公式](https://www.lingxing.com/help/article/ProfitStatementnew1) · [领星利润报表时间口径](https://www.lingxing.com/help/article/ProfitStatementnew) · [领星交易明细公式核对](https://www.lingxing.com/help/article/Formulacheck)

### 结算成本与90天实际退货

取证限定试点店铺、美国站、美元、结算日和同一交易状态。MSKU 由试点子体的 Listing 证据确认。利润报表按结算日、MSKU、子 ASIN 和延时状态校验唯一性。结算金额保持领星返回的精度和正负号。 [领星新版 MSKU 利润报表接口](https://apidoc.lingxing.com/new/api-docs/Finance/bdMSKU/)

| 指标 | 领星字段与算法 |
| --- | --- |
| 采购与头程成本 | 单件采购与头程取结算报表的期间均价 `cgUnitPrice` 与 `cgTransportUnitCosts`。总额取 `cgPriceTotal`、`cgTransportCostsTotal`，另保留采购和头程成本明细标记。领星帮助文档说明默认成本按相应数量乘产品采购价或目的国默认头程核算。当前取证展示报表均价。产品主档默认值、成本中心计价与账号实际配置须按同一报表进一步核验。 |
| 平台费和 FBA 发货费 | 分别保留 `platformFee`、`fbaDeliveryFee` 与多渠道 `mcFbaDeliveryFee`。 |
| 销售收入退款 | 使用有符号的 `totalSalesRefunds`，另保留 FBA/FBM 销售退款、费用退款 `totalFeeRefunds` 和退款件数 `refundsQuantity`。类目收入退款为底层记录同字段求和。 |
| 实际退货率 | 分子为 `fbaReturnsSaleableQuantity + fbaReturnsUnsaleableQuantity`，分母为 `fbaSalesQuantity + fbmSalesQuantity + mcFbaFulfillmentFeesQuantity`。跨日及跨 MSKU 先分别求和，再相除并乘 100%，最后保留 4 位百分比小数。零销量、缺字段或试点 MSKU 无返回时相应汇总率留空。 |
| 毛利润和毛利率 | 日明细保留 `grossProfit`、`grossProfitIncome`、`grossRate` 原值。完整记录的毛利润可汇总，汇总毛利率待核对领星账号实际采用的收入项。 |
| 可用性检查 | 子体缺同日可售库存、未取得任何可核实销量、销售记录的采购或头程均价缺失或非正数、相关费用缺失或领星利润缺字段时，标记 `profit_ready=false`。数值为 0 的已核实库存保留为 0。 |

[领星费用与退货口径](https://www.lingxing.com/help/article/ProfitStatementnew1) · [领星产品主档与默认头程字段](https://apidoc.lingxing.com/new/api-docs/Product/ProductDetails/) · [领星 FBA 成本计价流水](https://apidoc.lingxing.com/new/api-docs/Finance/CostStream/)

### 单品结算利润构成

所有金额以美元展示。对同店铺、同交易状态和结算日期范围内的子 ASIN，每个来源字段分别按已核定的 MSKU 日结算行求和，保留领星返回的正负号。任一应核验 MSKU 整段缺失时，子体分项留空。任一纳入的行缺字段时，该字段的合计留空，来源明确返回的零照常计入。结算区间随报告在页面单独显示。

| 页面指标 | 报表字段与算法 |
| --- | --- |
| 瀑布分组 | 平台收入取 `platformIncome`，平台支出取 `platformExpense`，商品成本取 `totalCost`，合计税费取 `grossProfitTax`。使用报表汇总字段，页面内的明细用于追溯。 |
| 毛利润 | 已通过库存、成本和结算覆盖校验后，对 `grossProfit` 求和。该字段沿用领星账号当期生效的利润公式。 |
| 口径差额 | `Σ grossProfit − (Σ platformIncome + Σ platformExpense + Σ totalCost + Σ grossProfitTax)`。四项齐全且毛利润通过校验时才计算。该差额只用于对齐展示，实际归属需用账号的费用和公式设置回读。 |
| 汇总毛利率 | `Σ grossProfit ÷ Σ grossProfitIncome × 100%`，四舍五入到两位小数。分母采用接口返回的毛利润收入，缺数据或分母为零时留空。账号实际勾选的收入项和汇总率仍需用同口径领星报表验证。 |
| 销售额与成本分项 | 结算销售额取 `totalSalesAmount`，采购取 `cgPriceTotal`，头程取 `cgTransportCostsTotal`，其他成本取 `cgOtherCostsTotal`。 |
| 费用与退款分项 | 平台费、FBA 发货费、多渠道履约费分别取 `platformFee`、`fbaDeliveryFee` 和 `mcFbaDeliveryFee`。销售收入退款和费用退款分别取 `totalSalesRefunds` 和 `totalFeeRefunds`。 |
| 结算广告费 | 取 `totalAdsCost` 的同范围有符号合计。领星账号的分摊配置决定该值的来源及其是否纳入毛利润；从广告归因模块查到的花费用于 ACOS 与 TACOS。页面毛利润直接呈现报表结果。 |

试点结算毛利润采用领星账号口径。页面另提供运营使用的预计退货预提。 [领星 MSKU 利润接口字段](https://apidoc.lingxing.com/new/api-docs/Finance/bdMSKU/) · [领星利润公式与广告费分摊](https://www.lingxing.com/help/article/ProfitStatementnew1)

### 退货预提与目标 ACOS

- 生效退货预提率优先取单品覆盖，其次取店铺规则的品类默认。首次保存店铺规则前，品类默认来自范围文件。0% 为有效覆盖。两个来源都缺失时，预计金额留空。
- 子体预计退货预提 = 已核验销量窗口的领星销售额 × 生效预提率 ÷ 100。结果四舍五入到四位美元小数。父体对各子体已四舍五入的金额求和，缺任一子体就显示待核验并标注缺项数量。项目的正式利润继续使用结算报表。
- 生效 ACOS 目标优先取单品设置，成熟期子体可继承店铺成熟期目标。使用当前销量窗口中未舍入的归因口径判断超标，即 `广告花费 × 100 > 广告归因销售额 × 生效目标 ACOS`。缺少目标或广告数据、归因销售额小于等于零时留空。任一子体超出自身目标时，父体可按 ACOS 预警筛选。变体角色用于运营识别。

### 运营阈值与预警

库存不足按 DOS 判断。低于高危线触发高危，等于高危线至低于预警线触发预警。完整 30 天确认无销量的子体不触发库存预警。父体在 DOS 覆盖完整时，采用有销量子体中最低的可售天数。

利润预警使用同一领星结算区间的未舍入毛利率，按 `Σ grossProfit × 100 < Σ grossProfitIncome × 毛利率底线` 判断。父体使用完整子体的金额合计。数据缺失或毛利率收入分母小于等于零时留空。利润底线只用于预警。

搜索词阈值采用同一店铺保存的规则。列表、ABA 补充和否词导出根据最新规则重新分类。未保存时，点击线 30、ABA 保护线 50,000、偶然出单上限 2、扩词 ACOS 上限 28%，库存预警 30 天和高危 20 天，最低结算毛利率 12%，成熟期目标 ACOS 35%。这些是 V5 初始规则，可在试点据实际情况调整。

### 每日待办

- 库存和 ACOS 使用已发布范围和当前规则，按子体生成。库存展示快照日期、可售与在途。ACOS 使用广告归因口径与该子体生效目标，并给出可用的父体统筹 ACOS。已核验子体可独立触发预警。
- 搜索词待办包括已导入记录中尚未标记、规则分类为无关或高点击无单、核心词保护、偶然出单或扩词机会的条目。缺有效 ABA 的高点击无单另计数。待办和待复核队列使用同一判定规则，完成标记后退出队列。读取待办仅使用已有有效 ABA 缓存。
- 搜索词覆盖以店铺业务日为单位。已校验并入库的领星 SP 关键词及商品投放日包计为已验证，含已确认空包。手工上传只增加已见数据天数。覆盖不足时，待办数量表示已导入数据中已识别的条目。

### 总览指标卡和趋势

| 指标 | 来源和计算 |
| --- | --- |
| 总订单与总销量件数 | 领星产品表现的 `order_items` 和 `volume`，分别汇总。成交日缺同店铺子体的字段时，保留缺值。 |
| 销售额 | 有取数凭据的广告对账明细中的领星总销售额。无该日对账明细时，使用成功取得的领星 ASIN 销售额日源。 |
| 广告花费与归因销售额 | 对账明细中的 `spend` 和 `ad_sales` 分别汇总，沿用已核验的 SP、SD 及 SB/SBV 归因和分摊。 |
| ACOS 和 TACOS | 先分别汇总花费与对应销售额，再计算 `Σ 花费 ÷ Σ 归因广告销售额 × 100%` 或 `Σ 花费 ÷ Σ 总销售额 × 100%`。分母为零、负数或缺失时留空。 |
| 预计退货预提 | 每个子体的日销售额 × 当前生效预提率，四舍五入到四位美元小数后按日及子体加总。时间对比沿用同一份当前规则。 |
| 领星结算毛利润 | 逐日汇总 `grossProfit`，使用同一交易状态，保留符号。仅在整个结算窗口、来源条数、子体覆盖及毛利润回算都已核验时，将无结算记录的日期计为零。 |

本期与紧邻的前一等长美西日期区间对比。环比变化率为 `(本期 − 前期) ÷ |前期| × 100%`，前期为零或缺值时留空。ACOS 与 TACOS 同时返回百分点变化。卡片要求所选子体和日期的基础字段齐全。趋势逐日显示可用值，缺值处断线。最近 3 个已结束的美西业务日按归因待回补标注。业务来源的采集时间随证据显示。

### 品类经营贡献

- 品类来自当前已核验的父子体映射。品类销售额占比为 `Σ 品类销售额 ÷ Σ 全部试点子体销售额 × 100%`，包含尚待归类的试点子体。分母需完整且大于零。其他金额按所选区间和品类汇总。真实零值显示为 0，未验证的输入留空。
- 品类 TACOS 按 `Σ 广告花费 ÷ Σ 品类销售额 × 100%` 算。预计退货预提沿用总览和当前规则。
- 品类毛利润取领星同交易状态下的 `Σ grossProfit`。毛利率依据领星当前配置的收入分母，使用 `Σ grossProfit ÷ Σ grossProfitIncome × 100%`，保留来源符号，分母缺失或为零时留空。预计退货预提作为运营估算单列。 [领星利润报表口径](https://www.lingxing.com/help/article/ProfitStatementnew1) · [领星 MSKU 字段](https://apidoc.lingxing.com/new/api-docs/Finance/bdMSKU/)

### 运营日报快照

日报采用店铺最新可用的已结束美西业务日。同一店铺内切换父体或品类时仍使用该业务日。总销售额、总订单和广告花费分别汇总同范围的领星日源。任何子体缺该字段时，该指标留空。慢于美西昨日时，页面同时显示实际日报日和待更新的昨日日期。

| 指标 | 计算 |
| --- | --- |
| 自然单占比 | 先按子 ASIN 从领星产品表现同一行计算 `order_items − ad_order_quantity`。合计自然订单 ÷ 合计总订单 × 100%。缺订单数或广告订单数大于总订单数时留空。 |
| 广告 CPC | `Σ 广告花费 ÷ Σ 广告点击`。点击、花费和广告订单沿用同一 SP、SD、SB/SBV 取数与分摊。SP/SD 日源点击未齐，或有 SB/SBV 点击但分摊未核验时，保留点击缺值。 |
| 广告 CVR | `Σ 广告订单数 ÷ Σ 广告点击 × 100%`。保留订单数与售出件数的区别。 |

前一日取日报日前一天。前 7 日对比取连续七个已结束美西日，金额与总订单数按日均值计算，比例与 CPC 按七天分子合计除以分母合计。缺任一基准日的必要字段时留空。点击或订单分母为零时留空。金额和总订单展示相对涨跌，百分比指标展示百分点变化。广告归因可能回补的日期在日报标为待稳定。

### 昨日重点异动

只用美西昨日及其前一日，逐子体判定。日报卡片可展示较早的最近可用日期，异动清单在昨日覆盖不全时会标出待核验范围。

| 异动 | 判定与取数 |
| --- | --- |
| 库存低于高危线 | 昨日 FBA 快照的 `DOS = floor(可售数量 ÷ 近 30 天日均销量件数)` 小于规则中心高危天数时触发，默认 20 天。已确认无销量视为覆盖且不触发。其他日期的库存快照、缺少销量或库存证据时待核验。当前矩阵提供一个库存日期，判断当日低于阈值。 |
| 广告花费突增 | 两日都有同范围广告花费且前一日大于零时，`(昨日花费 − 前一日花费) ÷ 前一日花费 × 100%` 严格超过 25% 触发。按未四舍五入的值比较，昨日异动附广告归因待稳定提示。 |
| 自然单占比波动 | 两日均用同一领星产品表现口径。各日 `自然单占比 = (总订单 − 广告订单) ÷ 总订单 × 100%`。总订单均大于零且两日占比差的绝对值达到 10 个百分点即触发。10 个百分点是当前试点默认值，V5 未指定数值。 |

## 一期对账

先对一个已结束的美西业务日核对字段、金额、订单与件数，再以确认的 3 个父体近 30 天数据验证销售额、广告花费、广告销售额、订单数、销量件数及 FBA 可售库存。单项误差目标 ≤1%，差异逐项注明来源和原因。基准为领星同口径报表。原始样本和对账凭证留在测试服务器的私有目录。

领星基准有逐日子体记录时，按子体和单日定位差异。有整段子体汇总时，先将试点的 30 个美西业务日按子体汇总，再与领星整段数据比较。两种基准均以相同的父体 6 项阈值判定，试点侧逐日数据须齐全。FBA 为一次快照的可售量，使用实际取数的起止时间核验领星基准库存时点。对账记录保留输入和原始报表指纹。

| 对账输入 | OpenAPI 取数口径 |
| --- | --- |
| 父体与子体 | Listing 的 `asin` 与 `parent_asin`，保留卖家 SKU。同一子 ASIN 可有多个 SKU，父体归属须一致。 |
| 日销售额 | ASIN 日销量统计 `asin_type=1, type=1` 的 `map_value`，校验 `sid`、美西业务日与 `USD`。总销量与总订单数分别取 `type=2`、`type=3`，各自保留。 |
| 广告费、广告归因销售、订单与件数 | SP、SD 商品报表保留 `cost`、`sales`、`orders`、`units`，另检查 SP 的 7 天字段和 SD 的 14 天字段覆盖。SB 活动费按活动保存，购买报表分别保留 `sales14d`、`orders14d`、`units_sold14d` 和购买 ASIN。SB 子体花费进入正式对账前需按领星商品表现完成分摊核对。 |
| FBA 可售库存 | FBA 库存明细的 `afn_fulfillable_quantity`。预留、计划入库、运输中和接收中保持独立列。共享仓 `sid=0` 暂列未归属。按相同库存采集时点对账。 |

### FBA 可售天数核验

销量取领星 ASIN 日销量统计 `type=2` 的 `map_value`，覆盖连续 30 个已结束美西业务日。日均销量为 30 天销量件数之和 ÷ 30，报告显示四位小数。DOS 以原始整数 `floor(可售量 × 30 ÷ 30 天销量件数)` 计算。完整 30 天确认零销量时，按 V5 记 `999`，供界面显示 `99+ 天`。父体使用已完整核验的各子体 DOS 最小值，任一子体 DOS 未知则父体留空。 [领星 ASIN 销量统计](https://apidoc.lingxing.com/new/api-docs/Statistics/AsinDailyLists/)

FBA 可售取 `afn_fulfillable_quantity`，预留取 `afn_reserved_quantity`。试点的已发货及接收中数量取 `afn_inbound_shipped_quantity + afn_inbound_receiving_quantity`，计划入库 `afn_inbound_working_quantity` 单列。库存按该次快照内经店铺归属核验的仓库与 SKU 汇总。非零或数量未知的共享库存使相关字段暂缺。领星销量分析的 FBA 库存周转天数采用可配置 FBA 库存及前 7 天日均销量。实际对账需对齐界面指标名、仓库口径与日期。 [领星 FBA 库存报表](https://apidoc.lingxing.com/new/api-docs/Warehouse/FBAStock_v2/) · [领星销量分析口径](https://www.lingxing.com/help/article/salesAnalysis)

## 西柚排名快照与 7 天变化

试点实测的 `get_asin_keywords_daily` 返回 `organic`、`advertising` 及排位相关字段。`get_asin_keyword_rank_trends` 按日期返回 `displayPositions`，每项带 `displayPosition`、`totalRank` 与 `pageRank`。自然位取 `or` 的绝对排名，广告位取 `sp`、`sb`、`sbv` 中最靠前的有效绝对排名。推荐位保留其独立含义。工具完整输入字段和实测结果分别保存在测试服务器的 `xydc_tools_schema.json` 和 `xiyou-rank-fields.json`。 [西柚 MCP 工具说明](https://platform.xydc.com/mcp)

试点快照记录 `marketplace`、`child_asin`、`keyword`、`rank_type`、`snapshot_date`、`observed_at` 和 `total_rank`。同一站点、子 ASIN、关键词、排名类型在同一个美西业务日取最新有效快照。自然位和广告位分别使用各自的总排名比较，页面内名次作为补充信息。

趋势结果返回 `rank`、`rank_date`、`baseline_rank`、`baseline_date`、`rank_delta_7d` 和缺失日期。在同一维度下取展示日和 7 个自然日前的有效快照，变化量为 `baseline_rank - rank`。正值表示上升，负值表示下降，0 表示持平。任一日期缺少有效排名时，变化量置空并标记日期。测试服务器使用私有试点库，关键词与排名查询接入 Redis 与 PostgreSQL 两层缓存。

单品明细的展示日取已发布销量窗口的期末美西业务日。只展示确认绑定到该子 ASIN 的最多 5 个词。自然位和广告位分别显示绝对排名、可用的页内名次与 7 天变化。ABA 排名和周搜索量只读有效缓存，报告周结束日不晚于展示日，页面按西柚报告周原值展示。

手动刷新使用西柚 `get_asin_keywords_daily`，开始和结束日期均为展示日。`searchTerm` 与绑定关键词按去除首尾空格和忽略大小写后的值精确匹配。只接受查询日对应的 `rankTime`，同一展示类型取最靠前有效总排名。手动刷新仅更新期末日，7 天前仍读取已有快照。刷新结果的查询缓存为 24 小时。已保存的排名历史用于跨日比较，超出查询缓存有效期的历史仍可作为既有快照显示。 [西柚日级反查与计费](https://platform.xydc.com/docs/billing)

西柚关键词接口的 ABA 排名取 `abaReport.searchFrequencyRank`，搜索量取 `weeklySearchVolume` 并保留报告周。CPC 与竞价上下限分别记录。广告点击达到配置线且广告订单数明确为 0 时，若 ABA 排名 ≤50,000（可配置），标记符合保护条件。缺订单数、缺排名或只有过期缓存时，保护状态留空。该结果供 V5 搜索词规则使用。 [西柚关键词字段与计费](https://platform.xydc.com/docs/billing)


## SP 用户搜索词汇总

按领星 SP 用户搜索词报表的 `keyword` 和 `target` 两类来源取数。`target_id` 对应关键词、商品投放或关键词组，用于核验投放归属。页面中的子 ASIN 来自已核验归属表。两类日包按活动、广告组、已确认子体、匹配方式和搜索词聚合，缺少子体对应关系的记录按空子体保留。识别 `EXACT`、`PHRASE`、`BROAD`、`AUTO`，其余匹配值显示为待确认。

对同一工作台条目逐日求和。点击量取领星 `clicks`，花费取 `cost`，广告销售额取 `sales`，订单数取 `orders`，售出件数取 `units`。订单数或件数分别检查完整性，对应维度只要有原始记录缺值，该维度的汇总保持未知。金额用四位小数进行定点累加，ACOS 为总花费 ÷ 总广告销售额 × 100%，总广告销售额为零时显示空值。子体归属未确认的候选词暂缓导出到否定词表。 [领星 SP 用户搜索词报表](https://apidoc.lingxing.com/new/api-docs/newAd/report/queryWordReports/)

工作台按 V5 优先级复核。负面词根优先，其次是 ABA 保护、高点击无单、偶然出单、扩词及正常观察。首次保存前使用 V5 示例词根 `rv`、`outdoor`、`plastic`、`cheap`。词根按完整词匹配。ACOS 先用原始比例比较阈值，再按显示精度取整。
