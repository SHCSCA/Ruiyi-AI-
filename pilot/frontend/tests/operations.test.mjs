// Run against the real TypeScript functions with Node 22's native type stripping.
import test from 'node:test'
import assert from 'node:assert/strict'
import {dates, presetRange, publishedRange} from '../src/ops/calendar.ts'
import {change, format, sign, valueFor} from '../src/products/metrics.ts'
import {plot} from '../src/products/plot.ts'
import {dailyCalendar,dailyLines,dailyStatus,sameDays,selectedDays} from '../src/ads/termDays.ts'
import {endpoint} from '../src/ads/endpoint.ts'
import {budgetShift,direction,money,observedTime} from '../src/alerts/budget.ts'
import {position,queryTime,rankPeriod,rankSeries,rankText,rankTitle,winner} from '../src/products/rankDisplay.ts'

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

test('Pacific midnight keeps reports within published days until the first release', () => {
  const stale={today:'2026-12-30',last_day:'2026-12-29',first_day:'2025-12-29'}
  for(const [key,start,end] of [
    ['7d','2026-12-23','2026-12-29'],
    ['30d','2026-11-30','2026-12-29'],
    ['month','2026-12-01','2026-12-29'],
    ['lastMonth','2026-11-01','2026-11-30'],
    ['year','2026-01-01','2026-12-29'],
    ['365d','2025-12-30','2026-12-29'],
    ['yesterday','2026-12-28','2026-12-28'],
  ]) {
    const interval=publishedRange(key,stale)
    assert.deepEqual(interval,{start,end})
    assert.ok(interval.start>=stale.first_day && interval.end<=stale.last_day)
  }
  assert.deepEqual(publishedRange('today',stale),{start:stale.today,end:stale.today})
})

test('catching up without changing the Pacific clock restores all live presets', () => {
  const calendar={today:'2027-01-01',last_day:'2026-12-31',first_day:'2026-01-01'}
  const live={...calendar,last_day:calendar.today}
  for(const key of ['7d','30d','month','lastMonth','year','365d','yesterday','today']) {
    assert.deepEqual(publishedRange(key,calendar),presetRange(key,key==='today'?calendar.today:calendar.last_day))
    assert.deepEqual(publishedRange(key,live),presetRange(key,calendar.today))
    assert.deepEqual(publishedRange(key,{...live,last_day:'2027-01-02'}),publishedRange(key,live))
  }
  assert.deepEqual(publishedRange('7d',live),{start:'2026-12-26',end:'2027-01-01'})
  assert.deepEqual(publishedRange('month',live),{start:'2027-01-01',end:'2027-01-01'})
})

test('the first day bounds a partially retained year and leap days stay calendar days', () => {
  const leap={today:'2024-03-01',last_day:'2024-02-29',first_day:'2024-02-01'}
  assert.deepEqual(publishedRange('year',leap),{start:'2024-02-01',end:'2024-02-29'})
  assert.deepEqual(publishedRange('7d',leap),{start:'2024-02-23',end:'2024-02-29'})
  assert.deepEqual(publishedRange('30d',leap),{start:'2024-02-01',end:'2024-02-29'})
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

function daily(day,status,overrides={}) {
  const metrics = status==='active'
    ? {impressions:130,clicks:4,spend:'1.16',orders:1,sales:'17.30',acos:'6.705'}
    : status==='zero_activity'
      ? {impressions:0,clicks:0,spend:'0.00',orders:0,sales:'0.00',acos:null}
      : {impressions:null,clicks:null,spend:null,orders:null,sales:null,acos:null}
  return {campaign_id:'11',group_id:'22',term:'sink',day,status,first_seen_day:'2026-12-18',
    intraday:false,missing_reason:status==='missing_report'?'missing_report':null,...metrics,...overrides}
}
function termPage(items) {
  const counts={active:0,zero_activity:0,before_first_seen:0,missing_report:0}
  for (const item of items) counts[item.status]++
  return {release_id:1,query_id:'a'.repeat(64),items,total:items.length,page:1,page_size:366,
          calendar:{first_seen_day:items[0]?.first_seen_day??null,counts,intraday:items.filter(x=>x.intraday).map(x=>x.day)}}
}
function earlyDays() {
  return Array.from({length:18},(_,i)=>daily(new Date(Date.UTC(2026,11,17-i)).toISOString().slice(0,10),'before_first_seen'))
}

test('a verified zero is neutral, a missing report and unverified ownership never become zero',()=>{
  const page=termPage([daily('2026-12-22','zero_activity',{intraday:true}),
    daily('2026-12-21','missing_report',{missing_reason:'unverified_group'}),
    daily('2026-12-20','missing_report'),daily('2026-12-19','zero_activity'),daily('2026-12-18','active')])
  const result=dailyCalendar(page)
  assert.deepEqual(result.choices.map(c=>c.label),['全部 5 天','有触发 1 天','无触发(0) 2 天','首次出现前 0 天','缺报表 1 天 · 归属待核 1 天'])
  assert.deepEqual(result.rows.map(dailyStatus),['今日盘中暂无','归属待核','报表待补采','当日无触发','有触发'])
  assert.equal(dailyStatus(daily('2026-12-22','active',{intraday:true})),'盘中有触发')
  assert.deepEqual(selectedDays(result.rows,'zero_activity').map(d=>d.day),['2026-12-22','2026-12-19'])
  assert.equal(selectedDays(result.rows,'missing_report').every(row=>row.spend===null),true)
  const uncertain=dailyCalendar(termPage([page.items[1]]))
  assert.equal(uncertain.choices.at(-1).label,'归属待核 1 天')
})

test('before-first days collapse as one reversible range, without hiding missing dates or changing export rows',()=>{
  const page=termPage([daily('2026-12-18','active'),...earlyDays()])
  const {rows,choices}=dailyCalendar(page)
  assert.equal(choices.some(c=>c.key==='missing_report'),false)
  const folded=dailyLines(rows,new Set())
  assert.equal(folded.length,2)
  assert.deepEqual(folded[1],{kind:'range',start:'2026-11-30',end:'2026-12-17',count:18,
              key:'2026-11-30/2026-12-17',firstSeen:'2026-12-18'})
  const opened=new Set([folded[1].key])
  const details=dailyLines(rows,opened).filter(x=>x.kind==='day')
  assert.deepEqual(details.map(d=>d.row),page.items)
  assert.equal(dailyStatus(details[1].row),'首次出现于 2026-12-18')
  assert.equal(details[1].row.spend,null)
  opened.clear()
  assert.deepEqual(dailyLines(rows,opened),folded)
  const split=earlyDays()
  split[8]=daily(split[8].day,'missing_report')
  assert.deepEqual(dailyLines(split,new Set()).map(x=>x.kind),['range','day','range'])
  const before=selectedDays(split,'before_first_seen')
  assert.deepEqual(dailyLines(before,new Set()).map(x=>x.count),[8,9])
  assert.equal(sameDays(before,termPage(before)),true)
  assert.equal(sameDays(before,termPage(before.slice(1))),false)
})

test('calendar and filtered export reject partial, inconsistent or changed rows',()=>{
  const data=[daily('2026-12-19','zero_activity'),daily('2026-12-18','active')]
  const page=termPage(data)
  assert.equal(dailyCalendar({...page,total:3}),null)
  assert.equal(dailyCalendar(termPage([data[0],data[0]])),null)
  assert.equal(dailyCalendar(termPage([daily('2026-12-19','zero_activity',{spend:null})])),null)
  assert.equal(dailyCalendar(termPage([daily('2026-12-19','missing_report',{clicks:0})])),null)
  assert.equal(dailyCalendar(termPage([daily('2026-12-17','before_first_seen',{first_seen_day:null})])),null)
  for(const patch of [{status:'active'},{day:'2026-12-20'},{first_seen_day:null},{campaign_id:'12'},
                       {group_id:'23'},{term:'faucet'},{spend:'0.05'},{intraday:true},{status_label:'new'},{ctr:'3'}]) {
    assert.equal(sameDays(data,termPage([{...data[0],...patch},data[1]])),false)
  }
  assert.equal(sameDays(data,page),true)
  page.calendar.counts.active=2
  assert.equal(dailyCalendar(page),null)
})

test('full leap-year history stays in one daily response across both Pacific offset changes',()=>{
  const history=Array.from({length:366},(_,i)=>daily(new Date(Date.UTC(2024,11,31-i)).toISOString().slice(0,10),
                  'before_first_seen',{first_seen_day:'2025-01-01'}))
  const {rows}=dailyCalendar(termPage(history))
  const [range]=dailyLines(rows,new Set())
  assert.equal(range.count,366)
  assert.equal(range.start,'2024-01-01')
  assert.equal(range.end,'2024-12-31')
})

const reportDates={start_date:'2026-11-30',end_date:'2026-12-29',release_id:1500000143}
function adQuery(path,values) {
  return new URL(endpoint(path,{...reportDates,...values}),'https://workbench.invalid').searchParams
}

test('ad channels select a fixed attribution period independent of date range and stale controls',()=>{
  assert.equal(endpoint('',{window:30}),'')
  for(const [channel,expected] of [['ALL','7'],['SP','7'],['SD','7'],['BRAND','14'],['SB','14'],['SBV','14']]){
    for(const old of [undefined,1,7,14,30,'30','invalid']){
      const saved=Object.freeze({ad_type:channel,window:old})
      const q=adQuery('campaigns',saved)
      assert.deepEqual(q.getAll('window'),[expected])
      assert.equal(q.get('ad_type'),channel)
      assert.equal(q.get('start_date'),reportDates.start_date)
      assert.equal(q.get('end_date'),reportDates.end_date)
      assert.equal(saved.window,old)
      const csv=adQuery('campaigns',{...saved,query_id:'ad-token',export:'csv'})
      assert.deepEqual(csv.getAll('window'),[expected])
      assert.equal(csv.get('query_id'),'ad-token')
    }
  }
})

test('source-group drill-down and placement tabs do not restore legacy windows',()=>{
  const carry=Object.fromEntries(new URLSearchParams('campaign_id=42&group_id=18&window=1&window=30'))
  for(const path of ['top-group','campaigns/42/hourly-performance','campaigns/42/placements',
                     'campaigns/42/timeline','groups/18/targetings','groups/18/negatives']){
    const q=adQuery(path,carry)
    assert.deepEqual(q.getAll('window'),['7'])
    assert.equal(q.get('campaign_id'),'42')
    assert.equal(q.get('group_id'),'18')
  }
  for(const ad_type of ['SB','SBV','SD']){
    const q=adQuery('campaigns/42/timeline',{ad_type,campaign_id:'42',window:1})
    assert.equal(q.get('window'),ad_type==='SD'?'7':'14')
  }
})

test('daily search terms preserve filters, exact text and export cursor under the same seven-day rule',()=>{
  const saved=JSON.parse('{"window":14,"campaign_id":"42","sort":"spend","order":"desc"}')
  for(const mode of ['group','daily','compare','compare_daily']){
    const values={...saved,mode,term:'handle + tap & mixer',
      day_status:mode.endsWith('daily')?'zero_activity':undefined}
    const query=adQuery('groups/18/terms',values)
    const download=adQuery('groups/18/terms',{...values,query_id:'term-token',export:'csv'})
    assert.equal(query.get('window'),'7')
    assert.equal(query.get('term'),values.term)
    assert.equal(query.get('day_status'),values.day_status??null)
    assert.equal(download.get('query_id'),'term-token')
    assert.equal(download.get('export'),'csv')
    download.delete('query_id')
    download.delete('export')
    assert.deepEqual([...download],[...query])
  }
})

test('budget amounts preserve the observation precision without inventing a zero',()=>{
  assert.equal(money('1.86',true),'+$1.86')
  assert.equal(money('0.0000010',true),'+$0.000001')
  assert.equal(money('5.6600'),'$5.66')
  assert.equal(money('-0.00',true),'$0.00')
  assert.equal(money('0',true),'$0.00')
  assert.equal(budgetShift('-3.00'),'下调 $3.00')
  assert.equal(budgetShift('1.5'),'上调 $1.50')
  assert.equal(budgetShift('0.00'),'无变动')
  for(const value of [undefined,null,'','NaN','1e5','3x','+Infinity']){
    assert.equal(direction(value),null)
    assert.equal(money(value),'—')
  }
})

test('budget observation dates always use Pacific month/day and respect DST',()=>{
  assert.equal(observedTime('2026-12-30T17:06:28-08:00'),'美西 12/30 17:06:28')
  assert.equal(observedTime('2026-07-03T06:04:07Z'),'美西 07/02 23:04:07')
  assert.equal(observedTime('2026-03-08T09:59:59Z'),'美西 03/08 01:59:59')
  assert.equal(observedTime('2026-03-08T10:00:01Z'),'美西 03/08 03:00:01')
  assert.equal(observedTime('2026-11-01T08:30:00Z'),'美西 11/01 01:30:00（夏令时）')
  assert.equal(observedTime('2026-11-01T09:30:00Z'),'美西 11/01 01:30:00（冬令时）')
  assert.equal(observedTime('2026-12-30T17:06:28'),'时间待核对')
})

test('SP activity-only conflict filter keeps the operation date, type, and paging cursor',()=>{
  const q=adQuery('campaigns/42/timeline',{campaign_id:'42',ad_type:'SP',action:'budget',only_conflict:1,
    day:'2026-12-20',page:2,query_id:'approved',group_id:undefined})
  assert.equal(q.has('group_id'),false)
  assert.equal(q.get('window'),'7')
  assert.equal(q.get('only_conflict'),'1')
  assert.equal(q.get('day'),'2026-12-20')
  assert.equal(q.get('action'),'budget')
  assert.equal(q.get('page'),'2')
  assert.equal(q.get('query_id'),'approved')
})

test('rank dates distinguish closed reports, local query clocks, and a missing observation',()=>{
  assert.equal(rankPeriod('2026-12-29','2026-12-30'),'按美西已结日更新 · 截至 2026-12-29（2026-12-30 进行中）')
  assert.equal(rankPeriod('2026-12-31','2027-01-01'),'按美西已结日更新 · 截至 2026-12-31（2027-01-01 进行中）')
  assert.equal(queryTime('2026-12-30T20:41:12+08:00'),'美西 12/30 04:41:12')
  assert.equal(queryTime('2026-07-04T02:31:08Z'),'美西 07/03 19:31:08')
  assert.equal(queryTime(null),'尚未查询')
})

test('negative, pending, failed and never queried remain distinct for both channels',()=>{
  for(const [status,label] of [['not_queried','尚未查询'],['unobserved','排名待核实'],
    ['failed','查询失败'],['unranked','已确认未上榜'],['unknown','排名待核实']]){
    for(const channel of ['organic','advertising']){
      const p=position({status,organic:null,advertising:null},channel)
      assert.equal(rankText(p),label)
      assert.equal(rankTitle(p),label)
    }
  }
  assert.equal(rankText(position(undefined,'organic')),'保存后采集')
})

test('daily natural and paid positions use their own values and never infer a missing channel',()=>{
  const first={status:'ranked',organic:68,organic_page:2,organic_page_rank:20,advertising:null}
  const next={...first,organic:55,organic_page_rank:7,advertising:5,ad_page:3,ad_page_rank:5}
  assert.equal(rankText(position(first,'organic')),'P2-20')
  assert.match(rankTitle(position(first,'organic')),/总第 68 名/)
  assert.equal(rankText(position(first,'advertising')),'该渠道暂无数据')
  assert.equal(rankText(position(next,'organic')),'P2-7')
  assert.match(rankTitle(position(next,'organic')),/总第 55 名/)
  assert.equal(rankText(position(next,'advertising')),'P3-5')
  assert.match(rankTitle(position(next,'advertising')),/总第 5 名/)
  assert.equal(rankText(position({status:'ranked',advertising:5},'organic')),'该渠道暂无数据')
  assert.equal(rankText(position({status:'ranked',organic:8},'organic')),'#8')
})

test('ranking series preserve gaps, including failed days and absent paid positions',()=>{
  const rows=[{status:'ranked',organic:68},{status:'unobserved'},{status:'failed'},
    {status:'unranked'},{status:'not_queried'},{status:'ranked',organic:0,advertising:-1},
    {status:'ranked',organic:55,advertising:5}]
  assert.deepEqual(rankSeries(rows,'organic'),{data:[68,null,null,null,null,null,55],spanGaps:false})
  assert.deepEqual(rankSeries(rows,'advertising'),{data:[null,null,null,null,null,null,5],spanGaps:false})
})

test('a family must not claim all children are unranked when one remains unverified',()=>{
  const word=(...states)=>({children:states.map(status=>({latest:{status}}))})
  assert.equal(rankText(winner(word('unranked','unobserved'),'organic')),'排名待核实')
  assert.equal(rankText(winner(word('unranked','unranked'),'organic')),'已确认未上榜')
  assert.equal(rankText(winner(word('not_queried'),'organic')),'尚未查询')
  assert.equal(rankText(winner(word('failed'),'organic')),'查询失败')
  assert.equal(rankText(winner(word('ranked'),'advertising')),'该渠道暂无数据')
  const entry={...word('ranked'),organic:{rank:55,page:2,page_rank:7}}
  assert.equal(rankText(winner(entry,'organic')),'P2-7')
})
