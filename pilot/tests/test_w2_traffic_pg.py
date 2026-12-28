"""Release-bound child and parent evidence in a disposable test_* PostgreSQL fixture."""
from decimal import Decimal
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

import test_v6_product_rolling_trail_pg as rolling
import test_v6_product_traffic_source_pg as samples
from test_v6_focus_schema import STORE, SID, SCOPE
import v6_focus as focus
from v6_matrix_traffic import enrich
from v6_metrics import PERFORMANCE, PT, InvalidEvidence
import v6_parent_traffic as native
from v6_store import canonical, digest, scope_of


DAY = rolling.BUSINESS
PARENT = rolling.PARENT
CHILD = rolling.CHILD


def ad(n):
    return SimpleNamespace(order_items=2*n,volume=4*n,total_sales=str(100*n),spend=str(n),
                           ad_sales=str(5*n),ad_clicks=4*n,impressions=0,ad_orders=n,ad_units=0)


class TrafficPG(TestCase):
    def setUp(self):
        case=rolling.ProductRollingTrailPG()
        self.addCleanup(case.doCleanups)
        case.setUp()
        self.db=case.db
        with patch.object(rolling,"packet",side_effect=lambda *args,**kw:samples.packet(1)):
            self.ctx=case.publish(None,0,1)
        self.n=len(focus.members(PARENT))
        self.child=SimpleNamespace(child_asin=CHILD,advertising=ad(1))
        self.family=SimpleNamespace(parent_asin=PARENT,child_count=self.n,
                                    advertising=ad(self.n),children=[self.child])
        self.matrix=SimpleNamespace(release_id=self.ctx["release_id"],store_id=STORE,parents=[self.family],
                                    sales_start_date=DAY,sales_end_date=DAY)

    def seed_parent(self):
        db=self.db
        db.execute("""
            ALTER TABLE v6.sys_batch ADD COLUMN scope jsonb;
            CREATE TABLE v6.sys_reconciliation(
                 check_id text,store_id text,scope_id text,kind text,first_day date,last_day date,
                 inputs jsonb,results jsonb,outcome text,checked_at timestamptz);
            CREATE TABLE v6.dws_parent_performance_daily(
                 store_id text,scope_id text,batch_id text,report_date date,parent_asin text,
                 child_count integer,sessions_total bigint,page_views_total bigint,order_items bigint,
                 volume bigint,amount numeric,spend numeric,ad_sales_amount numeric,updated_at timestamptz)
        """)
        t=self.ctx["published"]
        query=dict(sid=str(SID),summary_field="parent_asin",search_field="parent_asin",
                   stat_scope="ALL",is_recently_enum=False,offset=0,length=4,currency_code="USD",
                   start_date=str(DAY),end_date=str(DAY),search_value=sorted(focus.PARENTS))
        wire=[]
        values=[]
        for p in sorted(focus.PARENTS):
            members=sorted(focus.members(p))
            n=len(members)
            wire.append(dict(sids=[SID],currency_code="USD",parent_asins=[dict(parent_asin=p,sid=SID)],
                asins=[dict(sid=SID,asin=c) for c in members],order_items=2*n,volume=4*n,amount=100*n,
                spend=n,ad_sales_amount=5*n,sessions_total=77,page_views_total=120))
            values.extend(dict(store_id=STORE,sid=SID,scope_id=SCOPE,parent_asin=p,child_asin=c,
                batch_id=self.ctx["batches"][DAY],report_date=DAY,order_items=2,volume=4,amount=100,
                spend=1,ad_sales_amount=5) for c in members)
        raw=canonical(dict(code=0,data=dict(total=4,list=wire))).encode()
        sha=digest(raw)
        scope=scope_of(PERFORMANCE,query)
        scope_id=digest(canonical(scope))
        batch=digest(canonical([STORE,PERFORMANCE,scope_id,"v1",[[query,t.isoformat(),sha,4,None]]]))
        envelope=dict(store_id=STORE,sid=SID,endpoint=PERFORMANCE,state="checked",source_kind="response",
                      scope=scope,scope_id=scope_id,batch_id=batch,request=query,body=raw,body_sha256=sha,
                      page_count=1,received_at=t,verified_at=t,currency="USD",contract_version="v1",
                      issues=dict(blocking=[]),first_day=DAY,last_day=DAY,expected_rows=4,received_rows=4)
        for corrupt in (dict(envelope,source_kind="extracted"),dict(envelope,body=raw+b" "),
                        dict(envelope,expected_rows=3),dict(envelope,sid=9999)):
            with self.assertRaises(InvalidEvidence):
                native.prepare(self.ctx,DAY,corrupt,values,t)
        with self.assertRaises(InvalidEvidence):
            native.prepare(self.ctx,DAY,envelope,[dict(values[0],amount=0),*values[1:]],t)
        proof=native.prepare(self.ctx,DAY,envelope,values,t)
        db.execute("""INSERT INTO v6.sys_batch
            (store_id,scope_id,batch_id,sid,endpoint,source_kind,state,issues,currency,
             received_at,verified_at,first_day,last_day,received_rows,expected_rows,scope)
            VALUES(%s,%s,%s,%s,%s,'response','checked','{"blocking":[]}', 'USD',
                   %s,%s,%s,%s,4,4,%s::jsonb)""",
                   (STORE,scope_id,batch,SID,PERFORMANCE,t,t,DAY,DAY,canonical(scope)))
        check=proof["reconciliation"]
        db.execute("""INSERT INTO v6.sys_reconciliation VALUES(
            %s,%s,%s,%s,%s,%s,%s::jsonb,%s::jsonb,'matched',%s)""",
                   (check["check_id"],STORE,SCOPE,check["kind"],DAY,DAY,
                    canonical(check["inputs"]),canonical(check["results"]),t))
        for p in proof["rows"]:
            db.execute("""INSERT INTO v6.dws_parent_performance_daily VALUES
                       (%(store_id)s,%(scope_id)s,%(batch_id)s,%(report_date)s,%(parent_asin)s,%(child_count)s,
                        %(sessions_total)s,%(page_views_total)s,%(order_items)s,%(volume)s,%(amount)s,
                        %(spend)s,%(ad_sales_amount)s,%(updated_at)s)""",p)

    def test_child_original_parent_coverage_and_binding(self):
        enrich(self.db,self.ctx,self.matrix)
        child=self.child.advertising.traffic
        self.assertEqual((child["sessions_total"],child["page_views_total"]),("20","32"))
        self.assertEqual(Decimal(child["cvr"]),Decimal(10))
        self.assertIsNone(self.family.advertising.traffic["sessions_total"])
        self.seed_parent()
        enrich(self.db,self.ctx,self.matrix)
        parent=self.family.advertising.traffic
        self.assertEqual((parent["sessions_total"],parent["page_views_total"]),("77","120"))
        self.assertIsNone(parent["source_note"])
        self.assertNotEqual(parent["sessions_total"],child["sessions_total"])
        for query in ("UPDATE v6.dws_parent_performance_daily SET spend=100000",
                      "UPDATE v6.sys_reconciliation SET inputs=inputs-'daily'",
                      "UPDATE v6.sys_reconciliation SET inputs=inputs-'members'",
                      "UPDATE v6.dws_parent_performance_daily SET sessions_total=0",
                      "UPDATE v6.sys_batch SET scope='{}' WHERE scope IS NOT NULL"):
            with self.subTest(sql=query),self.db.transaction(force_rollback=True):
                self.db.execute(query)
                enrich(self.db,self.ctx,self.matrix)
                self.assertIsNone(self.family.advertising.traffic["sessions_total"])
                self.assertEqual(self.child.advertising.traffic,child)

    def test_amount_or_version_conflict_is_not_published(self):
        self.matrix.release_id+=1
        with self.assertRaises(InvalidEvidence):
            enrich(self.db,self.ctx,self.matrix)
        self.matrix.release_id-=1
        self.child.advertising.total_sales="0"
        with self.assertRaisesRegex(InvalidEvidence,"matrix_traffic_amount_mismatch"):
            enrich(self.db,self.ctx,self.matrix)

    def test_flat_rows_do_not_adopt_family_counts(self):
        self.family.child_count=1
        self.family.advertising=ad(1)
        enrich(self.db,self.ctx,self.matrix,flat=True)
        self.assertEqual(self.child.advertising.traffic["sessions_total"],"20")
        self.assertFalse(hasattr(self.family.advertising,"traffic"))


class HistoricalProjection(TestCase):
    def test_legacy_fact_key_and_new_projection_share_original_without_false_revision(self):
        case=rolling.ProductRollingTrailPG()
        self.addCleanup(case.doCleanups)
        case.setUp()
        with patch.object(rolling,"packet",side_effect=lambda *args,**kw:samples.packet(1)):
            with patch.object(rolling.api,"project_traffic",return_value=None):
                historical=case.publish(None,0,1)
            current=case.publish(historical,0,2,original=historical["batches"][DAY])
        case.read(historical,status="empty")
        case.read(current,status="empty")
