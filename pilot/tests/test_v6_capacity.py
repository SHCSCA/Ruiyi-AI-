"""Capacity reads must not reveal machine details or touch another store."""
from datetime import datetime,timedelta,timezone
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock,patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

import v6_capacity as cap


START=datetime(2026,1,1,tzinfo=timezone.utc)
NOW=datetime(2026,3,8,10,15,4,tzinfo=timezone.utc)
PROFILE=dict(deployment=cap.DEPLOYMENT,database=cap.DATABASE,
             verified_at=(NOW-timedelta(hours=2)).isoformat(),
             cluster_started_at=START.isoformat(),backend_pid=17,
             product_limit_mib=13000,terms_limit_mib=12950,reserve_mib=4500)
SHOP=cap.STORE.upper()
URL='/api/v2/sync/capacity?store_id='+SHOP


class Capacity(unittest.TestCase):
    def setUp(self):
        path=Path(self.enterContext(TemporaryDirectory()))/'measurement.json'
        path.write_text(json.dumps(PROFILE),encoding='utf8')
        self.path=path
        self.enterContext(patch.object(cap,'BASELINE',path))
        self.enterContext(patch.dict(os.environ,{cap.ENV:cap.DEPLOYMENT}))
        self.connect=self.enterContext(patch.object(cap,'connect'))
        self.db=self.connect.return_value.__enter__.return_value
        self.db.info.dbname='ruiyi'
        self.binding=self.enterContext(patch.object(cap,'binding',return_value=dict(store_id=SHOP,stage='preview')))
        self.role='admin'
        self.app=app=FastAPI()
        @app.middleware('http')
        async def principal(request,call_next):
            if self.role:
                request.state.principal=SimpleNamespace(role=self.role)
            return await call_next(request)
        app.include_router(cap.router)
        self.client=self.enterContext(TestClient(app))

    def measure(self,size=11967*cap.MIB,active=True):
        self.db.execute.return_value.fetchone.side_effect=[(NOW,size,START),(active,)]
        response=self.client.get(URL)
        self.assertEqual(response.status_code,200)
        self.assertEqual(response.headers['cache-control'],'no-store')
        self.assertNotIn('backend_pid',response.text)
        self.assertNotIn('/data',response.text)
        return response.json()

    def test_no_other_role_can_read_or_trigger_a_probe(self):
        with patch.object(cap,'_disk') as disk:
            for role in (None,'viewer','operator','unknown'):
                self.role=role
                self.assertEqual(self.client.get(URL).status_code,403)
            self.role='admin'
            self.assertEqual(self.client.get(URL.replace(SHOP,'OTHER')).status_code,403)
            for extra in ('&release_id=24','&store_id='+SHOP,'&path=/','&unit=test'):
                self.assertEqual(self.client.get(URL+extra).status_code,422)
            self.connect.assert_not_called()
            disk.assert_not_called()

    def test_protected_threshold_equality_and_bytes(self):
        for amount,value in [(12950*cap.MIB-1,'near'),(12950*cap.MIB,'blocked'),
                             (12950*cap.MIB+1,'blocked')]:
            payload=self.measure(amount)
            self.assertEqual(payload['terms']['state'],value)
            self.assertEqual(payload['terms']['remaining_bytes'],12950*cap.MIB-amount)
            self.assertEqual(payload['product']['remaining_bytes'],13000*cap.MIB-amount)
        self.assertEqual(self.measure(13000*cap.MIB)['product']['state'],'blocked')
        self.assertEqual(cap._state(0,disk=True),'near')
        self.assertEqual(cap._state(-1,disk=True),'blocked')
        self.assertEqual(cap._state(cap.NOTICE+1),'ok')

    def test_direct_app_never_measures_the_windows_machine(self):
        with patch.object(cap.shutil,'disk_usage',side_effect=AssertionError()):
            data=self.measure()
        self.assertEqual(data['database_bytes'],11967*cap.MIB)
        self.assertEqual(data['disk'],dict(total_bytes=None,free_bytes=None,reserve_mib=4500,
                                           remaining_bytes=None,state='unknown'))
        self.assertEqual(data['observed_at'],'2026-03-08T03:15:04-07:00')
        self.assertEqual(data['verified_at'],'2026-03-08T00:15:04-08:00')
        self.assertIn('READ ONLY',self.db.execute.call_args_list[0].args[0])
        self.db.transaction.assert_called_once()
        self.binding.assert_called_once_with(self.db,SHOP)

    def test_unmounted_path_not_accepted_or_replaced_with_system_disk(self):
        with patch('v6_capacity.os.path.ismount',return_value=False), \
             patch.object(cap.shutil,'disk_usage',side_effect=AssertionError()):
            self.assertEqual(cap._disk(True),(None,None))

    def test_hosted_and_sampler_changed(self):
        self.app.state.pc_on_pg_host=True
        with patch.object(cap,'_disk',return_value=(80000*cap.MIB,4500*cap.MIB-1)) as disk:
            value=self.measure()
            disk.assert_called_once_with(True)
            self.assertEqual(value['disk']['state'],'blocked')
            lost=self.measure(active=False)
        self.assertEqual(lost['disk']['free_bytes'],value['disk']['free_bytes'])
        self.assertIsNone(lost['disk']['reserve_mib'])
        self.assertEqual(lost['product_source'],'unknown')
        self.assertEqual(lost['terms_source'],'snapshot')
        self.assertEqual(lost['product']['state'],'unknown')
        self.assertEqual(lost['disk']['state'],'unknown')

    def test_bad_snapshot_never_becomes_a_zero_or_assumed_threshold(self):
        for fields in (dict(database='unrelated'),dict(reserve_mib=0),dict(backend_pid=True),
                       dict(sampler_name='other-worker'),dict(sampler_name=False),
                       dict(verified_at=(NOW+timedelta(minutes=1)).isoformat()),
                       dict(cluster_started_at=(START-timedelta(days=1)).isoformat())):
            self.path.write_text(json.dumps(dict(PROFILE,**fields)),encoding='utf8')
            data=self.measure()
            self.assertIsNone(data['verified_at'])
            self.assertIsNone(data['terms']['limit_mib'])
            self.assertIsNone(data['product']['remaining_bytes'])
            self.assertEqual(data['product']['state'],'unknown')
        self.path.write_text('not json',encoding='utf8')
        self.assertEqual(self.measure()['database_bytes'],11967*cap.MIB)
        self.db.execute.return_value.fetchone.side_effect=[(NOW,None,START)]
        self.assertEqual(self.client.get(URL).status_code,503)

    def test_sampler_is_pinned_to_verified_deployment_and_not_shown_to_viewer(self):
        for name in ("ruiyi-pg-live33","ruiyi-pg-live40"):
            self.path.write_text(json.dumps(dict(PROFILE,sampler_name=name)),encoding='utf8')
            data=self.measure()
            self.assertNotIn(name,json.dumps(data))
            sql,params=self.db.execute.call_args.args
            self.assertIn("a.backend_start<=%s",sql)
            self.assertEqual(params[:3],(17,name,NOW-timedelta(hours=2)))
            self.assertIs(params[3],False)
            self.assertEqual(data['product']['limit_mib'],13000)
            self.assertIsNone(self.measure(active=False)['product']['limit_mib'])

    def test_masked_start_requires_exact_instance_and_does_not_reveal_it(self):
        label="ruiyi-pg-live49-"+'b'*24
        self.path.write_text(json.dumps(dict(PROFILE,sampler_name=label)),encoding='utf8')
        data=self.measure()
        sql,params=self.db.execute.call_args.args
        self.assertIn("a.backend_start IS NULL AND %s",sql)
        self.assertEqual(params[:4],(17,label,NOW-timedelta(hours=2),True))
        self.assertNotIn(label,json.dumps(data))
        self.assertEqual(data['product']['limit_mib'],13000)
        self.assertIsNone(self.measure(active=False)['product']['limit_mib'])
        for invalid in (label[:-1],label+"a",label[:-1]+"G"):
            self.path.write_text(json.dumps(dict(PROFILE,sampler_name=invalid)),encoding='utf8')
            self.assertIsNone(self.measure()['product']['limit_mib'])

    def test_only_bound_preview(self):
        self.binding.return_value=dict(store_id=SHOP,stage='verified')
        self.assertEqual(self.client.get(URL).status_code,403)
        self.binding.return_value=dict(store_id=SHOP,stage='preview')
        self.db.info.dbname='other'
        self.assertEqual(self.client.get(URL).status_code,403)
        self.db.execute.return_value.fetchone.assert_not_called()
