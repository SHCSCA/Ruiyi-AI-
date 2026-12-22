# PG 用户列偏好与每日复核

## 部署与迁移

在 `pilot` 目录使用已配置的 `RUIYI_STORAGE_BACKEND=v6_pg`、`RUIYI_V6_DSN` 和 `RUIYI_V6_STORE`。先安装 V6 基础表、发布清单表和存量证据表。下列命令使用指定店铺的 PG 存量批次，无需旧 public 数仓或本地文件。

```powershell
python -B v6_preferences.py init
python -B v6_preferences.py import --batch "$legacyBatch" --store "$store"
```

导入前核验店铺、SID、映射版本、来源身份、完整清单、来源计数、业务日期、序号和逐行摘要。仅处理 `public.sys_user_preferences` 与 `public.sys_pilot_inspection` 在 `v6.legacy_row` 内的快照。以上名称仅作为来源标识。缺来源、隔离行、跨店、重复主键、非法偏好值、日期或摘要不一致时整批回滚。迁移输出每个来源新增和保留的行数。

| 数据 | 目标表与使用边界 |
|---|---|
| 个人列偏好 | `v6.sys_user_preferences` 以账号、店铺和偏好键联合隔离。迁移保留原 revision 与 updated_at，新值和每次真实修改进入 `v6.sys_preference_revision`。重复导入不会覆盖已有设置。没有原始历史的旧值只保留快照中实际存在的版本 |
| 旧 PG 巡检 | `v6.legacy_pilot_inspection` 按批次、店铺和巡检日归档，保留原报告日、操作人、完成时间、发布摘要、证据及来源行序号。范围固定为 legacy_pilot，仅供历史回放 |
| V6 商品日报复核 | `v6.sys_daily_inspection` 独立记录店铺、范围、发布版本、报告日、原始批次、实际操作账号和证据摘要。旧记录不会累计为全店巡检进度 |

## 路由接入

PG 模式保留 `matrix_preferences.router`，登录用户可通过原 `GET/PUT /api/v1/user/preferences/columns` 读取和保存自己的设置。账号来自认证会话，店铺使用服务端绑定。配置读取独立于经营日发布状态。没有保存记录时使用默认列和版本 0，显式保存空数组表示隐藏所有可选列。相同内容重复保存不增加版本。响应保留 ETag，If-Match 不一致返回 412 及服务器当前设置。PG 故障返回不可用。

PG 模式用 `v6_preferences.router` 替换旧巡检路由。同一路径不要同时挂载两个实现。

- `GET /api/v1/daily/inspection/legacy?batch_id=<hash>&page=1&page_size=30` 分页查看指定批次历史，按巡检日降序。每页最多 200 条。只返回原证据中的日报、简报和否词摘要等允许字段。没有记录时返回 no_legacy_inspections。
- `GET /api/v1/daily/inspection` 省略版本时只提示当前可选正式版本，返回 explicit_release_required。带 `release_id` 才读取明确版本的取数依据。预览版、旧版本、未闭合的昨日、仅有提取行、缺日、缺对账或证据不匹配均不允许复核。
- `POST /api/v1/daily/inspection` 仅允许同源且拥有 operator 或 admin 权限的会话。请求体提供 store_id、整数 release_id 和前次 GET 返回的 revision，不接受客户端指定操作人、业务日或指标。保存前在正式发布锁内复核日期、发布绑定、批次、原始响应、事实投影和对账证据。跨日、版本变化或摘要变化返回 409。重复确认保留首位操作人并回读核对。

检查时间以数据库当前时刻换算 America/Los_Angeles，业务日为当地昨天。状态 product_review_available 表示可以复核该版本商品日报，product_review_recorded 表示已有人确认该版本。证据包括店铺、作用域、报告日、发布清单摘要、批次 ID、对账 ID、采集与来源更新时间、指标字典、值及三率口径。上述确认仅覆盖商品日报，`full_coverage` 始终为 false。简报、搜索词和否词交接在 `unverified_checks` 中单列，不能作为旧版连续工作日达标依据。

## 正式巡检的证据截止

正式版本按发布时间选取当日最近一次关联核验，先选记录再判断是否通过。要求美西业务日结束后取得两份同店、同账号、同日、已验证的原始响应，核验必须覆盖可加总字段和 ACOS、TACOS、ROAS，且差异为空。期间对账、发布时间之后的核验及更早的成功记录不能替代这个证据。旧巡检摘要变化时保留原记录并返回 `review_evidence_changed`。

应用端只读检查已发布批次，确认巡检仍在发布锁内核对。发布候选批次的行锁保持不变。无需授予应用角色修改批次的权限。
