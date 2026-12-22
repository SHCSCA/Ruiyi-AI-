# M2 运行期存储清单

本清单依据本地 `pilot/app.py` 的路由注册、各模块直接调用、后台任务入口和 `deploy/` 服务样例整理。未连接测试服，实际运行的进程、环境及近期调用量需另核对。以下“现有”指原 V1 路径，目标列列出建议切换点；不代表这些入口均已切换。表名未写模式时均指 `v6`。

## 统一开关与切换边界

- 主进程、后台任务、管理命令共同识别 `RUIYI_STORAGE_BACKEND=v6_pg`，仅使用 `RUIYI_V6_DSN` 和限定模式的 SQL。默认保留旧路径。显式选择新路径后，缺配置、缺表、缺授权、查询失败或未发布必须返回明确的不可用或待发布状态，严禁回探旧文件、旧库或样本。配置错误时拒绝启动或拒绝服务。
- `RUIYI_PILOT_BACKEND=postgresql` 仅改变 `core.select_database` 的 CSV 账本；`RUIYI_WAREHOUSE_DSN` 只连旧 public 数仓。设置两者均不能消除年度 SQLite、档案及证据 JSON 的读取。
- 由 `app.py` 在创建路由和依赖时统一选择实现。V1 入口未迁完须在路由入口阻断，不可只换页面或删除环境变量。特别检查旧的 `from ... import ...` 已绑定函数、启动时读文件、首次请求的 `stat/exists` 和进程缓存。以服务重启切换，避免混用两个版本。
- 经营数据以 `v6_release.head` 确认作用域与批准的读取阶段，同一次查询绑定 `sys_release_day` 的完整日期和批次，复用 `v6_read.overview/products`。历史缺日要保留缺口。财务利润继续使用现有关闭策略。账号等可变设置由独立事务读取，不依赖某日是否已发布。

## 文件与业务来源

| 业务域及原始存储 | 可达函数、读写方向及同义来源 | PG 落点和必须保留的语义 |
|---|---|---|
| 身份与会话，`auth/accounts.sqlite3` | `pilot_auth.configured/config_from_env/connect/start_session/principal/logout` 读取或更新 `pilot_user/pilot_session`；`authctl.initialize/add_user/reset_user/disable_user` 管理账号 | `sys_accounts/sys_account_sessions`。只从指定批次的 `legacy_account` 提取账号，浏览器/API 均重新登录。详见下文 |
| 店铺规则，`asin-profiles/profiles.sqlite3#cfg_business_rules` | `business_rules.current_rules/save_rules` 读取和写入；`business_rules_routes.get_rules/put_rules/rules_response/probe_model/configure_model_key` 还依赖 `profile_path` 和 `scoped_matrix`。总览、日报、商品分类、搜索词、问数均复用规则 | `sys_business_rules` 按大写店铺 ID、站点 US 唯一，校验 `BusinessRules`。保留 `revision`、`If-Match` 冲突 412、旧客户端未提交模型配置时继承原值，并填写操作人。仅无记录时可使用默认规则，读取失败不得重置默认值 |
| 商品档案与父体分类，同一 profiles 库 | `asin_profiles.profile_path/load_profiles/save_profile/parent_categories/save_categories`；`asin_matrix_routes.load_matrix/edit_categories/parent_matrix/edit_profile`，`product_workbench_routes.directory`，`v5_workspace.ads_review` 和 `overview_metrics.reserve_rates` 均依赖 | `dim_asin_profiles` 保存子体参数，旧 `target_acos_bp/return_reserve_bp` 按百分之一换算。保留“未设置”和显式清空的差异。父体分类是父体维度，建议独立父体覆盖表，不能靠复制到当前子体保证换父及新增变体后的正确归属 |
| 关键词候选与图片，`asin-profiles/rank-keyword-candidates.json`、`warehouse-source/listing-images.json` | `rank_keyword_candidates.candidates_for` 由档案路径推导同目录文件；`listing_images.listing_images` 从旧 Listing 文件推导；单品详情与列表使用 | 图片来自 `ods_lingxing_listings/dim_listings`；候选词需从真实搜索词聚合或另建候选词版本表，不能覆盖手工绑定的 `rank_keywords` |
| 年度索引，`annual-evidence/operations.sqlite` | `annual_workbench.index_version/source/metadata/closed_facts/parent_days/parent_basis/attach/latest_inventory` 读取 `meta/daily`。即使有旧 PG 发布，`operating_report_store.read_publication/published_matrix` 还会叠加该索引。`v5_workspace.workbench` 仅渲染页面也会调用 `calendar_window` | `sys_release/sys_release_day`、`dwd_product_performance_daily`、`dim_listing_history`、`dwd_fba_inventory_daily`。重放原始回执并逐日核对；冻结试点与所选父体不可混算。窗口用连续闭合日和实际发布清单。缺失不可改为 0 |
| 今日销售与盘中小时 | `annual_workbench.latest_observation/intraday` 先读索引 `meta.today`，可被 `today-observation.json` 覆盖；`collect_workbench_today.save` 写快照。另一条 `overview_today.overview_today/observation_view` 读取 Redis 和 SP 样本，`lingxing_today_cache.claim_local_observation` 还涉及旧范围资料 | 产品表现的盘中批次和 `sys_release_day`、`dwd_intraday_realtime/dwd_product_performance_hourly`。销售快照与 SP 样本分别标注，不拼装全渠道比率。Redis 可留作非权威缓存，必须能从 PG 复原 |
| 商品广告及用户搜索词，年度索引和旁路 JSON | `annual_workbench.period_terms/period_campaigns/catalog_period/directory_counts/term_word` 读 `terms/parts/links/activity`；`group_name_version/read_group_names/group_names` 读 `ad-group-names.json`。`product_workbench_routes.catalog_window/directory/counts/product_activity` 与 `ai_mcp_routes.child_keyword_orders/search_metrics` 同用上述来源 | `dim_ad_campaigns/dim_ad_groups`、日粒度 `dwd_ad_*_daily`、`dwd_ad_operation_timeline` 及对应原始页。区分广告类型、店铺、profile、活动、组、投放及原搜索词，不用最新组名重写历史。预算快照与动作日志要分开 |
| 词审批与手工标记，profiles 和 search-terms 两库 | `product_workbench_routes.review_keys/review` 直接访问 `workbench_term_reviews(store,term)`；`search_terms.change_marks` 更新 `search_term_marks`。一个是审核标记，一个是运营处理状态 | `dwd_search_term_reviews` 分别保留 `reviewed` 和 `ops_status`。先核准旧 term 键与 term_id 的映射、作用域和哈希规则，禁止简单按词面合并 |
| 搜索词明细，`search-terms/search-terms.sqlite3` | `search_terms_routes.db_path/search_rows/classified/upload/mark/export`，`search_terms.connection/aggregate/review_window/import_terms`，`overview_routes.search_action`，`ai_mcp_routes.search_metrics`。旧 PG 的 `warehouse.project_search_terms` 仍投影回 SQLite，`import_lingxing_search_terms` 也会写入 | `dwd_ad_search_term_daily`、`dwd_ad_product_daily`、`sys_batch/ods_response`。日期覆盖、无记录、未采集分开。CSV 导入必须隔离样本，不能混入领星发布。否词预览只生成建议 |
| 西柚坑位，`xiyou-ranks/ranks.sqlite3` | `xiyou_rank_history.snapshot_path/write_batch/write_snapshots/refresh_daily/rank_records/latest_rank_records/reports`；`daily_morning_brief.rank_changes`、`ai_mcp_routes.child_ranks`、商品活动与单品档案均读取 | `dwd_xiyou_ranks` 当前主键不含 store_id、`total_rank` 非空。多店使用前补齐键并保留“查询完成未排名”和未获取的区别。西柚 PG 缓存 `ruiyi_xiyou_pilot`、Redis、配额及 MCP 使用记录独立于排名事实 |
| 回刷与调度，`backfill/queue.sqlite3` | `backfill_routes.backfill_status/backfill_queue/enqueue`，`lingxing_backfill_queue.write_db/state/lookup_job/scheduled_jobs/claim`，`lingxing_schedule`、`lingxing_backfill_worker.execute_job`、`lingxing_local_jobs.receive_job`，`sync_continuity.continuity_status` | `sys_capture_checkpoint` 与 `v6_queue` 的租约、页回执、配额及暂停表，配合 `sys_sync_state/sys_sync_jobs`。原请求 ID、操作人、日结连续性和历史失败报警要保留；旧在途任务需先核对再重排，不能直接恢复过期租约。旧 jobs 类型约束未包含滚动 60 日 |
| 同步证据，`lingxing-status/*.json`、`local-intake/*/receipt.json`、`snapshot-association.json` | `lingxing_sync_log.write_event/read_event/latest_status`、`sync_status.lingxing_status/annual_status/status`、`lingxing_local_sync.archive/publish_bundle`、`warehouse.link_scheduled_snapshot` | `sys_batch/sys_capture_checkpoint/sys_reconciliation` 及不可变回执。旧年度审核只覆盖销售，不能据此标广告或三率通过。连接探测、任务运行、采集时间、发布状态分开 |
| 旧 CSV 账本，默认 `data/pilot.sqlite3` 或 `public.pilot_ads_daily` | `app.database/import_data/report/export` 对应 `/api/import`、`/api/daily`、`/api/daily.csv`，进入 `core.select_database/_ledger/import_csv/replace_product_window/daily_report`。它在 M1 六个主要 SQLite 之外，属于另一个可达入口，未证明存在线上数据 | 若仍开放导入则建独立导入批次和原始账本；否则显式停用旧入口。禁止将样例 CSV 直接当作真实经营数据 |
| 设计预览，`design-review/ads.json` | `v5_workspace.ads_review` 在 `/workbench/review/ads` 可直接读取样例和旧分类；`render_ads_review` 同时是正式目录共用模板 | PG 模式停用评审样例或显式使用隔离样本。HTML、JS、CSS、版本化接口合同与静态文档可继续读包内资源 |

## 旧 PostgreSQL 仍依赖文件的路径

| 入口 | 必须一并处理的依赖 |
|---|---|
| `asin_matrix_routes.load_source_matrix/load_matrix/scoped_matrix`、`operating_report_store.published_matrix/read_publication`、`warehouse.warehouse_inputs/configured_store` | 旧 PG 仍检查 `warehouse-source/scope.json`、`listing.json` 和可选 assignments。无 PG 来源时可读 `RUIYI_ASIN_MATRIX_FILE`。改用 `dim_stores/dim_listings/dim_listing_history` 及同版本表现、库存和广告事实 |
| `overview_metrics.load_file_evidence/load_evidence/metric_days/calculate_window`，`parent_sales.sales_by_parent`，`daily_snapshot.daily_scope`、`daily_period_logs.period_logs`、日报异常、简报、导出与问数 | 旧 `RUIYI_OVERVIEW_FILE`、年度叠加、`public.dwd_child_sales_receipt/dwd_sales_listing` 是并行来源。全部转同一已发布查询及选区，不能只换总览。校验金额、件数、订单及三率分母 |
| `campaign_routes.published_campaigns/product_campaigns`、`warehouse.campaign_workbench`、`promoted_products.group_days/sku_directory` | 旧 PG 的 `dwd_campaign_workbench/dwd_promoted_groups` 与 `RUIYI_CAMPAIGNS_FILE`、范围文件并存。将配置快照、推广归属和活动表现按日关联，单次预算不能代表全天 |
| `daily_inspection.inspection_state/history/save_inspection`、`matrix_preferences.active_scope/preference_db/saved_preference/write_columns` | 已写 `public.sys_pilot_inspection/sys_user_preferences` 仍调用旧矩阵或范围。V6 需独立巡检与偏好表，保留用户、店铺、偏好键、revision、ETag、默认列及并发冲突；不能把个人列配置放进店铺规则 |
| `warehouse.warehouse_status`、`warehouse_audit.audit_status/record_audit`、`sync_continuity.continuity_status` | 原日清单、快照、7/30 日对账、告警和旧本机队列互相引用。迁成同一发布清单加核对记录，并用实际业务日检查断档 |

## 账号、角色和凭据切换

1. `pilot_auth.configured()` 在旧环境变量全空时会跳过认证。PG 模式始终开启认证。保留 `RUIYI_PILOT_AUTH_KEY_FILE` 或 systemd 的 `CREDENTIALS_DIRECTORY/pilot-signing`。密钥和数据库任一不可用时拒绝认证，不能转本地预览。签名凭据不属于业务 JSON。
2. 从明确选择的 `legacy_batch → legacy_manifest → legacy_source → legacy_account` 获取 `auth/accounts.sqlite3#pilot_user`，校验批次、店铺、SID、摘要、完整性和口令算法。PBKDF2-SHA256 沿用 600000 轮、16 字节盐、32 字节摘要。快照导入幂等且不覆盖已存在的密码、停用状态、角色和锁定记录。旧会话不导入，切换需要重新登录。
3. `start_session/principal/logout` 和 `authctl` 使用同一存储分支。失败计数与锁定在账号行锁内更新，6 次失败锁定 5 分钟，保留过期解锁逻辑。浏览器 8 小时、API 30 分钟，逐次检查签名、类型、到期时间、服务端会话及账号当前状态和角色。重置或禁用时原子撤销会话。
4. `pilot_auth.permitted` 保留原有分级。viewer 可读、问数和保存自己的列配置；operator 另有档案、父体分类、查词、标记、导入、巡检等明确授权；admin 另可回刷、修改规则和配置模型。新 API 写入口必须逐动作列入权限判断。保留同源、HTTPS、本地受控通道及禁止客户端透传模型密钥等现有检查。
5. 模型偏好来自店铺规则的 `ai_model_config`。实际提供方由 `ai_model_provider.effective_provider` 和服务端覆盖配置决定，`model_key_store.key_directory/stored_key/save_key` 目前独立使用 `RUIYI_AI_KEY_DIR`。应保留受管密钥服务或加密引用，PG 中只存标识、状态、指纹、操作人。不得把明文复制进 `sys_model_keys.secret_value`、日志或前端。默认角色与模型供应方不能据 UI 状态推断。

## 任务、分工与验收

- 单独排查 `deploy/ruiyi-lingxing-backfill.service`、对应 timer、`deploy/run-ruiyi-lingxing-local.*`、`lingxing_local_sync.build_bundle/run_local_job/receive`、`lingxing_backfill_worker.publish_job/refresh_operating`、`publish_operating_reports.main` 和 `publish_annual_workbench.publish`。旧推送、回刷和年度重建会重新创建文件。切换时冻结旧写入口、核对最后增量、关闭旧任务调度，再启用 V6 工作进程。
- `v6_legacy`、原始回执采集与导入、`lx_collect`、`v6_product_capture`、`v6_ingest_spool`、`verify_*`、`assemble_reconciliation` 等可在离线迁移或受控暂存环境保留。业务服务不能从它们的输出目录查询。目录缓存、设计评审和独立 CSV 样例应与线上业务入口明确隔离。
- 可按互不重叠的模块并行处理认证与管理命令、规则读写、商品档案与父体分类、坑位历史、两种词状态、回刷调度。规则和档案均原用 profiles 库，需预先约好 PG 模式下的可写性判断。主集成统一处理 `app.py`、路由注册、V6 发布头、经营选区、旧路径阻断、部署开关和失败回退。当前代码中单独存在的 V6 模块不能作为已上线的证据。
- 建议在隔离环境中让所有旧 SQLite、业务 JSON、旧 public DSN 不可用，监测 `sqlite3.connect` 及旧路径的 `stat/open`。分别验证登录、登出、角色权限、停用、规则冲突、个人偏好、总览、日报、商品、问数、广告、巡检、导出、同步和后台重试；另测 PG 故障、无发布、过期令牌与跨日。切回旧版前先确认增量账号状态和已撤销会话不会复活。
