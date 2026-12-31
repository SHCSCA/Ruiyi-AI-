// Node 22 --experimental-strip-types --test src/termsReview/review.test.mjs
import {test} from 'node:test'
import assert from 'node:assert/strict'
import {createHash} from 'node:crypto'
import {
  browse,canReview,closedLabel,endpoint,excerpt,focusKey,isReviewHash,reviewHash,
  reviewRange,reviewSelection,tones,
} from './review.ts'

const scope={queue:'todo',release:123}
const group={campaign_id:'910003',group_id:'810005',campaign:'活动',group:'广告组'}
const term='Customer  search · 原词'
const queueUrl=options=>new URL(endpoint(options),'https://example.invalid')

test('only the literal review hash opens the new page',()=>{
  assert.equal(reviewHash,'#terms?view=review')
  assert.equal(isReviewHash(reviewHash),true)
  for(const value of ['#terms','#terms?window=7','#terms?view=review&term=private',
                      '#terms?view=review&view=review','#terms?VIEW=REVIEW','#alerts','#ads?view=review']){
    assert.equal(isReviewHash(value),false)
  }
})
test('review window is exactly 30 Pacific closed dates through month, year and DST changes',()=>{
  for(const [end,start] of [['2026-12-29','2026-11-30'],['2026-01-05','2025-12-07'],
                             ['2024-03-01','2024-02-01'],['2026-03-09','2026-02-08'],['2026-11-02','2026-10-04']]){
    assert.deepEqual(reviewRange(end),{start_date:start,end_date:end})
  }
  assert.equal(closedLabel(reviewRange('2026-12-29')),'美西 11/30 至 12/29')
})
test('group locator is an opaque lowercase digest and does not include the incident text',async()=>{
  const value=await focusKey(group.campaign_id,group.group_id)
  assert.equal(value,createHash('sha256').update('SP/910003/810005').digest('hex'))
  const url=queueUrl({...scope,...group,term,focus:value})
  assert.equal(url.searchParams.get('focus'),value)
  assert.equal(url.searchParams.has('q'),false)
  assert.deepEqual([...url.searchParams.keys()],['release_id','queue','focus'])
  assert.equal(url.hash,'')
  assert.equal(url.href.includes(term),false)
})
test('detail uses group identity and visible filters, never a cursor, alert query or browse dates',()=>{
  const key='3'.repeat(64)
  const filter={...scope,queue:'blocked',cursor:'previous',parent:'B012345678',focus:key,
    term,reviewTerm:term,keyword:'cross',window:14,start_date:'2025-03-01',search:' '}
  const url=new URL(endpoint(filter,key),'https://example.invalid')
  assert.equal(url.pathname,'/api/v2/terms/review/'+key)
  assert.deepEqual(Object.fromEntries(url.searchParams),{release_id:'123',queue:'blocked',parent_asin:filter.parent})
  assert.equal(queueUrl(filter).searchParams.get('cursor'),'previous')
  for(const bad of ['../another', 'G1BFCAE', '', group.campaign_id, key+'?queue=blocked']){
    assert.throws(()=>endpoint(filter,bad))
    assert.equal(queueUrl({...scope,focus:bad}).searchParams.has('focus'),false)
  }
})
test('user-entered search is trimmed UTF-8 base64url with no padding or duplicate keys',()=>{
  for(const text of ['faucet + tap / ?', '🌊 喷头+阀门', 'title&queue=todo',term]){
    const url=queueUrl({...scope,queue:'blocked',search:'  '+text+'  '})
    assert.equal(url.searchParams.get('queue'),'blocked')
    assert.deepEqual(url.searchParams.getAll('q'),[Buffer.from(text).toString('base64url')])
    assert.equal(url.href.includes(text),false)
  }
})
test('return to the original group pins the same raw word and does not invoke cross-group mode',()=>{
  const range=reviewRange('2026-12-29')
  const result=browse({...group,...range},term)
  assert.equal(result.termFocus,term)
  assert.deepEqual(result.sceneRange,['2026-11-30','2026-12-29'])
  assert.equal(result.keyword,undefined)
  assert.equal(result.group_id,group.group_id)
  assert.equal(result.campaign_id,group.campaign_id)
  assert.equal(result.fromReview,true)
})
test('link an authorized term alert without carrying the original seven-day filters into review',()=>{
  const event={category:'term',scene:{...group,term,start_date:'2026-12-23'}}
  assert.equal(canReview(event),true)
  assert.equal(canReview({...event,category:'budget'}),false)
  assert.equal(canReview({...event,scene:{term}}),false)
  assert.deepEqual(reviewSelection(event),{
    review:true,reviewTerm:term,campaign_id:group.campaign_id,group_id:group.group_id,
  })
})
test('title evidence highlights only the exact substring, preserving original case and punctuation',()=>{
  assert.deepEqual(excerpt('Chrome <Valve> only','Valve'),{before:'Chrome <',match:'Valve',after:'> only'})
  assert.equal(excerpt('Chrome <Valve> only','valve'),undefined)
  assert.equal(excerpt('Faucet',''),undefined)
  assert.equal(excerpt('Faucet','Chrome'),undefined)
})
test('all supported queue states have an explicit visual tone',()=>{
  assert.deepEqual(Object.keys(tones).sort(),['attribution','covered','cross','negate','observe','protect','quiet','verify'])
  assert.notEqual(tones.observe,tones.negate)
})
