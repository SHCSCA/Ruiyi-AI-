import type {Channel,FamilyWord,Position,RankDay} from './keywordData'
import type {Value} from './metrics'
import {observedTime} from '../alerts/budget.ts'

const names:Record<string,string>={
  not_queried:'尚未查询',
  unobserved:'排名待核实',
  failed:'查询失败',
  unranked:'已确认未上榜',
  ranked:'该渠道暂无数据',
  incomparable:'暂无可比排名',
  draft:'保存后采集',
}
export function position(row:RankDay|undefined,channel:Channel):Position {
  if(!row)return {status:'draft'}
  if(row.status!=='ranked')return {status:row.status}
  return {
    page:channel==='organic'?row.organic_page:row.ad_page,
    pageRank:channel==='organic'?row.organic_page_rank:row.ad_page_rank,
    rank:row[channel],status:row.status,
  }
}
export function place(n:Value) {
  const rank=Number(n)
  return Number.isSafeInteger(rank)&&rank>0?rank:null
}

export function rankText(p:Position) {
  const page=place(p.page),rank=place(p.pageRank),total=place(p.rank)
  if(page&&rank)return 'P'+page+'-'+rank
  if(total)return '#'+total
  return p.status&&Object.hasOwn(names,p.status)?names[p.status]:names.unobserved
}
export function rankTitle(p:Position) {
  const page=place(p.page),pageRank=place(p.pageRank),total=place(p.rank)
  if(page&&pageRank)return '第 '+page+' 页第 '+pageRank+' 名'+(total?' · 总第 '+total+' 名':'')
  if(total)return '总第 '+total+' 名，未提供页码'
  return rankText(p)
}

export function winner(item:FamilyWord,channel:Channel):Position {
  const leader=item[channel]
  if(leader)return {rank:leader.rank,page:leader.page,pageRank:leader.page_rank}
  const records=item.children.map(c=>c.latest)
  // Two positive but incomparable formats cannot determine a family winner.
  if(records.some(r=>r.status==='ranked'&&(place(r[channel]) || (channel==='organic'
    ?place(r.organic_page)&&place(r.organic_page_rank)
    :place(r.ad_page)&&place(r.ad_page_rank)))))return {status:'incomparable'}
  if(records.length&&records.every(r=>r.status===records[0].status)){
    return {status:records[0].status}
  }
  if(records.length&&records.every(r=>r.status==='ranked'||r.status==='unranked'))return {status:'ranked'}
  return {status:'unobserved'}
}

export function rankPoint(row:RankDay,key:Channel){
  return row.status==='ranked'?place(row[key]):null
}
export function rankSeries(rows:RankDay[],key:Channel){
  return {data:rows.map(row=>rankPoint(row,key)),spanGaps:false as const}
}
export function queryTime(value?:string|null) {
  return value?observedTime(value):'尚未查询'
}
export function rankPeriod(through:string,nextDay?:string){
  return '按美西已结日更新 · 截至 '+through+(nextDay?'（'+nextDay+' 进行中）':'')
}
