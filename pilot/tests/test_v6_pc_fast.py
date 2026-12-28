"""Private static caching, exclusion boundaries and exact product cache identity."""
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from decimal import Decimal
from hashlib import sha256
import os
from types import SimpleNamespace
from threading import Barrier, Event
import unittest
from unittest.mock import Mock,patch

from fastapi import FastAPI
from fastapi.testclient import TestClient
from fastapi.responses import Response

import v6_pc_assets as assets
import v6_pc_pages as cache
import v6_read as read
from v6_deployment import DATABASE, DEPLOYMENT, ENV
from v6_metrics import PT, VERSION


class Bundle(unittest.TestCase):
    def setUp(self):
        self.app=FastAPI()
        self.app.add_api_route('/pc-static/{name}',assets.asset,methods=['GET'])
        self.app.add_middleware(assets.CompressPublicCode)
        self.client=self.enterContext(TestClient(self.app))

    def test_identical_source_order_and_hash(self):
        body='<head><link rel="stylesheet" href="/v6-assets/products.css"></head><body>'+''.join(
            f'<script src="/{path}"></script>' for path in ('v5-shell.js','v6-assets/products.js','v5-workbench.js'))+'</body>'
        html=assets.render(body)
        self.assertEqual(html.count('<script src='),1)
        expected=b'\n;\n'.join((assets.ROOT/f).read_bytes() for f in ('v5-shell.js','v6/products.js','v5-workbench.js'))
        url='/pc-static/'+sha256(expected).hexdigest()+'.js'
        self.assertIn(url,html)
        self.assertIn('as="script" href="'+url,html)
        reply=self.client.get(url,headers={'Accept-Encoding':'br, gzip'})
        self.assertEqual(reply.content,expected)
        self.assertEqual(reply.headers['content-encoding'],'gzip')
        self.assertIn('private',reply.headers['cache-control'])
        self.assertIn('immutable',reply.headers['cache-control'])
        self.assertEqual(self.client.get(url,headers={'If-None-Match':reply.headers['etag']}).status_code,304)
        self.assertNotIn('content-encoding',self.client.get(url,headers={'accept-encoding':'gzip;q=0'}).headers)
        self.assertEqual(self.client.get('/pc-static/'+('a'*64)+'.js').status_code,404)

    def test_never_compress_identity_and_business_responses(self):
        for path in ('/api/v1/auth/me','/api/v1/ads/parent-matrix','/login'):
            self.app.add_api_route(path,lambda:Response('x'*6000,headers={'Cache-Control':'no-store'}))
            reply=self.client.get(path)
            self.assertNotIn('content-encoding',reply.headers)
            self.assertEqual(reply.headers['cache-control'],'no-store')


class Facts(unittest.TestCase):
    def test_single_flight_exceptions_and_mutation(self):
        pages=cache.PageCache()
        barrier=Barrier(6)
        gate=Event()
        load=Mock(side_effect=lambda: (gate.wait(3),{'n':[Decimal('0.100000001')]}))
        def hit():
            barrier.wait(timeout=3)
            gate.set()
            return pages.read('source',load)
        with ThreadPoolExecutor(6) as workers:
            results=[f.result() for f in [workers.submit(hit) for _ in range(6)]]
        self.assertEqual(load.call_count,1)
        self.assertEqual(sum(hit for _,hit in results),5)
        results[0][0][1]['n'].clear()
        self.assertEqual(pages.read('source',load)[0][1]['n'],[Decimal('0.100000001')])
        with self.assertRaises(ArithmeticError):
            pages.read('bad',lambda:1/0)
        self.assertEqual(pages.read('bad',lambda:99),(99,False))

    def test_storage_and_age(self):
        pages=cache.PageCache(count=2,budget=2048,ttl=12)
        with patch.object(cache,'monotonic',return_value=1):
            for k in ('a','b','c'):
                pages.read(k,lambda:[1])
            self.assertNotIn('a',pages.values)
            pages.read('large',lambda:'abc'*3000)
            self.assertNotIn('large',pages.values)
        with patch.object(cache,'monotonic',return_value=15):
            self.assertEqual(pages.read('c',lambda:34),(34,False))

    def test_new_version_revision_scope_or_filter_cannot_reuse_old_results(self):
        self.enterContext(patch.dict(os.environ,{ENV:DEPLOYMENT}))
        self.enterContext(patch.object(cache,'pages',cache.PageCache()))
        day=date(2026,12,1)
        info=SimpleNamespace(host='test',port=5432,dbname=DATABASE,user='ruiyi_pc_app')
        db=Mock(info=info)
        db.execute.return_value.fetchall.return_value=[('a','14',10,10)]
        release=read.Release('GOTONOVO-US','s',79,day,day,123,{day:'a'},
                             dict(stage='preview',currency='USD',timezone=PT.key,dictionary=VERSION,
                                  manifest_sha256='m',days=1))
        loader=Mock(return_value=123)
        def run(**changes):
            kws=dict(db=db,release=release,filters=read.Filters.parse(None,None,None,False),
                level='parent',page=1,size=25,search='',sort='amount',descending=True,reference=None,
                limits=None,load=loader)
            return cache.cached_page(**dict(kws,**changes))[1]
        self.assertFalse(run())
        self.assertTrue(run())
        for change in (dict(sort='spend'),dict(page=2),dict(size=50),dict(search="tap"),dict(descending=False),
                       dict(level='child'),dict(limits={'spend_min':Decimal('0.01')})):
            self.assertFalse(run(**change))
            self.assertTrue(run(**change))
        release.meta['manifest_sha256']='changed'
        self.assertFalse(run())
        db.execute.return_value.fetchall.return_value=[('a','15',10,10)]
        self.assertFalse(run())
        for _ in range(2):
            self.assertFalse(run(filters=read.Filters.parse(None,None,None,False,category='shower')))
        info.user='other'
        self.assertFalse(run())
