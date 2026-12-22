"""Business isolation and search regressions. Synthetic identities, no network."""
import unittest
from datetime import timedelta
from unittest.mock import patch
from starlette.datastructures import QueryParams

import v6_focus as focus
import v6_campaigns as campaigns
from test_v6_campaigns import CHILD,OTHER,P,C,STAMP,entry,directory,SETTINGS,SALES


class FocusGate(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(focus,'active',return_value=True))

    def test_membership_override_must_equal_the_reviewed_deployment(self):
        import json
        from pathlib import Path
        from tempfile import TemporaryDirectory
        with TemporaryDirectory() as d:
            path=Path(d)/"test.private.json"
            self.assertIs(focus._members_file(path),focus._EXAMPLE)
            path.write_text(json.dumps({k:sorted(v) for k,v in focus._EXAMPLE.items()}),"utf8")
            with self.assertRaisesRegex(RuntimeError,"invalid_pilot_membership"):
                focus._members_file(path)
            path.write_text("x"*4097,"utf8")
            with self.assertRaisesRegex(RuntimeError,"invalid_pilot_membership"):
                focus._members_file(path)
            with patch.object(focus,"__file__",str(Path(d)/"v6_focus.py")), \
                 patch.dict(focus.os.environ,RUIYI_V6_DEPLOYMENT="bound"):
                with self.assertRaisesRegex(RuntimeError,"missing_pilot_membership"):
                    focus._roster()

    def test_no_default_allow_or_unselected_consumer(self):
        self.assertEqual(len(focus.PARENTS),4)
        self.assertEqual(len(focus.CHILDREN),28)
        parent,other=list(focus.PAIRS)[:2]
        child=next(iter(focus.members(parent)))
        ok=QueryParams(dict(parent_asin=parent,child_asin=child))
        for path in ['/api/v1/ads/parent-matrix','/api/v1/daily/export','/api/v2/products',
                     '/api/v2/ads/product-terms','/api/v2/ads/campaigns']:
            with self.subTest(path=path):
                self.assertTrue(focus.permits(path,ok))
                self.assertFalse(focus.permits(path,QueryParams(dict(parent_asin=other,child_asin=child))))
                self.assertFalse(focus.permits(path,QueryParams('child_asin='+child+'&child_asin='+child)))
                self.assertFalse(focus.permits(path,QueryParams(dict(child_asin='B012345678'))))
        for path in ['/api/v2/sync/rechecks','/api/v1/ai/mcp-chat','/api/v2/ads/store-cost-check',
                     '/api/v2/sync/refresh','/api/v2/releases/564/changes','/api/v2/ads/brand-allocation',
                     '/api/v1/asins/B012345678/profile','/workbench/review/ads','/api/v2/unknown']:
            self.assertFalse(focus.permits(path,ok))
        self.assertTrue(focus.permits('/api/v1/asins/'+child+'/profile',ok))
        self.assertFalse(focus.permits('/api/v2/ads/campaigns',QueryParams('')))
        self.assertFalse(focus.permits('/api/v2/ads/mcp-terms',ok))
        self.assertTrue(focus.permits('/api/v2/ads/mcp-terms',QueryParams('campaign_id=1&group_id=2&ad_type=SP')))

    def test_only_one_product_one_group_one_pinned_hourly_day(self):
        path='/api/v2/ads/focus-group-hours'
        parent,wrong=list(focus.PAIRS)[:2]
        child=next(iter(focus.members(parent)))
        args=dict(store_id='GOTONOVO-US',release_id=focus.MIN_RELEASE,parent_asin=parent,child_asin=child,
                  ad_type='SP',campaign_id='1',ad_group_id='2',profile_id='3',
                  start_date='2026-12-19',end_date='2026-12-19')
        with patch.object(focus,'independent',return_value=False):
            self.assertFalse(focus.permits(path,QueryParams(args)))
        with patch.object(focus,'independent',return_value=True):
            self.assertTrue(focus.permits(path,QueryParams(args)))
            for bad in (dict(parent_asin=wrong),dict(end_date="2026-12-20"),dict(release_id="73"),
                        dict(ad_type='SD'),dict(group_id='2'),dict(child_asin='',parent_asin='')):
                self.assertFalse(focus.permits(path,QueryParams({**args,**bad})))
            for field in ('store_id','release_id','start_date','end_date','ad_group_id','profile_id','campaign_id'):
                self.assertFalse(focus.permits(path,QueryParams({k:v for k,v in args.items() if k!=field})))
                self.assertFalse(focus.permits(path,QueryParams(str(QueryParams(args))+'&'+field+'=4')))
            for legacy in ('hours','hour-index','daypart'):
                self.assertFalse(focus.permits('/api/v2/ads/'+legacy,QueryParams(args)))

    def test_sql_includes_all_fixed_pairs_only(self):
        clause=focus.SQL_FOCUS('d')
        for parent in focus.PARENTS:
            parts=[p for p in clause.split(' OR ') if parent in p]
            self.assertEqual(len(parts),1)
            for child in focus.CHILDREN:
                self.assertEqual(child in parts[0],child in focus.members(parent))
        with self.assertRaises(ValueError):
            focus.SQL_FOCUS('a b')


class DirectoryScope(unittest.TestCase):
    def test_free_text_cannot_qualify_using_other_product_group(self):
        for search in ['精准','广泛','组合','卫浴']:
            n=1 if search!='广泛' else 0
            for level in ('campaigns','groups'):
                self.assertEqual(directory(level,child_asin=CHILD,search=search)['total'],n)
        self.assertEqual(directory(child_asin=OTHER,search='广泛')['total'],1)
        self.assertEqual(directory(search='广泛')['total'],1)
        self.assertEqual(directory(search='广泛',group_name='精准')['total'],0)
        for gid,expected in (("11",1),("12",0),("",1)):
            counts=[(P,"SP",53,"keyword",C,gid,1,True)]
            got=directory(child_asin=CHILD,search="tap filter",counts=counts)
            self.assertEqual(got['total'],expected)
            if expected:self.assertEqual(str(got['items'][0]['metrics']['spend']),'4.33')

    def test_same_group_nonmatching_sku_fails_and_scope_corruption_cannot_restore(self):
        self.assertEqual(directory(child_asin=CHILD,search="sku-not-here",
            sales=[*SALES,(P,C,"11",OTHER,"sku-not-here",OTHER,*SALES[0][6:])])['total'],0)
        for ep in (48,49,50,54,57,60):
            old=entry(i=ep,bid="old")
            bad=list(entry(i=ep,bid="bad",stamp=STAMP+timedelta(seconds=1)))
            bad[3]="0"*64
            for records in ([old,bad],[bad,old]):
                winner=campaigns._latest(records,1,P)[P,ep,""]
                self.assertEqual((winner.batch,winner.state),("bad","unverified"))
