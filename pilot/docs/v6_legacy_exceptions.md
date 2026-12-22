# 旧库交接的搜索词隔离与会话排除复核

适用于 M1 存量快照交接。工具只生成复核清单，固定返回 `decision=hold`、`human_review=pending`。不会更改 PG、旧库、隔离状态、账号、发布版本或 `v6_readiness.py` 的检查结果。

## 交接基线

原始依据为 2026-12-14 开发验收目录中的 `verified/migration.json` 和 `verified/v6-readiness-deep.json`。以下数量用于核对当时的快照。冻结增量之后，应绑定新批次另出一份报告。

| 范围 | 输入 | 载入 | 隔离 | 排除 | 可核事实 |
| --- | ---: | ---: | ---: | ---: | --- |
| 本次迁移的 1,572 项来源 | 186,614 | 186,606 | 7 | 1 | 数量相等，仍有 1 个部分载入的来源 |
| 搜索词日表 | 30,505 | 30,498 | 7 | 0 | 隔离原因登记为 `store_mismatch`，原始行只留在受控旧档 |
| 会话表 | 1 | 0 | 0 | 1 | 迁移时只取计数，未读取会话明细 |

原检查中 `legacy_digests` 已通过，`legacy_accounting` 仍为 `blocked`。即使 7 条原档全部复核一致，部分载入仍是切换缺口。不得删除、重写或转挂隔离记录以消除该缺口。

## 执行

沿用 [切换前核验与回退手册](v6_cutover.md) 中的服务端店铺配置及受管审计环境。设置 `RUIYI_STORAGE_BACKEND=v6_pg`、`RUIYI_V6_DSN`、`RUIYI_V6_STORE` 和 `RUIYI_V6_STAGE`。预览通道仅可读测试库。通过受控迁移回执取得对应的 64 位小写十六进制 `LEGACY_BATCH`，不自动挑选最近批次。执行账号需有店铺维表和旧库快照的只读权限。账号表只做计数及存在性检查。

在候选包的 `pilot` 目录执行。以下 Bash 示例将脱敏 JSON 放进新建的私有文件，避免覆盖早先的证据。请关闭命令回显，勿把 DSN、旧库、客户搜索词或原始凭据附进工单。

```bash
set +x
umask 077
: "${LEGACY_BATCH:?}" "${EVIDENCE_ROOT:?}"
receipt=$(mktemp "$EVIDENCE_ROOT/legacy-exceptions.XXXXXXXX") || exit 1
rc=0
python v6_legacy_exceptions.py --legacy-batch "$LEGACY_BATCH" >"$receipt" || rc=$?
test "$rc" = 2 || exit 1
```

默认只查询 PG，不寻找旧文件。若已持有与该批次对应的、经授权独立封存的搜索词 SQLite 副本，可在新的私有文件中保存第二份报告。

```bash
: "${FROZEN_TERMS:?}"
replay=$(mktemp "$EVIDENCE_ROOT/legacy-originals.XXXXXXXX") || exit 1
rc=0
python v6_legacy_exceptions.py --legacy-batch "$LEGACY_BATCH" \
  --frozen-terms "$FROZEN_TERMS" >"$replay" || rc=$?
test "$rc" = 2 || exit 1
```

只指定搜索词库的独立冻结副本，使用规范文件路径。不要传运行库、目录、账号库、软链接或尚有 WAL、SHM、回滚日志的文件。工具用 SQLite 只读且不可变模式核对，禁止删除旁文件来绕过检查。没有完整副本时保留待核或缺档状态。程序不创建、不复制也不修改旧库。

退出码 `2` 表示已出报告，仍须人工复核。退出码 `1` 表示参数、范围、读取、数量或摘要检查失败，不能采信明细。错误只返回固定原因码。若数据库连接本身无法建立，先核实审计环境，不将未读取的记录当成零条。

## 判读

1. 核对 `snapshot_ref`、阶段、UTC 生成时间和 `counts`。工具在同一个只读、可重复读事务中绑定已登记的店铺及 SID，重算来源身份和整份清单摘要，逐源核对载入、隔离、排除和实际落表数量。`counts.itemized` 为列出的记录数，`outside_review` 为本次两个来源以外的例外数量。两者之和应等于隔离加排除。`matches_handover_exception_counts` 仅比较当时的 7 条店铺不符、1 条排除和 1 个部分来源，不能证明两个快照相同。
2. 对 `search_terms`，复算本店每条载入记录的主键、业务日和原文摘要，核实所属店铺。隔离记录与载入行按原序号合并，复算每个位置的行摘要、原因和有序来源摘要。早期快照虽无原因汇总，仍须逐条验证原因。其余来源只核清单和落表数，完整深检仍用 `v6_readiness.py --deep`。
3. 每条 `daily_search` 的 `ordinal` 是原表按店铺、日期、词键排序后的顺序号，从 1 开始。`review_ref` 是绑定批次的单向复核编号，可关联同一快照的两次报告。报告不输出原店铺名、其他店铺标识、账号、词、路径、批次号、原始行摘要或业务原文。去向 `quarantine_locator_only` 表示 PG 中只有定位摘要和原因，该序号没有业务载入行。受控原件由原档保管人留存。
4. 对 `legacy_session`，`ordinal=null`，只核排除计数、空记录流摘要及三个目标表均无该来源记录。`original_row=not_collected` 表示原设计从未采集会话明细，不能推断原会话已过期或撤销。即使以后排除多条，也只列一项并附实际计数。

| 字段或状态 | 可证明事项 | 尚需处理 |
| --- | --- | --- |
| `pg_record=confirmed` | 当前 PG 证据可重算，去向与登记一致 | 原始材料及归属另核 |
| `missing` | 选定批次缺目标来源，或明确指定的冻结文件不存在 | 向保管人核对原件位置及封存范围 |
| `pending` | 没提供原档、无法安全读取、版本不一致，或店铺键仍有歧义 | 不确认异店归属，不补写原库 |
| `original_row=confirmed` | 同一冻结表的结构、数量、顺序、所有行摘要及隔离定位均与该版本一致 | 仍由原档负责人确认留存和归属 |
| `distinct_store_key=confirmed` | 原行的非空店铺键去除首尾空白并忽略大小写后仍与本店不同 | 仅证明键不同，不判定任何其他店铺的身份或授权 |
| `matching_locators` | 指定冻结表中相同序号、原因及摘要的条数 | 只要整体摘要不一致，即使 7 条局部吻合也保持待核 |

## 逐条人工签收

在独立的受控交接记录中，以 `snapshot_ref` 和每个 `review_ref` 为索引，分别记录证据位置、原档保管责任、复核人、复核时刻、结论和后续动作。搜索词由有授权的负责人核对店铺边界、来源和隔离留存，禁止把异店原文带回本店。会话由账号负责人逐项确认旧登录失效、密钥轮换与新登录复验。未知原因、缺档和范围外例外单列升级处理。人工记录不回写此工具，切换仍按完整核验与审批流程执行。

离线用例运行 `python -B -m unittest discover -s tests -p test_v6_legacy_exceptions.py -v`，仅使用临时合成文件和模拟连接。隔离 PG 核验由部署方另行执行。
