# 搜索原词的首次观测与逐日变化

`v6_term_history.term_history` 只处理一条搜索原词在当前查询范围内的日序列。函数不读库、不联网，也不改动输入。调用方 `v6_ad_routes._term_days` 已按同一店铺、发布版本、广告账号、活动、广告组、广告类型和投放筛选，精确匹配原词。大小写和前后空格都保留。

```python
history = term_history(items, ad_type=q.ad_type, window=q.window, filters=filters)
```

传完整的 `_daily_items` 结果和本次请求的 `target_type`、`target_id` 筛选。不要拼接不同证据版本，也不要传整组的其他词或分页后的 `targets`。日序列不受明细日期、页码影响。店铺和版本身份由外层响应及 `evidence_id` 固定，函数无法从已聚合的日值反推身份。

## 读法

- `history.first_observed` 是查询区间内首次实际返回该原词的美西业务日。只标记“区间首次观测”。它不能证明这一天发现了全新搜索词。没有记录时返回 `null`。
- `first_observed_status` 为 `ready` 或 `partial`。部分回执中的 `observed_metrics` 足以证明见过该词，计入 `observed_days`，但不参与日差计算。只有部分回执且没有该词记录时，不计观测。
- `history.items` 与原日序列同序。`observed` 和 `first_observed` 分别标明当天是否有记录、是否首次观测。`previous_day` 只指向紧邻的上一美西日。按日历判断相邻，兼容夏令时的 23 或 25 小时。
- `comparable_days` 统计可比较的相邻日对。两日都为 `ready` 且至少一项可计算时，后一天的 `comparable=true`。单项是否可比还要检查 `deltas` 和 `unavailable`。首日、日期跳跃、两侧有部分或缺失回执时，`reason` 说明原因。不会跳过缺口去找更早记录。
- `no_record` 表示完整报表中未返回该原词，`empty` 表示报表为空，`unavailable` 表示没有可用回执。三者均不补零。已返回记录中的 0 保留为真实数值。重复日期、逆序或相互矛盾的范围和记录状态会抛出 `InvalidEvidence`。

发布版本所在的美西业务日按 `intraday=true` 展示盘中数据，`current_intraday` 或 `previous_intraday` 不比较全天变化。闭日回执最早一页仍在对应业务日内时标记 `intraday_only`，提示补采并排除出完整日汇总。跨午夜检查依据每个固定版本的发布时间，旧版本重读不能获得后来才到达的值。

## 变化值与单位

`deltas` 统一为当日值减前一日值，保留正负号。金额及比率按十进制字符串出接口，计数为整数。缺值传 `null`，界面显示“—”。

| 字段 | 两日各自使用的值 |
|---|---|
| `impressions`、`clicks`、`orders`、`units` | 曝光数、点击数、广告订单数、广告件数 |
| `cost`、`sales` | 广告花费、归因广告销售额，单位 USD |
| `cpc` | 花费 ÷ 点击数，单位 USD/次 |
| `acos_pp` | 花费 ÷ 归因广告销售额 × 100，变化单位为百分点。25% 到 40% 返回 15，显示时无需再乘 100 |
| `roas` | 归因广告销售额 ÷ 花费，变化单位为倍 |

先用每日原始合计计算。金额作精确十进制减法，比率先用精确分数相减，再以 60 位有效数字、半偶舍入转十进制。禁止用展示值相减或平均投放比率。分子为零且分母为正时比率为零。分母非正或任一必要字段缺失时，仅相关指标留空。`unavailable` 按字段给出原因，例如 `current_zero_sales`、`previous_negative_cost`、`current_missing_orders`。

SP 仅取 `windows` 中明确选择的 1、7、14 或 30 天归因值，不回退到其他窗口。SB 默认归因天数未核实，`window_days=null`，只比较曝光、点击、花费与 CPC。SD 不提供搜索原词，返回 `unsupported`，不以匹配对象代替。搜索词没有总销售额分母，不提供 TACOS 变化。

离线验证可在 `pilot/` 运行 `python -B -m unittest discover -s tests -p test_v6_term_history.py`。
