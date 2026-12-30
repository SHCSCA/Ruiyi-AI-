export const root='/api/v2/admin/alerts/'
export const fields={
  budget_pct:{name:'日预算消耗提醒线（%）',short:'预算消耗',suffix:'%',min:1,max:100,step:.01},
  hours_left:{name:'距美西当天结束至少（小时）',min:0,max:23,step:1},
  cpc_mult:{name:'单次点击成本上涨倍数',short:'点击成本',suffix:' 倍',min:1,max:100,step:.01},
  acos_pp:{name:'ACOS 高出近期水平（百分点）',short:'ACOS 上涨',suffix:' 个百分点',min:0,max:1000,step:.01},
  impression_pct:{name:'昨日曝光不超过平时的（%）',short:'曝光降至',suffix:'%',min:0,max:100,step:.01},
  impression_min:{name:'近 14 天曝光中位数门槛',min:1,max:1e9,step:1},
  waste_spend:{name:'近 7 天零出单花费门槛（美元）',short:'零出单花费',suffix:' 美元',min:.01,max:1e6,step:.01},
  growth_orders:{name:'起量好词最低 7 天订单数',short:'起量订单',suffix:' 单',min:1,max:100000,step:1},
  grace:{name:'允许延迟（分钟）',min:0,max:1440,step:1},
  confirmations:{name:'连续核对次数',min:2,max:4,step:1},
}
export const changeable=['budget_pct','cpc_mult','acos_pp','impression_pct','waste_spend','growth_orders'] as const
export const cards=[
  {id:'budget',name:'预算消耗过快与异常暂停',hint:'每天按美西时间核对活动花费和日预算。',fields:['budget_pct','hours_left']},
  {id:'efficiency',name:'ACOS / CPC 异常上涨',hint:'对比前 14 天正常水平，目标 ACOS 读取产品设置。',fields:['cpc_mult','acos_pp']},
  {id:'impression',name:'曝光骤降与零曝光',hint:'数据不全、无法确认可投时间时暂不提醒。',fields:['impression_pct','impression_min']},
  {id:'term',name:'搜索词花费浪费与起量好词',hint:'每日复核后评估，晚到订单改变结论时自动撤回。',fields:['waste_spend','growth_orders']},
  {id:'schedule',name:'分时策略核验',hint:'仅核对已确认的商品推广日预算或活动启停。',fields:['grace','confirmations']},
  {id:'rank',name:'核心词掉出首页',hint:'对比相邻两个已结束日期的真实页码。',fields:[]},
] as const

export type Metric=typeof changeable[number]
export type RuleValues=Record<typeof cards[number]['id'],boolean>&Record<keyof typeof fields,number>&{rank_scope:'both'|'organic'}
export type Override={parent_asin:string;patch:Partial<Record<Metric,number>>;start_date:string;end_date:string|null;reason:string}
export type Draft={revision:number;rules:RuleValues;overrides:Override[]}
export type Settings=Draft&{click_waste:number|null;scale_acos_max:number|string|null}
export type Score={hits:number;eligible:number;waiting:number}
export type Forecast={before:Score;after:Score}
export function description(patch:Override['patch']){
  return changeable.filter(key=>key in patch).map(key=>fields[key].short+' '+patch[key]+fields[key].suffix)
}
export function draftOf(state:Settings):Draft{
  return JSON.parse(JSON.stringify({revision:state.revision,rules:state.rules,overrides:state.overrides}))
}
