<script setup lang="ts">
import {computed,defineAsyncComponent,nextTick,onBeforeUnmount,ref,watch} from 'vue'
import {can} from '../api'
import {useRead} from '../ads/query'
import {usd} from '../ads/model'
import {shift,useOps,type Selection} from '../ops/context'
import Icon from '../components/Icon.vue'
import StateFeedback from '../components/StateFeedback.vue'
import DrawerSurface from '../components/DrawerSurface.vue'
import DailyTrend from './DailyTrend.vue'
import {browse,closedLabel,endpoint,excerpt,tones,type Group,type Detail,type Scope} from './review'

const Timeline=defineAsyncComponent(()=>import('../ads/TimelinePanel.vue'))
const props=defineProps<{group:Group;scope:Scope;focusTerm?:string}>()
const emit=defineEmits<{closed:[]}>()
const ops=useOps()
const surface=ref<InstanceType<typeof DrawerSurface>>()
const body=ref<HTMLElement>()
const source=computed(()=>endpoint(props.scope,props.group.group_key))
const {current,data,busy,issue,denied,load}=useRead<Detail>(source,0)
const detail=computed(()=>{
  const d=data.value
  if(current.value&&d?.group_key===props.group.group_key&&d.campaign_id===props.group.campaign_id&&
    d.group_id===props.group.group_id&&d.end_date===ops.context.closed_through&&d.start_date===shift(d.end_date,-29)&&
    d.terms?.length&&d.terms.every(t=>t.days?.length===30&&t.days[0].day===d.start_date&&t.days[29].day===d.end_date))return d
})
const selected=ref(0)
const currentTerm=computed(()=>detail.value?.terms[selected.value])
const showingChanges=ref(false)
const selectedMatch=ref(true)
const canInspect=computed(()=>can('ads:read')&&!!detail.value?.has_changes)
const path=computed(()=>'campaigns/'+encodeURIComponent(props.group.campaign_id)+'/timeline')
const query=computed(()=>({
  release_id:props.scope.release,start_date:shift(ops.context.last_day,-6),end_date:ops.context.last_day,
  campaign_id:props.group.campaign_id,group_id:props.group.group_id,ad_type:'SP',
}))
const citations=computed(()=>!can('matrix:read')?[]:(detail.value?.citations??[]).flatMap(c=>{
  const snippet=excerpt(c.text,c.match)
  return snippet?[{asin:c.asin,...snippet}]:[]
}))
watch(detail,item=>{
  if(!item)return
  const idx=props.focusTerm?item.terms.findIndex(t=>t.term===props.focusTerm):0
  selectedMatch.value=idx>=0
  selected.value=Math.max(idx,0)
},{flush:'sync'})
let scroll=0
const changes=ref<HTMLButtonElement>()
const back=ref<HTMLButtonElement>()
async function showChanges(active:boolean){
  if(active&&!canInspect.value)return
  if(active)scroll=body.value?.scrollTop||0
  showingChanges.value=active
  await nextTick()
  if(body.value)body.value.scrollTop=active?0:scroll
  ;(active?back:changes).value?.focus({preventScroll:true})
}
let destination:Selection|undefined
function go(){
  if(!detail.value||!currentTerm.value||!can('terms:read'))return
  destination=browse(detail.value,currentTerm.value.term)
  surface.value?.close()
}
function closed(){
  emit('closed')
  if(destination&&can('terms:read'))ops.navigate('terms',destination)
}

let timer:number
let token=0
const copying=ref(-1)
const copied=ref(-1)
const unavailable=ref(-1)
async function copy(i:number){
  const word=detail.value?.terms[i]?.term
  if(!word||!can('terms:read'))return
  const id=++token
  clearTimeout(timer)
  copying.value=i
  copied.value=unavailable.value=-1
  try{
    await navigator.clipboard.writeText(word)
    if(token!==id)return
    copied.value=i
    timer=window.setTimeout(()=>{copied.value=-1},1600)
  }catch{
    if(token!==id)return
    unavailable.value=i
    await nextTick()
    const fallback=body.value?.querySelector<HTMLInputElement>('[data-copy-fallback]')
    fallback?.focus()
    fallback?.select()
  }finally{if(token===id)copying.value=-1}
}
onBeforeUnmount(()=>{++token;clearTimeout(timer)})
</script>
<template>
  <DrawerSurface ref="surface" title-id="review-title" @dismiss="surface?.close()" @closed="closed">
    <section class="review-drawer">
      <header>
        <div>
          <h2 id="review-title">{{group.campaign}} · {{group.group}}</h2>
          <p class="muted">
            <span v-if="can('matrix:read')&&group.product">{{group.product}} · </span>
            <span v-if="showingChanges">{{closedLabel(query)}} 调整记录</span>
            <span v-else-if="detail">{{closedLabel(detail)}} · 近 30 天</span>
            <span v-else>近 30 天搜索词</span>
          </p>
        </div>
        <button class="btn ghost sm close" type="button" aria-label="关闭" @click="surface?.close()"><Icon name="x"/></button>
      </header>
      <div class="review-body" ref="body" :aria-busy="busy">
        <StateFeedback v-if="busy" state="loading"/>
        <StateFeedback v-else-if="!detail||!currentTerm" :state="denied?'forbidden':'error'"
          :message="issue||'暂时无法核对这组搜索词，请重新加载。'" @retry="load"/>
        <template v-else>
          <div v-if="showingChanges&&canInspect" class="stack timeline" key="timeline">
            <button class="btn sm ghost" type="button" data-review-back ref="back"
              @click="showChanges(false)">← 返回核查结论</button>
            <Timeline :path="path" :query="query"/>
          </div>
          <div v-show="!showingChanges||!canInspect" class="stack report" key="detail">
            <section class="summary-box" :class="tones[detail.status]">
              <h3>{{detail.label}} · {{detail.reason}}</h3>
              <p v-if="detail.summary&&detail.summary!==detail.reason">{{detail.summary}}</p>
            </section>
            <section>
              <div class="section-title">
                <h3>涉及搜索词（{{detail.terms.length}}）</h3>
                <span v-if="detail.terms.length>1">点词切换下方每日趋势</span>
              </div>
              <p v-if="!selectedMatch" class="muted">提醒中的原词不在当前词单，以下是同组其他搜索词。</p>
              <div class="terms" role="group" aria-label="切换搜索词">
                <article class="term-card" v-for="(term,i) in detail.terms" :key="term.term"
                  :class="{active:i===selected}" @click="selected=i">
                  <button class="choose" type="button" :aria-pressed="selected===i"
                    aria-controls="daily-panel" @click.stop="selected=i">
                    <span class="term-text">{{term.term}}</span>
                  </button>
                  <button class="btn sm copy" type="button" :class="{copied:copied===i}" :disabled="copying===i"
                    data-copy-term @click.stop="copy(i)">
                    <span v-if="copied===i" class="motion-check">✓ 已复制</span>
                    <span v-else>{{copying===i?'复制中…':'复制词'}}</span>
                  </button>
                  <div v-if="unavailable===i" class="fallback" @click.stop>
                    <label class="field">无法自动复制，请手动复制
                      <input readonly data-copy-fallback :value="term.term" @focus="($event.target as HTMLInputElement).select()"/>
                    </label>
                  </div>
                  <div class="term-meta">
                    <span>30 天花费 <b>{{usd(term.spend)}}</b></span>
                    <span>点击 <b>{{term.clicks}}</b></span>
                    <span>近 7 天 <b>{{usd(term.recent_spend)}}</b></span>
                  </div>
                  <div class="term-source" v-if="term.source||term.reason">
                    <span v-if="term.source">{{term.source}}</span>
                    <span v-if="term.reason!==term.source&&term.reason!==detail.reason">{{term.reason}}</span>
                  </div>
                </article>
              </div>
              <span role="status" class="sr">{{copied>=0?'已复制搜索词':''}}</span>
            </section>
            <div id="daily-panel">
              <DailyTrend :days="currentTerm.days" :avg-cpc="currentTerm.avg_cpc" :change-pct="currentTerm.change_pct"/>
            </div>
            <section v-if="detail.examples.length||citations.length">
              <div class="section-title"><h3>动手前提醒</h3></div>
              <div class="caution-box">
                <div v-if="detail.examples.length">
                  <b>同组相似出单词</b>
                  <div v-for="row in detail.examples" :key="row.term" class="example">
                    <span>{{row.term}}</span>
                    <span>{{usd(row.spend)}} · {{row.orders}} 单（{{usd(row.sales)}}）</span>
                  </div>
                </div>
                <div v-if="citations.length" class="quotes">
                  <b>在投商品的标题原文</b>
                  <p v-for="(c,i) in citations" :key="i">
                    <span class="mono">{{c.asin}}</span> {{c.before}}<mark>{{c.match}}</mark>{{c.after}}
                  </p>
                </div>
              </div>
            </section>
          </div>
        </template>
      </div>
      <footer v-if="detail">
        <button v-if="showingChanges&&canInspect" type="button" class="btn" @click="showChanges(false)">返回详情</button>
        <button v-else-if="canInspect" class="btn primary" type="button" ref="changes" data-review-changes
          @click="showChanges(true)">{{detail.changes_yesterday?'查看昨晚调整记录':'查看近期调整记录'}}</button>
        <button type="button" class="btn ghost browse" data-review-browse @click="go">去广告组 ›</button>
      </footer>
    </section>
  </DrawerSurface>
</template>
<style scoped>
:global(.drawer-layer:has(.review-drawer)){--width:min(552px,96vw)!important}
:global(dialog.motion-drawer:has(.review-drawer)){padding:0;overflow:hidden}
.review-drawer{display:flex;flex-direction:column;height:100%;overflow-wrap:anywhere}
header,footer{display:flex;align-items:center;justify-content:space-between;gap:10px;padding:15px 22px;flex:none}
header{padding-top:18px;align-items:flex-start;border-bottom:1px solid var(--line)}
header>div{min-width:0;max-height:18dvh;overflow:auto}
header p{margin-top:3px}
.close{flex:none;min-height:30px;border:1px solid var(--line);color:var(--muted)}
.review-body{overflow:auto;flex:1;min-height:0;padding:18px 22px;overscroll-behavior:contain;scrollbar-width:thin}
.report{gap:19px}
.timeline,.report{animation:surface-in var(--t-fast) var(--ease-out)}
.summary-box{padding:13px 15px;border-radius:10px;background:var(--subtle)}
.summary-box:is(.brand,.success){background:var(--tint);color:var(--accent)}
.summary-box.warning{background:var(--warning-tint);color:var(--warning)}
.summary-box.info{background:var(--info-tint);color:var(--info)}
.summary-box h3{font-weight:650;color:inherit}
.summary-box p{font-size:12.5px;line-height:1.65;color:var(--secondary);margin-top:4px}
.section-title{display:flex;align-items:center;justify-content:space-between;gap:4px 8px;flex-wrap:wrap;
  font-size:12px;color:var(--muted);margin-bottom:9px}
.section-title h3{color:var(--secondary);font-size:13px}
.terms{display:grid;gap:9px;max-height:max(304px,44dvh);overflow:auto;scrollbar-width:thin}
.term-card{display:grid;grid-template-columns:minmax(0,1fr) auto;align-items:center;gap:7px 10px;
  padding:11px 13px;border-radius:10px;border:1px solid var(--line);cursor:pointer;
  transition:border-color var(--fast),background-color var(--fast)}
.term-card:hover{border-color:var(--control)}
.term-card.active{border-color:var(--brand);background:color-mix(in srgb,var(--tint) 55%,var(--surface))}
.choose,.choose:hover:enabled{border:none;padding:0;text-align:left;justify-content:start;background:none;
  font-size:14px;color:var(--text);line-height:1.45;font-weight:650;min-height:28px;min-width:0}
.term-text{white-space:pre-wrap;overflow-wrap:anywhere}
.copy{font-size:12px;min-width:72px}
.copy.copied{background:var(--success-tint);color:var(--success);border-color:transparent}
.fallback,.term-meta,.term-source{grid-column:1/-1;font-size:12px}
.term-meta{display:flex;flex-wrap:wrap;gap:3px 13px;color:var(--secondary)}
.term-source{padding-top:7px;border-top:1px dashed var(--line);color:var(--muted);display:grid;gap:2px}
.sr{position:absolute;width:1px;height:1px;clip-path:inset(50%);overflow:hidden}
.caution-box{border:1px solid var(--line);border-radius:10px;padding:13px 14px;background:var(--subtle);
  color:var(--secondary);font-size:12px;display:grid;gap:9px}
.example{display:flex;justify-content:space-between;gap:4px 9px;align-items:baseline;flex-wrap:wrap;margin-top:5px}
.example>span:last-child{font-weight:600}
.quotes:not(:first-child){padding-top:8px;border-top:1px solid var(--line)}
.quotes p{margin-top:4px}
.quotes .mono{color:var(--muted)}
mark{border-radius:3px;color:var(--text);background:color-mix(in srgb,var(--warning) 22%,transparent);font-weight:650}
footer{border-top:1px solid var(--line);flex-wrap:wrap}
.browse{margin-left:auto}
.timeline>button{align-self:flex-start}
.timeline :deep(.timeline-panel){padding:0;box-shadow:none;border:0;gap:12px}
.timeline :deep(.panel-head){gap:7px}
.timeline :deep(.pager){max-width:100%;gap:6px}
.timeline :deep(.pager .toolbar){margin-right:0}
.timeline :deep(.pager .btn){padding-inline:5px}
.timeline :deep(.ctrl-banner){grid-template-columns:minmax(0,1fr);gap:7px}
.timeline :deep(.ctrl-stat){padding:8px 10px;display:grid;gap:3px 8px;grid-template-columns:auto minmax(0,1fr)}
.timeline :deep(.ctrl-stat strong){font-size:13px;text-align:right;margin:0}
.timeline :deep(.ctrl-stat span){grid-column:1/-1}
@media(max-width:580px){
  header,footer,.review-body{padding:12px}
  header h2{font-size:15px}
  .report{gap:14px}
  .term-card{padding:8px 10px;gap:5px 8px}
  .term-meta{gap:2px 9px}
  .term-source,.summary-box p{font-size:12px}
  .choose{font-size:13px}
  .summary-box{padding:11px 12px}
  .section-title{font-size:11.5px}
  .timeline :deep(.pager .toolbar){gap:4px}
}
</style>
