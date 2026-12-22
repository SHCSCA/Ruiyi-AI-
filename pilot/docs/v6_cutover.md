# M2 切换前核验与回退手册

适用于当前单店美国站。以下是命令模板和签收要求，未在任何主机执行。只读检查、隔离恢复和正式变更分开审批与留痕。没有签收时维持原入口，已经进入维护的站点继续维护。

## 1. 预览库只读检查

在候选包的 `pilot` 目录运行。通过受管服务环境注入 `RUIYI_V6_DSN`、`RUIYI_V6_STORE` 和权限受限的审计账号。不要传口令、令牌、完整 DSN 或打开命令回显。`RUIYI_STORAGE_BACKEND=v6_pg` 是显式 PG 模式。`preview` 只允许库名以 `test_` 开头或以 `_test` 结尾。正式候选包还须在隔离的 `verified` 通道复核，预览通过不能代替正式验证。

以下示例使用 Bash。`EVIDENCE_ROOT` 是受控加密备份盘中的私有目录，`DATA_MOUNT` 必须位于 PostgreSQL 数据实际使用的文件系统。应用与数据库异机时，磁盘检查应在数据库主机以相同版本的代码运行。每个实际挂载点均要单独确认。

```bash
set -euo pipefail
umask 077
: "${EVIDENCE_ROOT:?}" "${DATA_MOUNT:?}" "${RUIYI_V6_STORE:?}"
receipt=$(mktemp -d "$EVIDENCE_ROOT/cutover.XXXXXXXX")
export RUIYI_STORAGE_BACKEND=v6_pg RUIYI_V6_STAGE=preview
scan() {
    local label=$1 rc=0
    shift
    python v6_readiness.py --storage-path "$DATA_MOUNT" --timeout 120 "$@" \
        >"$receipt/$label.json" || rc=$?
    printf 'scan=%s exit=%s\n' "$label" "$rc"
    test "$rc" = 2 || return 1
    python - "$receipt/$label.json" <<'PY'
import json, sys
r = json.load(open(sys.argv[1], encoding="utf8"))
print(r["stage"], r["release_id"], r["technical"], r["decision"])
for c in r["checks"] + r["external"]:
    if c["status"] != "pass":
        print(c["status"], c["check"], c.get("reason", ""))
PY
}
scan quick
```

`scan` 只确认已生成可读的核验报告。原程序退出 `1` 表示参数、连接或事务不可信，退出 `2` 表示已出报告但禁止自动切换。`decision` 固定为 `hold`，必须另附外部签收。`technical` 为 `blocked` 时有失败项，为 `incomplete` 时仍缺证据，为 `passed` 时只代表本轮技术项通过。每次必须审阅完整 JSON 的 `checks` 和 `external`。输出保留版本号、汇总数量、业务日、秒数和公开合同序号，不打印店铺、账号、批次、路径、原始响应或数据库异常文本。

有多个历史快照时，须用迁移回执中已核准的 64 位摘要指定 `LEGACY_BATCH`。不按时间猜选。深检逐页解压、按序比对原包和 ODS、核对全历史类型与迁移摘要，安排在低峰。`--timeout` 是单条语句时限。深检采用同一只读可重复读快照，耗时长时关注数据库临时文件、复制延迟与旧版本回收。快检、深检、临切复查的发布号有变化时，重新核验待切版本。

```bash
: "${LEGACY_BATCH:?}" "${MAX_DB_MIB:?}"
scan deep --legacy-batch "$LEGACY_BATCH" --deep \
    --min-free-mib 2800 --max-db-mib "$MAX_DB_MIB" --max-age-seconds 3600
```

`2800 MiB` 与 `3600 秒` 分别是调度默认磁盘余量和本工具的预览新鲜度上限。依照现场容量预算和已批准的时效目标调整。30 秒合并请求只约束采集节奏，不能证明领星每秒更新。`source_updated_at` 缺失应单列，禁止用请求或落库时间补造源更新时间。

### 如何判读证据

| 项目 | 核验依据与处理 |
| --- | --- |
| 发布范围 | 店铺、sid、币种、美西时区、阶段、不可变清单摘要及逐日批次必须一致。连续覆盖截至美西昨天，另看最近 60 天、旧年度实际日期范围与当天实采年龄。无法确定旧年度范围时待核。 |
| 来源与字段 | 需要完整原始响应，提取样本不充当实采。检查页号、偏移、数量、请求及压缩摘要。快检核对最近封账日及当天，深检核对所有已发布日。逐子体逐日对比九项可加总字段和原始 ACOS、TACOS、ROAS，包括空值与领星特殊值。占位行只允许零贡献。 |
| 对账 | 截止本版发布时间，逐日准确绑定当前批次。最近封账日要有两次独立核对，另查截至当日的 7 天与 30 天同筛选期间回执。期间先求和，ACOS 为花费除以广告销售额，TACOS 为花费除以总销售额，两者按百分数展示，ROAS 为广告销售额除以花费。分母为零显示缺值。覆盖更长的期间不能抵消仍有差异的短期核对。 |
| 运行观察 | 刚过去的真实美西自然日按实际经过的 23、24 或 25 个小时检查，须每小时均有真实任务及关联发布记录，另有一次首次封账。报告最长观测间隔。封账对应前 1 日，另查前 2 至 14 日和前 15 至 60 日逐日回刷。按时段离线重放不能替代实时运行。 |
| 广告 | 对照 V3 的 66 项字典，区分直接非空、全空、未获证据与采集异常。单次非空仅证明该接口有回执，字段完整性和归因窗口仍需签收。重点检查各注册广告账号的 #4、#6、#10 的 keyword 与 target、#20 回刷。空响应仅算完成请求。#53 走独立批量视图，逐活动采集还需全活动清册、各分片状态及重复检查。缺权限、缺原文、未支持分时规则都要明确标示。 |
| 存量与身份 | 比对旧 SQLite、JSON、PG 清单，检查输入、已载入、隔离、排除的数量关系，深检复算逐源摘要与年度归档。会话不得迁移。异店搜索词单独列数并保持隔离，部分来源仍列为缺口。核对账号初始回执、可用管理员、失效账号会话、商品规则、人工标记、偏好和巡检迁移回执。 |
| 权限与资源 | 店铺授权、广告 profile、审计账号高权限、租约、队列积压、暂停或冷却、暂存页、失败记录、数据库容量和挂载盘余量分别展示。过往失败不得直接删记录，按任务证明已纠正或重新取证。角色检查只针对当前连接。 |

若审批范围仅含部分已开放接口，完整性报告仍保留其余缺口。禁止修改合同、假造回执、忽略退出码或通过清空失败记录让检查变绿。缺失证据的功能须隔离，任何范围调整都应由负责人书面确认并重做对应范围的验收。

### 单独签收

外部签收与冻结版本绑定，记录负责人、UTC 和美西时间、版本号、包摘要、签收范围、证据位置与未决项。以下事项不能仅凭脚本通过。

- 用领星后台同店、同币种、同日期、同筛选的导出复核。分别核对 14 个试点子体、18 个完整子体的历史口径与全店范围。按 12 月 6 日原版本核验 43 个有花费、广告销售额和总销售额均为零的子体。其原始值应保留为 100%、100%、0.00，后续采集按各版真实回执复核。另查跨父体、父体未分配、多 SKU 和零分母。对同一版本核对工作台、报表、导出和问答，人工核验手机及桌面交互。
- 逐账号批准广告范围，复核 API 权限、中转或直连出口授权、操作日志、预算工具和否词分片。演练令牌失效、中断重启、跨午夜、夏令时、限流、断点和重放。
- 确认冻结后的旧库增量齐全，PG 模式各入口对旧业务文件与旧业务库零访问。复查停用账号、角色矩阵、密钥轮换与旧会话失效。
- 验证隔离备份恢复及增量补偿。实测磁盘、WAL、备份峰值、并发与可恢复时长，确定可容忍的数据损失与停机窗口。明确切换人、回退人、复核人、触发条件和审批记录。

## 2. 变更前准备与入口控制

以下开始涉及变更。只在批准的窗口逐段执行。现有 `deploy/ruiyi-pilot-nginx.conf` 为单入口示例，仓库没有已部署的 V6 服务名、热切换开关或生产域名映射。先按实际主机盘点，确认 V5、待切 V6、上一稳定 V6 使用各自固定代码目录、隔离库、不同本地端口与受控环境。入口只允许从经授权的反向代理访问。禁止两套实例同时接受业务写入。

```bash
systemctl list-unit-files --type=service --type=timer | grep -E 'ruiyi|lingxing'
systemctl list-timers --all | grep -E 'ruiyi|lingxing'
nginx -t
date --utc --iso-8601=seconds
TZ=America/Los_Angeles date --iso-8601=seconds
```

把窗口内实际使用的受控服务名单分别放到 `V5_WEB_UNIT`、`V6_WEB_UNIT`、`PREVIOUS_WEB_UNIT`、`V6_SCHEDULER_UNIT`。如存在预览守护进程、额外工作进程、一次性导入、cron、Windows 本地采集、手工刷新或异地任务，逐项列入停写清单。先核对自动拉起、定时器和进程管理器。避免打印含密钥的环境、服务定义或完整进程参数。

下面是采用 Nginx 站点软链接时的审阅模板。前提是 `ACTIVE_SITE` 为唯一启用站点的软链接，四个 `*_SITE` 指向事先审查过、位于 include 匹配范围之外的完整站点文件。目录和文件须仅允许管理员写入，操作期间只有一位变更人。维护站保留 TLS 与 ACME，其他入口包括 API、登录和静态入口均返回 503 和禁止缓存指令。其余站点保留原有工作台跳转与鉴权。若实际宿主由面板托管普通文件，应走该宿主已演练的版本切换机制，跳过软链接模板。

```bash
activate_site() {
    local candidate previous stage
    : "${ACTIVE_SITE:?}" "${MAINTENANCE_SITE:?}" "${V6_SITE:?}" "${PREVIOUS_SITE:?}" "${V5_SITE:?}"
    case "$1" in
        maintenance) candidate=$MAINTENANCE_SITE ;;
        v6)          candidate=$V6_SITE ;;
        previous)    candidate=$PREVIOUS_SITE ;;
        v5)          candidate=$V5_SITE ;;
        *) return 1 ;;
    esac
    test -L "$ACTIVE_SITE" || return 1
    previous=$(readlink -e -- "$ACTIVE_SITE") || return 1
    candidate=$(readlink -e -- "$candidate") || return 1
    test -f "$candidate" && test -f "$previous" || return 1
    stage=$(mktemp -d "$(dirname -- "$ACTIVE_SITE")/.switch.XXXXXXXX") || return 1
    ln -s -- "$previous" "$stage/before" || return 1
    ln -s -- "$candidate" "$stage/after" || return 1
    mv -Tf -- "$stage/after" "$ACTIVE_SITE" || return 1
    if nginx -t && systemctl reload nginx; then
        printf 'previous site link retained in %s\n' "$stage"
        return 0
    fi
    mv -Tf -- "$stage/before" "$ACTIVE_SITE" || return 1
    nginx -t && systemctl reload nginx || return 1
    return 1
}
```

切换返回成功后仍需从真实入口确认响应。若维护页未生效，立即停止后续动作并在上游隔离流量。Nginx 平滑重载可能保留旧连接，等待旧连接释放并核对在途事务。若维护页生效后应用切换失败，入口继续停留在维护配置。

## 3. 暂停写入与保存两个时间点

首次切换前记为 T0。回退触发时立即重复以下停写与备份，另建目录记为 T1。每次都同时记录 UTC、美西时间、代码包摘要、当前角色与服务是否启用、发布号和清单摘要、快照批次、队列进度、归档摘要与业务修订基线。原始清单和备份属于敏感材料，只存私有加密位置。对外只发汇总。

```bash
activate_site maintenance
: "${PUBLIC_BASE:?}"
test "$(curl --silent --show-error --output /dev/null --write-out '%{http_code}' \
    --max-time 10 "$PUBLIC_BASE/workbench")" = 503
test "$(curl --silent --show-error --output /dev/null --write-out '%{http_code}' \
    --max-time 10 "$PUBLIC_BASE/api/v2/ads/groups")" = 503
```

先停止任务触发器并禁止新任务，等待已在执行的任务有明确结果。下面假设已确认存在对应单元，旧版回填为一次性服务。额外触发器在相同步骤停用，未安装的服务不使用该命令。只有确认可安全中断、暂存已持久化且在途任务可逐一追溯后才能停工作进程。

```bash
: "${V5_WEB_UNIT:?}" "${V6_WEB_UNIT:?}" "${V6_SCHEDULER_UNIT:?}"
systemctl stop ruiyi-lingxing-backfill.timer
systemctl show -p ActiveState -p SubState ruiyi-lingxing-backfill.service
test "$(systemctl show -p ActiveState --value ruiyi-lingxing-backfill.service)" = inactive
systemctl stop -- "$V6_SCHEDULER_UNIT"
systemctl stop -- "$V5_WEB_UNIT" "$V6_WEB_UNIT"
for unit in "$V5_WEB_UNIT" "$V6_WEB_UNIT" "$V6_SCHEDULER_UNIT" ruiyi-lingxing-backfill.timer
do
    test "$(systemctl show -p ActiveState --value "$unit")" = inactive
done
```

若当前为上一稳定 V6，也停其 Web 与调度。留意旧版 `deploy/run-ruiyi-lingxing-local.ps1` 和 `.pyw` 可能从另一台主机回传数据。由数据库管理员确认没有剩余写入通路及在途事务。只读核验使用单独凭据。未过期租约、未提交整批和无结论的写入必须保留证据，禁止清队列或直接改状态。

在 `V6_SOURCE_SERVICE` 指向已确认的单店源库时，使用受管的 libpq 服务名读取汇总。`point` 每次都创建新目录。应用实际读取的发布号仍以 `v6_readiness.py` 的绑定为准。

```bash
: "${V6_SOURCE_SERVICE:?}"
point=$(mktemp -d "$receipt/point.XXXXXXXX")
PGSERVICE="$V6_SOURCE_SERVICE" psql -X -v ON_ERROR_STOP=1 >"$point/watermarks.txt" <<'SQL'
BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY;
SELECT transaction_timestamp() AT TIME ZONE 'UTC' AS utc,
       transaction_timestamp() AT TIME ZONE 'America/Los_Angeles' AS pacific;
SELECT stage, count(*), max(release_id) FROM v6.sys_release_proof GROUP BY stage;
SELECT phase, status, count(*), max(completed_at)
  FROM v6.sys_capture_checkpoint GROUP BY phase, status ORDER BY phase, status;
SELECT (SELECT count(*) FROM v6.sys_product_inflight) AS inflight,
       (SELECT count(*) FROM v6.sys_profile_history) AS profiles,
       (SELECT count(*) FROM v6.sys_preference_revision) AS preferences,
       (SELECT count(*) FROM v6.dwd_term_change) AS terms,
       (SELECT count(*) FROM v6.dwd_rank_observation) AS ranks,
       (SELECT count(*) FROM v6.sys_daily_inspection) AS inspections,
       (SELECT count(*) FROM v6.sys_accounts) AS accounts;
COMMIT;
SQL
```

数量只能辅助定位变化。账号停用、改名、角色收回和密码更新可能完全不改变行数。必须保留完整受控快照用于逐键对比。

### 备份和恢复演练

先核验签收过的上一个正常版本备份可用。停写后另存新备份，不覆盖 T0、T1 或上一个稳定版本。测试库使用 [独立恢复演练](v6_restore.md)，仅限两个不同、事先确认过的 PG18 测试库。目标必须为空且隔离。命令会写入目标库，仅核验时不要执行。

```bash
python v6_restore.py --pg-bin /usr/lib/postgresql/18/bin \
    --archive "$point/test-v6.dump" --receipt "$point/verification.json"
```

正式环境走获批备份系统并保留时间点恢复能力。下例仅作独立模式逻辑副本，不包含全局角色、ACL、密钥或外部配置。完整灾备需额外保存这些依赖、WAL 和业务文件，演练原鉴权及角色恢复。`V6_RESTORE_SERVICE` 由管理员确认指向不同、全新、无其他连接的隔离目标，不能只凭服务名不同判断。禁用目标实例的所有采集与外发。

```bash
PGSERVICE="$V6_SOURCE_SERVICE" pg_dump --format=custom --schema=v6 \
    --no-owner --no-acl --file="$point/v6.dump"
sha256sum "$point/v6.dump" >"$point/v6.sha256"
sha256sum --check "$point/v6.sha256"
pg_restore --list "$point/v6.dump" >"$point/v6.toc"
```

确认归档来源、清单、摘要、目标身份与空库状态后，在隔离目标恢复。禁止 `--clean`、原地恢复或手工删表。恢复后复核模式、序列、权限、逐表行数与摘要，以及应用实际选中的发布号。单独校验文件传输摘要不能证明数据库已恢复。

```bash
: "${V6_RESTORE_SERVICE:?}"
test "$V6_SOURCE_SERVICE" != "$V6_RESTORE_SERVICE"
pg_restore --dbname="service=$V6_RESTORE_SERVICE" --single-transaction \
    --exit-on-error --no-owner --no-acl "$point/v6.dump"
```

同步保留 V5 的旧 PG、SQLite、年度原包、配置和代码。在无写入下对完整旧数据卷拍一致快照，须包含 SQLite 的 WAL 和相关文件。可在隔离副本上使用 SQLite 在线备份 API 并执行完整性检查。跨库备份要覆盖所有已启用的旧广告和西柚来源。禁止只复制主 SQLite 文件。

## 4. 从旧版切到 V6

1. 在隔离副本上进行冻结后的最终盘点。`RUIYI_LEGACY_DSN` 必须由受管服务配置显式指向旧库，避免默认连接到新库的 `public`。`V5_DATA_ROOT` 使用只读冻结副本。`SCOPE_SID` 与店铺登记必须匹配。启用独立广告或西柚库时，盘点与迁移一并加上 `--include-ads` 或 `--include-xiyou` 并配置各自只读来源。旧迁移脚本会生成含批次及来源清单的私有报告，禁止公开。退出 `2` 表示有缺口，逐项解决后再继续。

```bash
: "${RUIYI_LEGACY_DSN:?}" "${V5_DATA_ROOT:?}" "${SCOPE_SID:?}"
python v6_legacy.py inventory --root "$V5_DATA_ROOT" --include-pg \
    --store "$RUIYI_V6_STORE" --sid "$SCOPE_SID" >"$point/inventory.json"
```

2. 若快照变化，在**隔离的候选库**按批准的范围导入，审核新回执中的批次号，单独设置 `LEGACY_BATCH` 后再执行核对。不得从上次快照复用批次号。迁移只保全证据，正式账号和业务状态的初次导入回执还需分别核对。已存在人工修改时，先做下节的逐键差量审计，禁止用全量快照再次覆盖。

```bash
python v6_legacy.py migrate --root "$V5_DATA_ROOT" --include-pg \
    --store "$RUIYI_V6_STORE" --sid "$SCOPE_SID" >"$point/migration.json"
```

```bash
python v6_legacy.py verify --batch "$LEGACY_BATCH" --check-archives \
    --store "$RUIYI_V6_STORE" --sid "$SCOPE_SID" >"$point/legacy-check.json"
```

3. 经审批在正式候选包的专用环境使用 `verified`。测试预览不能靠更改环境名变成正式清单。正式候选须已经存在满足同输入核对、登记范围及发布证明的版本。核验前再次确认实际 DSN、版本和应用配置匹配。`plan` 仅预览计划，可按审批的 profile 和已获授权的接口调整，不得靠一次成功取样推断未来权限。

```bash
export RUIYI_STORAGE_BACKEND=v6_pg RUIYI_V6_STAGE=verified
scan candidate --legacy-batch "$LEGACY_BATCH" --deep --max-db-mib "$MAX_DB_MIB"
python v6_schedule.py plan --profile-id "$AD_PROFILE_ID" --ad-ids 4,6,10,20 \
    --interval 30 --storage-path "$DATA_MOUNT" --max-db-mib "$MAX_DB_MIB" \
    >"$point/schedule-plan.json"
```

4. 完成签收后，先在维护状态只启动候选 Web，按实际本地端口经隔离验证入口测试。核验未登录、普通用户、运营、管理员权限，单店绑定，默认及指定日期，导出与页面同源，原词和时间轴，版本与错误提示。审计测试写入，禁止影响真实业务。经正式批准才切换站点。切换后从真实入口复测，确认旧任务仍停止，再启动唯一调度进程。

```bash
systemctl start -- "$V6_WEB_UNIT"
systemctl is-active --quiet "$V6_WEB_UNIT"
```

```bash
activate_site v6
```

```bash
systemctl start -- "$V6_SCHEDULER_UNIT"
systemctl is-active --quiet "$V6_SCHEDULER_UNIT"
```

之后监看真实采集、令牌互斥、接口冷却、首次跨日封账、回刷与磁盘余量。核对首个业务写入的读取版本及审计记录。旧版保持停写并保留备份，按已批准的保留期限处置。

## 5. 回退选择

出现同范围指标不一致、缺日或混版、越权、账号状态恢复异常、漏写、无可核原包、发布批次损坏、容量触线或服务不可用，立即暂停切换或回到维护页。按第 3 节再次停写、核查连接和留存 T1。禁止绕开门禁、篡改已发布批次或同时启动两套调度。

### A. 回到上一稳定的 V6

- 仅应用变更且旧代码已在隔离副本验证兼容当前数据与模式时，可用上一签收的代码包读取当前库，保留全部新写入。若数据本身有问题，此方式无效。
- 若要连数据版本一起回退，使用**目标发布仍为对应阶段最新版本时**的可信备份或已验证恢复点，恢复到独立实例，配套当时的代码与受控授权。第 3 节中的恢复命令需使用该历史备份和对应清单，T1 另行封存。不能对现库删除发布记录，不能用最新发布号减一。单个 API 的 `release_id` 只控制这一次读取，系统没有全局固定旧发布号的环境开关。
- 先按第 6 节处理增量。保持维护，使用目标实例对应的受管环境重新运行只读核验，核对默认发布号、清单摘要、登录和业务权限。恢复点过旧时先补齐并核对日期缺口。确需仅提供历史只读版本时，另行审批有限服务范围、明确显示数据截止时间、封锁写入口和调度。没有安全只读能力时继续维护。

```bash
: "${PREVIOUS_WEB_UNIT:?}" "${EXPECTED_RELEASE:?}"
scan previous --legacy-batch "$LEGACY_BATCH" --deep --max-db-mib "$MAX_DB_MIB"
python - "$receipt/previous.json" "$EXPECTED_RELEASE" <<'PY'
import json, sys
r = json.load(open(sys.argv[1], encoding="utf8"))
if r["stage"] != "verified" or r["release_id"] != int(sys.argv[2]):
    raise SystemExit("unexpected_release")
PY
```

仅在目标核验与回退签收完成后启动旧服务，验证本地入口，再切回。调度仅恢复与目标库及代码兼容的上一稳定服务，且须先核对过期租约、待重试范围和回刷缺口。

```bash
systemctl start -- "$PREVIOUS_WEB_UNIT"
systemctl is-active --quiet "$PREVIOUS_WEB_UNIT"
```

```bash
activate_site previous
```

### B. 回到 V5

用经核验的 V5 版本及独立恢复副本，隔离 V6 数据。V5 的服务环境明确配置旧库、数据根目录和强制登录。仅该旧版服务使用其原有后端设置，禁止全局取消 `RUIYI_STORAGE_BACKEND` 使 V6 进程暗中回读旧库。轮换签名密钥、注销所有恢复出的历史会话，核对停用、锁定、改密和角色回收。无法将安全变化可靠同步到旧版时维持维护。

V5 的历史指标、试点范围和广告证据不能保证符合 V6。仅开放已经独立核准的能力。隐藏未经核准的报表与错误数字，明确数据截止时间和不可用范围。只读回退需在服务端隔离所有业务写入，保留受控登录与安全状态更新。无法实施隔离时不开放旧站。禁止在原始冻结快照上直接启动 V5。

```bash
systemctl start -- "$V5_WEB_UNIT"
systemctl is-active --quiet "$V5_WEB_UNIT"
```

完成鉴权、数据范围和只读验证后再执行入口切换。旧版只读服务期间不得重启采集。只有完整回退、增量复核完毕、写入另获批准且该定时器原先已启用时，才单独恢复旧版回填。

```bash
activate_site v5
```

```bash
systemctl start ruiyi-lingxing-backfill.timer
```

## 6. 新增数据处理与恢复写入

没有通用的 V6 到 V5 自动逆迁移。T0、T1 和回退目标各保留只读副本。在隔离环境按完整业务键、修订号和内容摘要做三方比对，共同基线选择目标版本仍正常时的快照。目标早于 T0 时，还要覆盖该版本到 T0 的变化。不能只比较时间戳、最大编号、总行数或最后状态。每个差异登记来源版本、前后摘要、责任人、应用结果及重放凭证，原文仅留私有审计区。

| 类型 | 补偿规则 |
| --- | --- |
| 账号与权限 | 逐用户核对启停、密码更新、角色、失败次数、锁定及删除。安全收紧优先，对冲突账号先禁用。使用已批准的账号维护路径重新设密或强制重置。禁止导出密码材料、重放旧会话或复制签名密钥。 |
| 商品与规则 | 按店铺、对象种类、对象 ID 和修订号检查 `sys_profile_history`，核对当前表。保留撤销、清空、父体分类和业务规则。目标与基线均一致才允许顺序应用对应变化。 |
| 词、排名、偏好 | `dwd_term_change` 按店铺、渠道、词哈希和修订核对，保留已取消标记。`dwd_rank_observation` 按观察身份与版本去重。`sys_preference_revision` 按用户、店铺、偏好键和版本处理。缺失与空值分开。 |
| 巡检与发布 | `sys_daily_inspection` 保持原发布与证据绑定。旧版核查记录不能自动视为 V6 已签收。保留 `sys_release_day`、`sys_revision`、原文与对账记录，禁止直接改发布号。 |
| 采集与队列 | 对照 `sys_capture_checkpoint`、`sys_capture_page`、`sys_product_inflight` 及批量页摘要。保留原始回执和未完成任务，按目标版本允许的范围重取或重投影。禁止跨快照拼页、复制运行中的租约或重放下游授权。 |

仅通过经演练的受控导入或应用写入口逐项处理。相同键与摘要已存在则跳过。目标已发生不同修改、版本断档或 V5 无法表达时，单独隔离并保持对应功能停写。核实身份与权限后，对每项已应用变化回读比对，重复执行应无新增，验收隔离项与未恢复业务范围。只有确认无未解释差异、无未授权入口、目标版本和首个写入可追溯后才恢复写入。再次切回 V6 时，把 V5 临时服务期间新增变化也纳入同一流程。
