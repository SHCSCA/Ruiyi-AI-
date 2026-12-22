"""Pacific rolling-window validation. No network access or production identities."""
from datetime import date, timedelta
import gzip
import hashlib
import os
import unittest
from unittest.mock import MagicMock, patch

from test_v6_store import DSN, SID, item, page
import v6_context
import v6_local_close as close
import v6_queue as queue
import v6_release as release
import v6_store as store
from v6_metrics import InvalidEvidence, PERFORMANCE, PT, bounds

SHOP = 'GOTONOVO-US'
SCOPE = release.product_scope(SID)
CTX = dict(store_id=SHOP, scope_id=SCOPE, sid=SID, stage='preview')
ENV = {'RUIYI_V6_DEPLOYMENT': 'gotonovo-us-test', 'RUIYI_V6_RECENT_DAYS': '3'}
DAY = timedelta(days=1)


def prior(day):
    return dict(intraday=True, first=day-DAY, last=day, closed_through=day-DAY,
                published=bounds(day)[1]-timedelta(minutes=3), stage='preview',
                release_id=6, batches={day-DAY:'closed', day:'live'})


def task(day, age=0, phase=None):
    return queue.Task(SHOP, PERFORMANCE, SCOPE, day-age*DAY,
                      phase or ('manual' if age else 'intraday'), bounds(day)[0])


class LocalClose(unittest.TestCase):
    def test_calendar_not_fixed_24_hours(self):
        for day,hours in ((date(2026,3,8),23), (date(2026,11,1),25), (date(2026,12,14),24)):
            self.assertEqual(bounds(day)[1]-bounds(day)[0],timedelta(hours=hours))
            self.assertIsNone(close._candidate(prior(day),day))
            self.assertEqual(close._candidate(prior(day),day+DAY),day)
            for age in (0,1,2):
                close.validate_lease(task(day+DAY,age),day+DAY)
            with self.assertRaisesRegex(InvalidEvidence,'outside_window'):
                close.validate_lease(task(day+DAY,3),day+DAY)
            with self.assertRaisesRegex(InvalidEvidence,'outside_slot'):
                close.validate_lease(task(day,1),day+DAY)

    def test_no_invented_day_or_unbound_deployment(self):
        today=date(2026,12,14)
        for prev in (None, prior(today-2*DAY), prior(today+DAY),
                     dict(prior(today-DAY),batches={}),
                     dict(prior(today-DAY),closed_through=today-DAY),
                     dict(prior(today-DAY),stage='verified')):
            with self.assertRaises(InvalidEvidence):
                close._candidate(prev,today)
        db=MagicMock()
        db.info.dbname='ruiyi'
        for env,store_id,stage in ((dict(ENV,RUIYI_V6_RECENT_DAYS="1"),SHOP,'preview'),
                                   (dict(ENV,RUIYI_V6_DEPLOYMENT=''),SHOP,'preview'),
                                   (ENV,'Other','preview'),(ENV,SHOP,'verified')):
            with patch.dict(os.environ,env), self.assertRaisesRegex(InvalidEvidence,'not_authorized'):
                close._binding(db,store_id,SCOPE,stage)
        with patch.dict(os.environ,ENV), patch.object(v6_context,'binding',return_value=CTX):
            self.assertEqual(close._binding(db,SHOP,SCOPE,'preview'),CTX)
            with self.assertRaisesRegex(InvalidEvidence,'scope_mismatch'):
                close._binding(db,SHOP,'other','preview')
            db.info.dbname='other'
            with self.assertRaisesRegex(InvalidEvidence,'not_authorized'):
                close._binding(db,SHOP,SCOPE,'preview')

    def test_cannot_reuse_pair_tasks_or_revise_before_today(self):
        today=date(2026,11,2)
        for job in (None,task(today,1,'close'),task(today,2,'rolling14'),task(today,15,'rolling60')):
            with self.assertRaises(InvalidEvidence):
                close.validate_lease(job,today)
        with patch.object(close,'_binding',return_value=CTX):
            with self.assertRaisesRegex(InvalidEvidence,'requires_live'):
                close.validate_publication(None,SHOP,SCOPE,'preview',prior(today-DAY),today,task(today,1))
            self.assertIsNone(close.validate_publication(None,SHOP,SCOPE,'preview',prior(today),today,task(today,1)))

    def test_read_exact_previous_original_and_reject_tamper(self):
        day=date(2026,11,1)
        stamp=bounds(day)[1]-timedelta(minutes=4)
        src=page([item('B123456789')], day=str(day), at=stamp.isoformat())
        zipped=gzip.compress(src.body)
        q=src.meta['request']
        receipt=(1,q,store.digest(store.canonical(q)),stamp,1,1,zipped,hashlib.sha256(zipped).digest(),src.meta['sha256'])
        db=MagicMock()
        meta=(stamp,'response',1,1)
        db.execute.return_value.fetchall.return_value=[receipt]
        with patch.object(close,'verify_page_rows') as verify:
            close._originals(db,SCOPE,day,'source',meta)
            verify.assert_called_once()
            self.assertEqual(verify.call_args.args[1:3],('source',1))
            for changed in ([],[receipt,receipt],[(2,*receipt[1:])],
                            [(*receipt[:5],2,*receipt[6:])],
                            [(*receipt[:3],bounds(day)[1],*receipt[4:])],
                            [(*receipt[:7],b'bad',receipt[-1])],
                            [(*receipt[:-1],'a'*64)]):
                db.execute.return_value.fetchall.return_value=changed
                with self.assertRaises(InvalidEvidence):
                    close._originals(db,SCOPE,day,'source',meta)
            verify.assert_called_once()

    def test_source_or_projection_mismatch_does_not_advance(self):
        today=date(2026,11,2)
        day=today-DAY
        db=MagicMock()
        db.execute.return_value.fetchone.return_value=(True,)
        self.enterContext(patch.object(close,'_binding',return_value=CTX))
        meta=self.enterContext(patch.object(close,'checked'))
        self.enterContext(patch.object(close,'projection'))
        self.enterContext(patch.object(close,'_originals'))
        typed=self.enterContext(patch('v6_readiness._typed'))
        for kind,status,ok in [('response','blocked',False),('extracted','pass',False),('response','pass',True)]:
            meta.return_value={day:(bounds(day)[1]-timedelta(minutes=5),kind,1,1)}
            typed.return_value=[dict(status=status)]
            args=(db,SHOP,SCOPE,'preview',prior(day),today,task(today))
            if ok:
                self.assertEqual(close.validate_publication(*args),day)
                self.assertEqual(meta.call_args.args[-1],{day:'live'})
                self.assertEqual(typed.call_args.args[1]['first'],day)
            else:
                with self.assertRaises(InvalidEvidence):
                    close.validate_publication(*args)

    def test_freshness_check_is_scoped_to_today_and_all_pages(self):
        today=date(2026,12,14)
        slot=bounds(today)[0]
        now=slot+timedelta(minutes=5)
        db=MagicMock()
        db.execute.return_value.fetchone.return_value=(True,)
        close.validate_capture(db,'key',today-DAY,(now,'response',12,2),slot,today,now)
        sql,params=db.execute.call_args.args
        self.assertIn('bool_and',sql)
        self.assertIn("(p.request->>'start_date') IS NOT DISTINCT FROM",sql)
        self.assertIn("(p.request->>'end_date') IS NOT DISTINCT FROM",sql)
        self.assertEqual(params,(2,slot,now,str(today-DAY),str(today-DAY),now,'key'))
        db.execute.return_value.fetchone.return_value=(False,)
        for stamp in (now,slot-timedelta(seconds=1)):
            with self.assertRaises(InvalidEvidence):
                close.validate_capture(db,'key',today-DAY,(stamp,'response',12,2),slot,today,now)

    def test_hourly_change_is_bound_to_the_requested_manifest_not_a_later_version(self):
        end=date(2026,11,2)
        db=MagicMock()
        batches={end-2*DAY:'first',end-DAY:'second',end:'third'}
        sha=release.manifest_hash("preview",SHOP,SCOPE,batches)
        header=MagicMock()
        header.fetchone.return_value=(9,min(batches),end,sha,True,end-DAY,bounds(end)[0])
        records=MagicMock()
        records.fetchall.return_value=[(d,bid,bid!='first') for d,bid in batches.items()]
        db.execute.side_effect=[header,records]
        with patch.dict(os.environ,ENV):
            self.assertEqual(release.head(db,SHOP,SCOPE,release_id=9)['local_closed_days'],(end-DAY,))
        sql,args=db.execute.call_args.args
        self.assertEqual(args,(9,SHOP,SCOPE)*2)
        self.assertIn('p.release_id<=%s',sql)
        self.assertIn('(d.report_date,d.batch_id) IN',sql)
        self.assertIn('cardinality(p.check_ids)=0',sql)
        self.assertIn("p.reason='manual'",sql)


@unittest.skipUnless(DSN,'requires isolated PostgreSQL')
class _LocalFixture(unittest.TestCase):
    lag = 1

    def setUp(self):
        self.db=db=self.enterContext(store.connect(DSN))
        self.assertRegex(db.info.dbname,r'^(?:test_[a-z0-9_]+|[a-z][a-z0-9_]*_test)$')
        self.enterContext(db.transaction(force_rollback=True))
        store.install(db,SHOP,SID)
        queue.install(db)
        release.install(db)
        self.enterContext(patch.dict(os.environ,ENV))
        # Only the physical deployment marker is replaced in the synthetic cluster.
        self.enterContext(patch.object(close,'_binding',return_value=CTX))
        self.today=db.execute('SELECT clock_timestamp()').fetchone()[0].astimezone(PT).date()
        self.yesterday=self.today-DAY
        last=self.today-self.lag*DAY
        stamp=bounds(last)[1]-timedelta(minutes=10)
        batches={d:self.ingest(d,stamp) for d in (last-2*DAY,last-DAY,last)}
        db.execute("UPDATE v6.sys_batch SET verified_at=received_at+interval '1 second' WHERE store_id=%s",(SHOP,))
        sha=release.manifest_hash('preview',SHOP,SCOPE,batches)
        pin=db.execute("""INSERT INTO v6.sys_release(store_id,scope_id,first_day,last_day,
            is_intraday,published_at,manifest_sha256) VALUES (%s,%s,%s,%s,true,%s,%s) RETURNING release_id""",
            (SHOP,SCOPE,min(batches),max(batches),stamp+timedelta(minutes=1),sha)).fetchone()[0]
        for day,bid in batches.items():
            db.execute("""INSERT INTO v6.sys_release_day(release_id,store_id,scope_id,report_date,batch_id)
                       VALUES (%s,%s,%s,%s,%s)""",(pin,SHOP,SCOPE,day,bid))
        db.execute("""INSERT INTO v6.sys_release_proof(release_id,stage,changed_on,check_ids,reason,last_closed)
                      VALUES (%s,'preview',%s,'{}','replay',%s)""",(pin,list(batches),last-DAY))
        self.before=release.head(db,SHOP,SCOPE)

    def ingest(self,day,at,amount='10'):
        data=page([{**item("B123456789"),'amount':amount}],day=str(day),at=at.isoformat())
        return store.ingest(self.db,SHOP,SID,[data])['batch']

    def publish(self,age):
        job=task(self.today,age)
        key=queue.enqueue(self.db,job)
        lease=queue.claim(self.db,'fixture',store_id=SHOP,endpoint=PERFORMANCE,
                          scope_id=SCOPE,task_key=key,lease_seconds=120)
        self.assertIsNotNone(lease)
        with self.db.transaction():
            now=self.db.execute('SELECT clock_timestamp()').fetchone()[0]
            bid=self.ingest(job.report_date,now,'15')
            return release.append(self.db,SHOP,SCOPE,{job.report_date:bid},lease=lease)


class DowntimePostgres(_LocalFixture):
    lag=3

    def test_restart_after_two_missed_days_with_exactly_three_real_receipts(self):
        old=self.before
        close.validate_schedule(self.db,CTX)
        for age in (2,1,0):
            current=self.publish(age)
            self.assertEqual(current['last'],self.today-age*DAY)
            self.assertEqual(current['closed_through'],self.today-max(age,1)*DAY)
            self.assertEqual(current['intraday'],age==0)
            self.assertEqual({d:current['batches'][d] for d in old['batches']},old['batches'])
            close.validate_schedule(self.db,CTX)
        self.assertEqual(release.head(self.db,SHOP,SCOPE,release_id=old['release_id']),old)
        self.assertEqual(current['local_closed_days'],(self.today-3*DAY,self.today-2*DAY,self.yesterday))
        self.assertEqual(self.db.execute('SELECT count(*) FROM v6.sys_batch').fetchone(),(6,))
        self.assertEqual(self.db.execute('SELECT count(*) FROM v6.sys_revision').fetchone(),(0,))
        self.assertEqual(self.db.execute('SELECT sum(cardinality(check_ids)) FROM v6.sys_release_proof').fetchone(),(0,))

    def test_cannot_skip_a_missing_date_or_change_the_frozen_day(self):
        for age in (0,1,3):
            with self.assertRaises(InvalidEvidence):
                self.publish(age)
        self.assertEqual(release.head(self.db,SHOP,SCOPE),self.before)
        self.assertEqual(self.db.execute('SELECT count(*) FROM v6.sys_batch').fetchone(),(3,))


class LocalClosePostgres(_LocalFixture):
    def test_rollover_and_two_single_receipts_no_fabricated_check(self):
        import v6_data_routes as routes
        def calendar_state(record):
            ctx={**CTX,**record}
            checks=[{'first':self.yesterday,'last':self.yesterday,'status':'pending'}]
            view=routes._rolling_window(self.db,ctx,checks)
            result=routes._recheck_days(self.db,ctx)['items']
            self.assertEqual(routes._closed_coverage(self.db,ctx),dict(days=3,native=3,matched=0))
            self.assertEqual(checks[0]['status'],'pending')
            self.assertEqual(checks[0]['single_receipt_days'],1)
            return result[0]['status'],view['carried_days']
        close.validate_schedule(self.db,CTX)
        old=self.before
        self.assertEqual(old['local_closed_days'],())
        carried=self.publish(0)
        self.assertEqual(carried['closed_through'],self.yesterday)
        self.assertEqual(carried['batches'][self.yesterday],old['batches'][self.yesterday])
        self.assertEqual(carried['local_closed_days'],(self.yesterday,))
        self.assertEqual(calendar_state(carried),('carried',1))
        new=self.publish(1)
        self.assertNotEqual(new['batches'][self.yesterday],old['batches'][self.yesterday])
        self.assertEqual(new['local_closed_days'],(self.yesterday,))
        self.assertEqual(calendar_state(new),('single',0))
        self.assertEqual(calendar_state(carried),('carried',1))
        last=self.publish(2)
        self.assertEqual(last['local_closed_days'],(self.today-2*DAY,self.yesterday))
        self.assertEqual(release.head(self.db,SHOP,SCOPE,release_id=old['release_id']),old)
        self.assertEqual(release.head(self.db,SHOP,SCOPE,release_id=carried['release_id']),carried)
        self.assertEqual(self.db.execute('SELECT count(*) FROM v6.sys_batch').fetchone(),(6,))
        self.assertEqual(self.db.execute('SELECT count(*) FROM v6.sys_reconciliation').fetchone(),(0,))
        self.assertEqual(self.db.execute('SELECT sum(cardinality(check_ids)) FROM v6.sys_release_proof').fetchone(),(0,))
        self.assertEqual(self.db.execute('SELECT count(*) FROM v6.sys_revision').fetchone(),(2,))
        with self.assertRaisesRegex(InvalidEvidence,'outside_window'):
            self.publish(3)
        self.assertEqual(release.head(self.db,SHOP,SCOPE),last)
        self.assertEqual(self.db.execute('SELECT count(*) FROM v6.sys_batch').fetchone(),(6,))

    def test_corrupt_carry_rolls_new_capture_back_in_one_transaction(self):
        bid=self.before['batches'][self.yesterday]
        self.db.execute("""UPDATE v6.dwd_product_performance_daily SET spend=99
                           WHERE batch_id=%s AND report_date=%s""",(bid,self.yesterday))
        with self.assertRaisesRegex(InvalidEvidence,'projection_mismatch'):
            self.publish(0)
        self.assertEqual(release.head(self.db,SHOP,SCOPE),self.before)
        self.assertEqual(self.db.execute('SELECT count(*) FROM v6.sys_batch').fetchone(),(3,))

    def test_reference_rejects_title_or_digest_drift_and_keeps_prior_release(self):
        bid=self.before['batches'][self.yesterday]
        valid=self.db.execute(f"""SELECT d.raw_payload ? '_lx_ref_v1',NOT d.raw_payload ? 'spend',
             o.raw_payload ? 'spend', {store.product_payload_matches()}
             FROM v6.dwd_product_performance_daily d JOIN v6.ods_record o USING(batch_id,page_no,row_no)
             WHERE d.batch_id=%s""",(bid,)).fetchall()
        self.assertEqual(valid,[(True,True,True,True)])
        for column in ('_lx_ref_v1','item_name'):
            with self.db.transaction(force_rollback=True):
                self.db.execute("""UPDATE v6.dwd_product_performance_daily SET
                     raw_payload=jsonb_set(raw_payload,ARRAY[%s::text],to_jsonb('invalid'::text))
                     WHERE batch_id=%s""",(column,bid))
                with self.assertRaisesRegex(InvalidEvidence,'projection_mismatch'):
                    self.publish(0)
                self.assertEqual(release.head(self.db,SHOP,SCOPE),self.before)
                self.assertEqual(self.db.execute('SELECT count(*) FROM v6.sys_batch').fetchone(),(3,))
