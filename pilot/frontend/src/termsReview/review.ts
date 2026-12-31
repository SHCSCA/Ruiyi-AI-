import {shift} from '../ops/calendar.ts'
import type {Selection} from '../ops/context'
import type {Incident} from '../alerts/model'

export const reviewHash='#terms?view=review'
export const isReviewHash=(hash:string)=>hash===reviewHash
export type Queue='todo'|'blocked'
export type Status='observe'|'negate'|'attribution'|'protect'|'covered'|'quiet'|'cross'|'verify'
export interface Group {
  group_key:string
  campaign_id:string
  group_id:string
  parent_asin:string|null
  asin:string|null
  product:string
  campaign:string
  group:string
  status:Status
  label:string
  reason:string
  spend:number
  term_count:number
  recent_spend:number
  clicks:number
}
interface Range {release_id:number;start_date:string;end_date:string}
export interface Page extends Range {
  queue:Queue
  counts:Record<Queue,number>
  total:number
  next_cursor:string|null
  items:Group[]
}
export interface Day {
  day:string
  spend:number|null
  clicks:number|null
  cpc:number|null
  in_attribution_window:boolean
}
export interface Term {
  term:string
  spend:number
  clicks:number
  recent_spend:number
  reviewed_spend:number
  source:string
  reason:string
  days:Day[]
  avg_cpc:number|null
  change_pct:number|null
}
export interface Detail extends Group, Range {
  summary:string
  terms:Term[]
  examples:{term:string;spend:number;orders:number;sales:number}[]
  citations:{asin:string;text:string;match:string}[]
  has_changes:boolean
  changes_yesterday?:boolean
}
export const tones: Record<Status,string> = {
  observe:'warning',negate:'brand',attribution:'',protect:'info',covered:'success',quiet:'',
  cross:'info',verify:'warning',
}

export function reviewRange(closed:string) {
  return {start_date:shift(closed,-29),end_date:closed}
}
export function closedLabel(range:Pick<Range,'start_date'|'end_date'>) {
  const short=(s:string)=>s.slice(5).replace('-','/')
  return '美西 '+short(range.start_date)+' 至 '+short(range.end_date)
}
const opaque=/^[a-f0-9]{64}$/
export interface Scope {
  release:number
  queue:Queue
  parent?:string
  search?:string
  focus?:string
  cursor?:string
}
function encodeSearch(query:string) {
  // Keep user-entered text out of clear request URLs. Authorization remains server-side.
  return btoa(String.fromCharCode(...new TextEncoder().encode(query)))
    .replaceAll('+','-').replaceAll('/','_').replace(/=+$/,'')
}
export function endpoint(scope:Scope,group?:string) {
  const params=new URLSearchParams({release_id:String(scope.release),queue:scope.queue})
  if(scope.parent)params.set('parent_asin',scope.parent)
  if(scope.search?.trim())params.set('q',encodeSearch(scope.search.trim()))
  if(group!==undefined&&!opaque.test(group))throw new Error('请重新选择要查看的广告组。')
  if(!group&&scope.cursor)params.set('cursor',scope.cursor)
  if(!group&&scope.focus&&opaque.test(scope.focus))params.set('focus',scope.focus)
  return '/api/v2/terms/review'+(group?'/'+group:'')+'?'+params
}
export function canReview(item:Incident) {
  return item.category==='term'&&!!item.scene.campaign_id&&!!item.scene.group_id
}
export function reviewSelection(item:Incident):Selection {
  return {review:true,campaign_id:item.scene.campaign_id,group_id:item.scene.group_id,
    reviewTerm:item.scene.term}
}
export async function focusKey(campaign:string,group:string) {
  const message=new TextEncoder().encode('SP/'+campaign+'/'+group)
  const result=await crypto.subtle.digest('SHA-256',message)
  return [...new Uint8Array(result)].map(x=>x.toString(16).padStart(2,'0')).join('')
}
export function browse(detail:Detail,word:string):Selection {
  return {campaign_id:detail.campaign_id,campaign_name:detail.campaign,
    group_id:detail.group_id,group_name:detail.group,termFocus:word,
    sceneRange:[detail.start_date,detail.end_date],fromReview:true}
}
export function excerpt(text:string,match:string) {
  const i=match?text.indexOf(match):-1
  if(i<0)return
  return {before:text.slice(0,i),match,after:text.slice(i+match.length)}
}
