"""Synthetic #53 snapshots. No connection, credentials, customer names or live IDs."""
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from lx_collect_routes import PATHS
from v6_metrics import InvalidEvidence
import v6_negative_history as history


T = datetime(2026, 12, 13, 18, 20, 0, 123456, tzinfo=timezone.utc)
CTX = dict(store_id="demo", sid=15, release_id=5, published=T+timedelta(hours=2))
KEY = "9007199254740993123"
NAME = " Keyword 办公 "
Q = SimpleNamespace(store_id="demo", release_id=5, profile_id="12", campaign_id="23", ad_group_id="34",
                    ad_type="SP")


def snapshot(**overrides):
    return SimpleNamespace(**{**dict(endpoint=PATHS[53], state="captured", source="bulk_campaign",
        variant="keyword", batch_id="snapshot", scope_id="scope", received_at=T+timedelta(seconds=2),
        first_received_at=T-timedelta(seconds=2)), **overrides})


def event(**overrides):
    return {**dict(object_type="NEGATIVE_KEYWORD", object_id=KEY, object_name=NAME, level="group",
                   occurred_at=T-timedelta(days=7), negative_match_type=None,
                   negative_details=dict(match_type=None, text=NAME), batch_id="operation"), **overrides}


def setting(**overrides):
    row = dict(batch="snapshot", page=8, row=42, observed=T, account="12", campaign="23", group="34",
               target=KEY, text=NAME, kind="negativeKeyword", mode="negativeExact", state="enabled")
    row.update(overrides)
    return tuple(row.values())


def lookup(rows, values, *, ref=None, q=Q):
    db=MagicMock()
    db.execute.return_value=values
    history.annotate(db,CTX,q,ref or snapshot(),rows)
    return db


class ConfigurationHistory(unittest.TestCase):
    def test_same_target_different_levels_and_same_page_per_event_timestamp(self):
        rows=[event(),event(level="campaign",occurred_at=T+timedelta(seconds=1)),
              event(occurred_at=T),event(object_type="NEGATIVE_TARGET"),event(object_type="KEYWORD")]
        original=deepcopy(rows)
        db=lookup(rows,[setting(),setting(group=None,mode="negativePhrase",row=46)])
        self.assertEqual(db.execute.call_count,1)
        sql,args=db.execute.call_args.args
        self.assertIn("v6.negative_snapshot",sql)
        self.assertIn("raw_payload->'ad_group_id'='null'::jsonb",sql)
        self.assertIn("n.target_type='keyword'",sql)
        self.assertIn("n.verified_at<=%s",sql)
        for blocked in ("v6.bulk_page","v6.bulk_batch","v6.negative_index","v6.negative_seal","INSERT","UPDATE"):
            self.assertNotIn(blocked,sql)
        self.assertEqual(args[:4],["demo",15,"snapshot","scope"])
        self.assertEqual(args[-5:],["12","23","34",[KEY],[KEY]])
        self.assertNotIn(NAME,repr(args))
        self.assertNotIn(KEY,sql)
        expected=dict(status="matched", match_type="negativeExact", state="enabled", batch_id="snapshot",
                      observed_at="2026-12-13T10:20:00.123456-08:00",relative_to_event="after",page_no=8,row_no=42)
        self.assertEqual(rows[0].pop("configuration_evidence"),expected)
        self.assertEqual(rows[1].pop("configuration_evidence"),
                         dict(expected,match_type="negativePhrase",row_no=46,relative_to_event="before"))
        self.assertEqual(rows[2].pop("configuration_evidence"),dict(expected,relative_to_event="same"))
        self.assertEqual(rows,original)

    def test_ods_source_scope_and_no_group_fallback_to_campaign(self):
        for origin in ("response","extracted"):
            rows=[event(),event(level="campaign")]
            db=lookup(rows,[setting(group=None)],ref=snapshot(source=origin,first_received_at=None))
            sql,args=db.execute.call_args.args
            self.assertIn("v6.ods_record",sql)
            self.assertIn("v6.ods_response",sql)
            self.assertIn("v6.sys_batch",sql)
            self.assertIn("b.scope#>>'{filters,target_type}'='keyword'",sql)
            self.assertIn("b.state='captured'",sql)
            self.assertEqual(args[6:8],[origin,PATHS[53]])
            self.assertEqual(rows[0]["configuration_evidence"],dict(status="not_found"))
            self.assertEqual(rows[1]["configuration_evidence"]["status"],"matched")

    def test_wrong_level_or_different_key_does_not_match_by_text(self):
        items=[event(level="campaign"),event(object_id="21"),event()]
        lookup(items,[setting()])
        self.assertEqual([r["configuration_evidence"]["status"] for r in items],
                         ["not_found","not_found","matched"])
        for fields in (dict(text=NAME.lower()),dict(text=NAME.strip()),dict(text="office"),dict(text=NAME+" ")):
            with self.subTest(fields=fields):
                all_rows=[event()]
                lookup(all_rows,[setting(**fields)])
                self.assertEqual(all_rows[0]["configuration_evidence"],dict(status="name_mismatch"))

    def test_ambiguous_id_even_when_only_one_row_agrees_and_event_precedence(self):
        rows=[event()]
        lookup(rows,[setting(),setting(text="different",row=43)])
        self.assertEqual(rows[0]["configuration_evidence"],dict(status="ambiguous"))
        for fields in (dict(negative_match_type="negativePhrase"),
                       dict(negative_details={"text":NAME,"match_type":"negativePhrase"})):
            items=[event(**fields)]
            original=deepcopy(items[0])
            lookup(items,[setting()])
            self.assertEqual(items[0].pop("configuration_evidence"),dict(status="conflict"))
            self.assertEqual(items[0],original)
        items=[event(negative_match_type="negativeExact")]
        lookup(items,[setting()])
        self.assertEqual(items[0]["configuration_evidence"]["status"],"matched")
        self.assertEqual(items[0]["negative_match_type"],"negativeExact")

    def test_snapshot_selection_includes_empty_conflict_and_missing_without_older_rows(self):
        db,archive=MagicMock(),MagicMock()
        archive._configuration.return_value={"internal":True}
        for status in ("empty","conflict","missing","partial"):
            expected=status if status!="partial" else "unverified"
            with self.subTest(status=status):
                candidate=snapshot(state=status)
                archive._negative_sources.return_value=[snapshot(variant="target"),candidate]
                with patch.dict(sys.modules,{"v6_ad_archive":archive}):
                    ref=history.select_snapshot(db,CTX,Q)
                self.assertIs(ref,candidate)
                archive._negative_sources.assert_called_with(db,CTX,Q,{"internal":True})
                items=[event()]
                history.annotate(db,CTX,Q,ref,items)
                self.assertEqual(items[0]["configuration_evidence"],dict(status=expected))
        for candidates in ([],[snapshot(),snapshot()],[snapshot(variant="target")]):
            archive._negative_sources.return_value=candidates
            with patch.dict(sys.modules,{"v6_ad_archive":archive}),self.assertRaises(InvalidEvidence):
                history.select_snapshot(db,CTX,Q)
        db.execute.assert_not_called()

    def test_wrong_source_unknown_modes_and_untrusted_time_or_position_are_not_evidence(self):
        for change in (dict(variant="target"),dict(endpoint=PATHS[58]),dict(source="unknown"),
                       dict(received_at=T+timedelta(days=1)),dict(scope_id=None)):
            with self.subTest(change=change):
                items=[event()]
                db=lookup(items,[setting()],ref=snapshot(**change))
                db.execute.assert_not_called()
                self.assertEqual(items[0]["configuration_evidence"],dict(status="unverified"))
        for change in (dict(kind="negativeTarget"),dict(mode="broad"),dict(mode=None),dict(page=0),
                       dict(row=0),dict(observed=T+timedelta(seconds=3)),dict(observed=T-timedelta(seconds=3)),
                       dict(observed=T.replace(tzinfo=None)),dict(state=""),dict(text=None)):
            with self.subTest(change=change):
                items=[event()]
                lookup(items,[setting(**change)])
                self.assertEqual(items[0]["configuration_evidence"],dict(status="unverified"))

    def test_foreign_or_unproven_scope_never_returns_evidence(self):
        for change in (dict(account="21"),dict(campaign="93"),dict(group="16"),dict(batch="older"),
                       dict(target="18")):
            with self.subTest(change=change),self.assertRaisesRegex(InvalidEvidence,"query_scope"):
                lookup([event()],[setting(**change)])
        for change in (dict(store_id="other"),dict(release_id=6),dict(profile_id=None),
                       dict(campaign_id=""),dict(ad_group_id=None)):
            q=SimpleNamespace(**{**vars(Q),**change})
            with self.subTest(change=change),self.assertRaisesRegex(InvalidEvidence,"history_scope"):
                lookup([event()],[setting()],q=q)

    def test_non_sp_non_negative_and_invalid_events_do_not_read_configuration(self):
        items=[event()]
        other=SimpleNamespace(**{**vars(Q),"ad_type":"SB"})
        db=lookup(items,[setting()],q=other)
        self.assertEqual(items,[event()])
        db.execute.assert_not_called()
        with self.assertRaisesRegex(InvalidEvidence,"history_scope"):
            history.select_snapshot(db,CTX,other)
        items=[event(object_type="NEGATIVE_TARGET"),event(object_id=0),event(object_id=1.2),
               event(level="portfolio"),event(object_name=None),event(occurred_at=T.replace(tzinfo=None))]
        db=lookup(items,[])
        db.execute.assert_not_called()
        self.assertNotIn("configuration_evidence",items[0])
        self.assertTrue(all(x["configuration_evidence"]==dict(status="invalid") for x in items[1:]))

    def test_pt_fall_back_uses_the_absolute_instant(self):
        observed=datetime.fromisoformat("2026-11-01T01:05:00-08:00")
        earlier=datetime.fromisoformat("2026-11-01T01:59:00-07:00")
        rows=[event(occurred_at=earlier)]
        lookup(rows,[setting(observed=observed)],ref=snapshot(first_received_at=observed,received_at=observed))
        self.assertEqual(rows[0]["configuration_evidence"]["relative_to_event"],"after")
        self.assertEqual(rows[0]["configuration_evidence"]["observed_at"],"2026-11-01T01:05:00-08:00")


if __name__ == "__main__":
    unittest.main()
