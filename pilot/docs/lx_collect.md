# 领星广告只读采集与断点恢复

## 入口与职责

`lx_collect_routes.py` 按编号固定可读路径。每次任务只允许向领星固定域名发出一类 POST 查询。服务不接受外部 URL、不跟随重定向、不下载响应中的链接。接口目录版本取自 [字段合同](lx_contract.md)，每个端点的官方文档链接保存在 [机器合同](lx_contract_v1.json) 对应的 `documentation` 字段。

66 项中，55 项能定位读取路径。18、25、28、30、31、32、33、35、36、37、65 共 11 项只确认了目录，`catalog_only` 禁止发请求。不能从接口名猜测路径。接口可构造请求和店铺实际有权、有数据、有完整历史分别记录。

`plan_for_day(sid, day, **scope)` 返回任务列表和未满足条件的原因。调度方先用当前店铺的授权资料绑定 SID、广告账号、商品和活动，再传这些参数。一次采集只传一个广告账号的同店活动。按日期调度日报和事件，按采集批次单独调度配置快照。历史日重放不可复制当前配置作为当天配置。

```python
from lx_collect import plan_for_day, collect

jobs, gaps = plan_for_day(
    sid, pacific_day, profile_id=authorised_profile,
    campaign_ids={"sp": sp_ids, "sb": sb_ids, "sd": sd_ids},
    asins=store_asins, mskus=store_skus,
)
for job in jobs:
    result = collect(api, token, job, private_run_dir, sink=commit_ods_page)
```

以上参数由现有采集进程注入。先确认出口、授权和店铺，测试服使用受信中转，正式服使用独立凭据和白名单直连。不要把 token、签名或私钥放入任务命令行、回执或错误日志。指定 `jobs_for_day(..., ids=[...])` 时，任何需求不满足即拒绝该组，避免静默漏项。

## 取数契约

| 目录编号 | 请求维度和分页 |
|---|---|
| 1 | [操作日志](https://apidoc.lingxing.com/new/api-docs/newAd/apiLogStandard/) 按站点日取首尾同日，来源选 all。SP、SB、SD 分别枚举活动、组、商品广告、关键词、否定关键词、商品投放、否定商品投放和预算设置。广告组合单独在 SP 查询。偏移量按已收条数推进。 |
| 2 | [自动规则执行](https://apidoc.lingxing.com/api-docs/newAd/AutoRuleLogs/) 发送 sid、startDate、endDate，limit 最大 100。响应 total 是当前页条数。下一页把 next_token 传入 nextToken，游标消失才结束。未获得规则定义时保留执行证据，不倒推触发阈值。 |
| 3–17、19–24 | SID 加报告日期。支持详细归因的路由显式传 show_detail=1。10 和 15 分 keyword、target 两次查询，14 显式选全部广告和投放类型。20、22、24 走偏移量，其余走返回游标。以报告总数核验，不把非空末页游标当另一页证据。参见 [SP 原词](https://apidoc.lingxing.com/new/api-docs/newAd/report/queryWordReports/) 和 [SB 原词](https://apidoc.lingxing.com/api-docs/newAd/report/hsaQueryWordReports/)。 |
| 26、27、29、34 | 按渠道和广告账号，已授权活动每 50 个一批。按业务日期取小时明细，29 选 [广告、投放、位置联合维度](https://apidoc.lingxing.com/new/api-docs/newAd/report/spTargetHourData/)。不允许缺行。26、27、34 的官方表同时列单个和批量字段，本实现用批量参数，仍需实盘核定。无法区分重复小时的原记录留待时区复核。 |
| 38、39 | [DSP 广告主](https://apidoc.lingxing.com/new/api-docs/newAd/report/dspAdvertiserList/) 涵盖部门，只有传入 department_scope=True 才启用。偏移值是从 0 起的分页索引。39 必须显式指定已授权 advertiser_ids，按广告主与日期分别查询。 |
| 40、45、46 | [出单时段](https://apidoc.lingxing.com/api-docs/newAd/report/ProductAnalysisList/) 传本店 MSKU，最多 10 条一批，小时和周独立请求。响应可有汇总行且 total 为 0，保留汇总行，禁止叠加到明细。45 和 46 按 ASIN 每 10 条一批，使用 [page / limit 和 data.total](https://apidoc.lingxing.com/api-docs/newAd/report/AdAnalyzeSearchTerm/)。 |
| 41–43 | 41 以 profile_id 和日期取 SB 分摊。42、43 分别传 SP、SB 的已授权活动和广告账号，按偏移量查受众。 |
| 44、66 | 必须显式提供国家代码。44 取每日 ABA，66 定位本周周日的[周报描述](https://apidoc.lingxing.com/new/api-docs/newAd/reportDownload/abaReport/)，成功也只记 evidence_only。带签名的下载地址按凭证处理，不保留含凭证原文。 |
| 47–64 | 当下配置，以接收时刻定快照。53 按 [否定关键词与否定投放](https://apidoc.lingxing.com/api-docs/newAd/baseData/spNegativeTargetsOrKeywords/) 分开采集。56 显式选 SB 和 SBV、关键词和定位全范围。无状态筛选，保留归档行。 |

## 可靠性和验收

1. 运行目录在 Git 外，Linux 权限 0700，由采集账户独占。Windows 使用预置且 ACL 受限的暂存目录。每个新观测窗口使用新目录，续传时使用同一目录、Job 和 page_size。任务键包含接口、SID、账号、业务日和筛选条件。
2. 每次请求间隔默认 1.1 秒，沿用现有 OpenApi 的有限退避。429 和供应方限流按 5、15、45 秒退避，临时网关和网络问题按 1、3 秒退避。权限或其他拒绝立即停止该任务，仅记录 HTTP 码或供应方状态码。调度者对相关范围暂停重试，复核授权再恢复。
3. 保存 HTTP 解码后原始 JSON 字节及 SHA-256。数值解析采用 Decimal。顶层游标随原始响应保留，回执的请求参数只存游标摘要。每页先写 0600 临时文件并原子改名，再调用幂等的 `sink(receipt, raw)`。只有数据库已持久提交才可返回，异常或返回 False 会保留 pending，重试该页不重复发起外部请求。未传 sink 时仅暂存，不能作为生产游标写入承诺。
4. `max_pages` 是单次新页预算，达到预算但未收齐返回 partial。异常范围、总数漂移、游标断裂或循环、同页重复、关键自然键重复等会留下 invalid.json，隔离非敏感原文。禁止用原批次继续拼接。缺少权限、空页、无记录和未做采集均不算完成业务覆盖。
5. 可通过 `iter_pages(private_run_dir, job)` 顺序复核每页，得到回执和原文字节。完整结束的目录另有 `receipt.json` 可供 `v6_store.manifest_groups` 使用。complete 仅代表已通过当前任务的分页和范围校验。数据库读回、字段合同、业务键和金额核对、跨渠道完整性、版本发布各有独立门槛。无法从接口证明的历史字段保留缺口。
