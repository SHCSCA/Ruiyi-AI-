"""Exact PC report cache keys and real invalidation triggers, no external traffic."""
from concurrent.futures import ThreadPoolExecutor
from datetime import date,timedelta
from decimal import Decimal
import os
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock,Mock,patch

from v6_deployment import DATABASE,DEPLOYMENT,ENV
from v6_metrics import InvalidEvidence,PT,VERSION
import v6_pc_pages as cache
import v6_read as read


EARLY=date(2026,11,1)
END=EARLY+timedelta(days=1)
SHOP='GOTONOVO-US'


class ReportCache(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ,{ENV:DEPLOYMENT,'RUIYI_V6_PC_FAST':'1'}))
        self.enterContext(patch.object(cache,'reports',cache.PageCache()))
        self.db=Mock()
        self.db.info=SimpleNamespace(host='host',port=5432,dbname=DATABASE,user='ruiyi_pc_app')
        self.ctx=dict(store_id=SHOP,scope_id="scope",release_id=19,stage="preview",sid=12,
                      batches={EARLY:'a',END:'b'})
        self.revision=[(0,'a','13','1','1'),(0,'b','9','1','1'),(1,'p','2','5','shower')]
        self.db.execute.return_value.fetchall.return_value=self.revision.copy()
        self.active=read._READ_CONNECTION.set(self.db)
        self.addCleanup(read._READ_CONNECTION.reset,self.active)
        self.loader=Mock(return_value=[('p','c','shower',5,[(END,END)])])
        self.agg=Mock(return_value=[(END,Decimal('3.000001'))])
        self.ledger=read.Release(SHOP,'scope',19,EARLY,END,12,self.ctx['batches'],dict(
              stage='preview',currency='USD',timezone=PT.key,dictionary=VERSION,manifest_sha256='v'))
        self.filters=read.Filters.parse(None,None,None,False)

    def owned(self,**changes):
        opts=dict(db=self.db,ctx=self.ctx,earliest=EARLY,first=END,last=END,load=self.loader)
        return cache.ownership(**{**opts,**changes})

    def sums(self,**changes):
        opts=dict(db=self.db,release=self.ledger,filters=self.filters,grain='day',load=self.agg)
        return cache.aggregate_rows(**{**opts,**changes})

    def test_copies_on_read_and_recomputes_for_batch_revision_category_revision_and_prior(self):
        self.owned()[0][-1].clear()
        self.assertEqual(self.owned()[0][-1],[(END,END)])
        self.assertEqual(self.loader.call_count,1)
        self.assertEqual(self.db.execute.call_count,2)
        for labels in [self.revision[:2],self.revision[:2]+[(1,'p','3','6','shower')],
                        [(0,'a','15','1','1'),*self.revision[1:]]]:
            self.db.execute.return_value.fetchall.return_value=labels
            self.owned()
        self.owned(first=EARLY)
        self.owned(ctx={**self.ctx,'release_id':20})
        self.assertEqual(self.loader.call_count,6)
        self.db.execute.return_value.fetchall.return_value=self.revision[1:]
        with self.assertRaisesRegex(InvalidEvidence,'invalid_release_batch'):
            self.owned()
        with self.assertRaisesRegex(InvalidEvidence,'release_day_gap'):
            self.owned(ctx={**self.ctx,'batches':{END:'b'}})

    def test_aggregation_grain_precision_and_unapproved_filters(self):
        versions=[('a','13',1,1),('b','9',1,1)]
        self.db.execute.return_value.fetchall.return_value=versions
        self.sums().clear()
        self.assertEqual(self.sums()[0][1],Decimal('3.000001'))
        self.assertEqual(self.agg.call_count,1)
        self.sums(grain='period')
        self.sums(grain='week')
        self.db.execute.return_value.fetchall.return_value=[('a','16',1,1),versions[1]]
        self.sums()
        self.assertEqual(self.agg.call_count,4)
        for filters in [read.Filters.parse(None,None,'sku',False),
                        read.Filters.parse('p',None,None,False),
                        read.Filters.parse(None,'c',None,False),
                        read.Filters.parse(None,None,None,True),
                        read.Filters.parse(None,None,None,False,category='faucet')]:
            self.sums(filters=filters)
            self.sums(filters=filters)
        self.assertEqual(self.agg.call_count,14)
        self.db.execute.return_value.fetchall.return_value=versions[:1]
        with self.assertRaises(InvalidEvidence):
            self.sums()

    def test_scope_store_session_and_read_transaction_boundaries(self):
        self.owned()
        self.owned()
        for name,value in [('user','other'),('dbname','test_other'),('host','other'),('port',55582)]:
            with patch.object(self.db.info,name,value):
                self.owned()
        with patch.dict(os.environ,{'RUIYI_V6_PC_FAST':'0'}):
            self.owned()
        self.owned(ctx=dict(self.ctx,stage='verified'))
        self.owned(ctx=dict(self.ctx,store_id='OTHER-US'))
        self.owned(db=Mock(info=self.db.info))
        self.assertEqual(self.loader.call_count,9)

    def test_parallel_readers_get_one_independent_immutable_observation(self):
        def request(_):
            db=MagicMock(info=self.db.info)
            db.execute.return_value.fetchall.return_value=self.revision.copy()
            with read.snapshot(db):
                x=self.owned(db=db)
                self.assertEqual(len(x[0][-1]),1)
                x[0][-1].clear()
        with ThreadPoolExecutor(max_workers=5) as pool:
            list(pool.map(request,range(20)))
        self.assertEqual(self.loader.call_count,1)
