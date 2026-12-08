# 锐一控股 Amazon AI 广告智能运营工作台 — 第一期看板 100% 收官需求与领星一致性核验单

> **提出人**：项目总负责人 / UI 总设计师 / 交互体验师  
> **日期**：2026-12-08  
> **关联原型稿**：[`pilot/docs/prototypes/v5-phase1-closure-prototype.html`](prototypes/v5-phase1-closure-prototype.html)  
> **目标分支与合并发布**：`feature/single-store-pilot-intake`（与本地已完成的「DeepSeek 模型供应方配置」15 个改动文件合并后统一发布至测试服 `https://ruiyi.shcai.top/`）  
> **结算利润红线**：按现有项目节奏，**结算利润模块本期不开启**（保持 `settlement_display_enabled()` 默认关闭，不拉取、不展示）。

---

## 一、 核心交付目标

将第一期单店试点看板推进至 **100% 完整收官状态**，同步解决线上走查与接口审计发现的 4 类关键缺陷，并确保 **API 数据拉取、统计口径、计算公式与页面展示与领星 ERP 100% 一致**：

1. **全站 UI / 交互壳层 100% 一体化**（消除 `/workbench` 与 `/workbench/products` 的割裂体验）；
2. **领星 API 数据 100% 一致性闭环**（修复跨页 FBA 库存快照不一致、全站金额取整精度偏差、同步时间滞后与旧对账记录残留，产出可复核的领星 100% 一致性核验脚本与报告）；
3. **合并发布 DeepSeek 模型方配置与一期全部改动至测试服**（更新 GitHub 远端与测试服 `ruiyi-pilot.service` release，处理旧版报错定时任务，实现一期看板可交付态）。

---

## 二、 详细需求清单（严格对照原型稿落地）

### 需求 A：`/workbench/products` 与 `/workbench` 壳层 100% 一体化（UI/UX 设计要求）

严格参照原型稿 [`v5-phase1-closure-prototype.html`](prototypes/v5-phase1-closure-prototype.html) 的视觉规范与现有 V5 风格（`#0f172a` 240px 侧栏、`#f1f5f9` 画布、`.lx-seg-group` 9 档日期条、双行吸顶顶栏）：

1. **统一左侧导航栏**：
   - `/workbench/products`（`pilot/docs/prototypes/ads-workbench.html` + `product_workbench_routes.py` + `product-operations.js`）补齐与 `/workbench` 完全一致的导航角标（`走势`、`巡检`、待处理搜索词数、`可调参`、`100%`）；
   - 侧栏底部统一展示双源连接状态灯（`领星 OpenAPI 已接入 · PST 时区`、`西柚 MCP 已挂载 · 24h 缓存`）、真实最新校准时间（美西时间）以及 `退出登录` 按钮。
2. **统一顶栏第一行**：
   - 保留店铺、卫浴品类选择器、绿色真实同步状态胶囊（显示当前最新数据采集/发布美西时间，不再停留在 `12/03`）；
   - 右侧统一展示当前登录用户信息（如 `ruiyi-viewer · 管理员`）与 `✦ AI 双核问数` 按钮（角标联动显示当前生效模型供应方或双核标识，点击可直接打开问数或跳转 `/workbench` 抽屉）。
3. **统一顶栏第二行（9 档领星快捷日期分段条）**：
   - 将 `/workbench/products` 原有的裸 `起始 / 截止 / 应用` 替换为与 `/workbench` 完全一致的 **9 档领星快捷日期条**（`今日 / 昨日 / 近7天 / 近30天 / 本月 / 上月 / 今年 / 近一年 / 自定义`）+ 当前区间胶囊 + 红色边框 `美西今天 YYYY-MM-DD · 已结数据截至 YYYY-MM-DD` 标识 + 跨度联动提示；
   - 点击任意快捷档位立即按美西业务日重算并加载对应区间的商品搜索词与广告数据；点「自定义」时弹出/展开起止日期选择并应用；在 `/workbench` 与 `/workbench/products` 之间跳转时自动透传 `start_date`、`end_date`、`category` 等当前筛选状态。

---

### 需求 B：领星数据 100% 一致性修复与全面校验（统计口径 + 计算方法 + 数据展示）

#### B1. 修复 FBA 库存跨页面不一致（严重数据缺陷）
- **当前实测问题**：同一 ASIN `B0F66XSJSM` 在 `/workbench` 运营总览待办（`action-center` 传入 `2026-11-07 ~ 2026-12-06`）显示 `FBA 可售 1 件 · DOS 6 天`（读了 12/03 旧快照），而在运营日报异动与父子体矩阵显示 `FBA 可售 0 件 · DOS 0 天`（读了 12/07 最新快照）。
- **目标改造**：
  - 在 `asin_matrix_routes.py` / `operating_report_store.py` / `overview_routes.py` 中统一库存读取规则：当查询区间为当前最新已结期（`end_date == closed_through` 或当日）或属于当期风险巡检（`action-center`）时，统一使用最新已核验的领星 FBA 库存快照（当前为 `2026-12-07`），确保**运营总览待办、运营日报异动、父子体矩阵三处同一 ASIN 的可售库存、在途库存与 DOS 100% 一致**；
  - 运营总览待办与运营日报异动卡片均显式展示 `库存快照 YYYY-MM-DD`，杜绝运营误判快照时点。

#### B2. 统一全站金额显示精度为 2 位小数（与领星 ERP 视觉 100% 对齐）
- **当前实测问题**：后端 API 返回精确小数（如 `spend = 3748.3800`、`ad_sales = 12519.5200`、`daily spend = 127.1300`），但前端 `v5-workbench.js` / `prototype/index.html` 中对广告花费与广告销售额调用了取整格式（显示 `$3,748`、`$12,520`、`$127`），导致与领星后台比对或手工验算 `ACOS = spend / ad_sales` 时出现视觉偏差。
- **目标改造**：
  - 运营总览 8 张指标卡、运营日报 6 张指标卡与日/周/月经营流水、品类贡献、父子体矩阵、待办花费提示等所有美元金额**统一保留 2 位小数**（如 `$3,748.38`、`$12,519.52`、`$127.13`），百分比指标统一保留 2 位小数（或按口径统一，并在工具提示/验算中精确到 2 位），严格遵循 `tabular-nums` 右对齐；
  - 校验全站公式 100% 遵循「先按原始定点精度汇总分子与分母，再做除法，最后四舍五入」：`ACOS = Σ花费 ÷ Σ归因广告销售额 × 100%`、`ROAS = Σ归因广告销售额 ÷ Σ花费`、`TACOS = Σ试点花费 ÷ Σ试点总销售额 × 100%`、`CVR = Σ广告订单 ÷ Σ点击 × 100%`、`CPC = Σ花费 ÷ Σ点击`、`自然单占比 = Σ(总订单 - 广告订单) ÷ Σ总订单 × 100%`、`DOS = floor(可售库存 × 30 ÷ 近30天销量件数)`。

#### B3. 修复数仓同步状态、顶栏同步时间与 100% 领星对账展示
- **当前实测问题**：`/api/v1/sync/status` 仅读取 12 月 3 日的遗留日志和旧库（显示 `12/03 01:58 美西`、`loaded_days: 31`、`snapshot_days: 1`、`rolling_14d_capture: pending_configuration` 以及旧版 `77201.02` 模拟/早期对账），导致 `v5-workbench.js` 把顶栏与侧栏同步时间覆写为 5 天前的 `12/03 01:58`。
- **目标改造**：
  - 改造 `pilot/sync_status.py` 与前端数仓同步中心渲染逻辑：接入真实在线生效的年度数仓索引 `annual_workbench`（`operations.sqlite` 元数据：364 个已结业务日 `2025-12-08 ~ 2026-12-06`、发布时间、最新库存快照日、`today-observation.json` 最新美西采集时刻，以及 `19,656` 逐日子体 + `117` 月度父体 + `9` 截图区间 = **100.00% 零差对账结果**）；
  - 顶栏 `headerLastSync` 与侧栏 `sidebarLastSync`（含 `/workbench` 与 `/workbench/products`）统一取最新真实同步/观察时刻（如 `12/07 17:59 美西`），彻底告别过期的 `12/03 01:58`。

#### B4. 产出自动化《领星 100% 数据一致性对照核验脚本与报告》
- 新增独立核验脚本（如 `pilot/verify_lingxing_parity.py`），在测试服实际运行，直接对比领星 OpenAPI 原始归档回执（`/var/lib/ruiyi-pilot/annual-evidence/`）与本地/线上工作台全部核心接口返回（`/api/v1/overview/summary-cards`、`/api/v1/overview/trend`、`/api/v1/overview/action-center`、`/api/v1/daily/snapshot`、`/api/v1/daily/anomalies`、`/api/v1/daily/period-logs`、`/api/v1/ads/parent-matrix`、`/api/v1/ai/mcp-chat`、CSV 导出）：
  1. 校验销售/订单/件数在总览、日报、问数、CSV 四入口与领星回执 **0 差额（100% 一致）**；
  2. 校验广告花费、广告销售额、ACOS、ROAS、TACOS、CPC、CVR、自然单占比逐项反算 **0 偏差**；
  3. 校验 FBA 可售库存、在途库存、DOS 在总览待办、日报异动、父子体矩阵三处 **100% 同一快照同一数值**；
  4. 将核验结果写入 `pilot/docs/2026-12-08-lingxing-parity-report.md` 供总负责人验收。

---

### 需求 C：一期 100% 收官、合并发布与定时同步止血

1. **合并提交并部署测试服**：
   - 将上述需求 A、B 与本机工作树中已完成的 **DeepSeek 模型供应方配置**（15 个改动文件）合并整理提交至 `feature/single-store-pilot-intake`，推送 GitHub，并原子发布部署到测试服 `154.217.247.39`（更新 `/www/wwwroot/ruiyi.shcai.top/app/releases/<sha>/pilot` 与 `ruiyi-pilot.service`）；
   - 验证测试服 `https://ruiyi.shcai.top/workbench`、`https://ruiyi.shcai.top/workbench/products` 与所有 API 正常响应、2 位小数展示、统一 9 档日期条、统一 `2026-12-07` FBA 快照、最新同步时间、DeepSeek 配置读写全部生效。
2. **止血本机旧定时任务与明确每日自动同步方案**：
   - 本机 Windows 计划任务 `\RuiyiPilot-LingxingDaily` 因指向旧版 `b96c66a2` 与失效出口 IP 每分钟报错（`exit=2`），请停止/清理该报错旧任务，避免继续刷错误日志；
   - 在文档与部署脚本中固化基于固定出口中转（`211.101.234.37`）的每日采集与原子发布入口（`collect_workbench_today.py` / 年度滚动更新说明），使一期每日同步链路清晰可运行。

---

## 三、 严格测试与研发纪律（必须遵守）

1. **严禁开发途中反复跑测试**：在需求 A、B、C 的全部代码修改完成之前，**不得反复执行测试套件或 CI**。
2. **仅允许 2 次集中测试**：
   - **第 1 次（模块开发全部完成后）**：本地一次性执行静态语法检查 + 完整单元测试集 + 领星 100% 一致性核验脚本；
   - **第 2 次（合并发布上测试服后）**：在 `https://ruiyi.shcai.top/` 上做一次性全量收官验证（含真机页面走查与 `verify_lingxing_parity.py` 线上复核）。
3. **汇报规范**：完成后统一向项目总负责人提交修改清单、线上发布版本号、领星 100% 一致性核验报告与线上截图证据（无需向外部 Gemini 会话发消息）。
