"""Full-year regression: 365 dates from one family, 363 frozen and 2 rolling."""
from datetime import timedelta
from unittest import TestCase

import test_v6_manual_review_store as users
import test_v6_focus_openapi as wire
import test_v6_focus_schema as demo
import v6_manual_review_worker as worker
import v6_manual_review_store as store
import v6_focus_recheck as auto
import v6_focus_recheck_schema as checks
import v6_manual_release_schema as views
from v6_store import canonical
from v6_release import days


class Year(TestCase):
    def test_365_previews_all_differences_and_only_363_revisions(self):
        case=users.ReviewStore()
        self.addCleanup(case.doCleanups)
        case.setUp()
        db,ctx=case.db,case.ctx
        db.execute("ALTER TABLE lx_source.receipt ADD COLUMN content bytea")
        checks.install(db,role=None)
        views.install(db,role=None)
        db.execute("""INSERT INTO v6.sys_release_day
              SELECT store_id,legacy_scope,legacy_release_id,batch_id,report_date
              FROM v6.focus_origin WHERE legacy_release_id IS NOT NULL;
            INSERT INTO v6.sys_batch
              SELECT store_id,legacy_scope,batch_id,sid,'/bd/productPerformance/openApi/asinList',
                  'response','checked','{"blocking":[]}'::jsonb,'USD',received_at,NULL,verified_at,
                  report_date,report_date,28,28
              FROM v6.focus_origin WHERE legacy_release_id IS NOT NULL;
            CREATE INDEX dwd_test ON v6.dwd_product_performance_daily(batch_id,child_asin);
            CREATE INDEX sys_days_test ON v6.sys_release_day(batch_id);
            INSERT INTO v6.dwd_product_performance_daily
              SELECT d.store_id,d.scope_id,o.batch_id,d.sid,o.report_date,d.child_asin,
                     d.parent_asin,d.page_no,d.row_no,d.seller_skus,d.raw_payload,d.currency_code,
                     d.source_scope,o.received_at,d.amount,d.spend,d.ad_sales_amount,d.order_items,
                     d.volume,d.ads_sp_cost,d.ads_sd_cost,d.shared_ads_sb_cost,d.shared_ads_sbv_cost,
                     d.acos,d.tacos,d.roas,d.clicks,d.impressions,d.ad_order_quantity,d.ads_sales_volume_quantity,
                     d.natural_orders,d.direct_ad_sales,d.b2b_amount,d.b2b_volume,d.b2b_order_items,
                     d.promotion_amount,d.promotion_volume,d.promotion_order_items,d.sessions_total,
                     d.sessions_browser,d.sessions_mobile,d.page_views_total,d.page_views_browser,
                     d.page_views_mobile,d.unit_session_percentage,d.volume_cvr,d.ads_sp_sales,d.ads_sd_sales,
                     d.shared_ads_sb_sales,d.shared_ads_sbv_sales,d.ad_cvr,d.ad_cpc,d.ad_ctr,d.avg_customer_price
              FROM v6.focus_origin o CROSS JOIN v6.dwd_product_performance_daily d
              WHERE d.scope_id=o.legacy_scope AND d.child_asin<>'B0ZZZZZZZZ';
            INSERT INTO v6.focus_item(fact_key,row_no,child_asin,parent_asin,seller_skus,raw_payload,
              amount,spend,ad_sales_amount,order_items,volume,ads_sp_cost,ads_sd_cost,shared_ads_sb_cost,
              shared_ads_sbv_cost,acos,tacos,roas)
              SELECT o.fact_key,d.row_no,d.child_asin,d.parent_asin,d.seller_skus,
                 '{"_focus_row_sha256":"test"}'::jsonb,d.amount,d.spend,d.ad_sales_amount,d.order_items,
                 d.volume,d.ads_sp_cost,d.ads_sd_cost,d.shared_ads_sb_cost,d.shared_ads_sbv_cost,d.acos,d.tacos,d.roas
              FROM v6.focus_origin o CROSS JOIN v6.dwd_product_performance_daily d
              WHERE o.fact_key IS NOT NULL AND d.batch_id='"""+demo.ARCHIVE+"""'
                AND d.scope_id='"""+demo.LEGACY+"""' AND d.child_asin<>'B0ZZZZZZZZ';
            ANALYZE v6.dwd_product_performance_daily; ANALYZE v6.focus_origin; ANALYZE v6.sys_batch;
            ANALYZE v6.sys_release_day; ANALYZE v6.focus_manifest;""")
        key=store.create(db,ctx,'admin',parent=users.PARENT,child=None,first=case.first,
                         last=case.today-timedelta(days=1))['job_id']
        request=worker._next(db,ctx)
        selected=store.members(request)
        rows=[r for r in wire.document()['data']['list'] if r['asins'][0]['asin'] in selected]
        for row in rows:
            row["sids"]=[demo.SID]
            for name in ("asins","parent_asins","price_list"):
                for x in row[name]:
                    if "sid" in x:x["sid"]=demo.SID
        raw=canonical(dict(code=0,data=dict(list=rows,total=len(rows)))).encode()
        scope=(demo.STORE,demo.SID,"4321")
        for d in days(request['first_day'],request['last_day']):
            q=wire.api.manual_query(demo.SID,d,parent=users.PARENT,child=None)
            worker._save_day(db,scope,ctx,request,d,store._time(db),q,raw)
        self.assertEqual(worker._seal(db,request),'preview')
        preview=store.get(db,ctx,'admin',key)
        self.assertEqual(preview['checked_days'],365)
        self.assertEqual(len(preview['changes']),365*len(selected))
        self.assertEqual(sum(v['can_apply'] for v in preview['changes']),363*len(selected))
        store.confirm(db,ctx,'admin',key,preview['token'])
        approved=worker._next(db,ctx)
        self.assertEqual(approved['state'],'confirmed')
        self.assertEqual(store.head(db,ctx),ctx)
        version=worker._publish(db,scope,ctx,approved)
        latest=store.head(db,ctx)
        self.assertEqual(latest['release_id'],version)
        self.assertEqual(sum(latest['batches'][d]!=x for d,x in ctx['batches'].items()),363)
        self.assertEqual(store.get(db,latest,'admin',key)['state'],'applied')
        self.assertEqual(len(auto._rows(db,latest,case.first)),28)
        case.tearDown()
