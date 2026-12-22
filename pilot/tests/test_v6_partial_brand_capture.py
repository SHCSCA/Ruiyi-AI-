"""Sparse intraday brand observations use an independent evidence path."""
from datetime import timedelta
import json
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, Mock, patch

from test_v6_mcp_brand import sample
from test_v6_mcp_product import DAY, NOW, SCOPE, reader
import v6_mcp_brand as brand
from v6_group_rollup import FIELDS
from v6_metrics import InvalidEvidence
import v6_recent_terms as recent

SUMMARY=dict(impressions="8",clicks="0",spends="0",sales="0",orders="0",
             ad_units=None,cpc="0",acos="0",roas="0")
ALL_NULL=dict.fromkeys(FIELDS)
SPARSE={**ALL_NULL,"impressions":0}
ZERO={**SUMMARY,"impressions":"0"}


def campaign(index,metrics=SPARSE,**changes):
    return {**sample(index),**metrics,**changes}


def envelope(rows,header=SUMMARY,total=None):
    data=dict(code=1,success=True,recordsFiltered=len(rows) if total is None else total,data=[header,*rows])
    return json.dumps(dict(code=1,success=True,data=data)).encode(),data


def collect(*replies,day=DAY,clock=lambda:NOW,allow_partial=True,allow_pending=True):
    return brand.collect(SCOPE,day,reader(*replies),clock,pause=lambda _:None,
                         allow_partial=allow_partial,allow_pending=allow_pending)


def opening():
    rows=[campaign(i+1,SUMMARY,impressions=v) for i,v in enumerate([4,3,1])]
    return envelope(rows+[campaign(i) for i in range(4,155)])


class Capture(unittest.TestCase):
    def test_real_shape_preserves_151_sparse_rows_and_three_complete_rows(self):
        reply=opening()
        with self.assertRaises(InvalidEvidence):
            brand._parse(SCOPE,DAY,1,reply[0])
        with self.assertRaises(InvalidEvidence):
            collect(reply,allow_partial=False)
        n,summary,rows=brand._parse(SCOPE,DAY,1,reply[0],allow_partial=True)
        self.assertEqual((n,len(rows)),(154,154))
        self.assertEqual(sum(brand.is_sparse(r) for r in rows),151)
        self.assertEqual([r[-9] for r in rows[:3]],[4,3,1])
        self.assertEqual([r[-8:-4] for r in rows[:3]],[(0,0,0,0)]*3)
        self.assertTrue(all(r[-4] is None for r in rows))
        self.assertTrue(all(r[-9:]==(0,)+(None,)*8 for r in rows[3:]))
        pages,totals=collect(reply)
        self.assertEqual((pages[0][2],pages[0][3],totals),(reply[0],rows,summary))
        self.assertEqual(totals["impressions"],8)
        # Replaying raw bytes yields exactly the same projection.
        replay=collect((pages[0][2],None),allow_pending=False)
        self.assertEqual(replay,(pages,totals))

    def test_no_partial_history_and_no_cross_midnight_commit(self):
        for age in (1,2):
            with self.assertRaises(InvalidEvidence):
                collect(opening(),day=DAY-timedelta(days=age))
            pages,_=collect(envelope([campaign(1,SUMMARY)]),day=DAY-timedelta(days=age))
            self.assertFalse(brand.is_sparse(pages[0][3][0]))
        times=iter([NOW,NOW,NOW+timedelta(days=1)])
        with self.assertRaisesRegex(InvalidEvidence,"business_day_changed"):
            collect(opening(),clock=lambda:next(times))

    def test_numeric_zero_impression_is_distinct_from_text_zero_and_false(self):
        # Header fields may be decimal strings even when the row is a JSON number.
        for value in (0,0.0):
            pages,head=collect(envelope([campaign(1,SUMMARY),campaign(2,impressions=value)]))
            metrics=pages[0][3][1][-9:]
            self.assertEqual(metrics,(0,)+(None,)*8)
            self.assertIs(type(metrics[0]),int)
            self.assertEqual(head["clicks"],0)
        for value in ("0","0.00"," 0 ",False,None):
            with self.subTest(value=value),self.assertRaises(InvalidEvidence):
                collect(envelope([campaign(1,SUMMARY),campaign(2,impressions=value)]))

    def test_raw_archive_replay_keeps_mixed_rows_and_excludes_real_complete_data(self):
        import v6_partial_brand as archive
        from v6_store import canonical,digest
        pages,header=collect(opening())
        body,attrs=archive._pack(SCOPE,DAY,pages)
        sha=digest(body)
        key=digest(canonical([SCOPE[0],"lingxing-mcp",brand.CAMPAIGN,sha,attrs]))
        restored,summary=archive._restore(SCOPE,DAY,key,NOW,NOW,body,sha,attrs)
        self.assertEqual(summary,header)
        self.assertEqual(restored["rows"],pages[0][3])
        self.assertEqual(sum(map(brand.is_sparse,restored["rows"])),151)
        full,_=collect(envelope([campaign(1,SUMMARY)]))
        with self.assertRaisesRegex(InvalidEvidence,"partial_brand_mixture"):
            archive._inspect(SCOPE,DAY,[p[:3] for p in full])

    def test_require_a_complete_campaign_and_unambiguous_summary(self):
        with self.assertRaisesRegex(InvalidEvidence,"brand_no_complete_campaign"):
            collect(envelope([campaign(1),campaign(2)],header=ZERO))
        rows=[campaign(1,SUMMARY),campaign(2)]
        for k in ("impressions","spends","sales","orders","clicks"):
            for replacement in [None,"—",False,"99"]:
                with self.subTest(key=k,value=replacement), self.assertRaises(InvalidEvidence):
                    collect(envelope(rows,header={**SUMMARY,k:replacement}))
            with self.assertRaises(InvalidEvidence):
                collect(envelope(rows,header={key:v for key,v in SUMMARY.items() if key!=k}))
        with self.assertRaises(InvalidEvidence):
            collect(envelope(rows,header={**SUMMARY,"ad_units":3}))
        pages,totals=collect(envelope([campaign(1,SUMMARY,ad_units=2),campaign(2)],
                                       header={**SUMMARY,"ad_units":2}))
        self.assertEqual(totals["ad_units"],2)
        self.assertIsNone(pages[0][3][1][-4])

    def test_sparse_key_presence_null_and_identity_are_not_coerced(self):
        def reject(candidate):
            with self.assertRaises(InvalidEvidence):
                collect(envelope([campaign(1,SUMMARY),candidate]))
        for k in FIELDS:
            with self.subTest(field=k):
                record=campaign(2)
                del record[k]
                reject(record)
                for invalid in ("", "-", "--", "—",False,True,1,"0.01"):
                    reject(campaign(2,**{k:invalid}))
                if k!="impressions":
                    reject(campaign(2,**{k:0}))
                    reject(campaign(2,**{k:"0"}))
        for changes in (dict(store_country="CA"),dict(store_name="other"),dict(profile_id="99"),
                        dict(key="wrong"),dict(creative_asins=["?"]),dict(sponsored_type="sd"),
                        dict(currency_code="EUR"),dict(report_date="2000-01-01")):
            reject(campaign(2,**changes))
        reject(campaign(2,ALL_NULL))
        reject(campaign(2,SUMMARY,clicks=None))
        reject(campaign(2,SUMMARY,spends="—"))
        reject(campaign(1))

    def test_real_zeros_empty_and_fully_pending_stay_distinct(self):
        pages,totals=collect(envelope([campaign(1,ZERO,ad_units=None)],header=ZERO))
        self.assertFalse(brand.is_sparse(pages[0][3][0]))
        self.assertEqual(pages[0][3][0][-9:-4],(0,0,0,0,0))
        self.assertEqual(totals["spends"],0)
        self.assertEqual(collect(envelope([],header=ZERO))[0][0][3],[])
        waiting,totals=collect(envelope([campaign(1,ALL_NULL)],header=ALL_NULL))
        self.assertFalse(brand.is_sparse(waiting[0][3][0]))
        self.assertEqual(waiting[0][3][0][-9:],(None,)*9)
        self.assertEqual(totals,ALL_NULL)

    def test_mixed_reports_can_span_pages_but_no_duplicate_or_missing_page(self):
        first=envelope([campaign(i) for i in range(1,201)],total=201)
        second=envelope([campaign(201,SUMMARY)],total=201)
        pages,_=collect(first,second)
        self.assertEqual([len(p[3]) for p in pages],[200,1])
        self.assertEqual(sum(brand.is_sparse(r) for p in pages for r in p[3]),200)
        first_complete=envelope([campaign(1,SUMMARY)]+[campaign(i) for i in range(2,201)],total=201)
        pages,_=collect(first_complete,envelope([campaign(201)],total=201))
        self.assertTrue(brand.is_sparse(pages[1][3][0]))
        for bad in (envelope([campaign(1,SUMMARY)],total=201),
                    envelope([campaign(201,SUMMARY)],total=201,header=ZERO),
                    envelope([],total=201),
                    envelope([campaign(201,SUMMARY),campaign(202)],total=202),
                    envelope([campaign(201,ALL_NULL)],header=ALL_NULL,total=201)):
            with self.assertRaises(InvalidEvidence):
                collect(first,bad)


class Tick(unittest.TestCase):
    def setUp(self):
        self.scope=SCOPE
        self.today=DAY
        self.sealed={}
        self.db=MagicMock(autocommit=True,closed=False)
        self.db.execute.side_effect=self.query
        self.partial=Mock(return_value={"status":"partial","rows":154,"reused":False})
        self.pending=SimpleNamespace(already_seen=Mock(return_value=False),save=Mock(return_value={"status":"pending"}))
        self.enterContext(patch.dict(sys.modules,{"v6_partial_brand":SimpleNamespace(save=self.partial),
                                                 "v6_pending_metrics":self.pending}))
        self.write=self.enterContext(patch.object(brand,"_write",return_value={"rows":1}))
        self.enterContext(patch.object(brand,"_scope",side_effect=lambda _:self.scope))
        self.enterContext(patch.object(brand,"_day",side_effect=lambda _:self.today))

    def query(self,sql,args=None):
        cursor=MagicMock()
        if "pg_try_advisory_xact_lock" in sql:
            cursor.fetchone.return_value=(True,)
        elif "pg_database_size" in sql:
            cursor.fetchone.return_value=(NOW,10)
        elif "max(last_seen)" in sql:
            return list(self.sealed.items())
        elif "clock_timestamp()" in sql:
            cursor.fetchone.return_value=(NOW,)
        else:
            raise AssertionError("unexpected query")
        return cursor

    def test_partial_cannot_enter_sealed_or_pending_only_tables(self):
        response=brand.tick(self.db,reader(opening()),age=0)
        self.assertEqual(response,dict(status="pending",partial=True,rows=154,reused=False))
        self.partial.assert_called_once()
        db,scope,day,pages,totals=self.partial.call_args.args
        self.assertEqual((db,scope,day),(self.db,SCOPE,DAY))
        self.assertEqual(len(pages[0][3]),154)
        self.assertEqual(totals["impressions"],8)
        self.assertEqual(self.partial.return_value["status"],"partial")
        self.write.assert_not_called()
        self.pending.save.assert_not_called()
        self.pending.already_seen.assert_not_called()
        # The partial save is not an hourly checkpoint. A complete day can be
        # loaded again during the same hour, then the sealed ledger wins.
        complete=brand.tick(self.db,reader(envelope([campaign(1,SUMMARY)])),age=0)
        self.assertEqual(complete,dict(status="committed",rows=1))
        self.write.assert_called_once()
        self.assertEqual(self.write.call_args.kwargs,{"brand":True})
        self.sealed[DAY]=NOW
        source=reader()
        self.assertEqual(brand.tick(self.db,source,age=0),dict(status="idle"))
        source.fetch.assert_not_called()

    def test_pending_uses_unchanged_evidence_path(self):
        waiting=envelope([campaign(1,ALL_NULL)],header=ALL_NULL)
        self.assertEqual(brand.tick(self.db,reader(waiting),age=0),{"status":"pending"})
        self.pending.save.assert_called_once()
        self.partial.assert_not_called()
        self.write.assert_not_called()

    def test_sparse_history_and_malformed_data_cannot_write(self):
        for age in (1,2):
            with self.assertRaises(InvalidEvidence):
                brand.tick(self.db,reader(opening()),age=age)
        with self.assertRaises(InvalidEvidence):
            brand.tick(self.db,reader(envelope([campaign(1),campaign(2)],header=ZERO)),age=0)
        self.partial.assert_not_called()
        self.write.assert_not_called()

    def test_invalid_save_status_and_midnight_roll_back(self):
        self.partial.return_value={"status":"committed"}
        with self.assertRaisesRegex(InvalidEvidence,"invalid_partial_brand_status"):
            brand.tick(self.db,reader(opening()),age=0)
        self.assertIs(self.db.transaction.return_value.__exit__.call_args.args[0],InvalidEvidence)
        self.partial.return_value={"status":"partial"}
        self.today=DAY+timedelta(days=1)
        with self.assertRaisesRegex(InvalidEvidence,"business_day_changed"):
            brand.tick(self.db,reader(opening()),age=0)
        self.assertIs(self.db.transaction.return_value.__exit__.call_args.args[0],InvalidEvidence)
        self.write.assert_not_called()

    def test_retry_is_300_seconds_not_an_hour(self):
        with patch.object(recent,"tick",return_value={"status":"idle"}), \
             patch("v6_mcp_product.tick",return_value={"status":"idle"}), \
             patch.object(brand,"tick",return_value={"status":"pending","partial":True}) as attempt:
            self.assertEqual(recent.cycle(self.db,pause=lambda _:None),300)
            self.assertEqual([c.kwargs["age"] for c in attempt.call_args_list],[0,1,2])
