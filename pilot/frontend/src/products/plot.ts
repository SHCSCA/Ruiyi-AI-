import {format,numberOf,type Metrics,type Field} from './metrics.ts'

/** Presentation only. A missing numerator is not evidence for a zero point. */
export function plot(field:Field,metrics?:Metrics|null) {
  const actual=numberOf(metrics?.[field])
  const spend=numberOf(metrics?.spend)
  const sales=numberOf(field==='tacos'?metrics?.sales:metrics?.ad_sales)
  let reason=''
  if (spend!==null && sales!==null) {
    if ((field==='acos'||field==='roas') && sales===0) reason='当日广告销售额 $0.00'
    else if (field==='roas' && spend===0) reason='当日广告花费 $0.00'
    else if (field==='tacos' && sales===0) reason='当日总销售额 $0.00'
  }
  const value=reason?0:actual
  return {value,label:format(field,value)+(reason?'（'+reason+'）':'')}
}
