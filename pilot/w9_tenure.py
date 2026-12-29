"""Historical campaign membership only. Never use archived mixed metrics as allocated spend."""
from datetime import date,timedelta
from v6_lingxing_pg import bound


def membership(db,book):
    from v6_focus import CHILDREN
    store,sid,profile=bound(db)
    end=date.fromisoformat(book["through"])
    groups={(x["campaign_id"],g["group_id"]):set(g["asins"])
        for x in book["campaigns"] if x["ad_type"]=="SP" for g in x["groups"]}
    args=(store,sid,profile,end-timedelta(days=365),end,store,list({c for c,g in groups}))
    q="""WITH chosen AS MATERIALIZED (
        SELECT DISTINCT ON (report_day) report_day,capture_id,row_count FROM lx_source.product_day_batch
         WHERE store_id=%s AND sid=%s AND profile_id=%s AND status='checked'
           AND tool_id='ad_campaign_product_report' AND last_seen<=sealed_at AND sealed_at<=transaction_timestamp()
           AND report_day BETWEEN %s AND %s AND (first_seen AT TIME ZONE 'America/Los_Angeles')::date>report_day
         ORDER BY report_day,last_seen DESC,sealed_at DESC,capture_id DESC
    ), population AS MATERIALIZED (
        SELECT d.report_day,d.row_count,p.campaign_id,p.group_id,p.child_asin,p.ad_type,
               count(*) OVER(PARTITION BY d.capture_id) n
        FROM chosen d JOIN lx_source.product_day_item p USING(capture_id) WHERE p.store_id=%s
    ) SELECT report_day,campaign_id,group_id,array_agg(DISTINCT child_asin)
      FROM population WHERE ad_type='SP' AND n=row_count AND campaign_id=ANY(%s::text[])
      GROUP BY report_day,campaign_id,group_id"""
    from collections import defaultdict
    by_day=defaultdict(dict)
    for day,c,g,asins in db.execute(q,args):
        by_day[day,c][g]=set(asins)
    valid=defaultdict(list)
    for (day,c),data in by_day.items():
        complete=all(children and children<=CHILDREN and children<=groups.get((c,g),set())
                     for g,children in data.items())
        if complete:
            for g,children in data.items():
                for child in children:
                    valid[c,g,child].append(str(day))
    return [[c,g,a,sorted(values)] for (c,g,a),values in sorted(valid.items())]
