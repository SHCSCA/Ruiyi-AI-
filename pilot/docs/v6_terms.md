# M2 搜索词人工状态与西柚排名历史

## 接入边界

`RUIYI_STORAGE_BACKEND=v6_pg` 时，读写都经 `v6_context.binding` 核对部署店铺、SID、美西时区、美元和读取阶段。客户端不能更换店铺或选择另一条发布通道。沿用受控的 `RUIYI_V6_DSN`、`RUIYI_V6_STORE` 和 `RUIYI_V6_STAGE`。PG 故障、业务源未初始化或发布读取器缺失时，业务请求报告不可用，不回探旧 SQLite、示例、年度文件或旧 public 数仓。

本模块不连接外部平台。PG 模式禁止旧样例、CSV 业务导入、ABA 补查和西柚在线刷新。原单品、日报等入口可读取已经保存在 PG 的排名。旧版商品目录、统计、商品活动和词热度路由在新读取器发布前返回 HTTP 503 和 `ad_catalog_pending`。商品工作台的人工复核动作单独保留。是否注册某条路由仍由应用入口和授权策略决定。

## 部署与初次迁移

数据库维护者先审阅并执行 `v6_terms.sql`，再在已指定的 PG 测试环境运行一次显式迁移。请使用已核验的 legacy 批号。支持 `v6_terms.seed(db, batch_id, store=None)` 或在 `pilot` 目录执行以下命令。

```powershell
python -B v6_terms.py --batch $LegacyBatch --store $Store
```

迁移先复算来源清单、批次摘要和店铺绑定，再逐行验证选中来源的原始键、记录、日期、顺序和摘要。三个业务源与两种历史身份索引分别登记，已选快照和来源保存在 `v6.sys_term_seed`。不按最新时间自动挑选批次。重复导入相同批次不创建新的人工修订。换用后续已核验批次时禁止倒退或丢失已选来源，原有状态保留。后续重新采集的经营数据应通过新发布读取器接入，不能将已保存的历史快照视为当前可发布事实。

| 来源 | 用途 |
|---|---|
| `asin-profiles/profiles.sqlite3#workbench_term_reviews` | 商品工作台人工复核，`channel=review`。明确未初始化的延迟建表来源可作为空初始状态 |
| `search-terms/search-terms.sqlite3#search_term_marks` | 运营状态，`channel=ops` |
| `xiyou-ranks/ranks.sqlite3#rank_snapshots` | 按店铺、站点、子体、词、排名类型、业务日及观察时刻保存独立版本 |
| `annual-evidence/operations.sqlite#terms` | 仅校验原工作台审核键和日期范围 |
| `search-terms/search-terms.sqlite3#search_term_daily` | 仅校验原搜索词处理键和日期范围 |

来源缺失时不启用对应能力。明确无行和未获取分开。任一选中来源记录不完整、摘要错误、排名结构异常或同一观察时刻发生冲突，整个导入事务回滚。原始键是词面或早期数字的标记只留在 `legacy_row` 并报告 `unmapped` 数量，不猜测与哈希键的对应关系。

## 两类人工状态

`v6.dwd_term_change` 以店铺、通道、原哈希、修订号唯一。当前值由 `v6.term_current` 读取。旧草案仅用店铺与哈希，无法隔离两种来源。每次变更追加修订，清除审核和恢复 `UNMARKED` 也有独立记录。相同状态重复提交不增加版本。操作人取自已认证请求，仅允许 operator 和 admin。批量变更同一事务内完成，按店铺串行化。

- 商品审核原键使用广告活动复合 ID、组 ID、原词、匹配方式、原始 owners 字符串和 outside 标志。请求 `POST /api/v1/products/term-review` 可附带 `expected_revision`，返回 `revision`。
- 运营状态原键使用活动 ID、组 ID、子 ASIN、匹配方式和原词。请求 `POST /api/v1/ads/search-terms/mark-status` 可附带 `expected_revisions`，按本次所有键提供版本，返回 `revisions`。允许的状态为 `TO_NEGATE`、`TO_SCALE`、`REVIEWED` 和 `UNMARKED`。仅记录本地处理意图，不调用广告写接口。
- 初始版本为 0。提交过期版本返回 409，整批不生效。旧调用未附带版本仍可用。写前核对同店铺、同日期范围、同一来源原键。分摊后产生的新哈希与原键不同，历史状态仍保留，但仅凭词面或另一种通道的标记不能授权。缺少相应身份依据时拒绝写入。

## 排名历史

`v6.dwd_rank_observation` 保存不可变观察。迟到的旧观测可补入历史，按观察时刻选用同一天最新版本。同一时间、同一身份、不同名次拒绝覆盖。词匹配沿用旧排名服务的去首尾空格及小写规则，广告用户原搜索词不会套用该规则。

`v6_terms.rank_records` 分批次无关地读取当前店铺的两个指定日期，`xiyou_rank_history.reports` 比较精确相隔七个日历日的值。只在两日都有名次时计算变化。V6 返回 `ranked`、`unranked` 或 `missing`，分别表示有名次、已查询无名次和未采集。空名次须有明确查询证据及观察时间，页内位次和位置类型也应为空。没有记录时禁止补 0。旧日报的数值比较入口仅接收有名次的记录。

## 新读取器与验收

新实现由服务端显式注入 `v6_terms.search_reader`、`coverage_reader` 和 `identity_reader`。三个读取器第一、第二参数分别是当前 PG 连接和已验证的店铺上下文。

- `search_reader(db, ctx, first, last, category, match_type, search, *, matrix, owned_only)` 返回同一发布版本的搜索词行，至少含唯一 `term_id`。适配层按精确键附加 `ops_status` 与 `revision`。
- `coverage_reader(db, ctx, first, last, category, **kwargs)` 保留旧覆盖查询的明细、观察日和已核验日三个返回项。完整空回执可覆盖日期，未采集日不可填零。
- `identity_reader(db, ctx, channel, tokens, first, last)` 必须按同一业务口径回传可编辑的确切键。不允许从请求注入回调。尚未注入时仅接受已选 legacy 快照中可按原算法复算的键。

集中验证使用 `tests/test_v6_terms.py`。另在隔离库核对源行数、两个标记通道、同一词面不同广告组、并发提交、晚到排名、空查询、跨日和停库情形。保留测试前后的原标记，禁止在真实业务账号上制造验收标记。
