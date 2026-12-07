# 领星 OpenAPI 权限核验与开通清单

**2026 年 12 月 7 日，北京时间。** 通过固定中转出口核验 gotonovo US 的当前应用权限，店铺 SID 为 6508。覆盖本项目已用和成本、费用规划涉及的 39 个只读接口。实际验证 37 个，其中 23 个可读、14 个返回权限拒绝。可读接口有 19 个返回数据、4 个成功返回空样本。订单详情和发货单详情需要真实单号，留待单独验证。

## 已拿到的费用与成本

- **运营订单成本与费用。** 「查询订单利润 - MSKU」已经可读。美西 2026-11-02 至 2026-12-02 共核到 14 条 MSKU 汇总记录，覆盖 10 个试点子 ASIN。`purchase_costs` 有 10 条非零值，`selling_fee` 和 `fba_fulfillment_fee` 各有 13 条非零值，14 条 `logistics_costs` 均为 0。这些数据按下单日使用。头程零值需要按 SKU、发货单和成本配置核对。 [订单利润接口](https://apidoc.lingxing.com/api-docs/Finance/OrderProfitListMSKU/) · [领星口径说明](https://www.lingxing.com/help/article/shippingProfit)
- **库存成本与预估费用。** FBA 库存 v2 的成本维度 `is_cost_page=1` 已返回单位采购成本 `cg_price` 和单位头程字段 `cg_transport_costs`，1 个子 ASIN 的样本确认采购成本为非零。销售 Listing 可读，返回 FBA 预估费、平台费及费率字段。批量 Listing 费用已抽到 5 个有值的 MSKU。 [FBA 库存 v2](https://apidoc.lingxing.com/new/api-docs/Warehouse/FBAStock_v2/) · [Listing](https://apidoc.lingxing.com/api-docs/Sale/Listing/) · [批量获取Listing费用](https://apidoc.lingxing.com/api-docs/Sale/GetPrices/)
- **产品关联。** 通过店铺 SID 和 MSKU 匹配 Listing，再由 Listing 的 ASIN、本地 SKU 关联子体与本地产品。一款 ASIN 可以有多条 MSKU。保留各条 MSKU 的商品映射及费用来源，按币种和日期口径使用成本。 [Listing 字段](https://apidoc.lingxing.com/api-docs/Sale/Listing/)
- **结算费用与毛利。** 正式看板如需按结算日对账，使用新版「查询利润报表 - MSKU」的 `cgPriceTotal`、`cgTransportCostsTotal`、`platformFee`、`fbaDeliveryFee`、`grossProfit` 等字段。当前该接口返回 403。亚马逊合作承运费和入库配置费可按报表独立字段核对。 [新版 MSKU 利润报表](https://apidoc.lingxing.com/api-docs/Finance/bdMSKU/) · [财务口径](https://www.lingxing.com/help/article/ProfitStatementnew)

## 要开的只读权限

用领星超管进入 **设置 → 业务配置 → 全局 → 开放接口**，给当前项目使用的 AppID 授权。现有登录角色看到「业务配置」无访问权限。已勾选的完整清单须在超管页查看。相同 AppID 能获取令牌并读到业务数据，因此本轮的 `403` 按领星文档归为对应接口授权问题。 [API 配置](https://apidoc.lingxing.com/guides/app-id/) · [403 说明](https://apidoc.lingxing.com/guides/qa/)

| 优先级 | 模块 | 搜索并勾选的接口名 | 用途 |
|---|---|---|---|
| 优先 | 基础数据 | 查询亚马逊店铺列表 | 自动识别站点与 SID，核对应用店铺授权 |
| 优先 | 产品 | 查询本地产品列表、批量查询本地产品详情 | 读取本地 SKU、采购成本、配置的运输成本。需要按单个 SKU 查档案时补「查询本地产品详情」。 [本地产品列表](https://apidoc.lingxing.com/api-docs/Product/ProductLists/) |
| 需要逐单对账时 | 销售 → 平台订单 | 查询亚马逊订单列表、查询亚马逊订单详情 | 核对状态、订单内商品和取消订单。现有销售总额、订单数、件数已可从销量统计取得。 [订单列表](https://apidoc.lingxing.com/api-docs/Sale/Orderlists/) |
| 需要送仓运输对账时 | FBA → 发货单 | 查询发货单列表、查询发货单详情 | 核对发货单运费、实付物流项目和批次归属。 [发货单详情](https://apidoc.lingxing.com/api-docs/FBA/getInboundShipmentListMwsDetail/) |
| 进入结算阶段时 | 财务 | 查询利润报表 - MSKU | 读取领星结算口径的采购及头程成本、平台费、配送费和毛利。逐笔核对时补结算中心交易明细，追溯批次成本时补 FBA 成本计价流水。 [MSKU 利润报表](https://apidoc.lingxing.com/api-docs/Finance/bdMSKU/) |

## 逐项核验

| 官方模块 | 接口 | 当前权限结果 | 核验说明 |
|---|---|---|---|
| 基础数据 | 查询亚马逊店铺列表 | 权限拒绝 403 | 固定 SID 的业务报表已能取数。这个权限用于自动发现和校验店铺。 [文档](https://apidoc.lingxing.com/api-docs/BasicData/SellerLists/) |
| 产品 | 查询本地产品列表 | 权限拒绝 403 | — [文档](https://apidoc.lingxing.com/api-docs/Product/ProductLists/) |
| 产品 | 查询本地产品详情 | 权限拒绝 403 | — [文档](https://apidoc.lingxing.com/api-docs/Product/ProductDetails/) |
| 产品 | 批量查询本地产品详情 | 权限拒绝 403 | — [文档](https://apidoc.lingxing.com/api-docs/Product/batchGetProductInfo/) |
| 产品 | 查询产品分类列表 | 权限拒绝 403 | — [文档](https://apidoc.lingxing.com/api-docs/Product/Category/) |
| 产品 | 查询产品品牌列表 | 权限拒绝 403 | — [文档](https://apidoc.lingxing.com/api-docs/Product/Brand/) |
| 销售 | 查询亚马逊Listing | 可读，返回记录 | 25 条 Listing 记录覆盖 14 个试点子 ASIN。11 条有本地 SKU，共 10 个不同的本地 SKU。 [文档](https://apidoc.lingxing.com/api-docs/Sale/Listing/) |
| 销售 | 查询亚马逊订单列表 | 权限拒绝 403 | 用于逐单核对销售及订单状态。 [文档](https://apidoc.lingxing.com/api-docs/Sale/Orderlists/) |
| 销售 | 查询亚马逊订单详情 | 待核验 | 未取得试点订单号，保留单独核验。 [文档](https://apidoc.lingxing.com/api-docs/Sale/OrderDetail/) |
| 销售 | 批量获取Listing费用 | 可读，返回记录 | 抽样 5 个 MSKU 均有 FBA 预估费用。 [文档](https://apidoc.lingxing.com/api-docs/Sale/GetPrices/) |
| 销售 | FBA费差异 - 异常订单 - MSKU | 可读，样本为空 | — [文档](https://apidoc.lingxing.com/api-docs/Sale/fbaFeeDifferenceMskuList/) |
| 销售 | FBA费差异 - 异常订单 - 订单 | 可读，样本为空 | — [文档](https://apidoc.lingxing.com/api-docs/Sale/fbaFeeDifferenceList/) |
| 统计 | 查询亚马逊销量统计 | 可读，返回记录 | 销售额、订单数、销量件数三种查询均通过。 [文档](https://apidoc.lingxing.com/api-docs/Statistics/AsinDailyLists/) |
| 统计 | 查询产品表现 | 可读，返回记录 | — [文档](https://apidoc.lingxing.com/api-docs/Statistics/AsinListNew/) |
| 统计 | 查询asin360小时数据 | 可读，返回记录 | — [文档](https://apidoc.lingxing.com/api-docs/Statistics/performanceTrendByHour/) |
| 统计 | 查询利润统计 - MSKU | 可读，返回记录 | 返回运营利润数据和成本、履约费字段。 [文档](https://apidoc.lingxing.com/api-docs/Statistics/statisticsOpenMSKU/) |
| 统计 | 查询订单利润 - MSKU | 可读，返回记录 | 核对 14 条运营订单利润汇总记录，覆盖 10 个试点子 ASIN。 [文档](https://apidoc.lingxing.com/api-docs/Finance/OrderProfitListMSKU/) |
| 仓库 | 查询FBA库存列表 - v2（数量维度） | 可读，返回记录 | 数量和成本维度均可读。成本样本有非零单位采购成本。 [文档](https://apidoc.lingxing.com/new/api-docs/Warehouse/FBAStock_v2/) |
| FBA | 查询发货单列表 | 权限拒绝 403 | — [文档](https://apidoc.lingxing.com/api-docs/FBA/GetInboundShipmentList/) |
| FBA | 查询发货单详情 | 待核验 | 未取得可验证的发货单号，待单独核验。 [文档](https://apidoc.lingxing.com/api-docs/FBA/getInboundShipmentListMwsDetail/) |
| FBA | 查询货件列表 | 权限拒绝 403 | — [文档](https://apidoc.lingxing.com/api-docs/FBA/FBAShipmentList/) |
| 广告 | SP广告商品报表 | 可读，返回记录 | — [文档](https://apidoc.lingxing.com/api-docs/newAd/report/spProductAdReports/) |
| 广告 | SP广告活动报表 | 可读，返回记录 | — [文档](https://apidoc.lingxing.com/api-docs/newAd/report/spCampaignReports/) |
| 广告 | SD广告商品报表 | 可读，样本为空 | — [文档](https://apidoc.lingxing.com/api-docs/newAd/report/sdProductAdReports/) |
| 广告 | SB广告活动报表 | 可读，返回记录 | — [文档](https://apidoc.lingxing.com/api-docs/newAd/report/hsaCampaignReports/) |
| 广告 | SP用户搜索词报表 | 可读，返回记录 | 关键词投放、商品投放两种搜索词查询均通过。 [文档](https://apidoc.lingxing.com/api-docs/newAd/report/queryWordReports/) |
| 广告 | SD广告活动报表 | 可读，样本为空 | — [文档](https://apidoc.lingxing.com/api-docs/newAd/report/sdCampaignReports/) |
| 广告 | SB广告归因于广告的购买报告 | 可读，返回记录 | — [文档](https://apidoc.lingxing.com/api-docs/newAd/report/hsaPurchasedAsinReports/) |
| 广告 | SB广告创意报告 | 可读，返回记录 | — [文档](https://apidoc.lingxing.com/api-docs/newAd/report/listHsaProductAdReport/) |
| 广告 | SP广告活动 | 可读，返回记录 | — [文档](https://apidoc.lingxing.com/api-docs/newAd/baseData/spCampaigns/) |
| 广告 | SD广告活动 | 可读，返回记录 | — [文档](https://apidoc.lingxing.com/api-docs/newAd/baseData/sdCampaigns/) |
| 广告 | SB广告活动 | 可读，返回记录 | — [文档](https://apidoc.lingxing.com/api-docs/newAd/baseData/hsaCampaigns/) |
| 广告 | SB广告创意 | 可读，返回记录 | — [文档](https://apidoc.lingxing.com/api-docs/newAd/baseData/sbAdHasProductAds/) |
| 广告 | SP投放小时数据 | 可读，返回记录 | — [文档](https://apidoc.lingxing.com/new/api-docs/newAd/report/spTargetHourData/) |
| 采购 | 查询采购单列表 | 权限拒绝 403 | — [文档](https://apidoc.lingxing.com/api-docs/Purchase/PurchaseOrderList/) |
| 财务 | 查询利润报表 - MSKU | 权限拒绝 403 | 拟作为正式结算日口径的主来源。 [文档](https://apidoc.lingxing.com/api-docs/Finance/bdMSKU/) |
| 财务 | 查询利润报表 - 父ASIN | 权限拒绝 403 | — [文档](https://apidoc.lingxing.com/api-docs/Finance/bdParentASIN/) |
| 财务 | 查询结算中心 - 交易明细 | 权限拒绝 403 | — [文档](https://apidoc.lingxing.com/api-docs/Finance/settlementTransactionList/) |
| 财务 | 查询FBA成本计价流水 | 权限拒绝 403 | — [文档](https://apidoc.lingxing.com/api-docs/Finance/CostStream/) |

核验回执由采集机私有保存。项目收录接口用途、返回状态和字段覆盖。正式接入前以对应报告日期、站点、币种和 MSKU 重新核验。
