"""SP source-grain and optional transactional integration tests for V6."""
import os
import unittest
from datetime import date
from decimal import Decimal
from unittest.mock import patch

import v6_ad_facts as facts
from v6_store import Page, canonical, connect, digest, ingest, install

DSN = os.getenv("RUIYI_V6_INTEGRATION_DSN") or os.getenv("RUIYI_WAREHOUSE_INTEGRATION_DSN")
DAY = "2026-12-06"
STORE, SID = "GOTONOVO-US", 6508
LARGE = 987654321098765432109876543210


def report(endpoint):
    row = {"profile_id": LARGE, "campaign_id": 88, "report_date": DAY,
           "impressions": 70, "clicks": 3, "cost": "1.005",
           "future_key": {"deep": [Decimal("123456789.123456789123456789")]}}
    for n, window in enumerate(("", "_1d", "_7d", "_14d", "_30d")):
        for stem in ("orders", "sales", "units", "same_orders", "same_sales", "same_units"):
            row[stem + window] = f"{n}.25010" if "sales" in stem else n
    if endpoint == facts.QUERY:
        row.update(ad_group_id=46, target_id=LARGE, query=" Exact  Term ", match_type="", target_text="x")
    elif endpoint == facts.PRODUCT:
        row.update(ad_group_id=46, ad_id=LARGE, asin="B000000001", sku="XyZ-01")
    elif endpoint == facts.PLACEMENT:
        row.update(placement_type="OFF AMAZON")
        for k in facts.MISSING_PLACEMENT:
            row.pop(k)
    return row


def entry(code, value):
    return {"code": code, "value": value}


def operation():
    return {"profile_id": LARGE, "campaign_id": 88, "ad_group_id": None, "object_id": LARGE,
            "operate_type": "campaigns", "sponsored_type": "sp", "operate_time": DAY + " 00:23:37",
            "change_type": "update", "function_name": "TimingTactics",
            "operate_before": [entry("BUDGET_AMOUNT", "110.50")],
            "operate_after": [entry("BUDGET_AMOUNT", "5.00")]}


def events(row):
    return [item for _, item in facts._events(row, {}, "a" * 64, 1, 4)]


class ProjectionCases(unittest.TestCase):
    def test_original_term_match_and_windows(self):
        data = report(facts.QUERY)
        day, typed = facts._report(data, facts.QUERY, {"target_type": "target"})
        self.assertEqual(day, date.fromisoformat(DAY))
        self.assertEqual(typed["query_raw"], " Exact  Term ")
        self.assertEqual(typed["query_term"], typed["query_raw"])
        self.assertEqual(typed["term_hash"], digest(data["query"]))
        self.assertEqual(typed["target_id"], str(LARGE))
        self.assertEqual((typed["match_type"], typed["target_type"]), ("", "target"))
        self.assertEqual(typed["cost"], Decimal("1.005"))
        self.assertEqual({k: typed[k] for k in facts.METRICS},
                         {k: Decimal(data[k]) for k in facts.METRICS})
        with self.assertRaisesRegex(facts.Conflict, "unproven_target_type"):
            facts._report(data, facts.QUERY, {})
        with self.assertRaisesRegex(facts.Conflict, "unproven_target_type"):
            facts._report({**data, "target_type": "keyword"}, facts.QUERY, {"target_type": "target"})

    def test_unknown_placement_and_unavailable_window(self):
        row = report(facts.PLACEMENT)
        row["placement_type"] = "NEW LOCATION"
        _, result = facts._report(row, facts.PLACEMENT, {})
        self.assertEqual(result["placement_code"], "NEW LOCATION")
        self.assertNotIn("ad_group_id", result)
        self.assertIsNone(result["same_sales_1d"])
        self.assertEqual(result["units_1d"], 1)
        row["same_sales_1d"] = "0.00"
        self.assertEqual(facts._report(row, facts.PLACEMENT, {})[1]["same_sales_1d"], 0)
        row["units_7d"] = "0.5"
        with self.assertRaises(ValueError):
            facts._report(row, facts.PLACEMENT, {})

    def test_pacific_repeated_and_missing_hours(self):
        for text, code in [("2026-11-01 01:30:00", "ambiguous"), ("2026-03-08 02:30:00", "nonexistent")]:
            with self.assertRaisesRegex(facts.Conflict, code):
                facts._pacific(text)
        early = facts._pacific("2026-11-01T01:30:00-07:00")
        late = facts._pacific("2026-11-01T01:30:00-08:00")
        self.assertEqual(late.timestamp() - early.timestamp(), 3600)
        self.assertEqual(facts._pacific("2026-12-07T07:59:59Z").date().isoformat(), DAY)

    def test_operation_occurrences_stay_distinct(self):
        data = operation()
        data["operate_before"] += [entry("BEFORE_ONLY", "old"), entry("BUDGET_AMOUNT", "100.25")]
        data["operate_after"] += [entry("BUDGET_AMOUNT", "1.75"), entry("PLACEMENT_TOP", "0")]
        rows = events(data)
        self.assertEqual(len(rows), 3)
        self.assertEqual(len({row["event_id"] for row in rows}), 3)
        self.assertEqual(rows[0]["action_type"], "DAYPART_BUDGET")
        self.assertEqual(rows[1]["before_numeric"], Decimal("100.25"))
        self.assertEqual(rows[1]["after_numeric"], Decimal("1.75"))
        self.assertEqual(rows[2]["action_type"], "PLACEMENT_ADJUST")
        self.assertIsNone(rows[2]["before_numeric"])
        self.assertEqual(rows[2]["after_numeric"], 0)
        self.assertEqual(rows[2]["context_note"], "after_only")
        self.assertEqual(rows[0]["object_id"], str(LARGE))
        self.assertEqual(rows[0]["ad_group_id"], "")
        data["operate_after"] = data["operate_before"]
        self.assertEqual(events(data)[0]["context_note"], "unchanged")

    def test_negatives_must_use_historical_evidence(self):
        row = {**operation(), "operate_type": "negativeKeywords", "change_type": "create",
               "function_name": "history", "operate_before": [], "operate_after": [entry("STATUS", "CREATED")]}
        item = events(row)[0]
        self.assertEqual(item["action_type"], "NEGATIVE_ADD")
        self.assertIsNone(item["negative_match_type"])
        self.assertIsNone(item["negative_details"]["text"])
        row["operate_after"].append(entry("MATCH_TYPE", "negativeExact"))
        self.assertEqual(events(row)[0]["negative_match_type"], "negativeExact")
        row.update(change_type="update", operate_before=[entry("STATUS", "ENABLED")],
                   operate_after=[entry("STATUS", "ARCHIVED")])
        self.assertEqual(events(row)[0]["action_type"], "NEGATIVE_REMOVE")


def page(endpoint, rows, **extra):
    query = {"sid": SID, "offset": 0, "length": 1000, **extra}
    if endpoint == facts.LOG:
        query.update(start_date=DAY, end_date=DAY, sponsored_type="sp", operate_type="campaigns")
    else:
        query.update(report_date=DAY, show_detail=1)
    blob = canonical({"code": 0, "data": rows, "total": len(rows)}).encode()
    return Page.parse({"endpoint": endpoint, "records": len(rows), "total": len(rows), "request": query,
                       "sha256": digest(blob), "observed": "2026-12-13T17:43:46-08:00"}, blob)


@unittest.skipUnless(DSN, "requires isolated PostgreSQL test DSN")
class ProjectionPostgres(unittest.TestCase):
    def test_four_grains_replay_and_rollback(self):
        with connect(DSN) as db, db.transaction(force_rollback=True):
            install(db, STORE, SID)
            q = report(facts.QUERY)
            inputs = [
                page(facts.QUERY, [q, {**q, "query": "exact term"}, {**q, "target_id": 37}], target_type="target"),
                page(facts.QUERY, [q], target_type="keyword"),
                page(facts.PRODUCT, [report(facts.PRODUCT)]),
                page(facts.PLACEMENT, [report(facts.PLACEMENT)]),
                page(facts.LOG, [{**operation(), "function_name": s} for s in ("WebPage", "history")]),
            ]
            ids = []
            for source in inputs:
                result = ingest(db, STORE, SID, [source])
                self.assertEqual(result["state"], "captured", result)
                batch = result["batch"]
                ids.append(batch)
                first = facts.project(db, batch)
                self.assertEqual(first["status"], "projected", first)
                self.assertEqual(first["projected_rows"], len(source.data))
                self.assertEqual(facts.project(db, batch)["status"], "replayed")
                state = db.execute("SELECT state FROM v6.sys_batch WHERE batch_id=%s", (batch,)).fetchone()
                self.assertEqual(state, ("captured",))
            saved = db.execute("""SELECT query_raw,cost,same_sales_30d,target_id,
                            (raw_payload#>>'{future_key,deep,0}')::numeric
                        FROM v6.dwd_ad_search_term_daily WHERE batch_id=%s AND query_raw=%s AND target_id=%s""",
                               (ids[0], q["query"], str(LARGE))).fetchall()
            self.assertEqual(saved, [(q["query"], Decimal("1.005"), Decimal("4.25010"), str(LARGE),
                                      Decimal("123456789.123456789123456789"))])
            self.assertEqual(db.execute("""SELECT placement_raw,orders_1d,units_1d FROM v6.dwd_ad_placement_daily
                    WHERE batch_id=%s""", (ids[3],)).fetchall(), [("OFF AMAZON", None, 1)])
            self.assertEqual(db.execute("""SELECT count(DISTINCT event_id),count(DISTINCT execution_source)
                    FROM v6.dwd_ad_operation_timeline WHERE batch_id=%s""", (ids[4],)).fetchone(), (2, 2))
            self.assertEqual(db.execute("""SELECT child_asin, seller_sku, ad_id FROM v6.dwd_ad_product_daily
                    WHERE batch_id=%s""", (ids[2],)).fetchall(), [("B000000001", "XyZ-01", str(LARGE))])
            # Two rows share a business key, but different source values mean
            # the byte-level duplicate check alone cannot catch this conflict.
            damaged = ingest(db, STORE, SID, [page(facts.QUERY, [q, {**q, "cost": "9.5"}],
                                                  target_type="target")])["batch"]
            with patch.object(facts, "CHUNK", 1):
                mismatch = facts.project(db, damaged)
            self.assertEqual(mismatch["status"], "conflict")
            self.assertEqual(mismatch["issues"][0]["code"], "duplicate_business_key")
            self.assertEqual(db.execute("""SELECT count(*) FROM v6.dwd_ad_search_term_daily
                    WHERE batch_id=%s""", (damaged,)).fetchone(), (0,))
            db.execute("""UPDATE v6.dwd_ad_search_term_daily SET sales_7d=0 WHERE batch_id=%s""", (ids[0],))
            self.assertEqual(facts.project(db, ids[0])["issues"][0]["code"], "projection_readback_mismatch")
            empty = ingest(db, STORE, SID, [page(facts.PRODUCT, [])])["batch"]
            self.assertEqual(facts.project(db, empty)["status"], "skipped")
