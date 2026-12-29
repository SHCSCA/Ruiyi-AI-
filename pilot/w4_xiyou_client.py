"""Worker-only transport for the four approved, read-only Xiyou calls."""
from datetime import date, timedelta
import http.client
import json
import os
import ssl
import time

import mcp_check as mcp

TASK = ("新增新词一次性 30 天历史回补（get_asin_keyword_rank_trends，2点/词，幂等+熔断）；"
        "全站排名升级为西柚同款 P1-XX（P1 首页高亮）；"
        "后续每日定时任务继续用 get_asin_keywords_daily 按子体批量追更最新 1 天排名永久沉淀历史。"
        "开启测试服 ruiyi-w4-xiyou.timer（仅限 4 试点父体）并安全实跑 1 次。")
DAILY = "get_asin_keywords_daily"
TRENDS = "get_asin_keyword_rank_trends"
BID = "get_keyword_info"
QUOTA = "get_account_credit_quota"


class Source:
    def __init__(self):
        service = mcp.SERVICES["xiyou"]
        credential = os.environ.get(service.key_env)
        if not mcp.visible_header(credential):
            raise mcp.CheckError("invalid_credential_format")
        self.client = mcp.HTTPSClient(service, credential, 20)
        self.tools = mcp.catalog(self.client,credential)
        self.request_id = 9000

    def _request(self, name, args, reason):
        if name not in (QUOTA,DAILY,TRENDS,BID) or name not in self.tools or not mcp.xiyou_call_allowed(name,args):
            raise mcp.CheckError("unsupported_read")
        self.request_id += 1
        # The old collector accepts context fields only for the single-word endpoints.
        # Validate the business fields above, then attach the same audit context for every RPC.
        call = dict(jsonrpc="2.0",id=self.request_id,method="tools/call",
                    params=dict(name=name,arguments=dict(args,user_task=TASK,intent_summary=reason)))
        service = mcp.SERVICES["xiyou"]
        conn = http.client.HTTPSConnection(service.host, timeout=20, context=ssl.create_default_context())
        try:
            conn.request("POST",service.path,json.dumps(call).encode(),self.client.headers)
            with conn.getresponse() as res:
                if res.status!=200:
                    raise mcp.CheckError("http_"+str(res.status))
                reply=mcp.read_result(res,self.request_id,time.monotonic()+20)
            if reply.get("isError"):
                raise mcp.CheckError("remote_tool_error")
            payload=next(mcp.tool_data(reply),None)
            if not isinstance(payload,dict) or payload.get("status")!=200 or not isinstance(payload.get("data"),dict):
                raise mcp.CheckError("unverified_business_response")
            cost=payload.get("cost_credits")
            if type(cost) is not int or cost<0:
                raise mcp.CheckError("unknown_cost")
            return payload
        finally:
            conn.close()

    def quota(self):
        p=self._request(QUOTA,{},"只读核实测试服额度，限额内安排批量刷新。")
        d=p["data"]
        return dict(week=d["weekly"]["remaining"],month=d["monthly"]["remaining"],
                    callable=d["callable"],time=d["queriedAt"],cost=p["cost_credits"])

    def ranks(self,asin,words,day):
        from v6_focus import CHILDREN
        if type(day) is not date or asin not in CHILDREN:
            raise ValueError("invalid rank selection")
        args=dict(asin=asin,country="US",start_date=str(day),end_date=str(day),page=1,
                  page_size=mcp.XIYOU_RANK_PAGE_SIZE,
                  filters=[dict(field="searchTerm",type="or",filter=words)])
        return self._request(DAILY,args,"查询试点单款在指定日期的自然和广告排名及实际扣点，供后台定时缓存。")

    def trends(self,asin,word,day):
        from v6_focus import CHILDREN
        if (type(day) is not date or asin not in CHILDREN or not isinstance(word,str)
                or not 1<=len(word)<=160 or not word.isprintable() or word!=word.strip()):
            raise ValueError("invalid rank selection")
        args=dict(asin=asin,country="US",keyword=word,start_date=str(day-timedelta(days=29)),end_date=str(day))
        return self._request(TRENDS,args,"只读取已登记试点核心词近 30 个结账日的自然和广告页码、页内位置及总排名。")

    def bids(self,words):
        if not 1<=len(words)<=100 or any(not 1<=len(w)<=160 or not w.isprintable() for w in words):
            raise ValueError("invalid bid terms")
        return self._request(BID,dict(country="US",keywords=words),
                             "核对投放词西柚建议竞价、ABA、周搜索量和扣点，供试点缓存。")
