import { api } from '../api'
import type { Value } from './metrics'
export { place,position,rankText,rankTitle } from './rankDisplay'

export interface Position {
  page?:number|null
  pageRank?:number|null
  rank?:number|string|null
  status?:string|null
}
export type Channel = 'organic'|'advertising'
export interface RankDay {
  day:string
  status:string
  organic:number|null
  advertising:number|null
  organic_page:number|null
  organic_page_rank:number|null
  ad_page:number|null
  ad_page_rank:number|null
  spend?:Value
  clicks?:Value
  orders?:Value
  observed_at?:string|null
  query_at?:string|null
}
export interface Performance {
  term?:string
  spend:Value
  acos?:Value
  orders:Value
  clicks?:Value
  coverage_days:number
}
export interface Quote {
  aba:Value
  period_end?:string|null
  stale?:boolean
  weekly?:Value
}
export interface RankTimes {
  last_query_at:string|null
  last_ranked_day:string|null
}
export interface HistoryRecord extends RankTimes {
  latest:RankDay
  history:RankDay[]
  delta:Record<Channel,number|null>
  seven:Performance|null
}
export interface Word extends HistoryRecord {
  term:string
  quote:Quote|null
}
export interface CoreData {
  asin:string
  release_id:number
  revision:number
  through:string
  next_day:string
  items:Word[]
  hot:(Performance & {term:string})[]
  source_state:string
}
export interface Target {
  child_asin:string
  title?:string|null
  finish?:string|null
  revision:number
  target_acos:Value
  keywords:string[]
}
export interface Leader {
  child_asin:string
  finish?:string|null
  rank:number|null
  page:number|null
  page_rank:number|null
  day:string
}
export interface Variant extends HistoryRecord {
  child_asin:string
  finish?:string|null
}
export interface FamilyWord extends RankTimes {
  term:string
  organic:Leader|null
  advertising:Leader|null
  children:Variant[]
  seven:Performance|null
  quote:Quote|null
}
export interface Family {
  parent_asin:string
  release_id:number
  through:string
  next_day:string
  children:Target[]
  items:FamilyWord[]
}
export type BatchRow = {child_asin:string; status:'saved'|'full'|'unchanged'|'conflict'; revision:number}
export type Batch = {items:BatchRow[]}

export function movement(n?:number|null) {
  return n==null?'':n===0?'持平':n>0?'↑ '+n:'↓ '+(-n)
}
export const parentPath = (asin:string) => '/api/v2/products/parents/'+encodeURIComponent(asin)
export async function family(asin:string, release:number, signal:AbortSignal) {
  const data=await api<Family>(parentPath(asin)+'/core-keywords?release_id='+release,{signal})
  if(data.parent_asin!==asin||data.release_id!==release)throw new Error('商品数据已变化，请重新打开。')
  return data
}
export const batchStatus:Record<BatchRow['status'],string>={
  saved:'已保存',full:'已满 5 词，未添加',unchanged:'无需修改',conflict:'其他人已修改，请刷新核对',
}
