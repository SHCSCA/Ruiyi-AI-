import type { Entity } from './context'

export const adTypes = ['SP', 'SB', 'SBV', 'SD'] as const
const names: Record<string,string> = { SP:'商品推广', SB:'品牌广告', SBV:'品牌视频', SD:'展示广告' }
export function isBrand(type?:string) {
  return type==='SB' || type==='SBV' || type==='BRAND'
}
export function channelLabel(type?:string) {
  return type && Object.hasOwn(names,type) ? names[type]+' ('+type+')' : '—'
}
export function channelOption(type:string) {
  if(type==='BRAND') return 'SB/SBV 品牌整活动'
  return Object.hasOwn(names,type) ? type+' '+names[type] : '—'
}
export function adName(raw:string|null|undefined,id:string,kind:'广告活动'|'广告组',hint?:string|null) {
  for(const candidate of [raw,hint]){
    const name=candidate?.trim()
    if(name && !/^(?:(?:广告活动|广告组)\s*)?\d+$/.test(name))return name
  }
  return kind+' '+id
}
export function entityAdName(item:Entity,kind:'campaign'|'group') {
  const name=kind==='campaign' ? item.campaign_name : item.group_name
  const caption=kind==='campaign' ? '广告活动' : '广告组'
  return adName(name,item.id,caption,adName(item.name,item.id,caption,item.label))
}
