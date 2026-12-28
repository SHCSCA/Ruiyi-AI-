# PostgreSQL 商品档案与店铺规则

## 开启与导入

由部署环境设置 `RUIYI_STORAGE_BACKEND=v6_pg`、`RUIYI_V6_DSN` 和 `RUIYI_V6_STORE`。沿用 `v6_context` 的站点、SID、币种、时区与发布范围校验。商品目录默认读取 verified，测试库预览需显式指定 `RUIYI_V6_STAGE=preview`。数据库或发布缺失时不读取旧 SQLite、业务 JSON、样例、旧 public 数仓或目录缓存。

在 `pilot` 目录运行。基础表和 `v6_legacy.sql` 需先安装。导入只从已迁入 PG 的指定存量证据快照中读取。下列变量指向已核准的快照 SHA-256 与环境绑定的店铺。

```powershell
python -B v6_profiles.py init
python -B v6_profiles.py import --batch "$legacyBatch" --store "$store"
```

初始化是独立迁移，处理档案版本、核心词可空性、父体分类和修改历史表。导入核验批次所属店铺与 SID、映射版本、清单摘要、来源摘要、行序号和逐行摘要。只解析 `asin-profiles/profiles.sqlite3` 下三个来源的 PG 快照行。旧的按需创建表如明确记录为 uninitialized 可为空。批次或来源不完整、重复业务键、字段非法或跨店时事务回滚。成功输出各来源 inserted 和 retained 数量。相同或不同快照再次导入均保留目标表已有数据，删除过的分类也不会被恢复。

| 原表 | PG 目标 | 处理 |
|---|---|---|
| asin_profiles | v6.dim_asin_profiles | 按店铺与子体唯一，两个 bp 字段除以 100 后保存百分数。未设置的核心词为 null，明确清空是空数组 |
| parent_categories | v6.dim_parent_categories | 按店铺与父体唯一，分类覆盖单独保存。清空分类保留空值和新版本 |
| cfg_business_rules | v6.sys_business_rules | 校验 BusinessRules，仅导入该店 US 配置，保留原 revision、更新时间和提供方偏好 |

旧档案没有操作人时用 `legacy-import` 标注迁移动作，`source_batch` 保存来源证据。没有历史时间的原记录只保留导入时间，不据此推断当时由谁修改。所有新变更按用户、对象、版本和时间追加到 `v6.sys_profile_history`。当前值和历史在同一事务内提交。按店铺使用事务级锁，避免并发首次写入丢失版本。

## 业务入口

- `GET /api/v1/rules`、`PUT /api/v1/rules` 使用店铺绑定，不要求经营日已发布。仅没有保存过规则时回到原业务默认值。管理员写入，保留 If-Match 版本冲突的 412，旧客户端省略 ai_model_config 时保留该店当前模型提供方。模型凭据继续走已有受管凭据组件，业务规则和历史表不保存密钥。
- `GET /api/v1/ads/parent-matrix` 复用 `v6_read.products`，按固定发布编号分页，读取到指定范围全部商品。默认取截至该版最后一天的最多 30 个自然日，也可给定起止日。使用当天真实父体关系，跨父体的子体按实际日期分配。没有唯一父体时每个子体独立成组。检索支持 ASIN、标题和卖家 SKU。列表与详情保留三率及来源。
- `GET /api/v1/asins/{child_asin}/detail` 只读取指定子体和关联家庭。跨期发生换父时，保留 parent_asins 并避免把整段业绩归给任一父体。档案返回 profile_revision 与 keywords_configured。没有库存、生命周期、清算和排名证据时保留未确认状态。未迁移的候选词返回 null，刷新排名返回 awaiting_snapshots。
- `PATCH /api/v1/asins/{child_asin}/profile` 仅保存明确提交的字段，支持带双引号的 If-Match 版本，例如 `"3"`。冲突返回 412。未绑定核心词时保存其他设置不会自动创建空词表。
- `PATCH /api/v1/ads/parent-categories` 在同一事务内核对全部父体的已发布店铺归属，批量去重后保存并返回各自版本。单品与父体修改均要求同源、operator 或 admin 身份，并在写入时复核发布归属。

PG 模式下 `asin_profiles.profile_path()` 返回 None。所有档案读写和规则接口通过后端分支直接访问 PG。未选用该模式时保留原有本地逻辑。路由是否对外开放、权限管理和上线切换由应用入口统一控制。
