"""Exercise a real append-only F manifest, the approval view and atomic rollback."""
from datetime import date, timedelta
import os
import unittest
from unittest.mock import patch
import test_v6_focus_openapi as raw
import test_v6_focus_schema as demo
import v6_focus_recheck as check
import v6_focus_recheck_schema as ddl
from v6_metrics import PT, InvalidEvidence
from v6_store import canonical, connect
from v6_focus_release import head
from v6_release import manifest_hash

DAY=timedelta(days=1)


class Calendar(unittest.TestCase):
    def test_rechecks_cannot_revisit_an_open_date_or_expand_a_period(self):
        today=date(2026,12,21)
        a=demo.OLD
        expected={today-age*DAY:age for age in (*range(1,15),30)}
        self.assertEqual(check.targets(today,a-31*DAY,set()),expected)
        self.assertEqual(check.targets(today,a-31*DAY,{(d,k) for d,k in expected.items()}),{})
        self.assertEqual(check.targets(today,a-31*DAY,set(),(a-DAY,a)),{a-DAY:9,a:8})
        self.assertEqual(check.targets(today,a-31*DAY,set(),(today-2*DAY,today-DAY)),
                         {today-2*DAY:2,today-DAY:1})
        with self.assertRaisesRegex(InvalidEvidence,"invalid_recheck_interval"):
            check.targets(today,today-365*DAY,set(),(today-61*DAY,today-60*DAY))
        self.assertEqual(check.targets(today,today-365*DAY,set(),(today-60*DAY,today-60*DAY)),
                         {today-60*DAY:60})
        for x,y in [(a,today),(a,a-DAY),(a-12*DAY,a),(a-32*DAY,a)]:
            with self.assertRaises(InvalidEvidence):check.targets(today,a-31*DAY,set(),(x,y))

    def test_manual_without_pin_has_no_read_or_write(self):
        with patch.object(check.cap,'_service'),self.assertRaisesRegex(InvalidEvidence,'invalid_recheck_approval'):
            check.run(None,interval=(demo.OLD,demo.OLD))


def document():
    doc=raw.document()
    for row in doc["data"]["list"]:
        row["sids"]=[demo.SID]
        for field in ("asins","parent_asins","price_list"):
            for item in row[field]:
                if "sid" in item:item["sid"]=demo.SID
    return canonical(doc).encode()


class Atomic(unittest.TestCase):
    def test_history_is_admitted_only_by_a_complete_revision(self):
        dsn=os.getenv("RUIYI_V6_INTEGRATION_DSN")
        if not dsn:self.skipTest("requires local disposable PostgreSQL")
        demo._target(dsn)
        with connect(dsn) as db,db.transaction(force_rollback=True):
            now=check.cap._clock(db)
            today=now.astimezone(PT).date()
            new=today-7*DAY
            midnight=demo.bounds(new)[0]
            self.enterContext(patch.multiple(demo,OLD=new-DAY,NEW=new,OLD_AT=midnight+demo.SECOND,
                                             NEW_AT=midnight+timedelta(minutes=3)))
            self.enterContext(patch.object(check.publication,"EFFECTIVE",new))
            demo._fixtures(db)
            db.execute("""ALTER TABLE lx_source.receipt ADD COLUMN object_name text,
                       ADD COLUMN content bytea,ADD COLUMN byte_sha256 text,
                       ADD COLUMN received_at timestamptz DEFAULT clock_timestamp()""")
            demo.schema.install(db)
            demo.FocusSchema()._populate(db)
            ddl.install(db,role=None)
            mapping={demo.OLD:demo.ARCHIVE}
            for i in range((today-demo.OLD).days):
                mapping[demo.OLD+(i+1)*DAY]=demo.digest("seed"+str(i))
            latest=demo.bounds(today)[0]
            legacy=dict(store_id=demo.STORE,sid=demo.SID,stage="preview",release_id=demo.ANCHOR_ID,
                        published=latest-timedelta(seconds=30),batches={demo.OLD:demo.ARCHIVE})
            scope=(demo.STORE,demo.SID,'4321')
            db.execute("""INSERT INTO v6.focus_manifest
               (store_id,sid,scope_id,legacy_release_id,first_day,effective_day,last_day,
                product_received_at,published_at,batches,manifest_sha256)
               VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s::jsonb,%s)""",
               (demo.STORE,demo.SID,demo.SCOPE,demo.ANCHOR_ID,demo.OLD,demo.NEW,today,
                latest,latest,canonical({str(d):v for d,v in mapping.items()}),
                manifest_hash('preview',demo.STORE,demo.SCOPE,mapping)))
            with patch.object(check.publication,"FIRST",demo.OLD),patch.object(check.cap,"_context",return_value=legacy):
                prior=head(db,legacy)
                before=check._rows(db,prior,demo.OLD)
                stamp=latest+(now-latest)/2
                obs=check.Observation(stamp,document())
                def apply():
                    return check._apply(db,scope,legacy,prior,{demo.OLD:0},{demo.OLD:obs},
                                        latest,now)
                # Corrupt only the *last* readback. Roll back all original bytes,
                # materialized rows, authorizations and the manifest together.
                real=check._rows
                def bad_read(db,ctx,day):
                    items=real(db,ctx,day)
                    if ctx['release_id']!=prior['release_id']:
                        items[0]['amount']=1
                    return items
                with self.assertRaisesRegex(InvalidEvidence,'recheck_readback_difference'),db.transaction(), \
                     patch.object(check,'_rows',side_effect=bad_read):
                    apply()
                self.assertEqual(head(db,legacy),prior)
                self.assertEqual(db.execute("SELECT count(*) FROM v6.focus_recheck").fetchone(),(0,))
                self.assertEqual(db.execute("SELECT count(*) FROM lx_source.receipt WHERE content IS NOT NULL").fetchone(),(0,))
                result=apply()
                self.assertEqual(result['status'],'revised')
                current=head(db,legacy)
                self.assertEqual(current['product_received_at'],prior['product_received_at'])
                self.assertEqual(real(db,prior,demo.OLD),before)
                self.assertEqual(len(real(db,current,demo.OLD)),28)
                self.assertNotEqual(current['batches'][demo.OLD],demo.ARCHIVE)
                self.assertEqual(db.execute("SELECT count(*) FROM v6.focus_recheck").fetchone(),(1,))
                self.assertEqual(db.execute("SELECT count(*) FROM lx_source.receipt WHERE content IS NOT NULL").fetchone(),(1,))
                # A later version inherits exactly one approved historical day.
                subsequent={**current['batches'],today:demo.digest('later-seed')}
                check._new_manifest(db,current,subsequent)
                newest=head(db,legacy)
                check.publication._verify_dates(db,newest,demo.OLD,demo.OLD)
                self.assertEqual(real(db,newest,demo.OLD),real(db,current,demo.OLD))
