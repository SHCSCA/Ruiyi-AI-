import { api } from '../api'
import type { Value } from './metrics'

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
export interface HistoryRecord {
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
export interface FamilyWord {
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
  children:Target[]
  items:FamilyWord[]
}
export type BatchRow = {child_asin:string; status:'saved'|'full'|'unchanged'|'conflict'; revision:number}
export type Batch = {items:BatchRow[]}

export function position(row:RankDay|undefined, channel:Channel):Position {
  return {
    page:channel==='organic'?row?.organic_page:row?.ad_page,
    pageRank:channel==='organic'?row?.organic_page_rank:row?.ad_page_rank,
    rank:row?.[channel],status:row?.status,
  }
}
export const place = (n:Value) => {
  const rank=Number(n)
  return Number.isSafeInteger(rank)&&rank>0?rank:null
}
export function rankText(p:Position) {
  const page=place(p.page), rank=place(p.pageRank), total=place(p.rank)
  if(page&&rank)return 'P'+page+'-'+rank
  if(total)return '#'+total
  return p.status==='unranked'?'未上榜':'—'
}
export function rankTitle(p:Position) {
  const page=place(p.page), pageRank=place(p.pageRank), total=place(p.rank)
  if(page&&pageRank)return '第 '+page+' 页第 '+pageRank+' 名'+(total?' · 总第 '+total+' 名':'')
  if(total)return '总第 '+total+' 名，未提供页码'
  if(p.status==='failed')return '本次查询未成功'
  return p.status==='unranked'?'已查询，未上榜':'当日尚未观察到排名'
}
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
export const statusOf = (row?:RankDay) => {
  if(!row)return '保存后采集'
  return ({ranked:'已观察',unranked:'未上榜',failed:'查询未成功',unobserved:'尚未观察'} as Record<string,string>)[row.status]||'尚未观察'
}
