"""Worker-only transport for the three approved, read-only Xiyou calls."""
from datetime import date
import http.client
import json
import os
import ssl
import time

import mcp_check as mcp

TASK = ("先用 1 款试点子体做 1 次最小实测，核实测试服西柚凭据连通性与实际单次扣点数，"
        "每 4 小时批量缓存排名与单次最多 100 词 get_keyword_info 西柚建议竞价。")
DAILY = "get_asin_keywords_daily"
BID = "get_keyword_info"
QUOTA = "get_account_credit_quota"


class Source:
    def __init__(self):
        service = mcp.SERVICES["xiyou"]
        credential = os.environ.get(service.key_env)
        self.client = mcp.HTTPSClient(service, credential, 20)
        self.tools = mcp.catalog(self.client,credential)
        self.request_id = 9000

    def _request(self, name, args, reason):
        if name not in (QUOTA,DAILY,BID) or name not in self.tools or not mcp.xiyou_call_allowed(name,args):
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
        if not isinstance(day,date):
            raise ValueError("invalid day")
        args=dict(asin=asin,country="US",start_date=str(day),end_date=str(day),page=1,
                  page_size=mcp.XIYOU_RANK_PAGE_SIZE,
                  filters=[dict(field="searchTerm",type="or",filter=words)])
        return self._request(DAILY,args,"查询试点单款在指定日期的自然和广告排名及实际扣点，供后台定时缓存。")

    def bids(self,words):
        if not 1<=len(words)<=100 or any(not 1<=len(w)<=160 or not w.isprintable() for w in words):
            raise ValueError("invalid bid terms")
        return self._request(BID,dict(country="US",keywords=words),
                             "核对投放词西柚建议竞价、ABA、周搜索量和扣点，供试点缓存。")
