"""Release-pinned OpenAPI negatives and independent operation history in a pilot group."""
from dataclasses import replace
from datetime import timedelta
from unittest import TestCase
from unittest.mock import patch

from fastapi import HTTPException

from lx_collect_routes import PATHS
import test_v6_ad_routes as fixture
import v6_ad_archive as archive
import v6_ad_routes as ads
import v6_campaigns as campaigns
import v6_negative_history as history
from v6_metrics import bounds
from v6_store import digest


DAY,CTX=fixture.DAY,fixture.CTX
EARLY,LATE=bounds(DAY)
AT=EARLY+timedelta(hours=9)
BEFORE=EARLY-timedelta(seconds=1)
AFTER=LATE
LOG=fixture.ref(ads.LOG,"negativeKeywords")
FILTERS=dict(ad_type="SP",include_campaign=False)
CONFIG=dict(**FILTERS,include_configuration=True,action_type="NEGATIVE_ADD",object_type="NEGATIVE_KEYWORD")
QUERY=ads.Scope(DAY,DAY,"7",fixture.PARAMS["campaign_id"],"91",release_id=9)


def receipt(variant,at=AT,*,first=None,source="response",state="captured"):
    key=digest(str(at)+variant)
    return ads.Batch(at.astimezone(ads.PT).date(),PATHS[53],variant,state,key,digest(key),at,
                     "v3",source,rows=1 if state=="captured" else 0,first_received_at=first or at)


def operation():
    # Leave the log's own match type unknown, even when a snapshot is present.
    return dict(n=1,present=True,event_id="operation",level="group",day=DAY,occurred_at=AT-timedelta(minutes=5),
                object_type="NEGATIVE_KEYWORD",object_id="98",object_name="Faucet",action_type="NEGATIVE_ADD",
                negative_match_type=None,negative_details=dict(text="Faucet"))


def negative(ref,**changes):
    return dict(dict(n=1,present=True,level="group",batch_id=ref.batch_id,observed_at=ref.received_at,
                     page_no=1,row_no=1,text="Allowed",object_id="201",match_type="negativePhrase",
                     state="enabled",negative_type="negativeKeyword"),**changes)


class FocusNegativePeriod(TestCase):
    def setUp(self):
        api=self.api=fixture.AdApi()
        self.addCleanup(api.doCleanups)
        api.setUp()
        api.use(LOG)
        self.enabled=self.enterContext(patch.object(ads.focus,"active",return_value=True))
        self.guard=self.enterContext(patch.object(campaigns,"require_focus_group",return_value="7"))
        self.enterContext(patch.object(archive,"_configuration",return_value={}))
        self.refs=[receipt("keyword"),receipt("target")]
        self.select=self.enterContext(patch.object(archive,"_negative_sources",return_value=self.refs))
        self.lookup=self.enterContext(patch.object(history,"_lookup",return_value={
            ("group","98"):[(1,2,AT,"Faucet","negativeKeyword","negativePhrase","enabled")]}))

    def timeline(self,**kwargs):
        self.api.rows.return_value=[operation()]
        return self.api.get("timeline",**{**CONFIG,**kwargs})

    def test_out_of_period_keyword_keeps_authorized_log_without_exposing_any_configuration(self):
        for instant in (BEFORE,AFTER):
            selected=self.refs[0]=receipt("keyword",instant)
            reply=self.timeline()
            self.assertEqual(reply.status_code,200,reply.text)
            data=reply.json()
            self.assertEqual(data["status"],"ready")
            self.assertEqual(data["evidence"],[{k:v for k,v in LOG.evidence().items() if k!="batch_rows"}])
            self.assertEqual(data["coverage"][0]["available"],1)
            row,=data["items"]
            self.assertEqual((row["event_id"],row["object_name"],row["negative_match_type"]),("operation","Faucet",None))
            self.assertEqual(row["configuration_evidence"],{"status":"missing"})
            info=data["keyword_configuration"]
            self.assertEqual((info["day"],info["state"],info["reason"]),(None,"missing","snapshot_outside_period"))
            for key in ("batch_id","scope_id","received_at","first_received_at","source","contract_version"):
                self.assertIsNone(info[key])
            self.assertNotIn(selected.batch_id,reply.text)
            self.assertNotIn(selected.scope_id,reply.text)
            self.assertNotIn("negativePhrase",reply.text)
            self.assertFalse(self.guard.call_args.kwargs["campaign_wide"])
        self.lookup.assert_not_called()

    def test_authorized_config_is_kept_separate_and_never_replaces_historical_match(self):
        reply=self.timeline()
        self.assertEqual(reply.status_code,200)
        item=reply.json()["items"][0]
        self.assertIsNone(item["negative_match_type"])
        self.assertEqual(item["configuration_evidence"]["match_type"],"negativePhrase")
        self.assertEqual(item["configuration_evidence"]["relative_to_event"],"after")
        self.assertEqual(reply.json()["keyword_configuration"]["batch_id"],self.refs[0].batch_id)
        self.lookup.assert_called_once()
        self.refs[0]=receipt("keyword",AT,first=BEFORE)
        other=self.timeline()
        self.assertEqual(other.status_code,200)
        self.assertEqual(other.json()["keyword_configuration"]["reason"],"snapshot_outside_period")
        self.lookup.assert_called_once()

    def test_mixed_roles_only_request_authorized_in_period_rows_and_keep_original_pagination_pin(self):
        old=self.refs[0]=receipt("keyword",BEFORE)
        current=self.refs[1]=receipt("target",AT,source="bulk_campaign")
        self.api.rows.return_value=[negative(current)]
        query=dict(**FILTERS,search="A%_",page_size=1)
        reply=self.api.get("negatives",**query)
        self.assertEqual(reply.status_code,200,reply.text)
        d=reply.json()
        self.assertEqual(d["status"],"partial")
        self.assertEqual(d["coverage"],[dict(basis="snapshot",available=1,required=2,status="partial")])
        self.assertEqual([e["snapshot_date"] for e in d["evidence"]],[None,str(DAY)])
        self.assertEqual([e["state"] for e in d["evidence"]],["missing","captured"])
        self.assertNotIn(old.batch_id,reply.text)
        self.assertEqual(d["total"],1)
        self.assertEqual(d["items"][0]["text"],"Allowed")
        _,sql,args=self.api.rows.call_args.args
        self.assertIn("v6.negative_snapshot",sql)
        self.assertNotIn("v6.ods_record",sql)
        self.assertNotIn(old.batch_id,args)
        self.assertIn(current.batch_id,args)
        self.assertIn("A%_",args)
        self.assertIn("observed_at>=%s AND observed_at<%s AND strpos(lower(text),lower(%s))>0",sql)
        self.assertEqual(args[-5:-2],[EARLY,LATE,"A%_"])
        self.assertIn("91",args)
        self.assertIn(False,args)
        expected=ads._headers(CTX,QUERY,self.refs,"negatives",dict(size=1,include_campaign=False,search="A%_"))
        self.assertEqual(d["evidence_id"],expected["evidence_id"])
        for change in (dict(page_size=2),dict(search="a%_"),dict(include_campaign=True)):
            result=self.api.get("negatives",**{**query,**change},evidence_id=d["evidence_id"])
            self.assertEqual(result.status_code,409)
        self.refs[0]=replace(old,batch_id=digest("changed withheld identity"))
        self.assertEqual(self.api.get("negatives",**query,evidence_id=d["evidence_id"]).status_code,409)
        self.api.rows.assert_called_once()

    def test_keyword_configuration_and_full_log_filters_remain_in_private_evidence_lock(self):
        old=self.refs[0]=receipt("keyword",AFTER)
        data=self.timeline().json()
        pin=data["evidence_id"]
        expected=ads._headers(CTX,QUERY,[LOG],"timeline",dict(size=50,action_type="NEGATIVE_ADD",
             object_type="NEGATIVE_KEYWORD",include_campaign=False,keyword_configuration=old.evidence()))
        self.assertEqual(pin,expected["evidence_id"])
        for change in (dict(action_type="NEGATIVE_REMOVE"),dict(object_type=None),dict(page_size=3),
                       dict(include_configuration=False),dict(window=14),dict(include_campaign=True)):
            self.assertEqual(self.timeline(evidence_id=pin,**change).status_code,409)
        self.refs[1]=receipt("target",BEFORE)
        self.assertEqual(self.timeline(evidence_id=pin,page=2).status_code,200)
        self.refs[0]=replace(old,batch_id=digest("newer"))
        self.assertEqual(self.timeline(evidence_id=pin,page=2).status_code,409)
        self.lookup.assert_not_called()

    def test_missing_empty_and_outside_do_not_query_disallowed_rows_or_resurrect_an_old_snapshot(self):
        self.refs[0]=receipt("keyword",AT,first=BEFORE,source="bulk_store")
        self.refs[1]=receipt("target",AFTER)
        reply=self.api.get("negatives",**FILTERS)
        self.assertEqual(reply.status_code,200)
        self.assertEqual((reply.json()["status"],reply.json()["items"]),("unavailable",[]))
        self.refs[1]=receipt("target",AT,state="empty")
        data=self.api.get("negatives",**FILTERS).json()
        self.assertEqual(data["coverage"][0]["available"],1)
        self.assertEqual([e["state"] for e in data["evidence"]],["missing","empty"])
        self.refs[0]=ads.Batch(DAY,PATHS[53],"keyword")
        self.assertIsNone(self.api.get("negatives",**FILTERS).json()["evidence"][0]["reason"])
        self.api.rows.assert_not_called()

    def test_no_campaign_privilege_or_group_permission_can_be_obtained_using_an_old_snapshot(self):
        self.guard.side_effect=HTTPException(403,"denied")
        for wide in (False,True):
            self.assertEqual(self.timeline(include_campaign=wide).status_code,403)
            self.assertIs(self.guard.call_args.kwargs["campaign_wide"],wide)
            self.assertEqual(self.api.get("negatives",ad_type="SP",include_campaign=wide).status_code,403)
            self.assertIs(self.guard.call_args.kwargs["campaign_wide"],wide)
        self.select.assert_not_called()
        self.api.rows.assert_not_called()

    def test_untrusted_individual_page_never_escapes_even_with_a_current_header(self):
        self.refs[0]=replace(receipt("keyword"),first_received_at=None)
        self.lookup.return_value={("group","98"):[(1,2,BEFORE,"Faucet","negativeKeyword","negativePhrase","enabled")]}
        item=self.timeline().json()["items"][0]
        self.assertEqual(item["configuration_evidence"],dict(status="unverified"))
        for diff in (dict(observed_at=BEFORE),dict(batch_id=digest("stale")),dict(level="campaign")):
            self.api.rows.return_value=[negative(self.refs[0],**diff)]
            self.assertEqual(self.api.get("negatives",**FILTERS).status_code,503)

    def test_nonpilot_retains_release_snapshot_even_if_outside_reporting_window(self):
        self.enabled.return_value=False
        self.refs[0]=receipt("keyword",AFTER)
        self.api.rows.return_value=[negative(self.refs[0])]
        result=self.api.get("negatives",**FILTERS).json()
        self.assertEqual(result["status"],"ready")
        self.assertNotIn("observed_at>=%s",self.api.rows.call_args.args[1])
        self.assertEqual(result["evidence"][0]["snapshot_date"],str(AFTER.astimezone(ads.PT).date()))
        self.assertEqual(self.timeline().json()["keyword_configuration"]["batch_id"],self.refs[0].batch_id)
        self.guard.assert_not_called()
