<script setup lang="ts">
import { computed } from 'vue'
import { can } from '../api'
import { useOps } from '../ops/context'
import StateFeedback from '../components/StateFeedback.vue'
import { label, usd, pct, number, productParams, type Term } from './model'
import { useRows } from './query'
import Pager from './Pager.vue'

const props=defineProps<{row:Term;mode:'daily'|'compare';window:number}>()
defineEmits<{jump:[item:Term,day?:string];close:[]}>()
const ops=useOps()
const path=computed(()=>'groups/'+encodeURIComponent(props.row.group_id)+'/terms')
const params=computed(()=>({...ops.range,...productParams(ops.selection),
  campaign_id:props.row.campaign_id,term:props.row.term,mode:props.mode,window:props.window}))
const {data,busy,issue,denied,current,load,go}=useRows<Term>(path,params,50)
const empty=(r:Term)=>['empty','missing','no_record','terms_unavailable','empty_terms','no_group_terms'].includes(r.status||'')
</script>
<template>
  <section class="history panel stack">
    <div class="panel-head">
      <h3>{{row.term}} · {{mode==='daily'?'每日表现':'跨组同名词对比'}}</h3>
      <div class="toolbar">
        <button v-if="can('ads:read')" class="btn sm primary" @click="$emit('jump',row)">进入来源活动 / 广告组 ›</button>
        <button class="btn sm" @click="$emit('close')">收起</button>
      </div>
    </div>
    <p v-if="data?.note" class="muted">{{ data.note }}</p>
    <StateFeedback v-if="busy" state="loading"/>
    <StateFeedback v-else-if="issue" :state="denied?'forbidden':'error'" :message="issue" @retry="load"/>
    <StateFeedback v-else-if="!data?.items.length" state="empty"/>
    <template v-else>
      <div class="table-wrap">
        <table>
          <thead><tr><th>{{mode==='daily'?'美西日期':'广告组'}}</th><th class="num">曝光</th><th class="num">点击</th>
            <th class="num">花费</th><th class="num">订单</th><th class="num">销售额</th><th class="num">ACOS</th><th>状态 / 追溯</th></tr></thead>
          <tbody>
            <tr v-for="(d,i) in data.items" :key="i">
              <td>{{mode==='daily'?d.day:d.group_name || d.group_id}}</td>
              <td v-if="empty(d)" colspan="6" class="absent">{{ d.status==='empty'?'当日原词报表为空':label(d.status) }} · 无可用词级指标</td>
              <template v-else>
                <td class="num">{{number(d.impressions)}}</td><td class="num">{{number(d.clicks)}}</td>
                <td class="num">{{usd(d.spend)}}</td><td class="num">{{number(d.orders)}}</td>
                <td class="num">{{usd(d.sales)}}</td><td class="num">{{pct(d.acos)}}</td>
              </template>
              <td>
                <button v-if="can('ads:read') && (mode==='compare'||empty(d))" class="btn sm ghost"
                    @click="$emit('jump',d,mode==='daily'?d.day:undefined)">{{mode==='daily'?'查看当日来源组操作 ›':'进入来源组 ›'}}</button>
                <span v-else class="badge">{{d.shared?'整组混投':label(d.status)}}</span>
              </td>
            </tr>
          </tbody>
        </table>
      </div>
      <Pager v-if="data.total>data.page_size" :result="data" :locked="!current" @go="go"/>
    </template>
  </section>
</template>
<style scoped>
.history{padding:15px;width:min(100%,calc(100vw - 385px));position:sticky;left:14px}
.history h3{overflow-wrap:anywhere;white-space:normal}
.table-wrap{max-height:260px}
td,th{padding:6px 9px;font-size:12px}
.absent{color:var(--warning)}
</style>
