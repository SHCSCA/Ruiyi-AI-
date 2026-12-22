# PostgreSQL 账户接入

## 切换条件

原有浏览器登录、API 令牌、退出、当前账户和角色校验仍由 `pilot_auth.py` 提供。部署清单须包含 `v6_auth.py`。未设置 `RUIYI_STORAGE_BACKEND` 时沿用旧模式。值为 `v6_pg` 时强制认证，即使旧设置 `RUIYI_PILOT_AUTH_REQUIRED=0` 也生效。其他非空值拒绝访问。选择由服务端环境决定。

| 项目 | 要求 |
| --- | --- |
| 数据库 | 服务端注入 `RUIYI_V6_DSN`。服务运行时只访问 `v6.sys_accounts`、`v6.sys_account_sessions`。缺配置、驱动或数据库不可用时拒绝相关操作，不访问旧账户文件。 |
| 签名 | 保留 `RUIYI_PILOT_AUTH_KEY_FILE` 或 systemd 的 `CREDENTIALS_DIRECTORY/pilot-signing`。服务端继续读取原有 64 位小写十六进制密钥文件，凭据不入库。 |
| 迁移 | 仅管理员控制台需要读取 M1 的批次、清单、来源、账户和隔离信息，并校验目标店铺。业务服务无需访问旧文件或快照。 |
| 部署 | M1 表就绪后单独应用 `v6_auth.sql` 或调用 `v6_auth.install(db)`。保持首版建表和校验脚本不变。安装动作由部署程序负责。 |
| 路由 | PG 模式下保留 `/login`、`/pilot-session.js`、`/api/v1/auth/session`、`/api/v1/auth/token`、`/api/v1/auth/me` 和 `/api/v1/auth/logout`，继续使用 HTTPS、Origin、服务端权限、缓存和登录请求校验。 |

## 一次性导入

1. 切换前冻结旧账户新增、禁用、改密和登录写入。选择冻结后核验过的 M1 批次，尤其要复核账户状态和锁定时间。离线快照不能体现冻结前后遗漏的变更。若没有满足要求的快照，先在迁移环境补取。原库与新库不得同时提供账户维护。
2. 在独立管理控制台注入 `RUIYI_STORAGE_BACKEND=v6_pg`、目标 `RUIYI_V6_DSN` 和店铺配置。检查 M1 及认证附加表，再执行导入。以下命令使用运维已核定的批次、店铺和 SID 环境变量。请勿把 DSN 或密码写入命令行。

```sh
python authctl.py init
python authctl.py migrate --batch-id "$BATCH_ID" --store-id "$RUIYI_V6_STORE" --sid "$SID"
```

3. `init` 只检查表及列。`migrate` 核验 `dim_stores` 的店铺及 SID，若配置了 `RUIYI_V6_STORE` 还要求相同。复算整批清单摘要，用 M1 编码规则复核 `auth/accounts.sqlite3#pilot_user` 来源、所有账号行及主键、角色、哈希参数和状态。拒绝空、缺失、隔离、算法不匹配或摘要不一致的账户来源。导入仅访问 PostgreSQL。
4. 首次导入只新增尚不存在的用户名，保留角色、盐、PBKDF2-SHA256 600000 次密码摘要、停用标志、失败次数和锁定截止秒。检查新增数与快照总数的差异，已有同名账户全字段保持原样。`v6.sys_account_seed` 记录一次全局导入回执，同批次再次执行只复核，其他批次拒绝。维护后的密码、权限、停用、锁定状态及已移除账户不会被重放覆盖。账户范围与现有模型一致，为整个部署共享，每次部署应绑定一个获准店铺。
5. 切换应用及所有副本后，原会话与 API 令牌均须重新登录。旧会话不导入。新令牌增加存储标识，数据库仅记录会话 ID 的 SHA-256 摘要。浏览器有效期 8 小时，API 有效期 30 分钟。每次请求重新查验会话、到期时间、账户启用和角色。连续失败 6 次锁定 5 分钟。
6. 从正常入口核对登录、角色、退出、改密撤销、锁定和禁用。异常时保持入口关闭并检查配置。切勿直接切回仍保留旧会话、旧密码或停用前状态的旧库。需要回退时先冻结全部写入，核对切换后所有账户变更并确保旧会话失效。

## 维护

PG 模式不接受 `--db`。通过受控终端交互输入密码，或沿用 `--password-file` 指向受保护的凭据文件。命令只输出固定提示和计数。

```sh
python authctl.py add example-viewer --role viewer
python authctl.py reset example-viewer --role operator
python authctl.py disable example-viewer
```

`reset` 可选修改角色，清空失败和锁定状态，保持停用账户停用。`reset` 和 `disable` 在同一数据库事务内撤销该用户全部浏览器及 API 会话。未提供重新启用命令。默认旧模式仍须带 `--db`，原有操作语义不变。

## 验收边界

`tests/test_v6_auth.py` 包含无数据库配置、驱动错误脱敏、旧令牌拒绝及 SQLite 禁用检查。设置 `RUIYI_V6_INTEGRATION_DSN` 或测试回退变量 `RUIYI_WAREHOUSE_INTEGRATION_DSN` 后，可在未导入真实账户的隔离测试库执行集成部分。仅接受 `test_` 开头或 `_test` 结尾的库名，使用外层回滚事务。还需要集中回归 `tests/test_pilot_auth.py` 及真实应用路由。
