# 单店广告日报开发版

该目录用于第一周核验。可以导入标准化广告 CSV、按美西业务日复核数字、导出明细，同时可单独检查领星和西柚 MCP 的授权工具。日报数据来自本次导入。内置样例单独使用 DEMO 店铺。

[指标与算法](metrics.md)记录领星字段映射、聚合方式、缺失值处理及利润报表口径。

## 本机或测试机启动

使用 Python 3.11 或以上，在本目录运行下列命令。服务默认仅监听本机回环地址，适合本地测试或通过已有 SSH 隧道访问。数据库默认建在 data/pilot.sqlite3，可通过 RUIYI_PILOT_DB 指定其他路径。

```bash
python -m venv .venv
. .venv/bin/activate
python -m pip install -r requirements.txt
python -m uvicorn app:app --host 127.0.0.1 --port 8765
```

打开 http://127.0.0.1:8765 ，点「导入样例并查看 DEMO 日报」。样例使用 2026-11-29，合计花费 60 美元、广告销售额 180 美元、2 单、3 件。再次导入同一文件，已有相同记录应为 2 条。服务仅供受控开发环境，数据库和真实店铺报表留在测试机私有目录。测试站 PostgreSQL 的启动方式见下节。服务端登录权限仍待联调。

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

## 只读 MCP 联调

通过测试机现有的密钥管理方式注入 LINGXING_MCP_KEY 和 XYDC_MCP_TOKEN。以下命令在服务器命令行运行，不需要模型 API。请勿向仓库上传真实报表、密钥及联调原始响应。

```bash
python mcp_check.py all
python mcp_check.py lingxing --tool-schema ad_auth_shops
python mcp_check.py lingxing --tool-schema ad_campaign_product_report
python mcp_check.py lingxing --read-shops
```

前者核验服务握手、工具目录及参数字段。后续命令查领星的授权店铺和推广商品报告参数。只有在现场返回的工具定义能匹配时，最后一条才查询授权店铺。它区分 sid 候选和广告 profile_id，仍需人工选定试点。厂家未返回可识别字段时输出 pending_contract。退出码 0 为本次指定检查通过，1 为失败，2 为配置或字段待核验。西柚当前核验工具目录，关键词或排名的真实结果和配额仍需用试点样本核对。

## 测试

```bash
python -m pip install 'httpx>=0.27,<1'
python -m unittest discover -s tests -v
```

测试覆盖导入覆盖更新、冲突回滚、跨店隔离、金额精度、未知与零、实际 HTTP 路由、只读工具限制与错误处理。第三方连接测试使用协议应答样本。
