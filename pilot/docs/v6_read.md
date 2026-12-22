# V6 发布版商品指标读取

`v6_read.py` 提供两个只读入口，供总览、日报、问数、导出和商品列表共用。每次调用在 `v6_store.connect()` 返回的连接上开启独立可重复读事务。调用方先按登录用户权限绑定店铺、范围与发布编号。服务核验数据库中的归属关系，不接受省略店铺或改读最新业务批次。

## 接入示例

```python
from v6_read import overview, products
from v6_store import connect, canonical

with connect() as db:
    binding = (store, scope_id, release_id, "2026-12-01", "2026-12-06")
    summary = overview(db, *binding, grain="day")
    weekly = overview(db, *binding, grain="week", child_asin=chosen_asin)
    parents = products(db, *binding, level="parent", page=1, page_size=50,
                       search=search_text, sort="spend", descending=True)
    children = products(db, *binding, level="child", parent_asin=chosen_parent)
    print(canonical(summary))
```

上述变量来自经过授权的请求。默认 `stage="verified"`。测试预览入口需显式传 `stage="preview"`，不能将客户端任意字符串用作权限判断。未找到指定发布版、日期越界、缺日、清单摘要不符、不同店铺、范围或业务日、非 checked 批次和无效参数均抛出 `v6_metrics.InvalidEvidence`。调用方应向用户提示当前范围不可用，并保留错误码。

- `start` 和 `end` 支持 Python date 或 YYYY-MM-DD，首尾包含。按 America/Los_Angeles 自然日，不使用固定 UTC 偏移。周按周一至周日，月按自然月，首末周期裁到查询边界。
- 通用筛选为 `parent_asin`、`child_asin`、`sku` 和 `unassigned`。前三者可传单个字符串或非空列表。同一筛选内取并集，不同筛选取交集。精确匹配当天归属，`unassigned=True` 只取当天缺少唯一父体的子体，不可同时指定父体。
- SKU 按当日事实的 `seller_skus` 数组是否相交筛选。一次命中多个 SKU 仍只累计一条子体事实。返回的金额属于命中的子体行，不能解读为各 SKU 独立业绩。
- `meta` 含 store、scope_id、release_id、manifest_sha256、stage、start、end、days、currency、timezone、dictionary、is_intraday、last_closed、published_at、captured_at、oldest_capture 和 source_updated_at。时间为带偏移的美西 ISO 字符串，最近接收时间和上游更新时间分别展示。任一选中日缺上游更新时间时，该字段为 null。元数据描述发布与日期范围，条目另带所选商品的来源时间。

## 指标与来源

`overview(..., grain="day")` 支持 `day`、`week`、`month` 和 `period`，返回 `{meta, grain, total, series}`。total 为整个请求区间的指标对象。series 各项在相同指标对象上增加 start 和 end。发布清单完整、筛选后个别周期没有事实时，保留该周期并标为 `not_returned`，其中金额和三率为 null。整个区间无匹配行时抛出 `no_matching_rows`。

| 指标字段 | 使用约定 |
|---|---|
| values | 沿用 v6_metrics 的 ADDITIVE、EXTRAS 及 acos、tacos、roas。金额和比率为 Decimal，计数为整数 |
| sources | 三率逐项保留 lingxing、ratio_of_sums 或 zero_denominator，缺行时为 not_returned |
| display | ACOS、TACOS 已转为百分数数值，ROAS 为倍数，按 HALF_UP 保留两位。界面只补单位 |
| basis | lingxing_day、lingxing_period、ratio_of_sums 或 not_returned，逐项来源以 sources 为准 |
| row_count、observed_days、expected_days | 命中的子体日事实行数、有返回的日期数和区间日数。缺少事实的日期不补零 |
| dictionary、reference_batch | 统一指标字典版本及实际使用的期间控制批次。无期间直返值时批次为 null |

单日且显式限定单个子体时优先使用当日直返比率。跨日单个子体须同时满足以下条件才能使用区间控制回执的比率。

1. 同店铺、范围、起止日和币种，`period_v1` 核验已 matched，`inputs.daily` 中每个日期及批次完全等于本次发布绑定。
2. 引用的控制批次本身 checked、回读完成、总行数相符，且为同一商品表现接口和子体粒度。同一组日报存在多个符合条件的控制批次时按接收时间降序、批次 ID 降序选一份。
3. 子体在该段每天都有筛选后的事实，其所有 ADDITIVE 合计与控制行一致。只覆盖三率的来源，日事实金额和额外指标保持原样。

店铺、父体、多子体及其余区间使用总分子与总分母重新计算三率。分母为零且无直返值时保留 null。非必填指标只要任意组成行缺失，合计也为 null。统一用 `v6_store.canonical` 序列化精确 JSON，避免转换为二进制浮点值后再计算。

## 商品分页

`products(..., level="parent", page=1, page_size=50, search="", sort="amount", descending=True)` 返回 `{meta, level, page, page_size, total, items}`。total 是筛选后的分组数量，越过最后一页仍返回总数与空列表。每页 1–500 项。按指标、child_count、parent_asin 或 child_asin 排序，缺值在末尾，使用固定分组键作第二排序条件。数据库完成聚合、检索、排序和分页。

检索词按字面子串匹配 ASIN、父体、SKU、标题，忽略大小写。检索命中某天后保留该分组在其余筛选条件内的整段事实。商品标题从相同发布批次的 item_name 或 local_name 读取，仅接受非空字符串。图片仅返回不含凭据、查询参数和片段的 HTTPS 地址。无法确认时保留 null。

条目包含指标字段及 group_key、parent_asin、child_asin、parent_asins、assignment、child_count、seller_skus、title、small_image_url、captured_at、source_updated_at。展示标题和图片采用区间内最后一个有记录日期的代表子体，按采集时间和子体编码稳定选择。

- 父体层按每一天的真实父体汇总，使用 `parent:<父体编码>`。同一子体发生归属变化时，会分别计入相应日期的父体。
- 当天无唯一父体时按 `unassigned:<子体编码>` 单独分组。展开该项时同时传 `unassigned=True` 与对应的 `child_asin`。
- 子体层使用 `child:<子体编码>`。区间跨多个父体时 assignment 为 mixed，parent_asin 为空，parent_asins 保留不同归属，避免以当前关系覆盖旧记录。
