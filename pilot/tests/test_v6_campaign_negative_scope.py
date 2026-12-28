"""Campaign negatives in SP #1. Synthetic only, including the real PC renderer."""
from unittest import TestCase, skipUnless
from unittest.mock import patch

import test_v6_native_operations as case
import test_v6_native_operations_ui as ui
import v6_sp_log_kinds as kinds
from v6_data_routes import public
from v6_metrics import InvalidEvidence
from v6_store import canonical


ROLE = "negativeKeywords"


def campaign_row(**updates):
    raw = case.operation(ROLE, operate_type="campaignNegativeKeywords", object_id="94",
                         ad_group_id=None, ad_group_name=None, object_name="campaign faucet",
                         operate_after=[case.field("NAME", "campaign faucet"), case.field("STATUS", "CREATED")])
    return dict(raw, **updates)


def campaign_projection(raw, ordinal=1):
    # The provider query stays negativeKeywords; the row carries the original
    # campaignNegativeKeywords subtype, including the explicit JSON null.
    fields = case.projected(dict(raw, operate_type=ROLE), row=ordinal)
    first, *rest = fields
    return [(*first[:-1], canonical(raw)), *rest]


def read(rows, wide=True):
    return public(case.NativeOperations().read(rows, wide=wide))


def both_levels():
    return read(campaign_projection(campaign_row()) +
                case.projected(case.operation(ROLE, object_name="group faucet"), row=2))


class CampaignNegativeScope(TestCase):
    def test_wire_identity_is_preserved_and_bound_to_one_sp_role(self):
        row = campaign_row()
        before = canonical(row)
        self.assertTrue(kinds.is_campaign_negative(row))
        self.assertEqual(kinds.effective(row), ROLE)
        self.assertEqual([role for role in case.ROLES if kinds.matches(row, role)], [ROLE])
        data = read(campaign_projection(row))
        self.assertEqual(canonical(row), before)
        self.assertEqual((data["unique_events"], data["total"], data["operations"]["total"]), (1, 0, 1))
        item, = data["operations"]["items"]
        self.assertEqual(item["object_type"], "negative_keyword")
        self.assertIs(item["campaign_negative"], True)
        self.assertIsNone(item["group_id"])
        self.assertIsNone(item["group_name"])
        self.assertEqual((item["object_id"], item["campaign_id"]), ("94", case.CAMPAIGN))
        self.assertEqual(item["action_types"], ["NEGATIVE_ADD"])
        self.assertIsNone(item["match_type"])
        self.assertEqual(len(item["fields"]), 2)

    def test_missing_or_non_null_group_and_mismatched_source_cannot_be_promoted(self):
        absent = campaign_row()
        del absent["ad_group_id"]
        for raw in [absent, *(campaign_row(ad_group_id=v) for v in (case.GROUP, "", "0", 0, False)),
                    campaign_row(ad_group_name="other"), campaign_row(profileId="12"),
                    campaign_row(object_id=case.CAMPAIGN), campaign_row(object_id=True),
                    campaign_row(sponsored_type="sb"), campaign_row(currency_code="CAD"),
                    campaign_row(operate_type="campaignNegativeTargets")]:
            with self.subTest(record=raw):
                self.assertFalse(kinds.is_campaign_negative(raw))
                self.assertFalse(kinds.matches(raw, ROLE))
                with self.assertRaises(InvalidEvidence):
                    list(case.facts._events(raw, {"operate_type": ROLE}, "a"*64, 1, 1))

    def test_null_group_without_explicit_campaign_subtype_fails_closed(self):
        for wide in (False, True):
            for missing in (False, True):
                raw = campaign_row(operate_type=ROLE)
                if missing:
                    del raw["ad_group_id"]
                with self.subTest(wide=wide, missing=missing):
                    self.assertFalse(kinds.is_campaign_negative(raw))
                    with self.assertRaises(InvalidEvidence):
                        read(case.projected(raw), wide=wide)
        with self.assertRaises(InvalidEvidence):
            read(campaign_projection(campaign_row()), wide=False)
        group, = read(case.projected(case.operation(ROLE)), wide=False)["operations"]["items"]
        self.assertEqual(group["group_id"], case.GROUP)
        self.assertNotIn("campaign_negative", group)

    def test_multiple_changed_fields_one_source_event_and_no_duplicate_position(self):
        raw = campaign_row(change_type="update",
                           operate_before=[case.field("STATUS", "enabled"), case.field("NAME", "original")],
                           operate_after=[case.field("STATUS", "paused"), case.field("NAME", "corrected")])
        fields = campaign_projection(raw)
        self.assertEqual(len(fields), 2)
        item, = read(fields[::-1])["operations"]["items"]
        self.assertEqual(len(item["fields"]), 2)
        self.assertIsNone(item["group_id"])
        self.assertEqual(read(fields)["unique_events"], 1)
        with self.assertRaises(InvalidEvidence):
            read(fields + fields[:1])
        with self.assertRaises(InvalidEvidence):
            read(fields[:1])
        self.assertEqual(read(fields+campaign_projection(raw, ordinal=2))["unique_events"], 2)

    @skipUnless(ui.NODE, "Node.js required for the offline PC renderer")
    def test_pc_campaign_and_group_filters_are_disjoint_and_fail_closed(self):
        payload = both_levels()
        self.assertEqual(payload["unique_events"], 2)
        with patch.object(ui, "sample", return_value=payload):
            ui.NativeOperationsUi().scene(r"""
render();
assert.ok(at('panel') && !at('error'),host.textContent);
assert.match(text('summary'),/已载入 2 条操作/);
assert.equal(new Set(ids()).size,2);
change('level','campaign');
assert.equal(ids().length,1);
assert.match(text('event'),/活动级 · 否定关键词/);
assert.match(text('event'),/campaign faucet/);
assert.match(text('event'),/否定匹配方式待核/);
assert.doesNotMatch(text('event'),/group faucet|广告组 ID/);
const campaignId=ids()[0];
change('level','group');
assert.equal(ids().length,1);
assert.notEqual(ids()[0],campaignId);
assert.match(text('event'),/group faucet/);
assert.doesNotMatch(text('event'),/campaign faucet|活动级 · 否定关键词/);
press('reset');
change('kind','negative');
assert.equal(ids().length,2);
change('kind','negative_exact');
assert.equal(ids().length,0);
for(const changeRow of [
  (n,x)=>{n.campaign_access=false},
  (n,x)=>{delete x.campaign_negative},
  (n,x)=>{x.group_id=n.group_id},
  (n,x)=>{x.group_name='unexpected group'},
  (n,x)=>{x.object_id=n.campaign_id},
  (n,x)=>{x.object_type='negative_target'},
  (n,x)=>{x.action_types=['BUDGET_CHANGE']},
  (n,x)=>{n.operations.items.find(e=>!e.campaign_negative).event_id=x.event_id}
]){
  const n=source(),x=n.operations.items.find(e=>e.campaign_negative);
  changeRow(n,x);
  render(n,{campaign_access:n.campaign_access});
  assert.ok(at('error')&&!at('event'),String(changeRow));
  assert.doesNotMatch(host.textContent,/campaign faucet/);
}
""")


@skipUnless(case.DSN, "requires an isolated local test PostgreSQL")
class CampaignNegativePostgres(TestCase):
    def test_real_query_mixed_shard_honors_explicit_scope_and_replay(self):
        from test_v6_focus_schema import _target
        expected = _target(case.DSN)
        with case.connect(case.DSN) as db, db.transaction(force_rollback=True):
            self.assertEqual(db.execute("SELECT current_database(),to_regnamespace('v6')").fetchone(),
                             (expected, None))
            case.install(db, *case.SCOPE[:2])
            for role in case.ROLES:
                entries = [case.operation(role)]
                if role == ROLE:
                    entries += [
                        campaign_row(),
                        case.operation(ROLE, ad_group_id=None, ad_group_name=None, object_id="96"),
                        case.operation(ROLE, ad_group_id="123", object_id="97"),
                    ]
                receipt = case.ingest(db, *case.SCOPE[:2], [case.page(role, entries)])
                self.assertEqual(receipt["state"], "captured", receipt)
                for state in ("projected", "replayed"):
                    result = case.facts.project(db, receipt["batch"])
                    self.assertEqual(result["status"], state, result)

            published = max(case.STAMP, db.execute("SELECT clock_timestamp()").fetchone()[0])
            ctx = dict(case.CTX, published=published, last=published.astimezone(case.PT).date())
            with patch.object(case.focus, "independent", return_value=True), \
                    patch.object(case.native, "bound", return_value=case.SCOPE):
                for wide, expected_ids in [(False, {"83": case.GROUP}), (True, {"83": case.GROUP, "94": None})]:
                    data = case.native.read(db, ctx, case.SCOPE, case.DAY, case.DAY, case.CAMPAIGN, case.GROUP,
                                            campaign_access=wide)
                    self.assertEqual(data["unique_events"], 8 if wide else 6)
                    terms = [x for x in data["operations"]["items"] if x["object_type"] == "negative_keyword"]
                    self.assertEqual(len(terms), len(expected_ids))
                    self.assertEqual({x["object_id"]: x["group_id"] for x in terms}, expected_ids)
                    self.assertTrue(all(x.get("campaign_negative", False) == (x["object_id"] == "94")
                                        for x in terms))
                    # The field drawer must not admit the nullable ordinary
                    # negative (96) as a campaign-level action.
                    q = case.ads.Scope(case.DAY, case.DAY, case.SCOPE[2], case.CAMPAIGN, case.GROUP)
                    refs = case.ads.select_batches(db,ctx,q.start,q.end,q.profile_id,[case.ads.LOG])
                    detail = case.ads._timeline(db,ctx,q,list(refs.values()),1,50,
                                                object_type="NEGATIVE_KEYWORD",include_campaign=wide)
                    from v6_event_context import annotate
                    annotate(db,ctx,q,list(refs.values()),detail["items"])
                    self.assertEqual({x["object_id"]:x["level"] for x in detail["items"]},
                                     {k:("group" if v else "campaign") for k,v in expected_ids.items()})
