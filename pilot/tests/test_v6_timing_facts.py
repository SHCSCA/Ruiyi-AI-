"""Original per-template facts and publication-bounded PC snapshots. No remote calls."""
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import MagicMock, patch

import test_v6_focus_settings as settings_case
import test_v6_focus_timing as fixture
import v6_focus_timing as timing
import v6_focus_settings as settings
from v6_metrics import PT, InvalidEvidence, bounds
from v6_store import canonical, digest


def observed(*templates, **fields):
    return timing._snapshot(fixture.SCOPE,fixture.CID,
                            {**fixture.FIELDS,"templates":list(templates),**fields})


class TemplateFacts(TestCase):
    def test_codes_zeros_and_missing_bases_are_separate_from_current_placement_values(self):
        data=observed(fixture.template(base_bid="0.0000",base_top_percentage=0,base_strategy=0,
                                      is_valid=1,range_type=2,base_value_type=0,
                                      base_product_page_percentage="2.2500",
                                      base_rest_search_percentage=None))
        template,=data["templates"]
        self.assertEqual(set(template),set(timing.TEMPLATE_FIELDS))
        self.assertEqual((template["is_valid"],template["base_value_type"],
                          template["range_type"],template["base_strategy"]),(1,0,2,0))
        self.assertEqual((template["base_bid"],template["base_top_percentage"],
                          template["base_product_page_percentage"],template["base_rest_search_percentage"]),
                         ("0.0000","0","2.2500",None))
        self.assertEqual(data["placements"],dict(top="30",product="10",rest="0",business="5"))
        self.assertEqual((data["daily_budget"],data["base_budget"]),("10.00","5.00"))
        absent=fixture.template()
        for key in (*timing._TEMPLATE_CODES,*timing._TEMPLATE_NUMBERS):
            del absent[key]
        spec,=observed(absent)["templates"]
        for key in (*timing._TEMPLATE_CODES,*timing._TEMPLATE_NUMBERS):
            self.assertIsNone(spec[key])

    def test_duplicate_display_names_cannot_swap_bid_and_budget_across_templates(self):
        specs=[fixture.template(uid="z-key",name="same",value="21.10",base_bid="0.51",base_strategy=7),
               fixture.template(uid="a-key",name="same",value="17",base_bid=None,base_strategy=3),
               fixture.template(uid="b-key",name="earlier",value=None,base_bid="1.0100",base_strategy=5)]
        initial=deepcopy(specs)
        for order in (specs,specs[::-1]):
            data=observed(*order,base="250.00")
            self.assertIsNone(data["base_budget"])
            self.assertEqual({(t["name"],t["base_budget"],t["base_bid"],t["base_strategy"])
                              for t in data["templates"]},
                             {("same","21.10","0.51",7),("same","17",None,3),
                              ("earlier",None,"1.0100",5)})
            self.assertNotIn("z-key",canonical(data))
        self.assertEqual(specs,initial)
        with self.assertRaises(InvalidEvidence):
            observed(specs[0],dict(specs[1],uuid="z-key"))
        single=observed(specs[0],base="99.00")
        self.assertIsNone(single["templates"][0]["base_budget"])
        self.assertEqual(single["templates"][0]["base_bid"],"0.51")

    def test_untrusted_values_and_identity_are_never_rule_fields(self):
        for invalid in (True,False,-5,0.3,"-2.00","3e7","NaN"," 3","4%",
                        "4\n","1"*25,"0."+"9"*19,[],{},fixture.SCOPE[2]):
            with self.subTest(invalid=invalid):
                values={k:invalid for k in timing._TEMPLATE_NUMBERS}
                t,=observed(fixture.template(**values))["templates"]
                self.assertTrue(all(t[k] is None for k in timing._TEMPLATE_NUMBERS))
        for invalid in (True,False,-1,1000,1.1,"2",[],{}):
            values={k:invalid for k in timing._TEMPLATE_CODES}
            t,=observed(fixture.template(**values))["templates"]
            self.assertTrue(all(t[k] is None for k in timing._TEMPLATE_CODES))
        specs=[fixture.template(uid="redacted-one",user_name="private operator",operator_name="other operator",
                               name="private operator",periods=["00:00"],callback="secret"),
               fixture.template(uid="redacted-two",name="redacted-one",value="0.00")]
        output=canonical(observed(*specs))
        for key in ("private operator","other operator","uuid","redacted-one","redacted-two",
                    "callback","periods","user_name","operator_name","profile_id"):
            self.assertNotIn(key,output)

    def test_historical_focus_release_excludes_runs_after_publication(self):
        lo,hi=bounds(fixture.DAY)
        approved=fixture.round_rows(lo)
        future=fixture.round_rows(lo+fixture.H,fields={**fixture.FIELDS,"daily_budget":"90.00"})
        cutoff=lo+fixture.H+timedelta(seconds=3)  # newer page arrived; its whole run did not finish
        db=MagicMock()
        db.info.dbname=timing.DATABASE
        def execute(sql,args=None):
            if "clock_timestamp()" in sql:
                return SimpleNamespace(fetchone=lambda:(hi,))
            if sql==timing.pulse._HOUR_PAGES:
                self.assertEqual(args[-1],cutoff)
                return iter(approved[0]+future[0])
            if sql==timing._OBSERVATIONS:
                self.assertEqual(args[-1],[approved[1][0][0]])
                return iter(approved[1])
            self.fail(sql)
        db.execute.side_effect=execute
        def read(stamp):
            ctx=dict(fixture.CTX,release_kind="focus",published=stamp)
            return timing.read(db,ctx,fixture.SCOPE[2],fixture.CID,fixture.GID,fixture.DAY)
        with patch.object(timing.focus,"active",return_value=True),patch.object(
                timing.campaigns,"require_focus_group",return_value=fixture.SCOPE[2]):
            result=read(cutoff)
            self.assertEqual((result["expected_hours"],result["observed_hours"]),(1,1))
            obs,=result["observations"]
            self.assertEqual(obs["daily_budget"],"10.00")
            self.assertEqual(obs["templates"][0]["base_bid"],"0.33")
            for bad in (None,cutoff.replace(tzinfo=None),lo-timedelta(seconds=1),hi+timedelta(seconds=1)):
                self.assertEqual(read(bad)["status"],"unavailable")

    def test_setting_projection_keeps_the_same_fields_and_pinned_evidence(self):
        case=settings_case.Settings()
        self.addCleanup(case.doCleanups)
        case.setUp()
        original=case.execute
        pin=case.payload()["evidence_id"]
        stamp=settings_case.STAMP-timedelta(days=1)
        spec=observed(fixture.template(base_bid="0.1200",name="verified",base_strategy=0))["templates"][0]
        datum=dict(observed_at=stamp.astimezone(PT).isoformat(timespec="seconds"),
                   templates=[dict(spec,uuid="private_uuid",user_name="private_user")])
        def sql(query,args=None):
            if query==settings._TEMPLATE_DAY:
                self.assertEqual(args[-2],case.ctx["published"])
                return SimpleNamespace(fetchall=lambda:[(settings_case.PRIOR,digest("template"),stamp)])
            return original(query,args)
        with patch.object(case,"execute",side_effect=sql),patch.object(
                timing,"_read",return_value=dict(observations=[datum])) as lookup:
            result=case.payload(include_timing=1,evidence_id=pin)
            binding=result["timing_binding"]
            self.assertEqual(binding["templates"],[spec])
            self.assertIsNone(binding["rule_definition"])
            self.assertNotIn("private_",str(binding))
            self.assertEqual(lookup.call_args.args[-1],case.ctx["published"])
            datum["templates"][0]["base_bid"]="0.1300"
            changed=case.payload(include_timing=1,evidence_id=pin)
            self.assertEqual(changed["evidence_id"],pin)
            self.assertNotEqual(changed["timing_binding"]["evidence_id"],binding["evidence_id"])
