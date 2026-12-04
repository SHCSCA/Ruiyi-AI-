"""Verify the weekday requirement and record real-shaped pilot evidence in isolation."""
from datetime import date, datetime, time, timedelta
from hashlib import sha256
import json
import os
import unittest
from unittest.mock import patch

from test_assemble_reconciliation import CHILD, SPEC
import test_pilot_auth as auth_fixture
from asin_matrix import build
from assemble_reconciliation import PACIFIC
from daily_inspection import progress, workdays
from operating_report_store import publish
from overview_evidence import DailyFact, OverviewEvidence
from pilot_auth import INSPECTION_PATH
from search_terms import change_marks, normalized_row, replace_lingxing_days
from warehouse import DSN_ENV, LISTING_ENV, SCOPE_ENV, SEARCH_DB_ENV, connect, initialize, store_identity

DSN = os.environ.get("RUIYI_AUDIT_INTEGRATION_DSN")


class InspectionCalendarTest(unittest.TestCase):
    def test_weekend_does_not_break_or_complete_the_three_workday_run(self):
        friday, saturday, sunday, monday, tuesday = (date(2026,12,day) for day in (4,5,6,7,8))
        pending = {day:{} for day in (friday,saturday,sunday,monday)}
        self.assertIsNone(progress(pending,monday)["qualified_dates"])
        qualified = progress({**pending,tuesday:{}},tuesday+timedelta(days=9))
        self.assertEqual(qualified["qualified_dates"],list(map(str,(friday,monday,tuesday))))


@unittest.skipUnless(DSN,"requires isolated PostgreSQL audit database")
class InspectionPostgresTest(unittest.TestCase):
    def test_roles_and_qualified_dates_require_accepted_daily_brief_and_search_evidence(self):
        auth = auth_fixture.AuthTest()
        self.addCleanup(auth.doCleanups)
        auth.setUp()
        root = auth.db.parent
        scope_path, listing_path, search = root/"inspection-scope.json", root/"inspection-listing.json", root/"inspection-search.sqlite3"
        store, sid = "FIXTURE-INSPECTION", 675119
        inspection_dates = workdays(datetime.now(PACIFIC).date()-timedelta(days=3))[::-1]
        data_days = [day-timedelta(days=1) for day in inspection_dates]
        spec = {**SPEC,"store_id":store,"lingxing_sid":sid,"end_date":str(data_days[0]),
                "inventory_date":str(inspection_dates[0])}
        scope_path.write_text(json.dumps(spec),encoding="utf-8")
        listing_path.write_text("{}",encoding="utf-8")
        matrix = build(spec)
        parent_by_child = {child:parent for parent,children in spec["parents"].items() for child in children}
        facts = DailyFact(total_sales="1.00",total_orders=1,spend="0",ad_orders=0,ad_clicks=0)
        report = OverviewEvidence(purpose="lingxing_overview_daily",store_id=store,parent_by_child=parent_by_child,
            sales_start_date=matrix.sales_start_date,sales_end_date=matrix.sales_end_date,
            facts={data_days[0]:dict.fromkeys(parent_by_child,facts)})
        with connect(DSN) as db:
            initialize(db)
            db.execute("INSERT INTO public.dwd_store_scope VALUES (%s,%s,%s)",store_identity(spec))
            for day in data_days[1:]:
                db.execute("INSERT INTO public.dwd_load_day VALUES (%s,%s,%s,now(),now(),0,0)",
                           (store,day,"b"*64))
                day_facts = json.dumps(dict.fromkeys(parent_by_child,facts.model_dump(exclude_none=True)))
                db.execute("""INSERT INTO public.dwd_operating_day VALUES
                    (%s,%s,%s,now(),%s,now(),%s,now(),%s::jsonb,false)""",
                    (store,day,"b"*64,"c"*64,"d"*64,day_facts))
        published = publish(DSN,spec,matrix,report,{"first_week":"a"*64})
        env = {DSN_ENV:DSN,SCOPE_ENV:str(scope_path),LISTING_ENV:str(listing_path),SEARCH_DB_ENV:str(search)}
        headers = auth.bearer("operator")
        viewer = auth.bearer("viewer")
        with (patch.dict(os.environ,env), patch("daily_inspection.datetime") as clock):
            for i,(today,day) in enumerate(zip(inspection_dates,data_days)):
                clock.now.return_value = datetime.combine(today,time(8),tzinfo=PACIFIC)
                self.assertEqual(auth.client.get(INSPECTION_PATH,headers=headers).json()["status"],"awaiting_search_terms")
                if i == 0:
                    other = root/"other-sid.sqlite3"
                    replace_lingxing_days(other,store,sid+1,{str(day):{}})
                    with patch.dict(os.environ,{SEARCH_DB_ENV:str(other)}):
                        self.assertEqual(auth.client.get(INSPECTION_PATH,headers=headers).json()["status"],"awaiting_search_terms")
                replace_lingxing_days(search,store,sid,{str(day):{}})
                draft = auth.client.get(INSPECTION_PATH,headers=headers).json()
                self.assertEqual((draft["status"],draft["report_date"],draft["evidence"]["negative_ready"]),("ready",str(day),0))
                self.assertFalse(auth.client.get(INSPECTION_PATH,headers=viewer).json()["can_record"])
                params = {"store_id":store,"revision":draft["revision"]}
                self.assertEqual(auth.client.post(INSPECTION_PATH,headers=viewer,json=params).status_code,403)
                if i == 1:
                    entry = normalized_row({"store_id":store,"report_date":str(day),"campaign_id":"321","ad_group_id":"654",
                        "target_asin":CHILD,"category":"shower","match_type":"PHRASE","keyword":"outdoor shower hose",
                        "clicks":"41","ad_orders":"0","ad_units":"0","spend":"3.14","ad_sales":"0"},store)
                    replace_lingxing_days(search,store,sid,{str(day):{entry[2]:entry}})
                    change_marks(search,store,[entry[2]],"TO_NEGATE")
                    stale = auth.client.post(INSPECTION_PATH,headers=headers,json=params)
                    self.assertEqual((stale.status_code,stale.json()["status"]),(409,"evidence_changed"))
                    draft = auth.client.get(INSPECTION_PATH,headers=headers).json()
                    evidence = draft["evidence"]
                    self.assertEqual(evidence["negative_ready"],1)
                    download = auth.client.get("/api/v1/ads/search-terms/export",headers=headers,params={
                        "store_id":store,"start_date":str(day),"end_date":str(day),
                        "view":"negative-handoff","revision":evidence["negative_revision"],
                    })
                    self.assertEqual(download.status_code,200)
                    self.assertEqual(evidence["negative_csv_sha256"],sha256(download.content).hexdigest())
                    params["revision"] = draft["revision"]
                recorded = auth.client.post(INSPECTION_PATH,headers=headers,json=params).json()
                self.assertEqual((recorded["status"],recorded["record"]["operator_id"]),("recorded","operator"))
                self.assertEqual(recorded["record"]["publication_sha256"],published["sha256"])
                repeated = auth.client.post(INSPECTION_PATH,headers=headers,json=params).json()
                self.assertEqual(repeated["record"],recorded["record"])
                self.assertEqual(recorded["qualified_dates"],
                                 None if i < 2 else list(map(str,inspection_dates)))
            clock.now.return_value += timedelta(days=1)
            end = auth.client.get(INSPECTION_PATH,headers=headers).json()
            self.assertEqual((end["status"],end["qualified_dates"]),
                             ("awaiting_daily_evidence",list(map(str,inspection_dates))))
        with connect(DSN) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM public.sys_pilot_inspection WHERE store_id=%s",
                                        (store,)).fetchone(),(3,))
