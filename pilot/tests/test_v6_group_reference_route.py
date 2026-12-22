"""Offline HTTP boundaries for batched SP reference rows and pinned history."""
from datetime import timedelta
from decimal import Decimal
from unittest import TestCase
from unittest.mock import patch

from fastapi import HTTPException

import test_v6_native_group_window as base
import test_v6_term_compare_route as route
import v6_ad_routes as ads
import v6_group_source_history as snapshots
import v6_sp_group_references as references
from v6_group_compare import _blank, _side
from v6_metrics import InvalidEvidence
from v6_release import days, manifest_hash
from v6_store import digest


DAY = base.PRIOR
TODAY = base.TODAY
D = timedelta(days=1)
ROLES = {"group","keyword","target","product","keyword_terms","target_terms"}


class GroupReferenceRoute(TestCase):
    def setUp(self):
        self.api = api = route.WindowEndpoint()
        self.addCleanup(api.doCleanups)
        api.setUp()
        api.fixture.w = 7
        self.set_range(DAY,TODAY)
        # Keep the actual two-report reader, signatures and single-day
        # adapter. Only replace the extra report reader and prior releases.
        self.references = self.enterContext(patch.object(references,"read_many",side_effect=self.extra))
        self.history = self.enterContext(patch.object(snapshots,"read",side_effect=self.prior))

    def set_range(self, first, last):
        api = self.api
        interval = days(first,last)
        api.params.update(start_date=str(first),end_date=str(last))
        if first < api.ctx["first"]:
            api.ctx["first"] = first
            api.ctx["batches"] = {d:digest(str(d)) for d in days(first,api.ctx["last"])}
            api.ctx["manifest_sha256"] = manifest_hash("preview",base.SHOP,api.ctx["scope_id"],api.ctx["batches"])
        api.fixture.refs = {key:r for d in interval for key,r in base.refs(d).items()}
        self.links = {(d,base.CID,base.GID):base.LINKS[DAY,base.CID,base.GID] for d in interval}
        api.permission.side_effect = None
        api.permission.return_value = (base.PROFILE,self.links,
            {d:api.fixture.refs[d,ads.PRODUCT,""] for d in interval})

    def extra(self, db, ctx, q, dates, links):
        self.assertIs(db,self.api.db)
        self.assertEqual(q.release_id,ctx["release_id"])
        self.assertEqual(q.window,self.api.fixture.w)
        self.assertEqual((q.campaign_id,q.ad_group_id),(base.CID,base.GID))
        self.assertEqual(list(dates),days(dates[0],dates[-1]))
        self.assertLessEqual(len(dates),31)
        self.assertIs(links,self.links)
        result = {}
        for d in dates:
            side = _side(d,"openapi",base.NOW,2,1,
                         (12,2,Decimal("1.002"),2,2,Decimal("96.50")))
            side.update(raw_payload="hidden-marker",batch_rows=93)
            result[d] = (dict(group=side,keyword=_blank("missing"),
                              target=_side(d,"openapi",base.NOW,3,0,None)),digest(str(d)))
        return result

    def prior(self, db, ctx, q, day, links, detail):
        self.assertIs(db,self.api.db)
        self.assertIs(links,self.links)
        self.assertEqual(q.release_id,ctx["release_id"])
        self.assertEqual(detail["day"],str(day))
        return dict(day=str(day),current_digest=detail["detail_digest"],
                    items=[dict(phase="intraday",status="unavailable")])

    def get(self, **params):
        reply = self.api.request(**params)
        self.assertEqual(reply.status_code,200,reply.text)
        self.assertEqual(reply.headers["cache-control"],"no-store")
        for hidden in ("hidden-marker","raw_payload","batch_rows",base.WORD.strip()):
            self.assertNotIn(hidden,reply.text)
        return reply.json()

    def pins(self):
        head = self.get()
        self.assertEqual(head["items"],[])
        self.assertNotIn("comparison",head)
        params = dict(compare_group="1",evidence_id=head["evidence_id"])
        report = self.get(**params)
        self.assertTrue({"source_list","source_detail","history"}.isdisjoint(report))
        self.assertNotIn("report_days",report["comparison"])
        self.references.assert_not_called()
        self.history.assert_not_called()
        return dict(params,source_digest=report["comparison"]["source_digest"])

    def reject(self, params, status):
        result = self.api.request(**params)
        self.assertEqual(result.status_code,status,result.text)
        for k in ("source_list","source_detail","hidden-marker","96.50",base.WORD.strip()):
            self.assertNotIn(k,result.text)
        self.history.assert_not_called()

    def test_batched_rows_equal_single_day_and_no_implicit_history(self):
        for w in (1,7,14,30):
            self.api.fixture.w = self.api.params["window"] = w
            pins = self.pins()
            data = self.get(**pins,source_start=str(DAY),source_end=str(TODAY))
            self.assertTrue({"source_detail","comparison","items"}.isdisjoint(data))
            self.references.assert_called_once()
            self.assertEqual(list(self.references.call_args.args[3]),[DAY,TODAY])
            page = data["source_list"]
            self.assertEqual((page["start_date"],page["end_date"],page["source_digest"]),
                             (str(DAY),str(TODAY),pins["source_digest"]))
            self.assertEqual([r["day"] for r in page["items"]],[str(DAY),str(TODAY)])
            self.assertEqual(len({r["detail_digest"] for r in page["items"]}),2)
            for entry in page["items"]:
                single = self.get(**pins,source_day=entry["day"])
                self.assertNotIn("source_list",single)
                self.assertEqual(entry,single["source_detail"])
                self.assertNotIn("history",entry)
                self.assertEqual(entry["window"],w)
                self.assertEqual(set(entry["reports"]),ROLES)
                status = "ready" if entry["day"]==str(DAY) else "intraday"
                self.assertEqual(entry["reports"]["group"]["status"],status)
                self.assertEqual(entry["reports"]["keyword_terms"]["values"]["sales"],str(w+1))
                self.assertEqual(entry["reports"]["target_terms"]["values"]["sales"],str(w))
                self.assertEqual(entry["reports"]["keyword"],_blank("missing"))
            self.history.assert_not_called()
            self.references.reset_mock()
        self.assertEqual(self.api.page.call_count,4)

    def test_31_day_slice_of_larger_query_preserves_original_scope(self):
        first = TODAY-31*D
        self.set_range(first,TODAY)
        pins = self.pins()
        self.reject(dict(pins,source_start=str(first),source_end=str(TODAY)),422)
        self.references.assert_not_called()
        page = self.get(**pins,source_start=str(first),source_end=str(DAY))["source_list"]
        self.assertEqual([r["day"] for r in page["items"]],list(map(str,days(first,DAY))))
        self.assertTrue(all(r["start_date"]==str(first) and r["end_date"]==str(TODAY)
                            for r in page["items"]))
        self.assertEqual(page["items"][-1],self.get(**pins,source_day=str(DAY))["source_detail"])
        tail = self.get(**pins,source_start=str(TODAY),source_end=str(TODAY))["source_list"]
        self.assertEqual([r["day"] for r in tail["items"]],[str(TODAY)])
        self.history.assert_not_called()

    def test_history_requires_exact_current_day_detail_pin(self):
        pins = self.pins()
        batch = self.get(**pins,source_start=str(DAY),source_end=str(TODAY))["source_list"]
        first,other = batch["items"]
        single = dict(pins,source_day=str(DAY))
        for bad in (other["detail_digest"],pins["source_digest"],pins["evidence_id"],digest("stale")):
            self.reject(dict(single,history_digest=bad),409)
        verified = self.get(**single,history_digest=first["detail_digest"])["source_detail"]
        previous = verified.pop("history")
        self.assertEqual(verified,first)
        self.assertEqual(previous,dict(day=str(DAY),current_digest=first["detail_digest"],
                                      items=[dict(phase="intraday",status="unavailable")]))
        self.history.assert_called_once()

    def test_duplicate_conflicting_outside_or_malformed_requests_do_not_read_sources(self):
        common = dict(self.api.params,compare_group="1",evidence_id=digest("list"),source_digest=digest("sources"))
        batch = dict(common,source_start=str(DAY),source_end=str(TODAY))
        single = dict(common,source_day=str(DAY),history_digest=digest("detail"))
        def rejects(query):
            reply = self.api.client.get(route.PATH,params=query)
            self.assertEqual(reply.status_code,422,reply.text)
        for key in ("source_start","source_end","source_digest","compare_group","evidence_id"):
            rejects({k:v for k,v in batch.items() if k!=key})
        for args in (batch,single):
            for key in set(args)-set(self.api.params):
                rejects([*args.items(),(key,args[key])])
        for change in (dict(source_day=str(DAY)),dict(history_digest=digest("detail")),
                       dict(source_start="20261217"),dict(source_end="2026-12-18T00:00:00"),
                       dict(source_end=""),dict(source_start="2026-02-30"),dict(page=2),
                       dict(source_start=str(TODAY),source_end=str(DAY)),
                       dict(source_start=str(DAY-D)),dict(source_end=str(TODAY+D))):
            rejects(dict(batch,**change))
        for bad in ("","a"*63,"f"*65,"F"*64,"g"*64):
            rejects(dict(single,history_digest=bad))
            rejects(dict(batch,source_digest=bad))
        rejects(dict(common,history_digest=digest("detail")))
        rejects(dict(self.api.params,history_digest=digest("detail")))
        self.api.permission.assert_not_called()
        self.references.assert_not_called()
        self.history.assert_not_called()

    def test_release_filter_hidden_shard_and_authorization_rechecked_before_read(self):
        pins = self.pins()
        detail = self.get(**pins,source_day=str(DAY))["source_detail"]
        self.references.reset_mock()
        requests = (dict(pins,source_day=str(DAY),history_digest=detail["detail_digest"]),
                    dict(pins,source_start=str(DAY),source_end=str(TODAY)))
        for params in requests:
            self.reject(dict(params,source_digest=digest("other")),409)
            self.reject(dict(params,search="edited"),409)
            self.reject(dict(params,page_size=10),409)
            with patch.dict(self.api.ctx,release_id=self.api.ctx["release_id"]+1):
                self.reject(dict(params,release_id=self.api.ctx["release_id"]),409)
            with patch.dict(self.api.fixture.items["target"][0],query="changed hidden input"):
                self.reject(params,409)
        self.api.permission.side_effect = HTTPException(403)
        for params in requests:
            self.reject(params,403)
        self.references.assert_not_called()

    def test_incomplete_or_corrupt_references_do_not_return_partial_rows_or_open_history(self):
        pins = self.pins()
        params = dict(pins,source_start=str(DAY),source_end=str(TODAY))
        first = self.get(**params)["source_list"]["items"][0]
        good = self.extra(*self.references.call_args.args)
        bad = {**good[TODAY][0],"group":dict(good[TODAY][0]["group"],
                                           received_at=base.NOW+timedelta(microseconds=1))}
        self.references.side_effect = None
        for damaged in ({DAY:good[DAY]},dict(list(good.items())+[(DAY-D,good[DAY])]),
                        {DAY:good[DAY],TODAY:(bad,good[TODAY][1])}):
            self.references.return_value = damaged
            self.reject(params,503)
        single = dict(pins,source_day=str(DAY),history_digest=first["detail_digest"])
        self.references.return_value = {DAY:(good[DAY][0],digest("replacement"))}
        self.reject(single,409)
        self.references.side_effect = InvalidEvidence("invalid_group_reference")
        self.reject(single,503)
        self.reject(params,503)
