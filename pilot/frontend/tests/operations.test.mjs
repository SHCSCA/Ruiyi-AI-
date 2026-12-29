// Run against the real TypeScript functions with Node 22's native type stripping.
import test from 'node:test'
import assert from 'node:assert/strict'
import {dates, presetRange} from '../src/ops/calendar.ts'
import {change, format, sign, valueFor} from '../src/products/metrics.ts'
import {plot} from '../src/products/plot.ts'

test('Pacific business day anchors every preset, including a closed prior month', () => {
  const today='2026-12-28'
  for(const [key,start,end,count] of [
    ['today',today,today,1],
    ['yesterday','2026-12-27','2026-12-27',1],
    ['7d','2026-12-22',today,7],
    ['30d','2026-11-29',today,30],
    ['month','2026-12-01',today,28],
    ['lastMonth','2026-11-01','2026-11-30',30],
    ['year','2026-01-01',today,362],
    ['365d','2025-12-29',today,365],
  ]) {
    assert.deepEqual(presetRange(key,today),{start,end})
    assert.equal(dates(start,end),count)
  }
})

test('new years, leap days and DST changes preserve calendar boundaries', () => {
  assert.deepEqual(presetRange('lastMonth','2027-01-01'),{start:'2026-12-01',end:'2026-12-31'})
  assert.deepEqual(presetRange('lastMonth','2024-03-01'),{start:'2024-02-01',end:'2024-02-29'})
  assert.deepEqual(presetRange('year','2024-12-31'),{start:'2024-01-01',end:'2024-12-31'})
  assert.deepEqual(presetRange('365d','2024-12-31'),{start:'2024-01-02',end:'2024-12-31'})
  assert.deepEqual(presetRange('7d','2026-03-10'),{start:'2026-03-04',end:'2026-03-10'})
  assert.deepEqual(presetRange('7d','2026-11-03'),{start:'2026-10-28',end:'2026-11-03'})
})

test('percentage metrics subtract percentage points, other metrics use relative change', () => {
  for(const key of ['acos','tacos','ctr','cvr','volume_cvr','ad_cvr','natural_share']){
    assert.equal(sign(change(key,'17.43','16.45')),'+0.98%')
    assert.equal(sign(change(key,0,2)),'-2.00%')
    assert.equal(sign(change(key,2,0)),'+2.00%')
    assert.equal(sign(change(key,2,null)),'—')
  }
  for(const key of ['orders','units','sales','spend','ad_sales','clicks','impressions','roas','cpc']){
    assert.equal(sign(change(key,5,4)),'+25.00%')
    assert.equal(sign(change(key,4,0)),'—')
    assert.equal(sign(change(key,null,4)),'—')
  }
})

test('zero attributed sales draw zero ACOS only in the chart, never for missing evidence', () => {
  for(const acos of [null,0,'0.00']){
    const metrics={spend:'2.31',ad_sales:'0.00',acos}
    assert.equal(format('acos',valueFor('acos',metrics)),'—')
    assert.deepEqual(plot('acos',metrics),{value:0,label:'0.00%（当日广告销售额 $0.00）'})
  }
  assert.deepEqual(plot('acos',{spend:5,ad_sales:null,acos:null}),{value:null,label:'—'})
  assert.deepEqual(plot('acos',{spend:null,ad_sales:0,acos:null}),{value:null,label:'—'})
  assert.equal(format('spend',0),'$0.00')
  assert.equal(format('spend',null),'—')
})
