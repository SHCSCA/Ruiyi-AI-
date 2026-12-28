<script setup lang="ts">
import { computed, nextTick, onMounted, onUnmounted, ref, watch } from 'vue'
import { Chart, CategoryScale, LinearScale, PointElement, LineElement, LineController, Tooltip, Legend } from 'chart.js'
import { api, can, ApiError } from '../api'
import { useOps } from '../ops/context'
import ProductIdentity from '../ops/ProductIdentity.vue'
import StateFeedback from '../components/StateFeedback.vue'
Chart.register(CategoryScale, LinearScale, PointElement, LineElement, LineController, Tooltip, Legend)

type Value = string | number | null
type Rank = { day:string; status:string; organic:number|null; advertising:number|null; observed_at:string|null }
type Performance = { term:string; spend:Value; acos:Value; orders:Value; coverage_days:number }
interface Word {
  term:string
  latest:Rank
  history:Rank[]
  delta:{organic:number|null;advertising:number|null}
  quote:{aba:Value;period_end:string|null;stale:boolean;weekly:Value}|null
  seven:Performance|null
}
type Data = { asin:string; release_id:number; revision:number; through:string; items:Word[]; hot:Performance[];source_state:string }
const props=defineProps<{asin:string;title?:string|null}>()
const emit=defineEmits<{close:[]; saved:[]}>()
const ops=useOps()
const panel=ref<HTMLDialogElement>()
const source=ref<Data>()
const words=ref<string[]>([])
const input=ref('')
const busy=ref(false)
const saving=ref(false)
const importOpen=ref(false)
const confirmClose=ref(false)
const error=ref('')
const note=ref('')
const denied=ref(false)
const expanded=ref('')
const canvas=ref<HTMLCanvasElement>()
const editable=can('keywords:write')
const definitions:Record<string,string>={ranked:'已有观测',unranked:'未上榜',unobserved:'未观察',failed:'接口异常'}
const endpoint='/api/v2/products/'+encodeURIComponent(props.asin)+'/core-keywords'
const changed=computed(()=>JSON.stringify(words.value)!==JSON.stringify(source.value?.items.map(w=>w.term)??[]))
const records=computed(()=>new Map<string,Word>(source.value?.items.map(item=>[item.term,item] as const)))
const current=computed(()=>records.value.get(expanded.value))
let controller:AbortController|undefined
let chart:Chart<'line'>|undefined
function amount(value:Value|undefined,unit='') {
  if(value==null)return '—'
  return (unit==='$'?'$':'')+Number(value).toLocaleString('zh-CN',{maximumFractionDigits:2})+(unit==='%'?'%':'')
}
function arrow(n?:number|null) {return n==null?'':n===0?'持平':n>0?'↑ '+n:'↓ '+(-n)}
function status(term:string) {
  const row=records.value.get(term)
  return row ? definitions[row.latest.status]??'未观察' : '保存后按计划采集'
}
async function load(){
  controller?.abort()
  controller=new AbortController()
  error.value=''
  denied.value=false
  busy.value=true
  const id=ops.range.release_id
  try{
    const data=await api<Data>(endpoint+'?release_id='+id+'&hot='+(can('terms:read')?1:0),{signal:controller.signal})
    if(data.asin!==props.asin||data.release_id!==id)throw new Error('商品已变更，请重新打开。')
    source.value=data
    words.value=data.items.map(x=>x.term)
  }catch(e){
    denied.value=e instanceof ApiError&&e.status===403
    error.value=e instanceof Error?e.message:'暂时无法加载监控词。'
  }finally{busy.value=false}
}
function add(text:string) {
  if(!editable||saving.value)return
  const word=text.trim().toLowerCase()
  if(!word||word.length>160||words.value.includes(word)){note.value='请填写一个尚未添加的关键词。';return}
  if(words.value.length>=5){note.value='每款最多监控 5 个词。';return}
  words.value.push(word)
  input.value=note.value=''
}
function move(i:number,n:number){
  const items=[...words.value]
  if(!editable||i+n<0||i+n>=items.length||saving.value)return
  items.splice(i+n,0,...items.splice(i,1))
  words.value=items
}
function remove(i:number){
  if(!editable||saving.value)return
  if(words.value[i]===expanded.value)expanded.value=''
  words.value.splice(i,1)
  note.value=''
}
async function save(){
  if(!source.value||!editable||!changed.value||saving.value)return
  saving.value=true
  note.value=''
  try{
    await api(endpoint,{method:'PUT',signal:controller?.signal,body:JSON.stringify({
      release_id:source.value.release_id,revision:source.value.revision,keywords:words.value,
    })})
    emit('saved')
    emit('close')
  }catch(e){note.value=e instanceof Error?e.message:'保存未完成，请核对后再操作。'}
  finally{saving.value=false}
}
function close(){
  if(saving.value)return
  if(changed.value)confirmClose.value=true
  else emit('close')
}
watch(current,async row=>{
  chart?.destroy()
  chart=undefined
  await nextTick()
  if(!row||!canvas.value||row!==current.value)return
  chart=new Chart<'line'>(canvas.value,{
    type:'line',
    data:{labels:row.history.map(r=>r.day.slice(5)),datasets:[
      {label:'自然排名',data:row.history.map(r=>r.organic),borderColor:'#0d9488',pointRadius:2},
      {label:'广告排名',data:row.history.map(r=>r.advertising),borderColor:'#d97706',pointRadius:2},
    ]},
    options:{animation:false,maintainAspectRatio:false,interaction:{mode:'index',intersect:false},
      spanGaps:false,scales:{y:{reverse:true,min:1,ticks:{precision:0}}}},
  })
})
onMounted(()=>{panel.value?.showModal();void load()})
onUnmounted(()=>{controller?.abort();chart?.destroy();panel.value?.close()})
</script>

<template>
  <dialog ref="panel" class="keywords" aria-labelledby="keywords-title" @cancel.prevent="close">
    <header class="panel-head">
      <h2 id="keywords-title">核心监控词</h2>
      <button class="btn ghost sm" aria-label="关闭核心词" @click="close">关闭</button>
    </header>
    <ProductIdentity :asin="asin" :title="title"/>
    <StateFeedback v-if="busy" state="loading" />
    <StateFeedback v-else-if="error" :state="denied?'forbidden':'error'" :message="error" @retry="load"/>
    <div v-else-if="source" class="stack">
      <p class="muted">每 4 小时按额度批量更新，打开窗口不消耗额度。近 7 日截至 {{source.through}}，只统计能独立归属的搜索词。</p>
      <div v-if="editable" class="toolbar">
        <form class="toolbar" @submit.prevent="add(input)">
          <input v-model="input" maxlength="160" :disabled="saving" placeholder="添加一个英文关键词" aria-label="监控词"/>
          <button :disabled="saving||words.length===5||!input.trim()" class="btn">添加 {{words.length}} / 5</button>
        </form>
        <button v-if="can('terms:read')" :aria-expanded="importOpen" @click="importOpen=!importOpen">
          {{importOpen?'收起推荐':'从高转化搜索词导入'}}
        </button>
      </div>
      <div v-if="importOpen" class="toolbar choices">
        <button v-for="entry in source.hot" :key="entry.term" class="btn sm"
                :disabled="saving||words.includes(entry.term.toLowerCase())||words.length===5" @click="add(entry.term)">
          ＋ {{entry.term}} · {{entry.orders}} 单
        </button>
        <span v-if="!source.hot.length" class="muted">{{source.source_state==='ready'?'暂无可独立核实的成交词。':'搜索词数据暂不可用。'}}</span>
      </div>
      <p v-if="note" role="alert" class="notice warning">{{note}}</p>
      <div v-if="words.length" class="table-wrap">
        <table>
          <thead><tr><th>关键词与观测日</th><th>西柚 ABA</th><th>自然排名</th><th>广告排名</th><th>7 日花费 / ACOS</th><th v-if="editable">优先级</th></tr></thead>
          <tbody>
            <tr v-for="(term,i) in words" :key="term">
              <td><button class="btn ghost sm word" :disabled="!records.has(term)" @click="expanded=expanded===term?'':term">{{term}}</button>
                <small>{{records.get(term)?.latest.day}} · {{status(term)}}</small></td>
              <td>{{amount(records.get(term)?.quote?.aba)}}<small>{{records.get(term)?.quote?.period_end}} {{records.get(term)?.quote?.stale?'上次缓存':''}}</small></td>
              <td>{{amount(records.get(term)?.latest.organic)}}<small>{{arrow(records.get(term)?.delta.organic)}}</small></td>
              <td>{{amount(records.get(term)?.latest.advertising)}}<small>{{arrow(records.get(term)?.delta.advertising)}}</small></td>
              <td>{{amount(records.get(term)?.seven?.spend,'$')}} / {{amount(records.get(term)?.seven?.acos,'%')}}
                <small v-if="records.get(term)?.seven">{{records.get(term)?.seven?.coverage_days}} 个来源日</small></td>
              <td v-if="editable"><div class="toolbar">
                <button class="btn sm" :disabled="i===0||saving" aria-label="上移" @click="move(i,-1)">↑</button>
                <button class="btn sm" :disabled="i===words.length-1||saving" aria-label="下移" @click="move(i,1)">↓</button>
                <button class="btn ghost sm" :disabled="saving" @click="remove(i)">移除</button>
              </div></td>
            </tr>
          </tbody>
        </table>
      </div>
      <p v-else class="notice">尚未设置监控词，可添加或从已成交的搜索词中选择。</p>
      <div v-if="current">
        <div class="panel-head"><h3>{{expanded}} · 近 30 日排名</h3><button @click="expanded=''">收起</button></div>
        <div class="trend"><canvas ref="canvas" aria-label="自然排名与广告排名，第一名在上方"/></div>
        <small>只比较相邻两个已结束日。未返回的日期保留断点。</small>
      </div>
      <div v-if="confirmClose" class="notice warning toolbar">
        放弃未保存的修改？
        <button @click="confirmClose=false">继续编辑</button><button @click="emit('close')">放弃修改</button>
      </div>
      <footer v-else class="toolbar">
        <button @click="close" :disabled="saving">{{editable?'取消':'关闭'}}</button>
        <button v-if="editable" class="btn primary" :disabled="!changed||saving" @click="save">{{saving?'保存中…':'保存监控词'}}</button>
      </footer>
    </div>
  </dialog>
</template>
<style scoped>
.keywords{width:min(960px,94vw);max-width:94vw;max-height:90vh;padding:24px;border:0;border-radius:18px;overflow:auto;color:inherit;background:var(--surface,#fff)}
header,.identity{margin-bottom:16px}
.keywords::backdrop{background:rgba(15,23,42,.42)}
small{display:block;font-size:12px;color:var(--muted);margin-top:4px}
.word{max-width:240px;white-space:normal;text-align:left;overflow-wrap:anywhere}
.choices{max-height:120px;overflow:auto}
footer{justify-content:flex-end}
.trend{height:206px}
</style>
