"""Release controls are selected before validation. Only public badge fields may escape."""
from datetime import date,timedelta
from decimal import Decimal
import json
import unittest
from unittest.mock import MagicMock

from v6_metrics import ADDITIVE, PT, bounds
from v6_reconcile import DAILY_COMPARISON, DAILY_FIELDS
from v6_store import canonical, digest
from v6_window_checks import window_checks


LAST=date(2026,11,1)
STAMP=bounds(LAST)[1]+timedelta(hours=12,microseconds=123)
CTX=dict(store_id='demo',sid=42,scope_id=digest('scope'),release_id=18,stage='preview',
         published=STAMP,first=LAST-timedelta(days=42),last=LAST+timedelta(days=1),closed_through=LAST,
         batches={LAST-timedelta(days=i):digest('batch'+str(i)) for i in range(-1,43)})
TOTAL={**dict.fromkeys(ADDITIVE,0),'amount':40,'spend':5,'ad_sales_amount':20,
       'acos':Decimal('25.00'),'tacos':Decimal('12.50'),'roas':Decimal('4.00')}


def proof(n, size=0, *, inputs=None, result=None):
    start=LAST-timedelta(days=n-1)
    selection={str(d):b for d,b in CTX['batches'].items() if start<=d<=LAST}
    values=dict(fields=list(ADDITIVE),rows=10,difference_count=size,control_totals=dict(TOTAL))
    if n==1:
        kind='daily_recheck_v1'
        flags=dict(left=CTX['batches'][LAST],right=digest('another'))
        values.update(comparison_version=DAILY_COMPARISON,fields=list(DAILY_FIELDS),
                      placeholder_rows=dict(left=1,right=1),independent_responses=True)
    else:
        kind='period_v1'
        flags=dict(daily=selection,reference=digest('reference'),stage='preview',release_id=14)
        values.update(days=n,daily_totals=dict(TOTAL))
    flags.update(inputs or {})
    values.update(result or {})
    identity=[CTX['store_id'],CTX['scope_id'],kind,str(start),str(LAST),flags]
    if n==1:
        identity.append(DAILY_COMPARISON)
    return (n,digest(canonical(identity)),STAMP-timedelta(seconds=3),'different' if size else 'matched',
            flags,values,size,2 if n==1 else 1,11 if n==1 else None,11 if n==1 else 10,n==1,True)


class WindowChecks(unittest.TestCase):
    def read(self,*rows,ctx=CTX):
        db=MagicMock()
        db.execute.return_value=rows
        result=window_checks(db,ctx)
        self.assertEqual([r['days'] for r in result],[1,7,30])
        if ctx['closed_through']:
            db.execute.assert_called_once()
            sql,params=db.execute.call_args.args
            self.assertEqual(params['published'],ctx['published'])
            self.assertEqual(params['release'],ctx['release_id'])
            self.assertEqual(params['stage'],ctx['stage'])
            self.assertEqual(params['store'],ctx['store_id'])
            self.assertEqual(params['scope'],ctx['scope_id'])
            expected=[n for n in (1,7,30) if (ctx['closed_through']-ctx['first']).days>=n-1]
            self.assertEqual([s['n'] for s in json.loads(params['windows'])],expected)
            for token in ("c.checked_at<=%(published)s","c.inputs->>'stage'=%(stage)s",
                          "c.inputs->'daily'=w.daily","ORDER BY c.checked_at DESC,c.check_id DESC LIMIT 1",
                          "b.source_kind='response'","p.stage=%(stage)s","b.verified_at<=c.checked_at",
                          "pg.earliest>origin.published_at","d.release_id=%(release)s","pg.complete"):
                self.assertIn(token,sql)
            self.assertNotIn('raw_payload',sql)
        else:
            db.execute.assert_not_called()
        return result

    def test_mixed_current_outcomes_and_unpublished_window(self):
        day,week,month=self.read(proof(7,3),proof(1))
        self.assertEqual(day['status'],'matched')
        self.assertEqual(day['difference_count'],0)
        self.assertEqual(week['status'],'different')
        self.assertEqual(week['difference_count'],3)
        self.assertEqual(week['first'],LAST-timedelta(days=6))
        self.assertEqual(week['last'],LAST)
        self.assertEqual(week['checked_at'].microsecond,0)
        self.assertEqual(week['checked_at'].tzinfo,PT)
        self.assertEqual(month['status'],'pending')
        self.assertIsNone(month['check_id'])
        self.assertEqual(self.read(proof(30))[2]['status'],'matched')

    def test_untrusted_receipts_do_not_expose_details(self):
        bad=[proof(7,inputs={'stage':'verified'}), proof(7,inputs={'daily':{}}),
             proof(7,inputs={'reference':CTX['batches'][LAST]}),
             proof(7,result={'days':30}),proof(7,result={'daily_totals':dict(TOTAL,acos=1)}),
             proof(7,result={'difference_count':True}),proof(7,3,result={'fields':[]}),
             proof(1,inputs={'left':digest('stale')}),proof(1,result={'independent_responses':False}),
             proof(1,result={'placeholder_rows':dict(left=0,right=0)})]
        for index,replacement in ((1,'not-a-hash'),(2,STAMP+timedelta(microseconds=1)),(3,'insufficient'),
                                  (6,2),(7,1),(8,12),(9,10),(10,False),(11,False)):
            row=list(proof(1))
            row[index]=replacement
            bad.append(row)
        for i,row in enumerate(bad):
            with self.subTest(case=i):
                entry=self.read(row)[0 if row[0]==1 else 1]
                self.assertEqual(entry['status'],'invalid')
                for key in ('check_id','difference_count','checked_at'):
                    self.assertIsNone(entry[key])

    def test_only_safe_fields_even_when_different(self):
        for n in (1,7,30):
            sample=proof(n,5,result={'other':'internal note'})
            entry=next(x for x in self.read(sample) if x['days']==n)
            self.assertEqual(entry['status'],'different')
            self.assertEqual(set(entry),{'days','first','last','checked_at','check_id','difference_count','status'})
            self.assertNotIn('internal note',str(entry))
            self.assertNotIn(CTX['batches'][LAST],str(entry))

    def test_short_or_absent_history(self):
        result=self.read(ctx=dict(CTX,first=LAST-timedelta(days=4)))
        self.assertEqual([s['status'] for s in result],['pending','outside','outside'])
        for item in self.read(ctx=dict(CTX,closed_through=None)):
            self.assertEqual(item['status'],'outside')
            self.assertIsNone(item['first'])
            self.assertIsNone(item['last'])
