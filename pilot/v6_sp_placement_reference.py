"""Whole-campaign placement measures from the approved W5 manifest only."""
from datetime import timedelta
from v6_metrics import InvalidEvidence,report_rate
from w4_ads_scope import pinned,DAILY,amounts


def observations(db,ctx,campaign,window,start,end):
    if window not in (1,7,14,30) or start>end or not ctx.get("marketplace"):
        raise InvalidEvidence("invalid_sp_placement_reference")
    query=pinned("dm_placement_daily","a.placement,"+DAILY,
                 "AND a.campaign_id=%(campaign)s")
    args=dict(store=ctx["store_id"],sid=ctx["sid"],market=ctx["marketplace"],
              release=ctx.get("base_id",ctx["release_id"]),first=start,last=end,campaign=campaign,
              part=(1,7,14,30).index(window)+1)
    for day,place,*raw in db.execute(query,args):
        yield day,place,amounts(*raw)


def _blank(status):
    return dict(source=None, status=status, received_at=None, rows=None, items=[], total=None)


def _metrics(values):
    def rate(top, bottom, scale=1):
        a, b = values[top], values[bottom]
        return report_rate(a*scale/b) if a is not None and b is not None and b > 0 else None
    return dict(values=values, display=dict(cpc=rate("cost", "clicks"), acos=rate("cost", "sales", 100),
                                          roas=rate("sales", "cost")))


def read_many(db,ctx,scope,refs):
    if "source_release_id" not in ctx:
        # Archive replay is an offline/audit operation; W5 Web contexts always
        # carry the approved source_release_id. There is no retry on a DM miss.
        from w5_ads_placement_proof import read_many as replay
        return replay(db,ctx,scope,refs)
    days={scope.start+timedelta(days=i):_blank("unavailable") for i in range((scope.end-scope.start).days+1)}
    for day,place,measures in observations(db,ctx,scope.campaign_id,scope.window,scope.start,scope.end):
        measures["cost"]=measures.pop("spend")
        record=days[day]
        record["items"].append(dict(placement=place,**_metrics(measures)))
        record.update(status="ready",source="openapi",rows=len(record["items"]))
    return days


def read(db,ctx,q):
    if "source_release_id" not in ctx:
        from w5_ads_placement_proof import read as replay
        return replay(db,ctx,q)
    from types import SimpleNamespace
    request=SimpleNamespace(start=q.start_date,end=q.end_date,campaign_id=q.campaign_id,window=q.window)
    return read_many(db,ctx,request,())[q.start_date]
