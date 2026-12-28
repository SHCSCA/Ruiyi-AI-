import json
import sqlite3
import tempfile
import unittest
from datetime import date
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import annual_workbench as annual
from parent_sales import day_totals
from publish_annual_workbench import SCHEMA


class AnnualWorkbenchTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "index.sqlite"
        env = patch.dict("os.environ", {"RUIYI_ANNUAL_INDEX":str(self.path)})
        env.start()
        self.addCleanup(env.stop)
        self.day = date(2026, 1, 8)
        self.matrix = SimpleNamespace(store_id="GOTONOVO-US", lingxing_sid=6508)
        scope = {"store_id":"GOTONOVO-US","sid":6508,"currency":"USD","observed_at":"2026-01-09T08:00:00-08:00",
                 "range_start":"2026-01-08","closed_through":"2026-01-08","current_parents":{"child1":"parent","child2":"parent"},
                 "operating_parents":{"child1":"parent"}}
        from contextlib import closing
        with closing(sqlite3.connect(self.path)) as db, db:
            db.executescript(SCHEMA)
            db.executemany("INSERT INTO meta VALUES(?,?)",[("scope",json.dumps(scope)),("settings","{}")])
            db.execute("INSERT INTO daily VALUES(?,?,?)",(str(self.day),'{}',json.dumps({"parent":{
                "total_sales":"60.01","total_orders":3,"total_units":4}})))
            db.execute("INSERT INTO activity VALUES(?,?,?,?,?,?,?)",(str(self.day),"SB/a/c",103000,200000,3,4,17))
            db.execute("INSERT INTO links VALUES(?,?,?,?)",(str(self.day),"SB/a/c","g",'["child1","child2"]'))
            db.execute("INSERT INTO terms VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (str(self.day),"k","tap",'["child1"]',1,"EXACT","SP/a/c","g",1000,0,0,0,1))

    def test_partial_prior_does_not_hide_verified_sales(self):
        first = date(2025,12,1)
        basis = annual.parent_basis(self.matrix, ["parent"], first, self.day)
        self.assertEqual(basis["parents"]["parent"], {"child1","child2"})
        self.assertEqual(str(day_totals(basis,self.day)["total_sales"]), "60.01")
        self.assertIsNone(day_totals(basis,first)["total_orders"])
        self.assertIsNone(annual.source("ANOTHER",6508))

    def test_directory_counts_keep_unique_and_shared_owners_at_the_correct_level(self):
        from contextlib import closing
        scope = {"store_id":"GOTONOVO-US","sid":6508,"operating_parents":{"a":"p","b":"p","c":"q"}}
        day = str(self.day)
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("UPDATE meta SET value=? WHERE key='scope'", (json.dumps(scope),))
            db.executemany("INSERT INTO terms VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)", [
                (day, key, key, json.dumps(children), outside, "EXACT", "SP/a/c", "z", 0, 0, 0, 0, 0)
                for key, children, outside in [("single",["a"],0),("single",["a"],0),("family",["a","b"],0),
                                               ("cross",["b","c"],0),("mixed",["a"],1)]])
            db.executemany("INSERT INTO links VALUES(?,?,?,?)", [
                (day,"SB/a/c","g1",'["a","b"]'), (day,"SB/a/c","g2",'["b","c"]'), (day,"absent","g",'["a"]')])
        result = annual.directory_counts(annual.source(), day, day)
        self.assertEqual(result, {"p":{"terms":4,"campaigns":1},"q":{"terms":1,"campaigns":1},
                                  "a":{"terms":1,"campaigns":1},"b":{"terms":0,"campaigns":1},"c":{"terms":0,"campaigns":1}})

    def test_shared_brand_and_search_terms_preserve_attribution(self):
        (self.path.parent / "ad-group-names.json").write_text(
            json.dumps({"sid":6508,"names":{"SB/a/c/g":"真实名称"}}),encoding="utf-8")
        version = annual.source()
        terms, campaigns = annual.catalog_period(version,str(self.day),str(self.day))
        self.assertEqual(terms[0]["cost"],.1)
        self.assertTrue(terms[0]["outside"])
        campaign, = campaigns
        self.assertEqual(campaign["totals"]["cost"],10.3)
        group, = campaign["groups"]
        self.assertEqual(group["name"], "真实名称")
        self.assertEqual(group["parts"],{})
        self.assertEqual(group["related"],["child1","child2"])
        self.assertIsNone(annual.term_word(version,"k","2026-01-05","2026-01-06"))
        import os
        replacement = self.path.parent / "names-next.json"
        replacement.write_text(json.dumps({"sid":6508,"names":{"SB/a/c/g":"更新名称"}}),encoding="utf-8")
        os.replace(replacement, self.path.parent / "ad-group-names.json")
        _, fresh = annual.catalog_period(version, str(self.day), str(self.day))
        self.assertEqual(fresh[0]["groups"][0]["name"], "更新名称")

