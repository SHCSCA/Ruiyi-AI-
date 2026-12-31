<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, shallowRef } from 'vue'
import { api, can, ApiError } from '../api'
import { useOps } from '../ops/context'
import ProductIdentity from '../ops/ProductIdentity.vue'
import StateFeedback from '../components/StateFeedback.vue'
import RankBadge from '../components/RankBadge.vue'
import InfoTip from '../components/InfoTip.vue'
import Icon from '../components/Icon.vue'
import { format } from '../products/metrics'
import { movement, position, type CoreData, type Word } from '../products/keywordData'
import { rankPeriod } from '../products/rankDisplay'
import RankTimes from '../products/RankTimes.vue'
import KeywordHistory from '../products/KeywordHistory.vue'
import UnsavedPrompt from '../products/UnsavedPrompt.vue'
import { useEditGuard } from '../products/useEditGuard'
import { toast } from '../motion'
import '../products/keywordSheets.css'

const props=defineProps<{asin:string; parentAsin?:string;title?:string|null;initialTerm?:string}>()
const emit=defineEmits<{close:[]; saved:[]}>()
const ops=useOps()
const panel=ref<HTMLDialogElement>()
const source=shallowRef<CoreData>()
const words=ref<string[]>([])
const input=ref('')
const busy=ref(false)
const saving=ref(false)
const importOpen=ref(false)
const error=ref('')
const note=ref('')
const denied=ref(false)
const expanded=ref('')
const editable=can('keywords:write')
const performance=can('terms:read')
const endpoint='/api/v2/products/'+encodeURIComponent(props.asin)+'/core-keywords'
const normalized=computed(()=>input.value.trim().toLowerCase())
const original=computed(()=>source.value?.items.map(w=>w.term)??[])
const changed=computed(()=>!!source.value&&(!!normalized.value||JSON.stringify(words.value)!==JSON.stringify(original.value)))
const {asking,guard,discard,keep}=useEditGuard(()=>changed.value,()=>saving.value)
const records=computed(()=>new Map<string,Word>(source.value?.items.map(item=>[item.term,item] as const)))
const lines=computed(()=>words.value.map(term=>({term,row:records.value.get(term)})))
const channels=['organic','advertising'] as const
const reason='仅汇总可独立归属本子体和该搜索词的记录。共享广告组无法拆分时，保留空白。'
let controller:AbortController|undefined
function close(){guard(()=>panel.value?.close())}
function adReport(term:string) {
  guard(()=>ops.navigate('terms',{child_asin:props.asin,parent_asin:props.parentAsin,keyword:term}))
}
async function load(){
  controller?.abort()
  const task=controller=new AbortController()
  error.value=''
  denied.value=false
  busy.value=true
  const id=ops.range.release_id
  try{
    const data=await api<CoreData>(endpoint+'?release_id='+id+'&hot='+(performance?1:0),{signal:task.signal})
    if(task.signal.aborted)return
    if(data.asin!==props.asin||data.release_id!==id)throw new Error('商品已变更，请重新打开。')
    source.value=data
    words.value=data.items.map(x=>x.term)
    if(props.initialTerm){
      const term=props.initialTerm.trim().toLowerCase()
      if(words.value.includes(term))expanded.value=term
      else note.value='该词已不在当前监控清单中。'
    }
  }catch(e){
    if(task.signal.aborted)return
    denied.value=e instanceof ApiError&&e.status===403
    error.value=e instanceof Error?e.message:'暂时无法加载监控词。'
  }finally{if(controller===task)busy.value=false}
}
function add(text:string,fromInput=false) {
  if(!editable||saving.value)return false
  const word=text.trim().toLowerCase()
  if(!word||word.length>160||words.value.includes(word)){note.value='请填写一个尚未添加的关键词。';return false}
  if(words.value.length>=5){note.value='每款最多监控 5 个词。';return false}
  words.value.push(word)
  if(fromInput)input.value=''
  note.value=''
  return true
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
  if(!source.value||!editable||!changed.value||saving.value||asking.value)return
  if(normalized.value&&!add(input.value,true))return
  saving.value=true
  note.value=''
  try{
    await api(endpoint,{method:'PUT',signal:controller?.signal,body:JSON.stringify({
      release_id:source.value.release_id,revision:source.value.revision,keywords:words.value,
    })})
    if(controller?.signal.aborted)return
    toast('已保存 '+words.value.length+' 个核心词')
    panel.value?.close()
    emit('saved')
  }catch(e){note.value=e instanceof Error?e.message:'保存未完成，请核对后再操作。'}
  finally{saving.value=false}
}
onMounted(()=>{panel.value?.showModal();void load()})
onBeforeUnmount(()=>controller?.abort())
</script>

<template>
  <dialog ref="panel" class="keyword-sheet keywords" aria-labelledby="keywords-title" @cancel.prevent="close" @close="emit('close')">
    <header class="toolbar">
      <h2 id="keywords-title">核心监控词</h2>
      <ProductIdentity :asin="asin" :title="title"/>
      <button class="btn ghost sm closing" aria-label="关闭" :disabled="saving" @click="close"><Icon name="x"/></button>
    </header>
    <div class="sheet-body stack">
      <StateFeedback v-if="busy" state="loading" />
      <StateFeedback v-else-if="error" :state="denied?'forbidden':'error'" :message="error" @retry="load"/>
      <template v-else-if="source">
        <div class="panel-head">
          <form v-if="editable" class="toolbar add" @submit.prevent="add(input,true)">
            <input v-model="input" maxlength="160" :disabled="saving" placeholder="添加一个英文关键词" aria-label="监控词"/>
            <button :disabled="saving||words.length===5||!normalized" class="btn">添加 {{words.length}} / 5</button>
            <button v-if="performance" type="button" :aria-expanded="importOpen" @click="importOpen=!importOpen">
              {{importOpen?'收起推荐':'从成交搜索词导入'}}
            </button>
          </form>
            <p class="helper">
              <span data-rank-period>{{rankPeriod(source.through,source.next_day)}}</span>
              <InfoTip text="仅展示已结日的自然位与广告位。最近查询是该词的实际查询时间，最近有排名日取近 30 天的记录。打开窗口不会发起新查询。"/>
          </p>
        </div>
        <div v-if="importOpen" class="toolbar notice choices">
          <button v-for="entry in source.hot" :key="entry.term" class="btn sm"
                  :disabled="saving||words.includes(entry.term.toLowerCase())||words.length===5" @click="add(entry.term)">
            ＋ {{entry.term}} · {{entry.orders}} 单
          </button>
          <span v-if="!source.hot.length" class="muted">{{source.source_state==='ready'?'暂无可独立核实的成交词。':'搜索词数据暂不可用。'}}</span>
        </div>
        <p v-if="note" role="alert" class="notice warning">{{note}}</p>
        <table v-if="words.length" class="kb-table" aria-label="子体核心词">
            <thead><tr><th class="word-col">关键词 / 查询记录</th><th>西柚 ABA</th><th>自然排名</th><th>广告排名</th>
            <th v-if="performance">近 7 日花费 / ACOS <InfoTip :text="reason"/></th>
            <th class="trailing">操作</th></tr></thead>
          <tbody>
            <template v-for="({term,row},i) in lines" :key="term">
                <tr :class="{selected:expanded===term}" :data-keyword-status="row?.latest.status">
                <td>
                  <button class="btn ghost sm term" :data-keyword="term" :aria-expanded="expanded===term"
                          :disabled="!row" @click="expanded=expanded===term?'':term">
                    <Icon class="word-arrow" name="down" :size="15"/>{{term}}
                  </button>
                  <RankTimes v-if="row" :row="row"/>
                  <small v-else>保存后采集</small>
                </td>
                <td data-label="西柚 ABA">
                  {{format('orders',row?.quote?.aba)}}
                  <small v-if="row?.quote?.period_end">截至 {{row.quote.period_end}}{{row.quote.stale?' · 上次记录':''}}</small>
                </td>
                <td v-for="k in channels" :key="k" :data-channel="k" :data-label="k==='organic'?'自然排名':'广告排名'">
                  <RankBadge v-bind="position(row?.latest,k)"/>
                  <small v-if="row&&row.delta[k]!=null" :class="{gain:(row.delta[k]??0)>0,loss:(row.delta[k]??0)<0}">
                    {{movement(row.delta[k])}}
                  </small>
                </td>
                <td v-if="performance" data-label="近 7 日花费 / ACOS">
                  {{format('spend',row?.seven?.spend)}} / {{format('acos',row?.seven?.acos)}}
                  <small v-if="row?.seven">近 7 日
                    <InfoTip :text="'其中有 '+row.seven.coverage_days+' 日可单独核对。'+reason"/>
                  </small>
                </td>
                <td class="trailing">
                  <div v-if="editable" class="actions">
                    <button class="btn sm compact-btn" :disabled="i===0||saving" aria-label="上移" @click="move(i,-1)">↑</button>
                    <button class="btn sm compact-btn" :disabled="i===words.length-1||saving" aria-label="下移" @click="move(i,1)">↓</button>
                    <button class="btn ghost sm" :disabled="saving" @click="remove(i)">移除</button>
                  </div>
                  <button v-if="performance" class="btn ghost sm link" :disabled="saving" @click="adReport(term)">看广告表现 ›</button>
                  <span v-if="!performance&&!editable" class="muted">只读</span>
                </td>
              </tr>
              <tr v-if="row&&expanded===term" class="keyword-detail">
                <td class="details" :colspan="performance?6:5">
                  <KeywordHistory :history="row.history" :term="term" :asin="asin" :through="source.through"/>
                </td>
              </tr>
            </template>
          </tbody>
        </table>
        <p v-else class="notice">{{editable?'尚未设置监控词，可添加或从已成交的搜索词中选择。':'该子体尚未设置监控词。'}}</p>
      </template>
    </div>
    <footer class="toolbar">
      <UnsavedPrompt v-if="asking" @keep="keep" @discard="discard"/>
      <template v-else>
        <span class="tally">{{changed?'有未保存的修改':editable?'每款最多监控 5 个词':'仅可查看'}}</span>
        <button class="closing" @click="close" :disabled="saving">{{editable?'取消':'关闭'}}</button>
        <button v-if="editable" class="btn primary" :disabled="!changed||saving||busy" @click="save">{{saving?'正在保存…':'保存监控词'}}</button>
      </template>
    </footer>
  </dialog>
</template>
<style scoped>
.add input{width:225px}
.choices{max-height:120px;overflow:auto}
.keywords .sheet-body .panel-head{margin-bottom:0}
.keywords .trailing{width:150px}
@media(max-width:850px){
  .add{width:100%}
  .add input{flex:1;min-width:120px}
  .keywords .trailing{width:auto;display:flex;justify-content:space-between;flex-wrap:wrap;gap:6px}
}
</style>
