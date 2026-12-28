"""The operator list folds before pagination while the audit retains both source rows."""
from unittest import TestCase, skipIf

import test_v6_bid_comparison_ui as evidence
import test_v6_timing_roster_ui as ui
import test_v6_native_operations_ui as ledger


def projection():
    data=evidence.sample()
    data["bid_folds"]=[dict(p,release_id=data["release_id"],is_dedup_folded=True,raw_log_count=2,
                            label="含 2 条领星原始日志") for p in data["bid_comparisons"]]
    data["display_event_count"]=2
    return data


@skipIf(ui.sync_playwright is None, "requires offline Chromium")
class BidFoldUI(TestCase):
    @classmethod
    def setUpClass(cls):
        ui.TimingRoster.setUpClass.__func__(cls)

    setUpBrowser=evidence.BidComparisonUI.setUp
    tearDown=evidence.BidComparisonUI.tearDown
    at=evidence.BidComparisonUI.at
    show=evidence.BidComparisonUI.show
    download=evidence.BidComparisonUI.download
    ids=evidence.BidComparisonUI.ids
    expand=evidence.BidComparisonUI.expand

    def setUp(self):
        self.setUpBrowser()
        for asset in ("operation-display.js","native-operations.js"):
            self.p.add_script_tag(path=ui.STATIC/asset)

    def test_fold_and_audit_never_hide_originals_under_source_selection(self):
        self.show(projection())
        self.assertEqual(self.ids(),[evidence.WEB_TARGET,evidence.WEB_KEY])
        self.assertIn("显示 2 条，原始日志 4 条",self.summary.inner_text())
        self.assertEqual(self.events.first.get_attribute("data-raw-log-count"),"2")
        self.assertIn("含 2 条领星原始日志",self.events.first.inner_text())
        self.events.first.locator("summary").click()
        self.assertIn(evidence.HIST_TARGET,self.events.first.inner_text())
        self.expand()
        self.assertEqual(self.pairs.count(),2)
        export=self.download()
        self.assertEqual(len(export),2)
        self.assertIn(evidence.HIST_TARGET,export[0])
        self.assertIn(evidence.WEB_TARGET,export[0])
        self.at("source").select_option(evidence.HISTORY)
        self.assertEqual(self.ids(),[evidence.HIST_TARGET,evidence.HIST_KEY])
        self.assertFalse(self.export.count())
        self.assertNotIn("含 2 条",self.at("results").inner_text())
        self.at("reset").click()
        self.assertEqual(len(self.ids()),2)

    def test_tampered_version_scope_or_count_fails_open_to_the_complete_ledger(self):
        for corrupt in (lambda n:n["bid_folds"][0].update(release_id=n["release_id"]-1),
                        lambda n:n["items"][0].update(release_id=n["release_id"]-1),
                        lambda n:n["items"][0].update(object_id="77"),
                        lambda n:n["bid_folds"][0].update(raw_log_count=3),
                        lambda n:n.update(display_event_count=0)):
            data=projection()
            corrupt(data)
            self.show(data)
            self.assertEqual(self.events.count(),4)
            self.assertTrue(self.warning.is_visible())
            self.assertFalse(self.export.count())

    def test_no_pair_is_split_by_a_page_boundary(self):
        data=projection()
        for i in range(24):
            data["items"].append(evidence.event(f"{i+100:064x}", "关键词抢位",
                evidence.TODAY+f"T10:00:{i:02d}-08:00",evidence.KEYWORD,"1.10","1.25",10+i))
        data.update(unique_events=28,total=28,display_event_count=26)
        self.show(data)
        first=self.ids()
        self.assertEqual(len(first),25)
        self.assertEqual(first[-1],evidence.WEB_TARGET)
        self.at("next").click()
        self.assertEqual(self.ids(),[evidence.WEB_KEY])
        self.assertEqual(len(set(first+self.ids())),26)

    def test_name_only_is_a_separate_filter(self):
        data=ledger.sample()
        row=next(x for x in data["operations"]["items"] if x["object_type"]=="campaign")
        data.update(items=[],total=0,unique_events=1,display_event_count=1)
        row.update(action_types=["OTHER"],action_label="名称修改",categories=["name"],
                   shared_event=False,fields=[dict(label="名称",before="old",after="new",changed=None)])
        data["operations"].update(items=[row],total=1)
        self.show(data)
        self.at("kind").select_option("name")
        self.assertIn("名称修改",self.events.first.inner_text())
        for kind in ("state","bid","budget"):
            self.at("kind").select_option(kind)
            self.assertFalse(self.events.count())
