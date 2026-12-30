# 单店 PG 工作台发布

本目录只发布已授权的 GOTONOVO-US 试点。保留现有目录和数据、SQLite 封存状态、4 个父体及 28 个子体边界。命令使用已登记指纹的 Windows SSH 配置，公网检查固定请求正式域名。Web 进程不接触采集凭据。

## 发布前

在干净的候选分支准备一次验收。证据目录放在仓库外。使用已配置的 Node 和 Python 环境运行一次

```powershell
& $py -B scripts/release/accept.py --base $base --evidence $out
```

下列验收文件均由该命令产生。

- `hygiene.json` 由 `scripts/check_code_hygiene.py --base <完整基线提交> --output <路径>` 输出，需保留文件哈希。
- `isolated-result.json` 保留隔离 PG 的盘中链路、单测、浏览器、恢复与清理结果，发布前会再次核对其 SHA-256。
- `acceptance.json` 记录基线、分支、各项结果和前端产物摘要。浏览器入口 `browser.run(base, out, username, password)` 只接受隔离服务的本机回环地址。分支和源文件在验收期间须保持不变。

## 操作顺序

在候选工作树根目录使用已配置的 Python 环境。先设置 `$py` 和 `$out`。下面的版本、端口、服务前缀和补核参数仅适用于本次 12 月任务。未来发布省略 `--december`，按需多次指定 `--interval 标签 起始日 截止日`。

```powershell
& $py -B scripts/release/run.py promote --evidence $out --version v1.2.4 --prior v1.2.3-hotfix.1 --base fdbfc66dde8f669d7c0ddf8c0a5d172779c3f051 --lane ruiyi-w11 --prior-lane ruiyi-w10 --port 18772 --prior-port 18771 --december
```

首次参数写入 `release-config.json`。后续逐步执行 `& $py -B scripts/release/run.py <操作> --evidence $out`，每步核实成功再继续。

1. `promote` 核对分支、基线、文件、构建产物和远程引用。只提交验收清单，使用分离工作树生成合并提交，原子推送候选分支及 main。若推送回执丢失，使用 `push` 重新核对同一提交，禁止强推。
2. `ci` 查询本次 main 推送的 GitHub Actions。也可用已授权的 GitHub 连接读取并保存 `ci-green.json`，包含 `commit`、`event=push`、`head_branch=main` 和 `workflow_runs`。每项需保留 `id`、`name`、`status`、`conclusion`。Validate pilot、Validate prototype 和其余工作流均须成功。
3. `tag` 验证 CI 及远端后签发同名轻量标签。`package` 复用 `scripts/w6_release.py` 的允许清单，逐项与标签源码及已验收前端摘要匹配。不会再次构建。
4. `state`、`head` 只读核对路由、服务、容量、授权和日历。换日时等待原有封账与常规投影完成。`prepare` 预热当前包与 PG 安全只读包，在容量保护内以 owner 事务初始化新表及复核约束，为候选服务创建独立端口、套接字、缓存前缀和归档权限。现有定时器继续工作。
5. `switch` 核验预热凭据，依次暂停、排空旧任务，切换共享封账和复核服务目录，平滑重载 Nginx，读回 TLS 版本，启用唯一的新定时任务。开始切换后若出现故障，会先关写闸并转预热的 PG 安全只读包。紧急操作 `protect` 无需网络访问 GitHub。
6. `close` 需要内存提供的授权账号映射。可调用 `run.main(["close", "--evidence", str(out)], accounts=accounts)` 或向同名命令的标准输入发送 JSON，禁止把口令放入命令行、文件或日志。12 月任务须在 28 日已结且旧版最后一次 D-1/D-2 采集所在自然小时结束后，于美西每小时第 10 至 47 分之间启动。固定追平程序逐日复核 1–27 日，核实 28 日结日值并独立请求 1–28 日同期总额。该命令临时暂停四个竞争定时器，执行一次授权追平和一次本地投影，持有发布锁完成一次公网验活、截图与四出口核账，再恢复任务并读回状态。其他版本默认只核对最近 7、30 个已结日。
7. 查看 `alignment.json`、`public-live/public-result.json`、`public-live/public-reconciliation.json`、`public-live/public-ui.json` 及 `final-state.json`。同一时点的未收件数单独列示。仅在总差异为零、界面及权限通过且服务状态正确时认定完成。

## 异常处理

保留 `release-events.jsonl` 和每步回执。单次追平由服务器独占文件保护，丢失回执使用 `alignment` 只读恢复，禁止重发。已确认的登录、权限或账目异常立即进入 PG 安全只读状态。网络故障或未取得证据会中止验收，不能报告成功。可用 `state` 查看是否需要 `arm` 恢复暂停的计时器。写闸已关闭时不得强行恢复。除非明确需要从中断的阶段继续，否则使用 `close` 统一编排，避免单独执行 `pause`、`catchup`、`project`、`public`、`arm`。

## v1.2.4-hotfix.1 采集器联合发布

1. 对指定的父体、广告组小时、广告报表、全渠道目录逐文件计算 SHA-256，与 origin/main 及历史包比对。为旧版本、打包产物、私有名册、未提交修改分别归类。发现无法追溯的私有热修时先停报。将核实后的基线和只含路径与摘要的 files 映射存为仓库外 collector-baseline.json，私有名册仅在主机内比对。accept.py 将基线摘要与三份 PG 演练结果绑定。
2. 在新分支上依次执行一次 accept、promote、ci、tag、package。promote 增加 --november，本版使用 18773、ruiyi-w12 与前版 18772、ruiyi-w11。只为已授权的 2026 年 11 月核账使用此开关。执行 prepare 及 switch 会再次比对旧目录；切换时先排空旧任务，保存原绑定，核验候选工作目录和运行文件，再平滑改路由。旧 Web 在切换成功后退出以释放连接。protect 会关闸、保留安全只读版、停用竞争定时器并恢复采集器原绑定。不得删旧目录或强行开闸。
3. 用 pause 暂停相关计时器，restore_channels 和 repair_hours 仅重放本机原件。缺摘要、权限、成员或批次不符则停止。用 project 发布并查 head。使用 catchup 前核实已结至 11 月底、该月当前小时无重复，在美西小时第 10 至 40 分内避开其他采集启动。独占凭据禁止二次请求；接收中断时只用 alignment 读取已有回执。上游汇总与批准金额不一致、日汇总与整月不等时停报。
4. 先 project 再 parents，对照父体证明与五项控制；如存在真实差异，保留拒绝日志并停报。再 project 回读当期，使用 arm 恢复正常定时器。异常时若未触发只读保护也须还原暂停前正常调度，不能用临时停采掩盖故障。sp_status 读下一轮实际收件与各阶段耗时，102 仍按拒绝记录。确认四条采集线和回执后使用 close 完成一次公网 7、30 个已结日、11 月、12 月 1–28 日的 12 份 CSV 与截屏。close 在 --november 模式不会再次请求追平。

所有补证操作须遵守既有端点、店铺额度和容量预留。原件不传回工作站。保留定时器状态、脱敏修订凭据、授权复核、拒绝与未收件的区别。

### 修复未打标签的首次合并

若主分支首轮集成检查失败，保留失败记录并从该合并提交开新分支。取得复验授权后，用新证据目录执行 accept.py，传入 --previous-merge 和失败合并的完整提交号。--base 仍为线上版本。首次合并的第一父提交、修复前功能分支的父提交均须等于线上基线。全量文件清单、规范检查、预热时的前版校验仍从线上标签计算。推送只允许从指定合并向前推进，须重新取得修复合并的双绿回执。

### 固定北京时间复核和切换日

正式复核由 ruiyi-focus-recheck.timer 按 Asia/Shanghai 每天 07:00 唤起，使用美西日历确定 D-1 至 D-14、D-30 和 D-60。服务先检查范围，避开盘中和广告采集时段。跨两个时段只续处理尚未发出的日期。旧日历和早于切换日的修订凭证保留。

需在切换日运行一次常规复核时，promote 追加 --review-day YYYY-MM-DD，日期为最新美西已结日。switch 成功并回读后，在互斥空闲窗口依次执行 pause、rolling、project、parents、project、arm。rolling 使用独立一次性服务执行同一 v6_focus_recheck.py --due，复用凭据、限流文件、校验及原件写入机制。系统保留独占回执，网络或执行结果不明时不允许自动重跑。若出现部分完成，先核对已提交版本和回执，按需发布已核实结果并恢复 arm，差异日期不得强行入库。不得在同日重复触发滚动复核。版本切换失败时走原有 protect 只读回退分支。

数据盘基本预留仍为 4500 MiB，投影额外预留 128 MiB。应用库上限 24192 MiB，日报 24142 MiB，历史 23118 MiB，发布和隔离快照均需小于 23054 MiB。权限、日历和批次过滤不变，快照读端在连接大表之前显式绑定同一头版。
