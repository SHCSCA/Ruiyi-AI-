"""Read-only per-product review route and date index guards, no HTTP upstream."""
from datetime import timedelta
from unittest import TestCase
from unittest.mock import patch
from starlette.datastructures import QueryParams

import test_v6_calendar_routes as base
import v6_focus as focus
import v6_focus_calendar as calendar
import v6_product_review_trail as trail
from v6_metrics import InvalidEvidence

URL="/api/v2/sync/product-reviews"
CHILD=sorted(focus.CHILDREN)[0]
PAST=base.END-timedelta(days=8)
ARGS=dict(base.ARGS,child_asin=CHILD,start_date=str(base.END-timedelta(days=13)),end_date=str(base.END))


def row(day,checkpoint,covered,changed):
    return (day,"before","after",base.VERSION,checkpoint,base.PUB,base.PUB,base.PUB,covered,changed)


class ProductTrailRoute(TestCase):
    def setUp(self):
        self.api=api=base.CalendarAPI()
        self.addCleanup(api.doCleanups)
        api.setUp()
        self.read=self.enterContext(patch.object(trail,"read",return_value=dict(status="empty",items=[])))
        self.client=api.client

    def test_fail_closed_before_scope_access(self):
        self.assertTrue(focus.permits(URL,QueryParams(ARGS)))
        for key in ARGS:
            short={k:v for k,v in ARGS.items() if k!=key}
            self.assertFalse(focus.permits(URL,QueryParams(short)))
            self.assertEqual(self.client.get(URL,params=short).status_code,422)
        for params in (dict(ARGS,store_id="another"),dict(ARGS,parent_asin=next(iter(focus.PARENTS))),
                       dict(ARGS,child_asin=next(iter(focus.PARENTS))),dict(ARGS,child_asin="B0ZZZZZZZZ"),
                       dict(ARGS,release_id="00001"),dict(ARGS,report_date="20261214"),
                       [*ARGS.items(),("child_asin",CHILD)]):
            self.assertFalse(focus.permits(URL,QueryParams(params)))
            self.assertIn(self.client.get(URL,params=params).status_code,(403,422))
        for other in (dict(report_date=str(base.END+base.DAY)),dict(end_date="2026-10-31"),
                      dict(start_date=str(base.END-366*base.DAY)),dict(report_date="2026-02-30")):
            self.assertEqual(self.client.get(URL,params=dict(ARGS,**other)).status_code,422)
        self.assertEqual(self.client.post(URL,params=ARGS).status_code,405)
        self.api.enabled.return_value=False
        self.assertEqual(self.client.get(URL,params=ARGS).status_code,403)
        self.api.conn.assert_not_called()
        self.read.assert_not_called()

    def test_scoped_index_latest_change_and_old_day_selection(self):
        later=base.END-3*base.DAY
        self.api.db.execute.return_value=[row(later,3,[CHILD],{}),row(PAST,8,[CHILD],{CHILD:["spend"]}),
                                        row(PAST+base.DAY,-1,[],{})]
        self.read.return_value=dict(status="ready",items=[{"checkpoint":8}])
        reply=self.client.get(URL,params=ARGS)
        self.assertEqual(reply.status_code,200,reply.text)
        self.assertEqual(reply.headers["cache-control"],"no-store")
        body=reply.json()
        self.assertEqual(body["report_date"],str(PAST))
        self.assertEqual(body["review_dates"],[str(later),str(PAST)])
        self.assertEqual(body["child_asin"],CHILD)
        self.assertEqual(body["release_id"],base.VERSION)
        self.assertEqual(body["items"],[{"checkpoint":8}])
        self.assertIn("REPEATABLE READ READ ONLY",self.api.db.execute.call_args_list[0].args[0])
        self.assertEqual(self.api.db.execute.call_args.args[-1]["children"],[CHILD])
        self.read.assert_called_once_with(self.api.db,self.api.ctx,PAST,CHILD)
        self.read.return_value=dict(status="empty",items=[])
        wrong=self.client.get(URL,params=ARGS).json()
        self.assertEqual((wrong["status"],wrong["items"]),("unverified",[]))
        free=self.client.get(URL,params=dict(ARGS,report_date=str(PAST+base.DAY))).json()
        self.assertEqual((free["status"],free["items"]),("empty",[]))
        self.assertEqual(free["report_date"],str(PAST+base.DAY))

    def test_publication_conflicts_and_wrong_coverage(self):
        self.api.db.execute.return_value=[row(PAST,8,["B0ZZZZZZZZ"],{})]
        self.assertEqual(self.client.get(URL,params=ARGS).status_code,503)
        self.read.assert_not_called()
        self.api.head.side_effect=InvalidEvidence("focus_release_unavailable")
        self.assertEqual(self.client.get(URL,params=ARGS).status_code,409)
        self.api.head.side_effect=InvalidEvidence("store_not_authorized")
        self.assertEqual(self.client.get(URL,params=ARGS).status_code,403)
        self.read.assert_not_called()

    def test_no_history_is_not_a_zero_and_does_not_issue_a_manual_job(self):
        result=self.client.get(URL,params=ARGS)
        self.assertEqual(result.status_code,200,result.text)
        data=result.json()
        self.assertEqual((data["status"],data["report_date"],data["review_dates"],data["items"]),
                         ("empty",str(base.END),[],[]))
        self.assertNotIn("token",result.text)
        self.assertNotIn("job_id",result.text)
        self.assertNotIn("batch_id",result.text)
