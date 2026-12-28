"""HTTP contract for a single authorized day inside a pinned SP comparison."""
from datetime import timedelta
from decimal import Decimal
from unittest import TestCase
from unittest.mock import patch

from fastapi import HTTPException

import test_v6_term_compare_route as route
import test_v6_native_group_window as base
import v6_ad_routes as ads
from v6_group_compare import _blank, _side
from v6_metrics import InvalidEvidence, PT
from v6_store import digest


DAY=base.PRIOR
PIN=("store_id","release_id","stage","campaign_id","group_id","ad_type","basis",
     "start_date","end_date","targeted_as_of","timezone","currency","window",
     "attribution","evidence_id","source_digest")


class SourceEndpoint(TestCase):
    def setUp(self):
        self.api=api=route.WindowEndpoint()
        self.addCleanup(api.doCleanups)
        api.setUp()
        api.fixture.w=7
        # Exercise the existing list and comparison readers. Substitute only
        # the additional reports so we can verify exactly when they are read.
        self.sides=dict(group=_side(DAY,"openapi",base.NOW,10,1,
                          (9,3,Decimal("1.25"),2,2,Decimal("31.40"))),
                        keyword=_blank("missing"),
                        target=_side(DAY,"openapi",base.NOW,3,0,None))
        self.sides["group"].update(batch_rows=10,raw_payload="private-marker")
        self.read=self.enterContext(patch("v6_sp_group_references.read",
                                    return_value=(self.sides,digest("receipts"))))

    def pins(self):
        head=self.api.request()
        self.assertEqual(head.status_code,200,head.text)
        params=dict(compare_group="1",evidence_id=head.json()["evidence_id"])
        reply=self.api.request(**params)
        self.assertEqual(reply.status_code,200,reply.text)
        self.assertNotIn("source_detail",reply.json())
        self.comparison=reply.json()["comparison"]
        self.assertNotIn("source_reports",self.comparison)
        self.read.assert_not_called()
        return dict(params,source_day=str(DAY),source_digest=self.comparison["source_digest"])

    def detail(self,params):
        reply=self.api.request(**params)
        self.assertEqual(reply.status_code,200,reply.text)
        self.assertEqual(reply.headers["cache-control"],"no-store")
        data=reply.json()
        self.assertNotIn("comparison",data)
        self.assertNotIn("items",data)
        self.assertNotIn("batch_rows",reply.text)
        self.assertNotIn("private-marker",reply.text)
        self.assertNotIn(base.WORD.strip(),reply.text)
        detail=data["source_detail"]
        self.assertNotIn("days",detail)
        self.assertNotIn("summary",detail)
        for k in PIN:
            self.assertEqual(detail[k],self.comparison[k],k)
        self.assertEqual(detail["day"],params["source_day"])
        self.assertTrue(detail["shared"])
        self.assertRegex(detail["detail_digest"],"^[a-f0-9]{64}$")
        self.assertEqual(set(detail["reports"]),{"group","keyword","target","product","keyword_terms","target_terms"})
        return detail

    def test_exact_window_and_all_six_independent_sources_even_after_empty_filter(self):
        for window in (1,7,14,30):
            self.api.fixture.w=window
            self.api.params["window"]=window
            params=self.pins()
            detail=self.detail(params)
            self.read.assert_called_once()
            sides=detail["reports"]
            self.assertEqual(sides["group"]["values"]["sales"],"31.40")
            self.assertEqual(sides["group"]["received_at"],base.NOW.astimezone(PT).isoformat(timespec="microseconds"))
            self.assertEqual(sides["keyword"],_blank("missing"))
            self.assertEqual(sides["target"]["status"],"no_record")
            self.assertIsNone(sides["target"]["values"])
            self.assertEqual(sides["product"]["values"]["sales"],str(2*window))
            self.assertEqual(sides["keyword_terms"]["values"]["sales"],str(window+1))
            self.assertEqual(sides["target_terms"]["values"]["sales"],str(window))
            self.read.reset_mock()
        self.assertEqual(self.api.page.call_count,4)

    def test_selected_day_only_with_independent_receipt_fingerprint(self):
        self.api.params["end_date"]=str(base.TODAY)
        self.api.fixture.refs.update(base.refs(base.TODAY))
        links=dict(base.LINKS)
        links[base.TODAY,base.CID,base.GID]=links[DAY,base.CID,base.GID]
        self.api.permission.side_effect=None
        self.api.permission.return_value=(base.PROFILE,links,
            {day:self.api.fixture.refs[day,ads.PRODUCT,""] for day in (DAY,base.TODAY)})
        params=self.pins()
        self.assertEqual(len(self.comparison["days"]),2)
        first=self.detail(params)
        self.assertEqual(first["reports"]["product"]["status"],"ready")
        self.assertEqual(self.detail(params)["detail_digest"],first["detail_digest"])
        self.read.return_value=self.sides,digest("replacement")
        self.assertNotEqual(self.detail(params)["detail_digest"],first["detail_digest"])
        self.read.return_value={k:_blank("missing") for k in self.sides},digest("today")
        live=self.detail(dict(params,source_day=str(base.TODAY)))
        self.assertEqual(live["reports"]["keyword_terms"]["status"],"intraday")
        self.assertNotEqual(live["detail_digest"],first["detail_digest"])

    def test_hidden_missing_shard_never_turns_partial_terms_into_zero(self):
        key=DAY,ads.QUERY,"target"
        self.api.fixture.refs[key]=ads.Batch(*key)
        sides=self.detail(self.pins())["reports"]
        self.assertEqual(self.comparison["days"][0]["terms"],_blank("missing"))
        self.assertEqual(sides["target_terms"],_blank("missing"))
        self.assertEqual(sides["keyword_terms"]["values"]["sales"],"8")

    def test_wrong_parameters_never_open_the_group(self):
        params=dict(self.api.params,compare_group="1",evidence_id=digest("list"),
                    source_day=str(DAY),source_digest=digest("rows"))
        def reject(query,code=422):
            reply=self.api.client.get(route.PATH,params=query)
            self.assertEqual(reply.status_code,code,reply.text)
        for key in ("source_day","source_digest","compare_group","evidence_id","release_id","store_id"):
            reject({k:v for k,v in params.items() if k!=key})
        for key in ("source_day","source_digest"):
            reject([*params.items(),(key,params[key])])
        for value in ("","2026-02-31","20261217","2026-12-17T00:00:00","2026-12-16",str(base.TODAY)):
            reject(dict(params,source_day=value))
        for value in ("","0"*63,"a"*65,"A"*64,"x"*64):
            reject(dict(params,source_digest=value))
        for change in (dict(compare_group="0"),dict(page=2),dict(window=3),dict(child_asin=base.CHILD)):
            reject(dict(params,**change))
        for change in (dict(ad_group_id=""),dict(campaign_id=""),dict(ad_type="SD")):
            reject(dict(params,**change),403)
        self.api.permission.assert_not_called()
        self.read.assert_not_called()

    def test_list_and_source_drift_or_lost_permission_stop_before_reference_read(self):
        params=self.pins()
        for change in (dict(search="changed"),dict(evidence_id=digest("other")),dict(source_digest=digest("other"))):
            self.assertEqual(self.api.request(**dict(params,**change)).status_code,409)
        # Same release and batch IDs, changed row in a shard hidden by the list.
        with patch.dict(self.api.fixture.items["target"][0],query="changed"):
            self.assertEqual(self.api.request(**params).status_code,409)
        self.api.permission.side_effect=HTTPException(403)
        self.assertEqual(self.api.request(**params).status_code,403)
        self.read.assert_not_called()

    def test_failed_reference_verification_never_returns_partial_detail(self):
        params=self.pins()
        future=dict(self.sides["group"],received_at=base.NOW+timedelta(microseconds=1))
        for sides,stamp in ((dict(self.sides,group=future),digest("later")),
                            (dict(self.sides,product=_blank("missing")),digest("conflicting")),
                            (self.sides,"invalid")):
            self.read.return_value=sides,stamp
            reply=self.api.request(**params)
            self.assertEqual(reply.status_code,503)
            self.assertNotIn("source_detail",reply.json())
        self.read.side_effect=InvalidEvidence("invalid_reference")
        reply=self.api.request(**params)
        self.assertEqual(reply.status_code,503)
        self.assertNotIn("source_detail",reply.json())
