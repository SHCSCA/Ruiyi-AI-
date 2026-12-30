<script setup lang="ts">
import { computed, defineAsyncComponent, ref, watch } from 'vue'
import AnimatedMetric from '../components/AnimatedMetric.vue'
import SegmentedControl from '../components/SegmentedControl.vue'
import InfoTip from '../components/InfoTip.vue'
import {toast,reduced} from '../motion'
import { can } from '../api'
import StateFeedback from '../components/StateFeedback.vue'
import ProductIdentity from '../ops/ProductIdentity.vue'
import { holdPublication, useOps } from '../ops/context'
import TrendChart from '../products/TrendChart.vue'
import { useReport } from '../products/report'
import {
  alerts, categoryLabel, change, format, labels, numberOf, sign, tone, valueFor,
  type Field, type Trend, type Alert,
} from '../products/metrics'

import { usePageAlerts } from '../alerts/markers'
import { showIncident } from '../alerts/overlay'
interface RankMove {
  term:string; parent_asin:string; child_asin:string; channel:string
  page:number; page_rank:number; previous:number; day:string
}
const CoreKeywords=defineAsyncComponent(()=>import('./CoreKeywords.vue'))
const pending=ref<RankMove>()
holdPublication(()=>!!pending.value)
const modes=[{value:'metric',label:'指标对比'},{value:'time',label:'时间对比'}] as const
const ops = useOps()
const compareMode = ref<'time'|'metric'>('metric')
const defaults:Field[] = ['sales','acos','spend']
const selected = ref<Field[]>([...defaults])
const cards: {field:Field;color:string}[] = [
  {field:'units',color:'#0284c7'},{field:'sales',color:'#287de1'},
  {field:'spend',color:'#65a30d'},{field:'ad_sales',color:'#0d9488'},
  {field:'acos',color:'#dc5278'},{field:'tacos',color:'#8b5cf6'},
  {field:'roas',color:'#d97706'},{field:'orders',color:'#0369a1'},
]
const lines = computed(() => (compareMode.value==='time' ? selected.value.slice(0,1) : selected.value)
  .map(key => cards.find(c => c.field===key)!))
const {data,issue,denied,busy,refresh,dirty} = useReport<Trend & {rank_moves?:RankMove[]}>('overview/trend', () => ({
  compare_mode:compareMode.value,
}), '经营总览')
const values = computed(() => cards.map(c => ({
  ...c, active:lines.value.some(line=>line.field===c.field),
  current:valueFor(c.field,data.value?.summary),
  previous:change(c.field,valueFor(c.field,data.value?.summary),valueFor(c.field,data.value?.previous)),
})))
const reference = computed(() => {
  const item=data.value?.brand_reference
  return can('ads:read') && item?.coverage ? item : null
})
function showChannels(){
  if(reference.value && !dirty.value && !busy.value)ops.navigate('ads')
}
const maxSales = computed(() => Math.max(0,...(data.value?.categories??[]).map(
  c => numberOf(c.metrics.sales)??0)))
const {top}=usePageAlerts('overview',()=>[],()=>!!data.value&&!dirty.value&&!busy.value)
const urgent=computed(()=>top.value.filter(item=>item.category!=='rank'||!data.value?.rank_moves?.some(m=>
  m.child_asin===item.scene.child_asin&&m.term===item.scene.keyword&&m.day===item.day)))
const alertKeys = Object.keys(alerts) as Alert[]
const showAllMoves=ref(false)
const moves=computed(()=>data.value?.rank_moves??[])
const visibleMoves=computed(()=>showAllMoves.value?moves.value:moves.value.slice(0,5))
watch(()=>moves.value[0]?.day,()=>{showAllMoves.value=false})
const label = computed(() => compareMode.value==='time'
  ? '选择 1 项指标，本期与等长上期对比。' : '点击指标卡叠加走势，可同时选择 3 项。')
const changed=computed(()=>defaults.join()!==selected.value.join()||compareMode.value!=='metric')
function restore(){selected.value=[...defaults];compareMode.value='metric'}
function toggle(field:Field,event:MouseEvent) {
  if (compareMode.value==='time') {
    selected.value = [field,...selected.value.filter(k=>k!==field)].slice(0,3)
  } else if (selected.value.includes(field)) {
    if (selected.value.length>1) selected.value = selected.value.filter(k=>k!==field)
    else {
      toast('至少保留 1 项指标')
      if(!reduced.matches)(event.currentTarget as HTMLElement).animate(
        [{translate:'0'},{translate:'2px'},{translate:'-2px'},{translate:'0'}],{duration:180})
    }
  } else selected.value = [...selected.value.slice(-2),field]
}
function reset() {
  if (ops.range.category) ops.setCategory(null)
  ops.setPreset('7d')
}
</script>
<template>
  <section class="ops-report stack" :class="{'is-refreshing':!!data && (dirty || busy)}">
    <div class="panel stack">
      <div class="section-head">
        <div><h2>业绩走势</h2><span class="muted">{{ label }}</span></div>
        <div class="toolbar">
          <SegmentedControl label="走势对比" :options="modes" v-model="compareMode"/>
          <Transition name="motion-optional"><button v-if="changed" class="btn sm" @click="restore">恢复默认</button></Transition>
        </div>
      </div>
      <StateFeedback v-if="!data && !issue" state="loading" />
      <StateFeedback v-else-if="issue" :state="denied?'forbidden':'error'" :message="issue" @retry="refresh" />
      <StateFeedback v-else-if="!data?.items.length" state="empty" message="当前范围没有可用的业绩数据。">
        <button @click="reset">重置筛选</button>
      </StateFeedback>
      <template v-else>
        <div class="cards">
          <button v-for="card in values" :key="card.field" class="tile" :data-field="card.field" :aria-pressed="card.active"
                  :style="{ '--series': card.color }" @click="toggle(card.field,$event)">
            <span class="name">{{ labels[card.field] }}<i class="motion-check" v-if="card.active">✓</i></span>
            <AnimatedMetric :field="card.field" :value="card.current"/>
            <span class="compare" :title="card.field==='acos'||card.field==='tacos'?'本期与上期的百分点差':'相对等长上期的变化率'">
              <span>环比 <em :class="tone(card.field, card.previous)">{{ sign(card.previous) }}</em></span>
            </span>
          </button>
        </div>
        <div class="legend muted">
          <span v-for="line in lines" :key="line.field">
            <i :style="{borderColor:line.color}"/>{{ labels[line.field] }}
          </span>
          <span v-if="compareMode==='time'"><i class="previous"/>上期同长度</span>
          <span v-if="data.items.some(p=>p.rolling)"><i class="pending"/>近期数据<InfoTip text="最近几天的广告订单可能继续补入，更新后会计入原点击日。"/></span>
          <small>点击日期点查看运营日报</small>
        </div>
        <TrendChart :points="data.items" :lines="lines" :compare="compareMode==='time'"
                    :today="ops.context.today" @day="day=>ops.navigate('daily',{day})"/>
        <Transition name="motion-optional">
          <aside v-if="reference" class="portfolio ad-data" data-portfolio-summary aria-label="全渠道广告组合参考">
            <div class="reference-label">全渠道广告组合参考
              <InfoTip text="SP 按试点广告组合汇总，SB 和 SBV 按整活动统计，SD 按展示广告明细汇总。主卡按领星「产品表现」统计，两处花费可能重叠，请勿相加。"/>
            </div>
            <div class="channels">
              <span>SP 花费<strong data-sp-spend>{{format('spend',reference.sp_spend)}}</strong>
                <small v-if="reference.full_scope && reference.coverage.sp<reference.days">
                  已核实 {{reference.coverage.sp}} / {{reference.days}} 天</small>
              </span>
              <span>SB/SBV 花费<strong data-brand-spend>{{format('spend',reference.brand_spend)}}</strong>
                <small v-if="reference.coverage.brand<reference.days">
                  已核实 {{reference.coverage.brand}} / {{reference.days}} 天</small>
              </span>
              <span>SD 花费<strong data-sd-spend>{{format('spend',reference.sd_spend)}}</strong>
                <small v-if="reference.coverage.sd<reference.days">
                  已核实 {{reference.coverage.sd}} / {{reference.days}} 天</small>
              </span>
              <span>试点组合总花费<strong data-portfolio-spend>{{format('spend',reference.portfolio_spend)}}</strong></span>
            </div>
            <button type="button" data-portfolio-jump class="btn ghost sm" :disabled="dirty||busy"
                    @click="showChannels">查看各渠道明细 ›</button>
            <p v-if="!reference.full_scope">仅显示当前范围内的完整活动。SP 与合计仅在可查看全部试点时提供。</p>
            <p v-else-if="reference.unassigned">部分活动未核实所属组合，暂不合计。</p>
            <p v-else-if="reference.coverage_days<reference.days">部分日期缺少凭证，仅列出已核实花费，暂不合计。</p>
          </aside>
          <p v-else-if="can('ads:read')" class="muted">当前范围暂无可核实的广告组合明细。</p>
        </Transition>
      </template>
    </div>
    <div v-if="data?.items.length" class="bottom">
      <section class="panel stack">
        <div class="section-head"><h2>重点待办</h2><span class="muted">商品按所选区间统计，排名看最近结束日</span></div>
        <div class="toolbar">
          <button v-for="key in alertKeys" :key="key" class="pill" :disabled="!can('matrix:read')"
                  @click="ops.navigate('matrix',{alert:key})">
            {{ alerts[key] }} <b>{{ data.alerts[key] ?? '—' }}</b>
          </button>
        </div>
        <button v-for="item in urgent" :key="item.public_id" class="rank-move reminder" @click="showIncident(item.public_id)">
          <span>{{item.product}} · {{item.object}}</span>
          <b>{{item.title}} ›</b>
        </button>
        <button v-for="(m,i) in visibleMoves" :key="[m.child_asin,m.term,m.channel].join(' ')" class="rank-move" :class="{'motion-row':i>=5}"
          @click="pending=m" :title="m.child_asin+' · '+m.day+' · 查看历史排名'">
          <span>{{m.day.slice(5)}} · {{m.term}} · {{m.child_asin}}</span>
          <b :class="m.page===1?'better':'worse'">{{m.channel}}{{m.page===1?'进入首页':'掉出首页'}} P{{m.previous}} → P{{m.page}}-{{m.page_rank}} ›</b>
        </button>
        <button v-if="moves.length>5" class="btn ghost sm more-moves" :aria-expanded="showAllMoves" @click="showAllMoves=!showAllMoves">
          {{showAllMoves?'收起':'展开其余 '+(moves.length-5)+' 条'}} <span class="caret" aria-hidden="true">⌄</span>
        </button>
        <div v-for="row in data.highlights" :key="(row.child_asin||row.parent_asin)+row.alert" class="item">
          <ProductIdentity :asin="row.child_asin||row.parent_asin" :title="row.title" :finish="row.finish" :size="32"/>
          <span class="badge warning">{{ alerts[row.alert] ?? '关注花费' }}</span>
          <strong>{{ format('spend',row.metrics.spend) }}</strong>
          <button v-if="can('matrix:read')" class="btn sm ghost" @click="ops.navigate('matrix',{
            parent_asin:row.parent_asin,child_asin:row.child_asin??undefined})">查看 ›</button>
        </div>
        <p v-if="!data.highlights?.length && !data.rank_moves?.length && !urgent.length" class="muted">当前范围没有可列出的商品待办。</p>
      </section>
      <section class="panel stack">
        <div class="section-head"><h2>品类贡献</h2><span class="muted">销售额 · TACOS</span></div>
        <div v-for="row in data.categories" :key="row.category" class="bar">
          <span>{{ categoryLabel(row.category) }}</span>
          <div class="track"><i v-if="numberOf(row.metrics.sales)!==null && maxSales>0"
             :style="{transform:'scaleX('+Math.max(0,Number(row.metrics.sales)/maxSales)+')'}"/></div>
          <strong>{{ format('sales',row.metrics.sales) }}</strong><span>{{ format('tacos',row.metrics.tacos) }}</span>
        </div>
        <p class="muted" v-if="!data.categories?.length">当前范围没有可核对的品类数据。</p>
      </section>
    </div>
  </section>
  <CoreKeywords v-if="pending" :asin="pending.child_asin" :parent-asin="pending.parent_asin"
     :initial-term="pending.term" @close="pending=undefined" @saved="refresh"/>
</template>
<style scoped>
.bottom .reminder b{color:var(--danger);overflow-wrap:anywhere;white-space:normal;text-align:right;min-width:0}
.cards{display:grid;grid-template-columns:repeat(8,minmax(0,1fr));gap:8px;container-type:inline-size}
.tile{position:relative;display:grid;grid-template-columns:minmax(0,1fr);align-content:start;justify-items:stretch;
  text-align:left;gap:5px;padding:11px 9px 11px 12px;min-width:0;border-radius:10px;color:var(--text);
  background:var(--subtle);border-color:var(--line);font-weight:500;overflow:hidden;
  transition:scale var(--t-instant) var(--ease-out),transform var(--fast),border-color var(--fast),box-shadow var(--fast)}
.tile::before{content:'';position:absolute;inset:0 auto 0 0;width:3px;background:var(--series);
  transform:scaleY(0);transition:transform 150ms var(--ease)}
.tile[aria-pressed=true]{border-color:color-mix(in srgb,var(--series) 48%,var(--line));background:var(--surface);
  transform:translateY(-2px);box-shadow:0 5px 14px #0f172a0d}
.tile[aria-pressed=true]::before{transform:scaleY(1)}
.tile:enabled:hover{border-color:var(--series)}
.tile:enabled:active{transform:translateY(0)}
.tile .name{display:flex;align-items:center;justify-content:space-between;color:var(--secondary);font-size:12px}
.tile :deep(strong){font-variant-numeric:tabular-nums;font-size:clamp(15px,1.35vw,21px);letter-spacing:-.3px;overflow-wrap:anywhere}
.tile i,.tile em{font-style:normal;font-weight:600}
.tile[aria-pressed=true] :deep(strong),.tile i{color:color-mix(in srgb,var(--series) 85%,var(--text))}
.compare,.legend,.legend span{display:flex;align-items:center;flex-wrap:wrap;gap:6px}
.compare{color:var(--muted);font-size:11px;line-height:1.35}
.compare span{min-width:0;overflow-wrap:anywhere}
.legend{gap:13px}
.legend i{width:19px;border-top:2px solid currentColor}
.legend i.previous{border-top-style:dashed}
.legend i.pending{border-top-style:dotted}
.legend small{margin-left:auto}
.portfolio{display:grid;grid-template-columns:auto minmax(0,1fr) auto;align-items:center;gap:8px 18px;padding:11px 14px;
  color:var(--secondary);background:var(--tint);border-radius:9px;font-size:12px}
.reference-label{display:inline-flex;align-items:center;gap:2px;color:var(--accent);font-weight:600}
.channels{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));row-gap:8px;overflow-wrap:anywhere}
.channels span{padding-inline:12px 4px;border-left:1px solid var(--line)}
.channels strong{display:block;font-size:15px;font-variant-numeric:tabular-nums;color:var(--text);margin-top:2px}
.channels span:last-child strong{color:var(--accent)}
.channels small,.portfolio p{color:var(--warning);font-size:11px}
.portfolio p{grid-column:1/-1;margin:0}
.portfolio button{justify-self:end;white-space:nowrap}
@media(max-width:1150px){
  .portfolio{grid-template-columns:1fr auto}
  .portfolio button{grid-area:1/2}
  .channels{grid-column:1/-1}
}
@media(max-width:630px){.channels{grid-template-columns:repeat(2,minmax(0,1fr))}.portfolio{padding:10px;gap:8px}}
.bottom{display:grid;grid-template-columns:minmax(0,1.2fr) minmax(0,1fr);gap:14px}
.bottom b{color:var(--accent)}
.item,.bar{display:grid;align-items:center;gap:9px}
.item{grid-template-columns:minmax(100px,1fr) auto auto auto;padding-top:9px;border-top:1px solid var(--line)}
.bar{grid-template-columns:5em 1fr 6.5em 4.5em}
.bar strong,.bar span:last-child{text-align:right}
.track{height:8px;border-radius:8px;background:var(--canvas);overflow:hidden}
.rank-move{flex-wrap:wrap;justify-content:space-between;font-size:12px;overflow-wrap:anywhere}
.more-moves{align-self:center;margin-block:-6px}
.track i{display:block;transform-origin:left;transition:transform var(--t-data) var(--ease-out);height:100%;background:linear-gradient(90deg,#0d9488,#2dd4bf);border-radius:inherit}
@media(max-width:1400px){.cards{grid-template-columns:repeat(4,minmax(0,1fr))}}
@media(max-width:1130px){.bottom{grid-template-columns:1fr}}
@media(max-width:800px){.cards{grid-template-columns:repeat(2,minmax(0,1fr))}.item{grid-template-columns:minmax(0,1fr) auto}.bar{grid-template-columns:4em minmax(0,1fr) auto auto;font-size:12px}}
</style>
