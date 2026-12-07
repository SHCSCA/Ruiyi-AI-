# 单店广告日报开发版

该目录提供美国站单店试点的运营总览、日报、FBA 库存、广告活动和关键词工作台。私有试点使用已发布的真实领星日包和西柚关键词证据。标准化 CSV 导入和内置 DEMO 店铺用于独立联调。

[指标与算法](metrics.md)记录领星字段映射、聚合方式、缺失值处理及利润报表口径。

## 前端与交互原型

前端以仓库的 [V5 交互原型](../prototype/index.html) 为准。私有试点复用侧栏、全局店铺与品类筛选、美西日期预设、订单或件数切换和广告子页签。总览按原型用一张趋势图叠加最多四项指标，时间对比展示同一指标的本期和前期。鼠标指到日期可查当天数值，也可展开每日数据。图表和品类条使用试点接口返回的数据及归因暂定状态。

## 按商品查看广告与搜索词

| 运营入口 | 数据和计算口径 |
| --- | --- |
| 父子体矩阵 → 调整父体分类 | 按店铺和父 ASIN 持久保存人工分类，支持搜索、批量修改、待分类和恢复默认。子体继承父体选择，总览、日报、搜索词和商品广告使用同一分类。默认映射以领星核对的试点产品为准。 |
| 矩阵行 → 搜索词 | 按美西业务日、店铺、可核验的广告账号、活动及广告组关联整组推广商品。唯一子体可以直接归属。多个子体都属于同一试点父体时只在父体汇总。跨父共享、证据不足、已识别试点外商品有独立入口。归属按日判定后再合计。勾选、复核标记与导出沿用当前筛选。 |
| 矩阵行 → 广告 | SP、SD 从父体展开到子体、活动和组。父体花费为各子体推广花费之和。ACOS 为同区间总花费除以总广告销售额，ROAS 为其倒数，分母为零时留空。支持 ASIN、MSKU、活动名或编号、组编号、广告类型和状态筛选，组合及投放方式取实际设置字段。 |
| 品牌广告与归属缺口 | SB 整体活动和已识别 SBV 创意分别查看。显示实际覆盖天数与创意缺口。日预算来自活动观测或明确标注的配置快照，仅在活动行展示。多个商品共用预算时标出共享范围。 |
| 单品档案 | 管理员与运营可以保存变体角色，刷新已绑定核心词的坑位。页面反馈缓存、缺词、停售或上游失败。采购与头程、佣金、履约费与结算毛利待接入领星 MSKU 利润报表后启用。 |

PostgreSQL 保留日级推广商品关系和当日原包摘要。SQLite 保存父体分类、单品档案和搜索词复核标记。历史推广关系可从同一已验收入仓的本机领星日包恢复。新增闭合日随现有本机采集链路入仓。历史原包缺失的字段在筛选器中提示暂无来源数据。

## 一期数据接口清单

领星 OpenAPI 由已加入白名单的 Windows 本机发起。测试服通过受限 SSH 接收采集包，校验店铺、父子体、业务日期与来源后再入仓。已结束业务日按美西时间统计，金额使用美元。FBA 库存和预算配置保留各自的实际采集时间。西柚 MCP 查询走测试服的私有缓存和配额校验。

| 数据 | 领星接口或西柚工具 | 更新方式 | 页面及主要字段 |
| --- | --- | --- | --- |
| 店铺和父子体 | `/erp/sc/data/seller/lists`、`/erp/sc/data/mws/listing` | 首次确认授权店铺，日回刷末日采集 Listing 校验范围 | 父子体核验。店铺 SID、父子 ASIN、卖家 SKU 和在售状态，纳入已确认的停售子体。 |
| FBA 库存 | `/basicOpen/openapi/storage/fbaWarehouseDetail` | 每日采集当时库存并保留原始采集时间 | 父子体核验。可售、预留和各阶段在途。可售库存结合销量计算可售天数。 |
| 经营日指标 | `/erp/sc/data/sales_report/asinDailyLists`、`/bd/productPerformance/openApi/asinList` | 每日回刷最近 14 个已结束的美西业务日，另取 7 天和 30 天抽审基准 | 运营总览与日报。销售额、订单量、销量与经核对的广告汇总字段。 |
| 广告明细 | `spProductAdReports`、`sdProductAdReports`、`spCampaignReports`、`sdCampaignReports`、`hsaCampaignReports`、`hsaPurchasedAsinReports`、`listHsaProductAdReport` | 商品、活动与创意日报随 14 天窗口回刷 | 日报与父子体核验。花费、归因销售额、广告订单和售出件数。活动页可查看 SP、品牌广告合计和已核验 SBV。 |
| 广告预算和创意类型 | `spCampaigns`、`sdCampaigns`、`hsaCampaigns`、`hsaProductAds` | 取回刷当次配置快照 | 广告活动。按实际采集时间保存预算，按广告账号、活动、广告组和创意 ID 核对 SBV 分类。 |
| SP 搜索词 | `/pb/openapi/newad/queryWordReports`，分别取 `keyword` 与 `target` | 随 14 天窗口回刷并保留人工复核标记 | 搜索词清洗与否定词交接。点击、花费、归因数据、匹配方式和经核验的子体归属。 |
| ABA 和核心词排名 | `get_keyword_info`、`get_asin_keywords_daily`、`get_asin_keyword_rank_trends` | 按需从缓存或西柚取数，排名按已绑定的子体和核心词保存快照 | 搜索词清洗、单品档案和早会简报。关键词 ABA、自然位和广告位。 |
| 今日小时数据 | `performanceTrendByHour`、`spTargetHourData` | 运营总览请求后由本机领取，结果在 Redis 缓存最多 5 分钟 | 运营总览「今日」。试点子体 ASIN360 暂定销售和已核验 SP 活动的小时样本。 |

日回刷、失败重试与快照关联以[美西每日自动回刷](#美西每日自动回刷)为准。领星结算利润留作[后续扩展](#结算利润成本和退货率扩展)。

## 本机或测试机启动

使用 Python 3.11 或以上，在本目录运行下列命令。服务默认仅监听本机回环地址，适合本地测试或通过已有 SSH 隧道访问。数据库默认建在 data/pilot.sqlite3，可通过 RUIYI_PILOT_DB 指定其他路径。

```bash
python -m venv .venv
. .venv/bin/activate
python -m pip install -r requirements.txt
python -m uvicorn app:app --host 127.0.0.1 --port 8765
```

打开 [本机试点](http://127.0.0.1:8765)，点「导入样例并查看 DEMO 日报」。样例使用 2026-11-29，合计花费 60 美元、广告销售额 180 美元、2 单、3 件。再次导入同一文件，已有相同记录应为 2 条。本地样例可在未配置账户文件时运行。测试服务器使用私有账户访问。

### 试点登录与角色权限

从 [试点看板](https://ruiyi.shcai.top/) 用试点账户登录，进入运营总览。浏览器通过同一 HTTPS 域名请求数据接口，登录会话最长 8 小时。服务器应用监听 `127.0.0.1:8765`，管理员也可以通过已有 SSH 通道进行本地转发。调用接口时可向 `POST /api/v1/auth/token` 提交用户名和密码，使用响应中的 JWT 随后以 `Authorization: Bearer <token>` 访问，有效期 30 分钟。`GET /api/v1/auth/me` 查看当前身份，`POST /api/v1/auth/logout` 使当前会话或令牌失效。修改账号密码、角色或停用账号时，原有会话失效。

工作台用同一份 [V5 原型源码](../prototype/index.html) 渲染布局和操作，`/v5-workbench.js` 接入数据。试点版本位于服务器 `/www/wwwroot/ruiyi.shcai.top/app/releases/<提交号>`，与原型静态文件一起归入该虚拟主机目录。

经营风险卡片按子 ASIN 显示领星 Listing 的 `small_image_url`。首图目录 `listing-images.json` 与数仓的私有 Listing 文件放在同一目录，按已确认店铺和试点 ASIN 从原始回执生成。 [总览指标覆盖和计算](metrics.md#总览指标卡和趋势)

| 角色 | 权限 |
| --- | --- |
| `viewer` 只读 | 查询、导出和双核问数。 |
| `operator` 运营 | 另可导入日报和搜索词、更新复核标记与单品档案、请求西柚查词和排名刷新。 |
| `admin` 管理员 | 另可修改店铺规则、提交或重试领星回刷。 |

测试服务器的账户库为 `/var/lib/ruiyi-pilot/auth/accounts.sqlite3`。已授权的服务器管理员可从当前版本的 `pilot` 目录，以 `ruiyi-pilot` 服务账户运行 `authctl.py --db <账户库> add <用户名> --role viewer|operator|admin`。终端会交互确认密码。`reset` 可重设密码及角色，`disable` 可停用账户。签名密钥通过 systemd `LoadCredential` 供服务读取。已启用登录且配置不完整时，接口返回服务不可用。 [部署配置](../deploy/ruiyi-pilot-auth.conf) · [systemd 凭据说明](https://manpages.ubuntu.com/manpages/noble/man5/systemd.exec.5.html)

## 使用测试站的 PostgreSQL

在测试服务器登录终端，从已授权的项目 Config 或服务管理器将连接参数注入当前进程。连接使用标准 libpq 设置（PGHOST、PGPORT、PGUSER，以及既有的认证设置）。建库命令需要本机可执行的 psql；连接账户需有创建新测试库的权限，目标库已存在时只需库内的相应权限。以下命令在 pilot 目录执行。

```bash
python3 postgres_bootstrap.py
```

默认目标库为 `ruiyi_ads_test`。如果 Config 已指定其他独立测试库，用 `RUIYI_TEST_DATABASE` 指定经确认的测试库名，或传 `--database`。工具创建或复用 `public.pilot_ads_daily`，使用临时记录核验四位金额、缺失订单、读取和事务回滚。输出只包含实际目标库、表名和核验结果。重复运行应返回 `created: false`。

使用管理员已建立的锐一试点库 `ruiyi` 时，执行 `python3 postgres_bootstrap.py --database ruiyi --existing-only`。此模式只连接现有数据库。启动日报服务时同时设置 `RUIYI_TEST_DATABASE=ruiyi` 和 `RUIYI_PILOT_USE_EXISTING_DATABASE=1`。服务账号只需读取、新增和更新日报明细。

在同一个配置环境启动 PostgreSQL 版日报：

```bash
python -m pip install -r requirements-postgresql.txt
export RUIYI_PILOT_BACKEND=postgresql
python -m uvicorn app:app --host 127.0.0.1 --port 8765
```

若设置了 PGDATABASE，其值应与目标测试库相符。服务在每次读写前确认当前库名，连接故障时返回错误。保持数据目录和配置文件只对后台进程开放。

## 导入试点数据

下载页面中的样例查看表头。使用 UTF-8 CSV，金额使用美元，日期使用美国太平洋时间的业务日期。单次文件上限 5 MiB，可按日期拆分。将自己数据的店铺标识和页面店铺标识填成同一值；如 CSV 省略 store_id 列则采用页面输入。临时业务标识可以先用来核验，之后由运营确认与领星 sid 的对应关系。

| 字段 | 填写口径 |
| --- | --- |
| report_date、ad_type | YYYY-MM-DD；广告类型可用 SP、SB、SBV 或 SD |
| campaign_id、ad_group_id、child_asin | 活动 ID、广告组 ID、推广商品子 ASIN。先汇总至上述粒度再导入 |
| impressions、clicks | 曝光及点击次数 |
| spend、ad_sales | 广告花费、归因广告销售额，最多 4 位小数。页面显示 2 位，导出保留原始精度 |
| ad_orders、ad_units | 广告订单数和售出件数分列；未知订单数留空。零订单填写 0 |

同一店铺、日期、广告类型、活动、广告组、子 ASIN 对应一条记录。重传时更新已有行，同时保留本次文件以外的记录。同一文件内重复键、数值冲突时整批拒绝。总 ACOS 按合计花费和广告销售额计算；任一明细缺订单数时，当日合计订单数和 CVR 都显示待补充。这里导出广告日报明细，搜索词否定清单属于后续独立功能。

试点已用领星 MCP 拉取一个子 ASIN 在 2026-11-16 至 2026-11-29 的两轮独立快照，每轮 406 条源明细、378 条日报记录。第二轮导入零新增，14 天合计与 CSV 逐日回读通过。一次受控的归因回补测试仅更改原业务键对应的记录，核验后恢复源数据。证据摘要保存在测试服务器私有目录 `/var/lib/ruiyi-pilot/evidence/lingxing-mcp-14d-2026-11-29.json`。

## 只读 MCP 联调

通过测试机现有的密钥管理方式注入 LINGXING_MCP_KEY 和 XYDC_MCP_TOKEN。以下命令在服务器命令行运行，不需要模型 API。请勿向仓库上传真实报表、密钥及联调原始响应。

```bash
python mcp_check.py all
python mcp_check.py lingxing --tool-schema ad_auth_shops
python mcp_check.py lingxing --tool-schema ad_campaign_product_report
python mcp_check.py lingxing --read-shops
```

前者核验服务握手、工具目录及参数字段。后续命令查领星的授权店铺和推广商品报告参数。现场工具定义匹配后，最后一条查询授权店铺。项目分别记录 sid 候选与广告 profile_id，由运营选定试点。无法识别接口字段时输出 pending_contract。退出码 0 为指定检查通过，1 为失败，2 为配置或字段待核验。西柚已验证关键词 ABA、ASIN 自然位和广告位字段，现场契约归档在测试机私有目录。

试点的出站 MCP 客户端在建立 HTTPS 连接前检查服务地址、RPC 方法、真实工具名和入参字段。领星允许通过 `search` 查已登记的授权店铺或推广商品报表契约，通过 `action` 只执行已核验的无参授权店铺查询。西柚允许 `get_keyword_info`、`get_asin_keyword_rank_trends` 和 `get_account_credit_quota`。写入工具、未登记的工具、复合或嵌套的工具指令会在试点服务器内拒绝。V5 后续增加的路由按真实工具契约逐项登记，工具目录中出现的名称仍需通过出站检查。

### 西柚日排名与 7 天变化

在服务器完成下方缓存配置并设置 `XYDC_MCP_TOKEN` 后，以下命令取得西柚日趋势，把已结束的美西业务日排名保存到私有试点库。将示例子 ASIN 和关键词换成需要跟踪的组合。

```bash
python xiyou_rank_history.py capture --database /var/lib/ruiyi-pilot/evidence/xiyou-ranks.sqlite3 \
  --asin B0CHILD001 --keyword 'rain shower system' --end-date 2026-11-29
```

用相同参数执行 `show` 时只读本地，适合重复查看。每轮读取期末日至七天前的 8 个自然日，按美国站、子 ASIN、关键词、业务日和排名类型保存最新有效结果。缺少确切日期的自然位或广告位时，相应的变化值留空。缓存命中保留原采集时间，重复写入同一份证据计为零变更。试点排名历史存储于私有库，正式历史表按 V5 数仓阶段实施。 [西柚日趋势与调用计费](https://platform.xydc.com/docs/billing)

### 西柚查询缓存和每日配额

试点关键词与排名查询先查 Redis，再查 PostgreSQL，最后按配额直查西柚。PostgreSQL 命中会以剩余有效期回填 Redis，24 小时从直查成功时起算。试点使用独立的 `ruiyi_xiyou_pilot` 模式。通过服务器私有环境配置 `RUIYI_XIYOU_CACHE_DSN`、`RUIYI_XIYOU_CACHE_DATABASE`、`RUIYI_XIYOU_REDIS_URL` 和 `XYDC_MCP_TOKEN`。

```bash
python -m pip install -r requirements-xiyou-cache.txt
python xiyou_keyword.py init
python xiyou_keyword.py lookup --keyword 'shower head' --clicks 30 --ad-orders 0
```

日配额默认 1,000 次，可用 `RUIYI_XIYOU_DAILY_QUOTA` 设置。以美西日为单位，达到 80% 输出预警状态，达到 95% 后的新查询仅使用缓存。Redis 保留当日计数供观测，PostgreSQL 原子预留调用次数并记录审计，避免重启或并发使配额被重复使用。需要直查而额度已达阈值时，返回 `QUOTA_EXCEEDED` 并提供最近一份过期快照（如有）。直查失败也记录当次尝试。项目次数和西柚按工具返回的 Credits 分别核对。 [西柚 MCP 计费说明](https://platform.xydc.com/docs/billing)

从试点日报进入 `/sync` 可查看当日西柚请求、缓存、直连和最后成功刷新时间，以及领星回刷、快照与抽审记录。查询条目按实际处理的关键词或日期计数，批量查词的一次上游尝试计一次直连。有审计记录的有效 Redis 和 PostgreSQL 命中进入命中率分子，过期快照与配额拦截分别计数。没有查询时命中率留空。项目日配额和达到熔断前的剩余直连次数分别展示，页内刷新读取现有记录。

#### 测试服务器常驻缓存

测试机的私有试点通过独立的 `ruiyi-xiyou-postgres.service` 和 `ruiyi-xiyou-redis.service` 使用 Unix 套接字。PostgreSQL 数据与调用审计保存在 `/var/lib/ruiyi-xiyou-postgres`，重启后仍可读取。Redis 自身重启后从 PostgreSQL 回填尚未过期的记录。两个缓存服务与试点应用使用 `ruiyi-pilot` 账户，各自的套接字仅供该账户及系统管理员访问。

从与服务器版本匹配的代码发布目录执行 `bash deploy/install-pilot-xiyou-cache.sh`。脚本使用测试机现有的 PostgreSQL 和 Redis 可执行文件，初始化独立数据库，再接入试点应用。重复执行会复用已有数据并重新核验状态。应用配置由 `/etc/ruiyi-pilot/xiyou-cache.env` 提供。已轮换的西柚 `XYDC_MCP_TOKEN` 通过可选的 `/etc/ruiyi-pilot/xiyou-token.env` 注入，该文件由管理员私下配置并限管理员读取。缓存和监控可以先运行，缓存缺失时的自动直连等服务端令牌就绪后使用。

试点已有 10 次相同美国站关键词的串行直连样本，P50 为 702 ms，P95 为 798 ms，该轮观测到的账户已用 Credits 增量为 0。样本摘要保存在测试服务器私有目录的 `xiyou-keyword-latency.json`。西柚 `get_account_credit_quota` 可查看账户周或月周期额度、已用、剩余及重置时间。归档的 ASIN 日级反查契约注明 `page_size` 为 1–10,000，设置为 10,000 时只可请求第 1 页。该上限取自工具契约，满页返回和平台 QPS 仍需核验。 [西柚账户额度与 ASIN 反查计费](https://platform.xydc.com/docs/billing)

### 搜索词清洗工作台

从试点日报页进入搜索词清洗，或打开试点服务的 `/search-terms`。可先加载内置样例。手工导入使用与样例同列的 UTF-8 CSV，按店铺和已结束的美西业务日上传。活动、广告组、子 ASIN、匹配方式和搜索词组成跨日复核键。来源尚未确认子 ASIN 或品类时可留空。相同业务日的手工记录可覆盖重传，复核标记单独保存。

可按日期、品类、匹配方式及规则筛选，逐条或批量查词，批量标记待否定或待扩词并导出。每次可选最多 20 条，重复关键词合并查词，已缓存的关键词跳过直查，剩余词每组最多 10 个。ABA 同时提供可用的西柚周搜索量，点击已归属子体的排名链接可查看单品核心词的自然位和广告位。访问列表和导出均只读已有情报。高点击无单的词若仍缺可用 ABA 值，即使已标为待否定，也会显示暂缓导出。过期 ABA 快照可查看，规则继续显示待核实。

试点词表和复核状态存入服务端私有文件，可通过 `RUIYI_SEARCH_TERM_DB` 指定。接口为 `/api/v1/ads/search-terms`，另提供 `/import`、`/enrich-xiyou`、`/mark-status`、`/export`。导出的候选词表供人工复核。

#### 否定词交接

在运营日报选择「复核当日品类否定词」，可带入店铺、品类和日报显示的美西业务日。搜索词页按筛选条件标记「待否定」，再点「预览否定词 CSV」。预览显示可交接的广告组精准否定条数、暂缓原因和 ABA 排名。下载时重新计算规则和缓存证据。预览结果变化后需要刷新再下载。演示店铺的下载文件名带 `-demo`。

`GET /api/v1/ads/search-terms/negative-preview` 返回可导出及暂缓的预览、完整计数与 `revision`。带同一组筛选条件和 `revision` 调用 `GET /api/v1/ads/search-terms/export?view=negative-handoff`，可流式下载 UTF-8 CSV。CSV 含 `Campaign ID`、`Ad Group ID`、`Keyword text`、`Match type` 及试点日期、子体、ABA 和来源行数。运营可将对应字段填入 Amazon Ads 下载的 Sponsored Products 批量表，活动和广告组 ID 按文本读取以保留全部位数。 [否定词交接口径](metrics.md#sp-否定词交接) · [Amazon Ads 批量表说明](https://advertising.amazon.com/API/docs/en-us/bulksheets/2-0/understand-bulksheets-data)

#### 以领星日包回刷工作台

用同一家美国站试点店铺的范围 JSON 和已采集的 `lingxing-sources-YYYY-MM-DD.json`。例如在 `pilot` 目录执行以下命令。`--database` 与试点服务的 `RUIYI_SEARCH_TERM_DB` 使用同一私有路径。命令将各日输入摘要、原始条数、待确认条数和新增、更新、移除、无变化的计数输出到标准输出，可重定向到服务端私有日志。

```sh
python import_lingxing_search_terms.py --scope "$PILOT_SCOPE" --captures "$PILOT_CAPTURE_DIR" \
  --database "$RUIYI_SEARCH_TERM_DB" --end-date "$PILOT_PACIFIC_END_DATE" --days 14
```

支持 1、14 和 30 个连续的闭合业务日。每个日包须同时包含成功采集的 SP 关键词和商品投放或关键词组搜索词来源，成功且为空的报表可清除旧的领星日记录。缺包、店铺不符或重复明细会拒绝整批。同日只替换此前由领星日包写入的明细，手工上传与领星日包的相同复核键发生冲突时会明确拒绝覆盖。相同键的复核标记会保留，首次回刷后店铺标识与领星 `sid` 固定绑定。

已核验的子体归属可通过 `--target-mapping` 传入。文件包含店铺 `sid` 及 `assignments` 列表。每项包含 `campaign_id`、`ad_group_id`、`target_type`（`keyword` 或 `target`）、`target_id`、`child_asin`、核验依据 `evidence`，以及可选 `category`（`shower`、`faucet` 或 `tub`）。仅接受试点范围中的子体，归属依据须覆盖整个导入区间。先按活动和广告组查看未确认的记录，页面会标注「子体待确认」并暂缓否定词导出。核验后回刷会按子体生成新的复核键，须在新键上复核。

## 领星 OpenAPI 单日探针

真实采集和网络探针均在白名单 Windows 本机执行。正式回刷使用[本机采集入口](#通过白名单本机采集并更新测试服)，应用凭据保存在测试服私有配置中，由受限 SSH 临时读入本机采集进程。以下单日探针用于已有授权配置的本机联调环境，指定一个已结束的美西业务日后读取该店的 SP 推广商品报表。

链路排查在 Windows 本机查看实际公网出口和 HTTPS 响应。领星白名单填写本机实际使用的公网 IPv4。若未收到 HTTP 状态，再排查本机到 OpenAPI 域名的 443 路径。应用授权以取令牌结果为准。 [领星 API 信息查询与白名单配置](https://apidoc.lingxing.com/new/guides/app-id/)

```powershell
curl.exe -4fsS --max-time 12 https://toolbox.lingxing.com/api/getIp
python .\lingxing_openapi_probe.py --check-connection
```

退出码 0 表示已收到 HTTPS 响应，1 表示连接超时或网络请求失败，2 表示状态记录写入失败。收到 HTTP 4xx 或 5xx 仍证明 HTTPS 已连通，应用权限以实际获取令牌结果为准。

应用凭据和白名单就绪后，可先核对 OpenAPI 授权的美国站店铺。此步仅需 `LINGXING_OPENAPI_APP_ID` 和 `LINGXING_OPENAPI_APP_SECRET`。摘要显示美国站店铺数和其中可用的广告店铺数。提供 `--output` 后，SID、名称及授权状态写入私有 JSON。再用运营确认的店铺设置单日探针中的 `LINGXING_OPENAPI_SID`。 [领星 OpenAPI 店铺列表及 SID](https://apidoc.lingxing.com/new/api-docs/BasicData/SellerLists/)

```powershell
$ruiyiEvidence = Join-Path $env:LOCALAPPDATA 'RuiyiPilot\reports'
New-Item -ItemType Directory -Path $ruiyiEvidence -Force | Out-Null
python .\lingxing_openapi_probe.py --list-us-stores --output (Join-Path $ruiyiEvidence 'openapi-us-stores.json')
```

```powershell
python .\lingxing_openapi_probe.py --date 2026-11-29
```

探针用游标获取完整报表，核对返回行数、业务日期和广告 ID。它分别执行订单数与销量件数映射，汇总到活动、广告组和推广子 ASIN。终端只输出状态、源行数、汇总行数、缺订单数的分组数及 7 天归因字段覆盖。缺配置时输出 `pending_configuration`，不发网络请求。

如需导入测试日报做逐字段对账，可在已有的私有目录写入标准化 CSV。文件名已占用时选择新文件名。

```powershell
python .\lingxing_openapi_probe.py --date 2026-11-29 --store OPENAPI-CHECK --output (Join-Path $ruiyiEvidence 'openapi-sp-2026-11-29.csv')
```

鉴权、签名、分页及 CSV 回读已用模拟响应覆盖。真实店铺授权后，按相同日期和 SP 报表口径核对领星返回基础字段以及 7 天归因字段，再扩到其他广告类型和 14 天正式回刷。[领星接入指南](https://apidoc.lingxing.com/new/guides/new-instructions/) · [领星 SP 广告商品报表](https://apidoc.lingxing.com/new/api-docs/newAd/report/spProductAdReports/)

### 查验多路原始报表

沿用白名单 Windows 本机的探针配置。下列命令采集同一店铺的 Listing 父子体、ASIN 日销售额、销量和订单量、FBA 可售库存、SP 与 SD 商品及活动报表、SB 活动与购买归因、SB 创意统计与分类证据、三类活动预算快照，以及 SP 关键词和商品投放的搜索词报表。可追加 `--source` 选取指定来源。

```powershell
python .\lingxing_sources_probe.py --date 2026-11-29 --output (Join-Path $ruiyiEvidence 'lingxing-sources-2026-11-29.json')
```

单次取令牌供各来源复用。活动日表、商品日表和广告配置使用游标分页。SB 创意日表、Listing、销量统计和 FBA 使用偏移量分页。终端输出各来源状态、行数和字段覆盖，证据 JSON 保存用于对账的必要明细。某个来源被拒绝或返回异常时，报告保留其他已成功来源及失败原因。授权成功且返回空表时显示 `empty_source`。

Listing、FBA、活动预算和创意配置均带实际采集时间。FBA 使用可售字段，共享仓分开标记。SP 与 SD 活动日报保留 7 天与 14 天的归因字段及非空行数。SB 活动花费与购买 ASIN 的 14 天归因数据保留各自粒度，子体分摊待和领星商品表现核对。SP 搜索词按关键词、商品投放分开采集，子 ASIN 映射待核对。

同一日包同时取得 SB 创意日表和配置时，按广告账号、活动、广告组、创意 ID 匹配 `creative.type`，报告 SB、SBV、类型未知与匹配失败的行数。匹配结果以采集时创意配置为依据，历史类型仍待核对。

[领星 Listing](https://apidoc.lingxing.com/new/api-docs/Sale/Listing/) · [亚马逊销量统计](https://apidoc.lingxing.com/new/api-docs/Statistics/AsinDailyLists/) · [FBA 库存明细](https://apidoc.lingxing.com/new/api-docs/Warehouse/FBAStock_v2/) · [SD 商品报表](https://apidoc.lingxing.com/new/api-docs/newAd/report/sdProductAdReports/) · [SB 活动报表](https://apidoc.lingxing.com/new/api-docs/newAd/report/hsaCampaignReports/) · [SB 购买归因](https://apidoc.lingxing.com/new/api-docs/newAd/report/hsaPurchasedAsinReports/) · [SP 搜索词报表](https://apidoc.lingxing.com/new/api-docs/newAd/report/queryWordReports/)

[SP 活动日报](https://apidoc.lingxing.com/new/api-docs/newAd/report/spCampaignReports/) · [SD 活动日报](https://apidoc.lingxing.com/new/api-docs/newAd/report/sdCampaignReports/) · [SB 创意日报](https://apidoc.lingxing.com/new/api-docs/newAd/report/listHsaProductAdReport/) · [SB 创意配置](https://apidoc.lingxing.com/new/api-docs/newAd/baseData/sbAdHasProductAds/)

### 批量采集 14 天与 30 天验收证据

日常取数使用[白名单本机自动回刷](#美西每日自动回刷)。需要独立取证时，在白名单本机从期末向前取连续的已结束美西业务日。14 天模式采集 SP、SD、SB 报表、SB 创意日报和两类 SP 搜索词。两种模式都在最后一个日包附当前活动与创意配置。30 天模式还采集销售额、订单数、销量与产品表现流量字段，并在最后一个日包附 Listing 和当时的 FBA 库存快照。

```powershell
$ruiyiFirst = Join-Path $ruiyiEvidence 'rolling-first'
$ruiyiSecond = Join-Path $ruiyiEvidence 'rolling-second'
$ruiyiCaptures = Join-Path $ruiyiEvidence 'captures'
New-Item -ItemType Directory -Path $ruiyiFirst, $ruiyiSecond, $ruiyiCaptures -Force | Out-Null
python .\lingxing_capture_batch.py --days 14 --end-date 2026-11-29 --output-dir $ruiyiFirst
python .\lingxing_capture_batch.py --days 14 --end-date 2026-11-29 --output-dir $ruiyiSecond --compare-dir $ruiyiFirst
python .\lingxing_capture_batch.py --days 30 --end-date 2026-11-29 --output-dir $ruiyiCaptures
```

一个日包的全部必需来源采集成功后，才写入 `lingxing-sources-YYYY-MM-DD.json`。遇到失败日期时结束本轮，已完成的日包保留。用原目录续跑会校验其店铺、日期和必需来源，跳过已有的完整日包。独立回刷使用新目录，可与上轮同窗口比较各日证据行数和指纹。有新增必需来源的版本使用新目录重新采集。指纹根据日表行数与字段计算，忽略采集时间、行顺序及当前配置和库存快照。

批次按顺序请求，同一轮复用令牌。获取令牌或读取库存、广告等数据时，遇到连接失败、请求超时、连接中断或 HTTP 502、503、504，分别在 1 秒和 3 秒后重试。HTTP 429 或领星限流码沿用 5、15、45 秒退避。证书校验、鉴权、权限和白名单错误直接报告。当前来源的重试用完后结束本轮，保留已完成日包，待取日期下次继续。每轮的私有清单记录耗时、请求次数、短暂故障次数、限流次数、退避时长、每日报表行数及失败来源。30 天日包可以直接交给下面的对账整理程序。

#### 在同步监控查看最近采集

`/sync` 读取测试服保存的定时回刷、每日快照和对账记录。独立执行 `lingxing_sources_probe.py` 或 `lingxing_capture_batch.py` 时，可用 `--status-dir` 让本机保留任务结果，便于排查实际来源覆盖、失败日期和待补日期。

测试机使用 `/var/lib/ruiyi-pilot/lingxing-status`，目录归 `root:ruiyi-pilot` 并使用 `2770` 权限，供试点账号写入和读取。创建目录后，将 `deploy/ruiyi-pilot-lingxing-status.conf` 安装进试点服务的 systemd 配置目录。状态日志保留各次运行的简要结果，报表明细、店铺编号和上游错误正文继续独立存放于私有取证目录。同步监控的数仓快照天数由正式快照流程提供。

#### 验证 14 天广告明细回刷

同一店铺、同一美西期末各独立采集一轮。从同店铺的来源证据中提供已成功的 Listing 文件，核对试点范围内每个子 ASIN 的父体。两轮日包的采集时间依次衔接，使用前一轮复制件会被拒绝。范围文件中的 `end_date` 与两轮采集期末相同。

```bash
python verify_lingxing_rolling.py --scope "$PILOT_SCOPE" --listing-capture "$PILOT_LISTING_CAPTURE" \
  --first "$PILOT_ROLLING_FIRST" --second "$PILOT_ROLLING_SECOND" \
  --output "$PILOT_EVIDENCE_DIR/rolling-replay.json"
```

核验程序在输出目录下创建临时 SQLite 试点账本。它按业务日覆盖 SP 和 SD 推广商品明细，经日报读回逐键核对，再重放每一轮。回刷前后按新增、修正、保留和移除计数，重复回刷须为零变更。基础字段中的广告订单与售出件数分开读回，记录缺单字段和一单多件的记录数。报告还记录每日源行数、指纹、采集时间，以及 SP 7 天、SD 14 天归因字段在源数据中的非空行数。成功退出代表所给日包通过 SP/SD 商品回放核验。两轮均无试点商品记录、父子体映射有缺失或日包未独立重拉时，需要补齐证据。活动、搜索词和每日不可变快照的数仓验收按各自的入库流程核验。

### 观察美西今日的小时数据

联调时，在白名单 Windows 本机使用同店铺的 Listing 证据和试点范围。日期按美西时区计算。可追加 `--asin` 从试点子体中缩小取样。要同时观察 SP，追加 `--sp-campaign`，活动和广告账号须包含在同一个证据文件的 SP 活动配置里。

```bash
python lingxing_today_probe.py --scope scope.json --listing-capture lingxing-sources.json --output today-observation.json
```

程序记录采集起止、请求耗时和最近有指标的小时。核验上游同步延迟需要真实业务事件或领星回传的更新时间。 [ASIN360 小时销售](https://apidoc.lingxing.com/new/api-docs/Statistics/performanceTrendByHour/) · [SP 投放小时数据](https://apidoc.lingxing.com/new/api-docs/newAd/report/spTargetHourData/)

运营总览选择「今日」时，`GET /api/v1/overview/today` 按当前已发布店铺、品类和美西今日读取暂定汇总与小时明细。缓存缺失时页面先显示同步中。白名单 Windows 本机通过现有 `RuiyiPilot-LingxingDaily` 每分钟领取任务，优先处理日报回刷，再通过现有受限 SSH 上传小时快照。测试服核对当前试点范围、美西日期与采集时间，仅在 Redis 发布自采集结束起最多 5 分钟的缓存。日报、库存快照与历史对账使用已结束业务日的数仓记录。

日累计按各子体的领星日汇总求和，小时按同小时逐子体求和。某子体缺少相应数值时，对应汇总留空，明确返回的零值参与计算。服务端在 `RUIYI_LINGXING_TODAY_SP_CAMPAIGNS` 配置逗号分隔的已核验 SP 活动 ID，并通过 `RUIYI_LINGXING_TODAY_SP_EVIDENCE_FILE` 指向同店已发布取数包，活动需能在 `sp_campaign_settings` 查到广告账号。页面标明活动数，只汇总能归入试点子 ASIN 的 SP 明细。SB、SBV、SD 和 ACOS、TACOS 按已结束业务日查看。 [小时数据口径](metrics.md#今日暂定小时汇总)

## 对账 3 个父体的 30 天数据

使用领星同店铺、同日期、美元口径的报表作为基准。按运营确认的父子体清单，把独立导出的领星基准和试点结果分别整理为 UTF-8 CSV。业务日期统一为美西，库存字段填写双方同一快照时点的 FBA 可售数量。试点结果使用逐日子体明细，领星基准支持逐日明细或子体的 30 天汇总。

```text
store_id,report_date,parent_asin,child_asin,currency,total_sales,spend,ad_sales,ad_orders,ad_units,fba_available
```

日期区间以 `end_date` 结束，向前包含 30 个已结束的美西业务日。每个子 ASIN 每个业务日一行。确定无业务的日期填写已核实的零，缺失字段留空，由验收程序报出。库存快照时间用 `inventory_date` 对齐两份证据，默认与区间期末同日。库存日期在区间外时，按子 ASIN 单独增加库存快照行，日指标列可留空。

范围文件示例中的店铺和 ASIN 仅用于说明格式。自动整理试点结果时，`lingxing_sid` 必须填领星 OpenAPI 的店铺编号，`store_id` 则是两份 CSV 共用的试点店铺标识。

```json
{
  "store_id": "US_BATH_01",
  "lingxing_sid": 42,
  "end_date": "2026-11-29",
  "inventory_date": "2026-11-30",
  "parents": {
    "B0PARENT01": ["B0CHILD001", "B0CHILD002"],
    "B0PARENT02": ["B0CHILD003", "B0CHILD004"],
    "B0PARENT03": ["B0CHILD005", "B0CHILD006"]
  },
  "explanations": {}
}
```

把取数探针的 `lingxing-sources-YYYY-MM-DD.json` 按业务日存到同一个私有目录。每天需要成功采集 `sales_amount`、`sp_products`、`sd_products`、`sb_campaigns` 和 `sb_purchases`。默认从最后一个业务日的文件取 Listing 和 FBA 证据。证据分开采集时，可通过 `--listing-capture` 和 `--stock-capture` 指定文件。FBA 以实际采集时间为准，基准表应选同一快照时点。试点子体有非零共享仓库存时，先确认店铺归属。

取数证据里的 SP 与 SD 分别汇总到业务日、子 ASIN，再加入领星确认的 SB/SBV 分摊。订单数和销量件数分列求和。SB/SBV 有报表活动或指标未知的日子，需用 `--brand-allocation` 提供领星确认的子体分摊 CSV，当天每个试点子体一行，列为 `sid,report_date,child_asin,currency,spend,ad_sales,ad_orders,ad_units`。销售额明细缺行时，仅在独立来源核实为零后填写 `confirmed_zero_sales`，按日期和子 ASIN 记录凭据，例如 `{"2026-11-29":{"B0CHILD001":"领星业务报表导出记录确认该日为零"}}`。

```bash
python assemble_reconciliation.py --scope scope.json \
  --captures /var/lib/ruiyi-pilot/evidence/captures \
  --output /var/lib/ruiyi-pilot/evidence/pilot-result.csv
```

整理程序核对店铺、业务日、父子体、原始字段和库存采集日期。任一必需日包或订单数缺失时，程序指出首个问题并退出，修复证据后可重新运行。用独立导出的领星同口径报表填充 `lingxing-baseline.csv`，再和生成的试点结果对账。

```bash
python reconcile_30d.py --scope scope.json --baseline lingxing-baseline.csv \
  --observed /var/lib/ruiyi-pilot/evidence/pilot-result.csv \
  --output /var/lib/ruiyi-pilot/evidence/reconciliation-30d.json
```

若领星导出为整段日期的子 ASIN 汇总，将同一范围的销售、广告、可售库存整理成以下列，每个子 ASIN 一行。日期、`sid`、父子体和美元必须与范围文件一致。广告统计沿用相同广告类型和归因口径。广告订单数与售出件数分别取领星对应字段，两列都须齐全。原始导出含父体汇总行时，仅将子体行写入这份基准 CSV。 [领星产品表现报表](https://www.lingxing.com/help/article/productExpressionNew)

```text
store_id,sid,start_date,end_date,inventory_date,parent_asin,child_asin,currency,total_sales,spend,ad_sales,ad_orders,ad_units,fba_available
```

以下示例使用整段基准并保存取数凭据。从领星原始库存证据记录真实库存时点，含时区偏移。库存时点要落在实际 FBA 取数区间内。基准导出可以重复提供多个文件，用于保存各原始文件的名称与指纹。分别把变量设置为同一试点的私有路径和原始库存时点。

```bash
umask 077
python assemble_reconciliation.py --scope "$PILOT_SCOPE" --captures "$PILOT_CAPTURE_DIR" \
  --output "$PILOT_OBSERVED_CSV" --include-receipt > "$PILOT_OBSERVED_RECEIPT"
python reconcile_30d.py --scope "$PILOT_SCOPE" --baseline "$PILOT_BASELINE_CSV" \
  --baseline-grain period --baseline-export "$LINGXING_ORIGINAL_EXPORT" \
  --observed "$PILOT_OBSERVED_CSV" --observed-receipt "$PILOT_OBSERVED_RECEIPT" \
  --baseline-inventory-at "$LINGXING_INVENTORY_AS_OF" --output "$PILOT_RECONCILIATION_JSON"
```

报告包括每个父体的总销售额、广告花费、广告销售额、广告订单数、广告销量件数和 FBA 可售库存，共 18 项。五项日指标按子体和 30 天汇总，库存只汇总选定快照日。误差按 `abs(试点结果 - 领星基准) ÷ abs(领星基准)` 核验，阈值为 1%，以未取整金额判定。基准为 0 时，试点结果也须为 0 才通过。逐日基准记录每个子体每天的差异，整段基准记录各子体整段差异。即使子体差异在父体合计时抵消，也会保留可见的差异。核实原因后，可在 `explanations` 中以 `父 ASIN → 指标字段 → 原因` 的格式填写，再生成新报告。

退出码 0 表示 18 项数值均在阈值内且所见差异有说明。退出码 1 表示超阈值或有待解释差异，2 表示输入或文件错误。报告记录基准、试点结果和范围的 SHA-256。指定取数凭据时，还会核对实际 CSV 的指纹、试点映射及 30 个日包的来源指纹清单。仅核对到库存日期时，报告标注 `date_only`，正式验收仍须用领星原始库存证据核实共同快照时点。

### 首次真实接入检查

本期验收覆盖 FBA 库存与 DOS、广告回刷与归因对账、领星搜索词复核及西柚关键词。结算利润列入后续扩展。
#### 通过白名单本机采集并更新测试服

在已加入领星白名单的 Windows 本机运行采集命令。程序通过固定主机指纹的 SSH 读取测试服现有应用配置，凭据只在本次采集进程的内存中使用。领星 HTTPS 请求由本机发出，采集包通过同一 SSH 登录交给测试服。

```powershell
$login = 'C:\path\to\ssh-identity'
$known = 'C:\path\to\known_hosts'
$bundle = Join-Path $env:LOCALAPPDATA 'ruiyi-lingxing-first-day.json.gz'
python pilot/lingxing_local_sync.py collect --restricted --target 'root@TEST_HOST' --port 28 --identity-file $login --known-hosts $known --egress-ip 'ALLOWLISTED_IP' --bundle $bundle
```

将目标主机、出口 IP 和 SSH 文件路径替换为实际配置。默认按测试服已确认的期末业务日采集一天。两个独立的 14 天回刷和 30 天取证分别使用 `--days 14` 和 `--days 30`，每轮使用独立采集包。SSH 传输失败后可沿用同一包，将命令的 `collect` 换成 `send` 并去掉采集参数。测试服将采集包保存在 `/var/lib/ruiyi-pilot/local-intake/` 下，按现有的范围、Listing 和日包校验规则入仓。部分采集保留凭据和待补来源。FBA 库存沿用查询实际时间，首周验收同时核对独立的领星基准原件。

本机 14 天采集会在期末日包附上采集当时的 Listing。若领星返回的父子关系与已确认范围冲突，测试服会保存原始采集包并返回待入仓原因，待范围核对后继续。

| 顺序 | 检查内容 | 通过凭据 |
| --- | --- | --- |
| 1 | 从白名单本机确认领星 HTTPS 可达，并核对领星返回的本机公网 IP。 | 本机 HTTPS 响应及实际出口地址。应用授权以步骤 2 的实际取令牌结果核验。 |
| 2 | 将应用配置保存在测试服私有 `/etc/ruiyi-pilot/lingxing-openapi.env`，通过本机发起取令牌及授权店铺查询。 | OpenAPI 返回的美国站店铺及广告授权状态。店铺列表权限有待更新时，另用已确认的 SID 和成功获取的 OpenAPI Listing 验证试点范围。 |
| 3 | 运营确认一家美国站试点店铺和三个父体，每个父体至少两个子 ASIN。在同一服务端配置里填写 `LINGXING_OPENAPI_SID`，写入该店的 `scope.json` 和 `listing.json`。 | `/var/lib/ruiyi-pilot/warehouse-source/` 下的两份文件通过 SID、店铺和父子体映射校验。 |
| 4 | 采集一个已结束的美西业务日、两轮独立的 14 天日包和同一期末的 30 天日包。另取领星同口径报表及共同的 FBA 库存时点。 | `verify_first_week.py` 读回三组原始证据，生成对账和差异说明。通过后由 `publish_operating_reports.py` 发布试点日报与总览。 |
| 5 | 通过服务器私有 `/etc/ruiyi-pilot/xiyou-token.env` 提供已轮换的西柚令牌，再用确认的试点关键词、子 ASIN 做直连与重复读取。 | 响应字段、缓存命中、调用计数及用量记录可核对。 |

按领星报表计算正式指标，差异记录具体字段、周期和原因。算法和字段映射见 [指标字典](metrics.md)。发布后应保存连续 7 天的回刷与快照凭据，以及 3 个工作日的运营巡检记录。

### 合并首周领星核验证据

单日多路探针、两轮独立回刷、30 天取数及领星基准导出齐备后，用同一个试点范围生成首周报告。两轮 14 天回刷与 30 天对账使用同一期末。单日探针可选任意已结束的美西业务日，店铺与 Listing 须覆盖同一批试点父子体。

```bash
python verify_first_week.py --scope "$PILOT_SCOPE" --first-day-capture "$PILOT_FIRST_DAY" \
  --rolling-first "$PILOT_ROLLING_FIRST" --rolling-second "$PILOT_ROLLING_SECOND" \
  --captures "$PILOT_CAPTURE_DIR" --baseline "$PILOT_BASELINE_CSV" \
  --baseline-grain period --baseline-export "$LINGXING_ORIGINAL_EXPORT" \
  --baseline-inventory-at "$LINGXING_INVENTORY_AS_OF" \
  --output "$PILOT_EVIDENCE_DIR/lingxing-first-week.json"
```

命令在私有目录中复验单日各来源、重放两轮 SP/SD 商品明细，并从 30 个原始日包重新生成对账实际值。基准支持 `daily` 或 `period`。使用 `--baseline-export` 可附多个领星原始导出，库存时点须带时区且落在实际 FBA 采集区间内。可选的 `--listing-capture`、`--stock-capture` 和 `--brand-allocation` 沿用前文格式。

退出码 0 表示所给领星证据通过复验。退出码 1 保存待审阅报告，列出 14 天有效记录不足、超阈值或待解释差异。退出码 2 输出失败环节。报告包含取数指纹、两轮重放记录、18 项差异和领星原件指纹，Linux 上以 `0600` 权限创建，复验时使用新文件名。领星基准的导出来源由提交记录和原件核对。该命令仅读取本地证据，服务端西柚令牌与真实查询单独核验。

### 将首周核验证据发布到运营页面

先将同一 SID 和父子体范围入库，再使用通过的首周报告、原 30 天日包和领星基准发布。发布命令重算 18 项对账结果，并与首周报告核对输入指纹和库存时点。追加 `--check` 可以先在本地复验。正式发布读取试点的 `RUIYI_WAREHOUSE_DSN`。

```bash
python publish_operating_reports.py --scope "$PILOT_SCOPE" \
  --first-week-report "$PILOT_FIRST_WEEK_JSON" --captures "$PILOT_CAPTURE_DIR" \
  --baseline "$PILOT_BASELINE_CSV"
```

首周验收使用了独立 Listing、库存快照或 SB/SBV 分摊时，发布沿用同样的 `--listing-capture`、`--stock-capture` 和 `--brand-allocation`。订单数、销量件数和广告订单数分别读取对应领星字段。库存可售和 DOS 按实际证据展示并标明对应日期。可选利润参数用于后续发布领星结算证据。

父子体、运营总览和日报共用首批核验版本。重复发布相同证据复用原版本，按期末选取最新版本。同一期末的后续核验可发布修订。数仓还没有通过核验的版本时，服务继续读取已有的私有报表文件。

首批版本发布后，定时回刷会给期末之后的已结束美西业务日补采领星产品表现。日报和 CSV 可读取新发布的日数据，早会、经营流水和工作日巡检使用同一批证据。运营总览默认以最新发布日向前取 30 天，父子体矩阵的广告和销量仍按核验区间展示。FBA 库存单独发布，按实际美西采集时间显示。

新增业务日的销售额来自领星销售额报告，订单数和销量件数分别用产品表现的 `order_items`、`volume`，自然订单用同一行的 `order_items - ad_order_quantity`。无 SB/SBV 归因的业务日使用数仓已验收日包内的 SP/SD 子体广告明细。

出现 SB/SBV 活动或其归因无法确认归零时，广告花费与广告销售额分别合计领星产品表现中同一子 ASIN、同一美西业务日的 SP、SD、SB 和 SBV 分项。每项合计都需要对应的四个源字段，确认的零值参与合计。两项合计都与同一行的总花费和归因销售额一致时，采用该行的点击、广告订单、广告销量件数原值。缺少来源或汇总范围待核时留空。 [滚动日报指标算法](metrics.md#sb-与-sbv-滚动日报金额)

每个已发布的滚动业务日保留广告、销售额和产品表现三份证据的 SHA-256 与采集截止时间。原始证据与发布结果存入本轮私有目录，补采失败在同步监控中标记并按计划重试。回刷可更新同一天的证据，重复发布三份相同证据会复用已发布结果。

## 核验 FBA 可售天数

用同店铺的 30 天日包、Listing 及 FBA 快照生成私有 DOS 核验 JSON。范围文件使用 `lingxing_sid`、`end_date`、`inventory_date` 和已确认的试点父子体。默认使用期末日包内的 Listing 和库存，若另外采集则分别传入 `--listing-capture` 或 `--stock-capture`。`inventory_date` 填实际库存采集的美西日期。

```bash
python lingxing_inventory_audit.py --scope "$PILOT_SCOPE" --captures "$PILOT_CAPTURE_DIR" \
  --output "$PILOT_EVIDENCE_DIR/inventory-dos.json"
```

工具逐日查验领星销量（件数）并汇总各仓库的可售、预留、计划入库、已发货、接收中数量。报告保留各个子体的已核验天数、缺失日期、库存字段缺失原因，以及父体最短 DOS。某个成功取数日若缺子体销量，只有核实同店同口径且为零时，才在范围文件的 `confirmed_zero_units` 中按日期和子 ASIN 记录零值依据。整个来源尚未成功时该日继续缺失。退出码 0 表示字段覆盖完整，1 表示报告已保存且仍有缺项，2 表示范围或证据无效。精确计算方式见 [FBA 可售天数核验](metrics.md#fba-可售天数核验)。

自动采集成功后，库存批次按店铺、范围指纹和采集时点写入独立的 FBA 快照表。页面读取最新同范围快照和采集日前 30 个已结束的美西业务日销量，计算日均销量和 DOS。销量缺日时显示缺口，未核准共享库存的子体和父体保留待核状态。停售子体保留库存并暂停断货告警。首周对账所用的原始库存快照仍可追溯。

## 结算利润、成本和退货率扩展

利润模块默认关闭。对账通过并发布结算证据后，可设置 `RUIYI_ENABLE_SETTLEMENT_PROFIT=1`，开放看板及日报 CSV 的结算字段。

启用时先开通领星 MSKU 结算利润报表读取权限，再核对实际启用的利润公式、费用分摊及报表时间。复用试点范围文件及同店铺的 Listing 证据，按父子体和卖家 MSKU 查询领星新版结算利润报表。默认取期末及之前共 90 个美西结算日，拆为三个 30 天闭区间。可用 `--days 1` 先做单日验证。默认筛选已发放交易，领星基准使用含预结算时，可显式指定 `--order-status DisbursedAndPreSettled`。父体按细分类目汇总时，在范围文件加入 `parent_categories`，例如 `{"B0PARENT01":"花洒","B0PARENT02":"水龙头","B0PARENT03":"浴缸龙头"}`。

```bash
python lingxing_profit_audit.py --scope scope.json \
  --listing-capture /var/lib/ruiyi-pilot/evidence/captures/lingxing-sources-2026-11-29.json \
  --output /var/lib/ruiyi-pilot/evidence/profit-settlement-90d.json
```

单独采集库存时，通过 `--stock-capture` 指向同店铺证据。私有结果记录采购与头程均价、费用、退款、退货件数、销量和领星返回的毛利润与利润率。汇总按试点子体和已指定的类目生成。覆盖不足的指标留空，`profit_ready` 与阻断原因逐子体记录。测试或程序成功退出仅代表取证完成，正式指标还需与同交易状态、同日期范围及币种的领星报表核对。 [领星新版 MSKU 利润报表接口](https://apidoc.lingxing.com/new/api-docs/Finance/bdMSKU/) · [成本与退货计算说明](metrics.md#结算成本与90天实际退货)

## 查看父子体广告和 FBA 库存

从广告与数据进入 `/asin-matrix`，按父体或子体 ASIN、生命周期及预警筛选。点父体行或展开按钮，即可在同一张表看该组变体的广告、FBA 可售、在途、可售天数和在售状态。「导出 CSV」使用当前筛选结果及当前列，包含其下的全部子体。页面分别标注销量窗口与库存采集日期。

```bash
python asin_matrix.py --scope "$PILOT_SCOPE" --inventory "$PILOT_INVENTORY_AUDIT" \
  --ads "$PILOT_OBSERVED_CSV" \
  --ads-receipt "$PILOT_OBSERVED_RECEIPT" --output "$PILOT_EVIDENCE_DIR/asin-matrix.json"
```

库存、结算和广告核验可独立导入。广告 CSV 使用 `assemble_reconciliation.py --include-receipt` 所得的实际明细和对应取数凭据，两个文件需同时传入。SP/SD 商品报表的直接成交销售额用 `same_sales`，有 SB/SBV 分摊的业务日可在分摊 CSV 中补入领星已核实的 `direct_ad_sales` 列。旧日包缺直接成交时，归因 ACOS 仍可计算，直接 ACOS 标记待核验。

生成的精简文件以 `0640` 权限发布至私有目录 `/var/lib/ruiyi-pilot/asin-matrix/current.json`，组为 `ruiyi-pilot`。用 `deploy/ruiyi-pilot-asin-matrix.conf` 配置试点服务的 `RUIYI_ASIN_MATRIX_FILE`。`GET /api/v1/ads/parent-matrix` 读取已发布的数据，支持 `store_id`、同一已发布销量窗口的 `start_date` 和 `end_date`、`category`、`search` 与 `sort_by=dos_asc|profit_desc|spend_desc|acos_desc`。按子体搜索仍保留父体及其全部子体的汇总范围。

点击变体行的「查看库存与排名」打开右侧单品档案，查看 FBA 库存、广告归因和西柚核心词排名。`GET /api/v1/asins/{child_asin}/detail` 使用同一店铺、同一已发布销量窗口，支持 `store_id`、`start_date` 和 `end_date`。运营可以在单品档案为该 ASIN 保存最多 5 个已确认核心词，每行一个。未设置档案覆盖时沿用范围文件的 `rank_keywords`。保存空列表可清除该子体的绑定。核心词去首尾空格后转小写并按保存顺序展示。早会简报和双核问数读取同一份已绑定核心词。运营可展开「选取领星搜索词候选」，查看取数日期、广告订单和点击量，再按型号、尺寸和品牌规则选词。点「保存档案」完成绑定，排名通过单独的手动刷新读取。候选凭据为私有单品档案目录下的 `rank-keyword-candidates.json`，读取时核对试点 SID 和父子体范围。没有可确认候选的子体仍可手工填词。

用 `deploy/ruiyi-pilot-xiyou-ranks.conf` 配置 `RUIYI_XIYOU_RANK_DB`。试点排名快照库为 `/var/lib/ruiyi-pilot/xiyou-ranks/ranks.sqlite3`，由 `ruiyi-pilot` 用户以 `0600` 权限写入。使用前文 `xiyou_rank_history.py capture` 按绑定的 ASIN、核心词和期末美西日期补采含 7 天前的历史快照。打开单品页时只读快照和已有的有效关键词缓存。

`POST /api/v1/asins/{child_asin}/refresh-ranks` 提交当前 `store_id`，可同时提供同一已发布窗口的 `start_date` 和 `end_date`。按钮一次查询当前子体最近已发布的闭合美西业务日，最多 5 个已绑定核心词。有效缓存可以在 24 小时内复用，停售子体暂停主动刷新。服务端用 `get_asin_keywords_daily` 单页获取最多 20 条，按词精确匹配后才保存。一次直查预留一份项目日配额，按西柚规则最多 1 Credit。余额达到日熔断阈值、查询失败或本次缺词时，页面保留可用快照。轮换后的服务端令牌就绪后可启用主动刷新。 [西柚 MCP 计费](https://platform.xydc.com/docs/billing)

未来启用结算利润时，用 `lingxing_profit_audit.py` 采集并核对领星账单，再用 `asin_matrix.py --profit` 发布。单品明细通过 `profit_waterfall` 返回领星结算构成。旧版核验报告仍可显示原有毛利润，分项会显示待核验。平台收入、支出、成本、税费和毛利润在口径齐全时以瀑布展示。结算广告费按领星利润报表原值展示在费用分项中，销量窗口的归因广告花费仍在广告区单独显示。 [领星结算利润构成与公式](metrics.md#单品结算利润构成)

### 父子体自定义列

在父子体核验页展开「自定义列」，可逐列选择、全选或恢复默认列。勾选立即更新同一矩阵的父体和子体行，ASIN 固定在首列。浏览器先按账号和店铺读取本机保存的列，服务端配置在矩阵首屏绘制前完成核对。另一台浏览器登录同一账号后读取该账号在当前店铺的选择。

`GET /api/v1/user/preferences/columns` 返回当前账号、当前试点店铺的选列和默认列。`PUT` 接收列名数组，例如 `["vol","cvr","directAcos","parentAcos","tacos","profit","dos"]`，可带 `If-Match` 核对最近读到的版本。保存只影响当前登录者。返回 HTTP 412 时，页面保留本次勾选和重新保存入口，避免旧页面直接覆盖已更新的选择。配置保存在试点 PostgreSQL 的 `sys_user_preferences`。真实店铺范围待发布时，页面显示待配置。

### 单品档案

在单品页可维护变体角色、目标 ACOS 和退货预提率覆盖。用 `deploy/ruiyi-pilot-asin-profiles.conf` 配置 SQLite 私有档案库，目录 `/var/lib/ruiyi-pilot/asin-profiles` 权限为 `0700`，服务账号为 `ruiyi-pilot`。档案以已发布的店铺和子 ASIN 为键，跟随店铺保留到下次证据发布。

`PATCH /api/v1/asins/{child_asin}/profile` 必填查询参数 `store_id`，可同时提交页面所用的 `start_date` 和 `end_date`。只提交需要修改的 JSON 字段。角色使用 `DRIVER`、`HARVESTER`、`NEW_TEST` 或 `NORMAL`，默认常规。两个比率用最多两位小数的百分数填写，例 `6.50` 表示 6.5%。用 `null` 清除对应覆盖并恢复可用的店铺规则。范围文件可通过 `lifecycle_stages` 按子 ASIN 指定 `NEW`、`GROWTH`、`MATURE` 或 `CLEARANCE`，旧版摘要沿用 V5 的 `MATURE` 默认值。

保存后即时更新子体档案提示和父体预计退货预提。预计退货预提属于经营测算。试点的正式利润看领星结算结果。 [退货预提及目标 ACOS](metrics.md#退货预提与目标-acos)

### 店铺规则设置

在私有试点的 `/rules` 维护三类卫浴预提率、搜索词规则、库存预警线、结算毛利率底线和成熟期目标 ACOS。规则需对应已发布的美国站试点店铺，同单品档案保存在私有 SQLite 库。首次保存前，从摘要中的 `category_return_rates` 读取可用初始值，其他阈值沿用 V5 示例。首次保存后以店铺持久化规则为准，发布新报表时继续沿用。品类预提率可留空，使用已确认的值配置。

当前试点页面按搜索词与西柚大词保护、FBA 可售天数预警和成熟期目标 ACOS 分组。管理员在页首保存，读取广告、库存和关键词结果时会应用已保存的版本。启用结算证据后可在同一规则页维护预提率和结算毛利率底线。

`GET /api/v1/rules` 读取当前店铺规则，返回完整 `rules` 和版本 `revision`。`PUT /api/v1/rules?store_id=...` 提交该完整对象。页面保存时附带 `If-Match` 版本，例如 `"0"`。版本已被其他窗口修改时返回 HTTP 412，重新读取后可核对并提交。规则应用于父子体的预警、搜索词列表、补充 ABA 后的分类及当前否词 CSV。 [运营规则口径](metrics.md#运营阈值与预警)

### 跨页筛选

运营总览、运营日报、父子体核验、广告活动和搜索词共用店铺、卫浴品类、美西日期及订单或件数口径。切换筛选条件时重新加载当前页。同一浏览器标签页在导航时保留已应用的筛选，带明确店铺、日期或品类的业务链接优先使用链接中的条件。

测试服 `/workbench` 以美西 2026-12-02 作为演示当天，默认加载 2026-11-02 至 2026-12-02 共 31 天。日期条标出覆盖范围。所选区间超出覆盖时显示「所选日期暂无数据」。区间内的「今日」读取 12 月 2 日已发布的日报。

日、周、月汇总的上方指标卡使用同一明细表的最新期间，并与全局区间取交集。周一为自然周起点。CPC 按期间广告花费 ÷ 广告点击计算，CVR 按广告订单 ÷ 广告点击计算。自然订单占比用自然订单合计 ÷ 总订单合计。不完整字段留空。默认比较前一个等长期间，选择前 7 日均值时将可累加的指标折算到所选期间天数。

父子体按领星 OpenAPI 已核对的父 ASIN 归类，子 ASIN 继承父体品类。试点 `B0FHH716BR` 为面盆水龙头类，`B0HTHQH5V6` 和 `B0HS3P2G2D` 为淋浴花洒类。淋浴整套按用途归花洒，独立浴缸龙头归浴缸龙头类。品类贡献和已归属子体的搜索词使用同一关系。父、子体缩略图取已核验的 Listing 首图，父体优先用在售子体首图。

广告活动使用已发布的全店活动区间，并在活动页标出实际统计起止日。FBA 库存沿用已核验快照时点。演示日期和品类表见 `pilot/gotonovo_demo.py`。

### 运营总览的每日待办

从私有试点导航进入 `/overview`。待办按已发布店铺和销量窗口查询，可选花洒、水龙头或浴缸龙头。库存高危、库存预警和 ACOS 超标提供触发值与阈值，点击可直接打开该子 ASIN。搜索词待复核打开同店铺、日期和品类的待复核队列。每条待办包含可复制的只读诊断提问。

`GET /api/v1/overview/action-center` 支持 `store_id`、成对的 `start_date` 和 `end_date`，以及 `category=ALL|shower|faucet|tub`。省略日期时使用当前已发布窗口，显式日期需与该窗口一致。页面展示库存及 ACOS 的可判定子体数，以及搜索词已验证的领星 SP 日包天数。搜索词导入会记录已验证的空日包。手工上传 CSV 计入已见数据天数。 [每日待办口径](metrics.md#每日待办)

### 运营总览指标卡和趋势

总览日明细从同店铺、同父子体范围的领星日包、广告对账 CSV 和结算核验报告生成。准备当前及前期的日报证据后，可为每个不重叠的 30 天广告窗口重复传入 `--ads CSV RECEIPT`。历史窗口和当前范围应使用相同的试点父子体映射。有广告凭据的日期，业务日包的指纹需与该凭据相同。

```bash
python overview_evidence.py --scope "$PILOT_SCOPE" \
  --ads "$PILOT_OBSERVED_CSV" "$PILOT_OBSERVED_RECEIPT" --captures "$PILOT_CAPTURE_DIR" \
  --profit "$PILOT_SETTLEMENT_AUDIT" --output "$PILOT_EVIDENCE_DIR/overview.json"
```

发布到私有目录 `/var/lib/ruiyi-pilot/overview/current.json` 时使用 `0640` 权限和 `ruiyi-pilot` 组。用 `deploy/ruiyi-pilot-overview.conf` 配置 `RUIYI_OVERVIEW_FILE`。该文件与父子体摘要的店铺、当前区间和父子体映射须一致。可以只发布已核验的部分来源，页面保留缺项状态。

`GET /api/v1/overview/summary-cards` 和 `GET /api/v1/overview/trend` 支持 `store_id`、`date_preset`、`start_date`、`end_date`、`category` 和 `metric_mode=orders|units`。未明确选择期间时显示当前已发布窗口。近 7 天、30 天以已发布期末日为锚点。昨日、本月、上月和今年按当前美西日计算。今日小时趋势使用 `/api/v1/overview/today`。自定义日期最长 366 天。趋势可选择最多四个指标各自显示，或者用同一刻度比较一个指标的本期与前期。逐日数据表保留日期和原值。

品类贡献表与指标卡使用同一时间区间，横向比较花洒、水龙头和浴缸龙头。点击品类可核对当前发布区间的父子体。`GET /api/v1/overview/category-contribution` 支持 `store_id`、`date_preset`、`start_date` 和 `end_date`，包含试点销售额、三类指标和待归类子体的覆盖。使用新版 `overview_evidence.py` 从结算核验报告生成毛利率分母。旧证据可继续显示原有金额，毛利率标为待取证。 [品类经营贡献口径](metrics.md#品类经营贡献)

### 运营日报快照

从总览或广告明细进入 `/daily`，按品类和父体查看总销售额、总订单、广告花费、自然单占比、广告 CPC 和广告 CVR。`GET /api/v1/daily/snapshot` 支持 `store_id`、`parent_asin=ALL|具体父体`、`category` 和 `compare_base=t2|avg7`。采用店铺最新可用的已结束美西业务日。数据落后于昨日时，页面同时标出昨日待更新和实际日报日期。

页面按 V5 原型在顶部切换日、周、月汇总、父体和两种对比基准，可直接复制早会简报。经营流水的「导出当前汇总 CSV」使用页面已加载的同口径记录，文件保留美元币种、业务日覆盖、广告归因暂定状态和原始数值。缺项留空，零值保留。

用新版 `assemble_reconciliation.py` 重新生成广告 CSV 和取数凭据，再用 `overview_evidence.py` 生成逐日证据。`ad_clicks` 是可选的子体广告点击字段。领星 SB/SBV 有点击时，在已核验的分摊 CSV 逐子体保留 `ad_clicks`，已确认零点击显式填 0。旧 CSV 和证据文件可继续读取，缺的点击或自然单字段显示待取证。 [运营日报口径](metrics.md#运营日报快照)

在日报选择「下载子体日报 CSV」，按屏幕上的店铺、品类、父 ASIN 和美西业务日导出逐子体明细。文件使用带 BOM 的 UTF-8，金额是美元并保留四位小数。总订单、总件数、广告订单和广告件数分列。缺少证据的字段留空，并列在 `missing_fields`。已确认的零值保留。旧报表证据缺广告件数时，重新生成逐日证据后即可显示该列。

`GET /api/v1/daily/export` 接受 `store_id`、`category`、`parent_asin` 和 `report_date`。省略日期时跟随日报最近可用的已结束业务日。页面下载时携带快照返回的 `export_revision` 作为 `revision`，若同日同范围的 CSV 内容已变，返回 HTTP 409，刷新日报后可下载。所选日期和范围没有可用明细时返回 HTTP 404。

昨日异动 `GET /api/v1/daily/anomalies` 跟随店铺、品类和父体筛选，固定用美西昨日及其前一日。接口返回可判定子体数、实际库存快照日、已触发异动的证据及 `drawer_id`。`ready` 表示所选子体的三个指标均可判定，`partial` 表示有证据的部分已核验，`awaiting_daily_evidence` 表示当前没有可判定数据。每项异动可打开单品详情并复制领星与西柚诊断提问。提问按需人工提交，页面加载读取已发布的证据。 [异动判定公式](metrics.md#昨日重点异动)

经营流水 `GET /api/v1/daily/period-logs` 支持同样的店铺、品类和父体筛选。`granularity=day|week|month` 分别默认 14 天、6 周和 6 个月。`limit` 可分别指定 1–366 天、1–52 周或 1–12 个月。以美西昨日为截止倒序排列，保留无证据的周期和每项指标的 `covered_days`。ROAS 按周期合计归因广告销售额 ÷ 合计广告花费，以倍数显示。`period_to_date` 标记进行中的自然周或自然月，`provisional` 标记有近三日广告数据。`profit_basis` 返回领星结算字段、已核验结算区间和交易状态。 [经营流水口径](metrics.md#日周月经营流水)

`GET /api/v1/daily/morning-brief` 跟随店铺、品类和父体，返回纯文本字段 `brief_text`。按下「一键复制早会简报」可直接写入剪贴板，也可以展开预览。浏览器未授予复制权限时，会选中文本供手动复制。部分证据可用时生成有缺项说明的简报，没有可用证据时保持待数据。早会读取西柚本地已核验快照。 [早会简报口径](metrics.md#早会简报)

### 连续三个工作日运营巡检

在运营日报选择全部品类和父体，查看美西昨日的全店日报、早会简报和全店否词交接。按实际结果下载否词 CSV，或在无可交接否词时复核零条及暂缓数。复核后由运营或管理员点击「记录已完成巡检」。每店每天保存一条人审确认，包含账号、确认时间、数仓发布版本、日报及简报指纹、否词预览版本、可交接和暂缓条数。有可交接明细时也记录对应 CSV 的指纹。

巡检要求当日可读到前一美西业务日已通过对账的报表版本、可阅读的早会简报及同一领星 SID 的完整搜索词日包。领星确认为空的日包可用于记录零条。报表或否词凭据在复核后变化时，页面提示重新查询。同一天重复确认复用原记录。连续日期按美西周一至周五计算，周末记录留存。页面展示最近三个工作日和首个通过的连续区间。

`GET /api/v1/daily/inspection` 返回当前就绪状态和已有记录。`POST /api/v1/daily/inspection` 接收当前店铺和就绪响应中的 `revision`。接口验证证据版本，实际复核由提交记录的运营账号确认。

### 管理员手动回刷

在私有试点的「同步监控」提交连续 1 至 14 个已结束美西业务日。`POST /api/v1/sync/backfill` 接受 `start_date`、`end_date` 和 32 位十六进制 `request_id`，测试服务器使用管理员会话或 API 令牌鉴权。本地未启用账户登录的开发环境可沿用 `X-Ruiyi-Backfill-Key`。`GET /api/v1/sync/backfill` 和同步状态接口返回进度、待采日期及失败阶段。

同一个 `request_id` 可安全重传。进行中的相同区间合并为同一个任务，其他范围等当前任务结束。失败后用新 `request_id` 和原 `retry_job_id` 继续同一任务，先核验并复用已完成日包。工作进程中断后，下一次运行会检查同一任务已保存的日包，再取剩余日期。持续限流沿用 5、15、45 秒退避，耗尽后在页面显示失败日期和来源。

`ruiyi-lingxing-backfill.timer` 检查持久任务队列。`ruiyi-lingxing-backfill.service` 从 `/etc/ruiyi-pilot/lingxing-openapi.env` 读取 `LINGXING_OPENAPI_APP_ID`、`LINGXING_OPENAPI_APP_SECRET` 和 `LINGXING_OPENAPI_SID`。凭据齐全并通过本地格式校验后可排队，实际授权会在任务鉴权时核验。手动任务采集活动、商品、创意和搜索词等既有滚动来源，完成文件及每次执行清单保存在 `/var/lib/ruiyi-pilot/backfill-runs/<任务 ID>/`。数仓与已核验范围可用时，成功采集后会自动入库。入库失败会保留已采日包，继续同一任务可复用日包。

### 增量入库与每日快照

`warehouse.py init` 为独立的 `ruiyi_warehouse_test` 建表。使用 `RUIYI_WAREHOUSE_DSN` 连接，默认由部署配置通过本机 PostgreSQL 套接字访问。工作进程读取 `/var/lib/ruiyi-pilot/warehouse-source/scope.json` 和 `listing.json`，分别指向确认的试点范围和同一 SID 的 Listing 采集。可用 `RUIYI_WAREHOUSE_ASSIGNMENTS_FILE` 指定经确认的搜索词子体归属。曾完成采集的日包可用以下方式入库。

```bash
python warehouse.py load --captures /var/lib/ruiyi-pilot/backfill-runs/<任务ID> \
  --start-date 2026-11-16 --end-date 2026-11-29
```

入库前核对整段日期、来源状态、采集时间、店铺和父子体映射。PostgreSQL 在同一事务中更新 SP/SD 商品日明细、活动日明细和 SP 搜索词日明细。重复输入按业务键比对，归因修订替换对应日和行。更早采集或时间重叠的冲突版本会拒绝。确认已从完整来源消失的行按本次覆盖日期移除。品牌活动身份或视频分类不全时保留原有已核验行并报告缺口。

仅当整批恰好覆盖美西昨日及之前 13 天时，保存当日 SP/SD 商品切片。快照按业务日、广告类型、活动与子体汇总广告组，订单数缺失时保持未知，销量件数继续单列。每个店铺每天只保留第一次成功快照及其逐日来源指纹。后续归因回补继续更新日表。同步监控按实际数仓记录展示已导入天数与快照天数。试点页面的现有已发布报表通过各自的证据文件加载。

### 将回刷数据发布到工作台

回刷日包通过店铺 SID、Listing 范围、日期和来源校验后入库。SP 和 SBV 活动页直接读取同一事务发布的活动数据，保留最近 30 个美西日历日内已有的覆盖。新日包替换对应日期的来源记录，空日包也会取代旧日包。预算使用实际采集日，同日存在冲突时留空。没有已发布数仓版本时，页面仍可读取已配置的私有活动摘要。

回刷提交数仓后，按已入仓日期更新搜索词工作台。搜索词的业务行、空日包回执、运营标记和手工上传记录分别保存。重复运行按原业务键更新，已有标记继续生效。与手工记录冲突的日包会停止搜索词发布，并在同步监控标出失败阶段。原日包和数仓记录可用于重试。

手工导入既有 30 天核验日包时，可在 `warehouse.py load` 增加 `--search-workbench <搜索词数据库>` 同步搜索词。定时工作进程读取与试点网页一致的 `RUIYI_SEARCH_TERM_DB`。活动页和搜索词页的默认区间跟随已入仓活动窗口。父子体、总览和结算毛利润继续使用各自核验后的数据。

### 美西每日自动回刷

当前试点由白名单 Windows 本机运行 `lingxing_local_sync.py daily`。本机读取测试服队列，于美西 02:30 后领取当日窗口，通过本机出口调用领星，再以固定主机指纹的 SSH 提交原始日包。测试服按任务编号和范围发布数仓、日报和抽样对账，并将任务与实际冻结的快照关联。专用 SSH 密钥仅用于试点配置读取及采集提交，由 [服务器接收入口](../deploy/ruiyi-pilot-local-ssh.sh) 执行。本机定时任务使用 `pythonw.exe` 启动 [Windows 采集脚本](../deploy/run-ruiyi-lingxing-local.pyw)，以私有 `local-sync.json` 为唯一参数。采集和 SSH 在后台执行，重试凭据与日志保存在原本的本机目录。

回刷窗口为上一个已结束的美西业务日及之前 13 天，按调度日去重。自动任务与管理员提交的手动任务共用队列。春季夏令时当天的首轮计划为 03:00，本机当日恢复在线后可补跑。可重试的失败按第一次失败后 5 分钟、第二次失败后 15 分钟继续原任务，最多自动执行三次。跨过当日快照窗口后，剩余历史采集可由管理员重新提交手动回刷。`GET /api/v1/sync/backfill` 的 `scheduled` 展示当前状态、下一次计划时间和最近定时任务，同步监控展示相同信息。连续验收须读回同日快照中的 14 天来源指纹。

### 7 天与 30 天抽样对账及告警记录

同步中心的状态卡展示领星计划时间、实际快照数、店铺及西柚查询配额。任务表列出近期采集时点、实际覆盖和状态。

定时回刷同时留存店铺 ASIN 日销售额与商品订单数，入库后分别核对截至同一美西业务日的最近 7 天和 30 天。本机将独立请求的区间基准与日包一起提交。区间内至少一项数仓指标覆盖全部日期后，才使用同区间基准生成对账。可以先用 `lingxing_capture_batch.py --days 30` 取得完整历史日包，再通过 `warehouse.py load` 导入整个 30 天窗口。同步监控逐项显示本地覆盖天数、领星值、差额、误差率和准确率。

两个区间分别向领星请求同 SID、美国站美元、全部 ASIN 的产品表现。活动端按 SP、SD 和含 SBV 的 SB 活动合计，基准端汇总对应的 SP、SD、SB、SBV 字段。销售额和商品订单数按 ASIN 汇总。商品订单数由各 ASIN 的订单量相加。两端须使用同一业务日期及归因范围。字段缺失、相应日期未齐或基准不可读时保留待补或失败状态。 [领星销量统计](https://apidoc.lingxing.com/new/api-docs/Statistics/AsinDailyLists/) · [领星产品表现](https://apidoc.lingxing.com/new/api-docs/Statistics/AsinListNew/)

误差率为 `|数仓值 − 领星值| ÷ |领星值| × 100%`，准确率为 `max(0, 100% − 误差率)`。1% 整仍通过，严格超过 1% 时记录差异告警。两端为零时误差为零。领星为零而数仓有值时，记录差异并留空百分比。两个窗口分别保存报告和基准指纹，差异按店铺、区间、期末及指标各保留一条告警。回刷任务累积三次有失败记录的执行时，在同步监控出现一条失败告警。钉钉或飞书发送需配置并授权告警通道。

### 连续 7 天回刷与快照核验

`GET /api/v1/sync/status` 的 `continuity` 按匹配 SID 和父子体映射的试点店铺返回最近 7 个已到计划时间的美西调度日。每个调度日须同时存在已完成的 14 天回刷和与其任务 ID 关联的同日快照。快照凭据须包含该调度日前 14 个完整业务日的指纹。未经关联的历史快照显示为待核验。今日到点后如果前 6 天均通过且任务尚在等待或执行，状态显示等待今日回刷。历史缺口会逐日标出，夏令时缺少 02:30 的当天沿用自动回刷的 03:00。

### 广告活动明细

在试点导航打开 `/campaigns`。`GET /api/v1/ads/campaigns` 支持 `store_id`、成对的 `start_date` 和 `end_date`、`ad_type=ALL|SP|SB|SBV`、名称或活动 ID `search`、`page` 和 `page_size`。默认查询已发布日期范围。活动使用已确认试点店铺的领星 SID 汇总，活动和广告账号 ID 在接口中用字符串返回。「品牌广告合计」来自领星独立 SB 活动日报，覆盖该品牌活动的全部格式。SBV 视图单独显示已核验的创意覆盖和待分类行。页面显示最近采集到的预算与状态、昨日预算消耗率、区间广告花费、归因销售额、广告订单、ACOS、ROAS 和覆盖天数。 [活动判定与取数口径](metrics.md#私有试点广告活动明细)

用同一范围文件和私有日包生成活动摘要。`--settings` 可重复提供同一 SID 的补充配置采集文件。报告业务日来自日包，预算时点来自采集时间。发布时可用 `--group-readable` 生成试点服务组可读的文件，验证后再将其原子发布到 `/var/lib/ruiyi-pilot/campaigns/current.json`，由 `RUIYI_CAMPAIGNS_FILE` 指向。

```bash
python campaign_evidence.py --scope /var/lib/ruiyi-pilot/evidence/pilot-scope.json \
  --captures /var/lib/ruiyi-pilot/evidence/reconciliation \
  --output /var/lib/ruiyi-pilot/campaigns/candidate.json --group-readable
```

当天需要留存预算证据时，用 `lingxing_sources_probe.py` 的 `sp_campaign_settings`、`sb_campaign_settings` 及 `sb_creative_settings` 采集当时配置。采集时刻按美西实际查询时间入档，脚本参数的 `--date` 仍填写已结束的业务日。读取现有日包时，早期缺少 `profile_id` 的 SB 活动行无法作为昨日预算消耗率分子，需用新版采集的同账号活动行补齐。

### 双核问数

点页首「AI 双核问数」打开右侧面板，或直接访问 `/ask`。日报异动可带入对应子体和业务日，父体矩阵的「诊断」可带入父 ASIN 与已发布区间。试点支持店铺汇总、父体广告归因、自然单与库存排查、搜索词表现、搜索词与 ABA 联合核对、关键词 ABA 和绑定子体核心词排名。证据使用美西已结束业务日，日期留空时查询当前已发布范围。

`POST /api/v1/ai/mcp-chat` 接收 `query`、可选 `store_id`、可选 `session_id` 和 `context`。后者支持成对的 `date_start`、`date_end` 及 `intent`、`parent_asin`、`child_asin`、`keyword`。自然语言通过固定规则识别，结构化条件由页面填写。服务使用同源私有入口。问答无历史记录，每次返回 `request_id`、`status`、`answer_markdown` 和 `traces`。调用轨迹列出来源、逻辑工具名、实际证据类型、范围、覆盖状态和缓存命中。查询范围可通过 `GET /api/v1/ai/mcp-chat/capabilities` 读取。

当前读取已发布的领星报表、西柚快照以及既有关键词缓存。三类账户均可发起只读问数。后续待接入模型意图识别、授权后的实时只读工具、领星投放词去重和西柚 ASIN 流量反查。 [算法和证据口径](metrics.md#双核问数口径)

## 测试

```bash
python -m pip install -r requirements-openapi.txt
python -m pip install -r requirements-xiyou-cache.txt
python -m unittest discover -s tests -v
```

测试覆盖导入覆盖更新、冲突回滚、跨店隔离、金额精度、未知与零、实际 HTTP 路由、只读工具限制与错误处理。第三方连接测试使用协议应答样本。

试点开发分支通过面向 `main` 的 PR 运行 [Validate pilot](../.github/workflows/validate-pilot.yml)。同一次试点分支更新由 PR 检查执行一轮。`main` 上的发布提交也会由主分支流程校验。校验包含私有试点页面、部署脚本语法与完整 Python 测试。PostgreSQL、Redis 和套接字使用本轮临时目录，领星和西柚走模拟数据。Linux 上可用普通账户运行 `bash scripts/test_pilot_linux.sh` 复现。脚本可通过 `RUIYI_TEST_PYTHON`、`RUIYI_TEST_PG_BIN` 和 `RUIYI_TEST_REDIS_SERVER` 使用测试机已安装的程序。原型发布继续核验 `main` 对应的 Validate prototype 结果。
## 父体销售对账

业绩走势、品类销售额、日报和汇总 CSV 使用领星完整 Listing 的父子关系。每个美西业务日分别读取领星的销售额、订单和销量，按子 ASIN 去重后汇总到父体。Listing 按采集时间选取最新完整快照。已发布日包版本变化时，旧销售证据自动退出查询。三项销售指标缺少完整来源、父体映射缺失或有歧义时，页面显示缺数。查询无需实时连接领星。

广告、FBA 库存、搜索词及其逐子体导出使用冻结的运营试点。TACOS 为试点广告花费除以同范围销售额，自然订单占比为试点自然订单除以试点订单。广告 CVR 使用广告订单除以点击，库存 DOS 使用件数计算日均销量。总览和日报的口径说明可展开查看每个父体的两套合计。

本次验收区间为美西 2026-11-02 至 2026-12-02，共 31 天。运营范围为 3 个父体、14 个子体。试点外子体的销售可按最新 Listing 计入父体。页面逐期从日包计算差额，可展开查看相关子 ASIN。
