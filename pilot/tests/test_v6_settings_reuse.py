"""SP setting observation identity and an optional rollback-only PostgreSQL exercise."""
from dataclasses import replace
from datetime import date,timedelta
from decimal import Decimal
import gzip
import os
from pathlib import Path
from unittest import TestCase
from unittest.mock import Mock, patch

import lx_collect as collect
from lx_collect_routes import Job,PATHS
from lx_contract import V3_VERSION
from v6_metrics import InvalidEvidence,PT,bounds
import v6_settings_reuse as reuse
from v6_store import Page,canonical,digest,scope_of


STORE,SID,PROFILE="GOTONOVO-US",6508,"7654321"
DAY=date(2026,11,1)
AT=bounds(DAY)[0]+timedelta(hours=1,minutes=5)
HOUR=timedelta(hours=1)
A,B,C=map(digest,("first receipt","second receipt","third receipt"))
DDL=Path(reuse.__file__).with_suffix(".sql").read_text("utf-8")


def campaign(i):
    return dict(profile_id=int(PROFILE),campaign_id=i,daily_budget="10.10",state="enabled",
                bidding='{"adjustments":[{"predicate":"top","percentage":0}]}')


def pages(parts,*,at=AT,endpoint=48,profile=PROFILE,trace="a"):
    job=Job(endpoint,SID,str(at.astimezone(PT).date()),profile)
    progress=collect._Progress()
    result=[]
    for n,rows in enumerate(parts,1):
        stamp=at+timedelta(seconds=n-1)
        request=job.request(1000,n,progress.count,progress.cursor)
        response=dict(code=0,total=sum(map(len,parts)),data=rows,trace_id=trace+str(n))
        if n<len(parts):
            response["next_token"]="cursor-"+trace+str(n)
        raw=canonical(response).encode()
        meta=collect._receipt(job,request,stamp.isoformat(),progress,collect._safe_body(raw),raw,1000)
        result.append(Page.parse(dict(meta,capture_state="complete"),raw))
    return result


def sign(parts,**opts):
    return reuse._signature(pages(parts,**opts),opts.get("endpoint",48),SID,PROFILE,DAY)[0]


class SettingReuse(TestCase):
    def setUp(self):
        self.db=Mock()
        self.db.execute.side_effect=self.query
        self.verify=Mock()
        self.parts=[[campaign(11)],[campaign(12)]]
        self.fresh=pages(self.parts,at=AT+HOUR,trace="b")
        scope=dict(scope_of(PATHS[48],dict(sid=SID)),profile_id=PROFILE)
        header=(STORE,SID,digest(canonical(scope)),scope,DAY)
        self.batch=(*header,AT+HOUR+timedelta(seconds=1),None,2,2,"99")
        self.source=(*header,AT+timedelta(seconds=1),AT+timedelta(seconds=2),2,2,"99")
        self.owner=(A,2,2)
        self.earlier=[(1,1,2,AT),(2,1,2,AT+timedelta(seconds=1))]
        self.written=[(i,len(p.data),p.observed,p.meta["sha256"],digest(canonical(p.meta["request"])))
                      for i,p in enumerate(self.fresh,1)]

    def query(self,q,args):
        cursor=Mock()
        if q==reuse._HEADER:
            cursor.fetchone.return_value=self.source if args[0]==A else self.batch
        elif q==reuse._OWNER:
            cursor.fetchone.return_value=self.owner
        elif "FROM v6.ods_response" in q:
            cursor.fetchall.return_value=self.written if "request_sha256" in q else self.earlier
        elif "INSERT INTO v6.ods_setting_reference" in q:
            cursor.fetchone.return_value=args[:2]
        elif "pg_advisory_xact_lock" not in q:
            self.fail("unexpected database operation")
        return cursor

    def plan(self):
        with patch.object(reuse,"installed",return_value=True):
            return reuse.plan(self.db,B,self.fresh,verify_page_rows=self.verify)

    def test_observation_envelopes_are_independent_of_row_content_and_clocks(self):
        self.assertEqual(AT.astimezone(PT).hour,(AT+HOUR).astimezone(PT).hour)
        self.assertEqual(sign(self.parts),sign(self.parts,at=AT+HOUR,trace="b"))
        self.assertNotEqual(pages(self.parts)[0].body,self.fresh[0].body)
        self.assertNotEqual(pages(self.parts)[1].meta["request"],self.fresh[1].meta["request"])
        chosen=self.plan()
        self.assertEqual((chosen.reused,chosen.batch,chosen.owner),(True,B,A))
        self.assertEqual([c.args[1:] for c in self.verify.call_args_list],
                         [(A,1,self.fresh[0],1),(A,2,self.fresh[1],1)])
        reuse.record(self.db,chosen)
        self.assertEqual(self.db.execute.call_args.args[1][:2],(B,A))

    def test_all_five_types_and_private_or_nested_changes_are_not_collapsed(self):
        for ep,name in [(48,None),(49,"ad_group_id"),(50,"ad_id"),(51,"keyword_id"),(52,"target_id")]:
            row=campaign(1)
            if name:
                row.update(ad_group_id=36)
                row[name]=40
            without=sign([[row]],endpoint=ep)
            for value in (None,False,Decimal("0.00000000000000001"),{"unexpected":[1,2]}):
                self.assertNotEqual(without,sign([[dict(row,extra=value)]],endpoint=ep))
        with patch("v6_store.nested",return_value={"future":[True]}):
            changed=sign(self.parts)
        self.assertNotEqual(changed,sign(self.parts))
        self.assertNotEqual(sign(self.parts),sign(self.parts[::-1]))
        self.assertNotEqual(sign(self.parts),sign([self.parts[0]+self.parts[1]]))

    def test_first_copy_and_legacy_paths(self):
        self.owner=None
        selection=self.plan()
        self.assertFalse(selection.reused)
        self.assertEqual(selection.owner,B)
        self.verify.assert_not_called()
        reuse.record(self.db,selection)
        self.db.execute.reset_mock()
        other=[replace(self.fresh[0],meta=dict(self.fresh[0].meta,endpoint=PATHS[53]))]
        for stream in (self.fresh,other):
            self.assertIsNone(reuse.plan(self.db,B,stream,verify_page_rows=self.verify))
        reuse.record(self.db,None)
        self.db.execute.assert_not_called()
        self.batch=None
        self.assertIsNone(self.plan())

    def test_reject_alias_if_owner_cannot_be_reproduced(self):
        self.verify.side_effect=InvalidEvidence("row_readback_mismatch")
        with self.assertRaisesRegex(InvalidEvidence,"row_readback_mismatch"):
            self.plan()
        self.verify.side_effect=None
        self.owner=(A,2,1)
        with self.assertRaises(InvalidEvidence):
            self.plan()
        self.owner=(A,2,2)
        for col,value in ((0,"other"),(1,99),(2,C),(3,{}),(4,DAY-timedelta(days=1)),(6,None),(8,5)):
            with self.subTest(field=col),patch.object(self,"source",self.source[:col]+(value,)+self.source[col+1:]):
                with self.assertRaises(InvalidEvidence):
                    self.plan()
        self.earlier[1]=(3,1,2,AT)
        with self.assertRaises(InvalidEvidence):
            self.plan()

    def test_never_reuse_a_future_observation(self):
        self.source=(*self.source[:5],AT+2*HOUR,AT+3*HOUR,*self.source[7:])
        self.assertIsNone(self.plan())
        self.verify.assert_not_called()

    def test_cross_day_wrong_cursor_changed_page_partial_receipt_and_wrong_identity(self):
        p=self.fresh[0]
        for invalid in (replace(p,extracted=True),replace(p,body=b"{}"),replace(p,observed=AT-timedelta(days=1)),
                        replace(p,meta=dict(p.meta,capture_state="partial")),
                        replace(p,meta=dict(p.meta,profile_id="6543")),
                        replace(p,meta=dict(p.meta,page=3)),
                        replace(p,meta=dict(p.meta,request=dict(sid=SID,length=1000,cursor_sha256=C)))):
            with patch.object(self,"fresh",[invalid,self.fresh[1]]),self.assertRaises(InvalidEvidence):
                self.plan()
        self.verify.assert_not_called()

    def test_record_checks_observation_hash_before_inserting_pointer(self):
        selection=self.plan()
        self.written.pop()
        self.db.execute.reset_mock()
        with self.assertRaises(InvalidEvidence):
            reuse.record(self.db,selection)
        self.assertEqual(self.db.execute.call_count,1)

    def test_static_read_templates_only(self):
        template="WITH x AS (SELECT * FROM v6.ods_record WHERE batch_id=%s) SELECT * FROM x"
        self.assertEqual(reuse.sql(self.db,template),template)
        with patch.object(reuse,"installed",return_value=True):
            rewritten=reuse.sql(self.db,template)
            self.assertEqual(rewritten,template.replace("v6.ods_record","v6.ods_record_resolved"))
            self.assertEqual(reuse.sql(self.db,rewritten),rewritten)
            for q in ("DELETE FROM v6.ods_record","SELECT * FROM v6.ods_record; DROP TABLE x",
                      "WITH x AS (DELETE FROM v6.ods_record RETURNING *) SELECT * FROM x"):
                with self.assertRaises(InvalidEvidence):
                    reuse.sql(self.db,q)


class SettingsPostgres(TestCase):
    def setUp(self):
        dsn=os.environ.get("RUIYI_V6_INTEGRATION_DSN")
        if not dsn:
            self.skipTest("requires fresh, local disposable PostgreSQL")
        from test_v6_focus_schema import _target
        import v6_store as store
        import v6_ad_field_census as census
        name=_target(dsn)
        self.db=db=store.connect(dsn)
        self.addCleanup(db.close)
        self.enterContext(db.transaction(force_rollback=True))
        self.assertEqual(db.execute("SELECT current_database(),to_regnamespace('v6')").fetchone(),(name,None))
        store.install(db,STORE,SID)
        census.install(db)
        self.assertFalse(reuse.installed(db))
        self.store=store
        self.parts=[[campaign(11)],[campaign(12)]]
        self.ingest(pages(self.parts))
        db.execute(DDL)
        db.execute(DDL)
        self.assertTrue(reuse.installed(db))

    def ingest(self,stream,enabled=True):
        info=self.store.ingest(self.db,STORE,SID,stream,version=V3_VERSION,reuse_settings=enabled)
        self.assertEqual(info["state"],"captured",info)
        return info["batch"]

    def copies(self):
        first=pages(self.parts,at=AT+HOUR,trace="b")
        second=pages(self.parts,at=AT+2*HOUR,trace="c")
        root=self.ingest(first)
        alias=self.ingest(second)
        self.assertNotEqual(root,alias)
        self.assertEqual(alias,self.ingest(second,enabled=False))
        return root,alias,second

    def test_physical_rows_and_logical_observations_stay_distinct(self):
        from v6_ad_field_census import _native_rows
        db=self.db
        root,batch,stream=self.copies()
        self.assertEqual(db.execute("SELECT count(*) FROM v6.ods_record").fetchone(),(4,))
        self.assertEqual(db.execute("SELECT count(*) FROM v6.ods_record_resolved").fetchone(),(6,))
        self.assertEqual(db.execute("SELECT count(*) FROM v6.ad_field_census").fetchone(),(3,))
        self.assertEqual(db.execute("SELECT owner_id FROM v6.ods_setting_reference WHERE batch_id=%s",
                                    (batch,)).fetchone(),(root,))
        raw=db.execute("""SELECT p.observed_at,p.request,p.body_gzip,o.raw_payload
                           FROM v6.ods_response p JOIN v6.ods_record_resolved o USING(batch_id,page_no)
                           WHERE p.batch_id=%s ORDER BY p.page_no""",(batch,)).fetchall()
        self.assertEqual([(at,req,gzip.decompress(body),row) for at,req,body,row in raw],
                         [(p.observed,p.meta["request"],p.body,p.data[0]) for p in stream])
        self.assertEqual(list(_native_rows(db,batch,2)),self.parts[0]+self.parts[1])
        for other in (pages(self.parts,at=AT+3*HOUR),pages(self.parts[::-1],at=AT+4*HOUR),
                      pages(self.parts,at=AT+timedelta(days=2)),pages([[campaign(13)]],at=AT+5*HOUR)):
            self.ingest(other)
        self.assertEqual(db.execute("SELECT count(*) FROM v6.ods_setting_reference WHERE owner_id=%s",
                                    (root,)).fetchone(),(3,))
        self.assertEqual(db.execute("SELECT count(*) FROM v6.ods_record WHERE batch_id=%s",
                                    (batch,)).fetchone(),(0,))

    def test_canonical_row_corruption_or_alias_overlap_blocks_replay(self):
        db=self.db
        root,batch,stream=self.copies()
        for statement,args in [
             ("UPDATE v6.ods_record SET nested_json='{}' WHERE batch_id=%s",(root,)),
             ("UPDATE v6.ods_record SET raw_payload='{}' WHERE batch_id=%s",(root,)),
             ("""INSERT INTO v6.ods_record SELECT %s,page_no,row_no,raw_payload,nested_json
                  FROM v6.ods_record WHERE batch_id=%s""",(batch,root))]:
            with db.transaction(force_rollback=True):
                db.execute(statement,args)
                with self.assertRaises(InvalidEvidence):
                    self.ingest(stream)
        with patch.object(self.store,"verify_pages",side_effect=InvalidEvidence("forced_rollback")):
            with self.assertRaises(InvalidEvidence):
                self.ingest(pages(self.parts,at=AT+4*HOUR))
        self.assertEqual(db.execute("SELECT count(*) FROM v6.sys_batch").fetchone(),(3,))
        self.assertEqual(db.execute("SELECT count(*) FROM v6.ods_response").fetchone(),(6,))
        self.assertEqual(db.execute("SELECT count(*) FROM v6.ods_setting_reference").fetchone(),(2,))

    def test_snapshots_observation_time_and_indexable_page_lookup(self):
        import v6_campaigns as campaigns
        db=self.db
        root,batch,stream=self.copies()
        opts=campaigns.Options(profile_id=PROFILE,ad_type="SP")
        # Tiny synthetic tables would otherwise prefer a seqscan. Verify index
        # paths for the actual lateral page check, plus LIMIT on a single batch.
        db.execute("SET LOCAL enable_seqscan=off")
        plans=[]
        execute=type(db).execute
        def explain(conn,query,params=None,**kwargs):
            if isinstance(query,str) and "v6.ods_record_resolved" in query:
                plan=execute(conn,"EXPLAIN (ANALYZE, FORMAT JSON) "+query,params).fetchone()[0]
                plans.append(plan[0]["Plan"])
            return execute(conn,query,params,**kwargs)
        with patch.object(type(db),"execute",explain):
            ctx=dict(store_id=STORE,sid=SID,published=db.execute("SELECT clock_timestamp()").fetchone()[0])
            selected=campaigns.snapshots(db,ctx,opts,endpoint_ids={48})[PROFILE,48,""]
            self.assertEqual((selected.state,selected.batch),("captured",batch))
            self.assertEqual(selected.page_times,tuple(p.observed for p in stream))
            for bid in (root,batch):
                result=db.execute("SELECT raw_payload FROM v6.ods_record_resolved WHERE batch_id=%s LIMIT 1",
                                  (bid,)).fetchone()
                self.assertIsNotNone(result)
        def walk(p):
            yield p
            for child in p.get("Plans",[]):
                yield from walk(child)
        self.assertGreaterEqual(len(plans),4)
        for p in plans:
            for node in walk(p):
                if node.get("Relation Name")=="ods_record" and node["Actual Loops"]>0:
                    self.assertNotEqual(node["Node Type"],"Seq Scan")
