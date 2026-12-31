<script setup lang="ts">
import { computed, defineAsyncComponent, onBeforeUnmount, onMounted, ref, shallowRef } from 'vue'
import { can, ApiError } from '../api'
import { useOps } from '../ops/context'
import Icon from '../components/Icon.vue'
import InfoTip from '../components/InfoTip.vue'
import RankBadge from '../components/RankBadge.vue'
import SegmentedControl from '../components/SegmentedControl.vue'
import StateFeedback from '../components/StateFeedback.vue'
import ProductIdentity from '../ops/ProductIdentity.vue'
import KeywordHistory from './KeywordHistory.vue'
import { format } from './metrics'
import { family, position, type Channel, type Family, type FamilyWord, type Target } from './keywordData'
import { rankPeriod,winner } from './rankDisplay'
import RankTimes from './RankTimes.vue'
import './keywordSheets.css'

const CoreKeywords=defineAsyncComponent(()=>import('../views/CoreKeywords.vue'))
const Distribution=defineAsyncComponent(()=>import('./KeywordDistribution.vue'))
const props=defineProps<{parent:string; title?:string|null}>()
const emit=defineEmits<{close:[];saved:[]}>()
const panel=ref<HTMLDialogElement>()
const ops=useOps()
const data=shallowRef<Family>()
const selected=shallowRef<Target>()
const busy=ref(false)
const issue=ref('')
const denied=ref(false)
const editable=can('keywords:write')
const showAds=can('terms:read')
const channels=['organic','advertising'] as const
const view=ref('compare')
const choices=[{value:'compare',label:'子体对比'},{value:'history',label:'历史排名'}]
const active=ref('')
const pick=ref('')
const distributing=ref<string>()
const search=ref('')
const items=computed(()=>data.value?.items.filter(i=>i.term.toLowerCase().includes(search.value.trim().toLowerCase()))??[])
const current=computed(()=>items.value.find(v=>v.term===active.value))
const variant=computed(()=>current.value?.children.find(v=>v.child_asin===pick.value)??current.value?.children[0])
const directory=computed(()=>new Map(data.value?.children.map(c=>[c.child_asin,c] as const)))
let request:AbortController|undefined
async function load(){
  request?.abort()
  const task=request=new AbortController()
  issue.value=''
  denied.value=false
  busy.value=true
  try{
    const report=await family(props.parent,ops.range.release_id,task.signal)
    if(task.signal.aborted)return
    data.value=report
    if(active.value&&!report.items.some(w=>w.term===active.value))active.value=''
  }catch(e){
    if(task.signal.aborted)return
    denied.value=e instanceof ApiError&&e.status===403
    issue.value=e instanceof Error?e.message:'核心词暂不可用。'
    if(denied.value)data.value=undefined
  }finally{
    if(request===task)busy.value=false
  }
}
function saved(){
  emit('saved')
  void load()
}
function select(item:FamilyWord){
  if(active.value===item.term){active.value='';return}
  active.value=item.term
  pick.value=item.organic?.child_asin??item.advertising?.child_asin??item.children[0]?.child_asin??''
  view.value='compare'
}
function detail(asin:string){
  selected.value=directory.value.get(asin)
}
function childHistory(asin:string){
  pick.value=asin
  view.value='history'
}
function terms(term:string,asin?:string){
  ops.navigate('terms',{parent_asin:props.parent,child_asin:asin,keyword:term})
}
function leaderHistory(item:FamilyWord,channel:Channel){
  const row=item[channel]
  if(!row)return
  active.value=item.term
  childHistory(row.child_asin)
}
onMounted(()=>{panel.value?.showModal();void load()})
onBeforeUnmount(()=>request?.abort())
</script>
<template>
  <dialog ref="panel" class="keyword-sheet parent-keywords" aria-labelledby="family-keywords"
          @cancel.prevent="panel?.close()" @close="emit('close')">
    <header class="toolbar">
      <h2 id="family-keywords">父体核心词</h2>
      <ProductIdentity :asin="parent" :title="title" :image-asins="data?.children.map(c=>c.child_asin)" />
      <button class="btn ghost sm closing" aria-label="关闭" @click="panel?.close()"><Icon name="x"/></button>
    </header>
    <div class="stack sheet-body" :class="{'is-refreshing':!!data&&busy}">
      <StateFeedback v-if="issue" :state="denied?'forbidden':'error'" :message="issue" @retry="load"/>
      <StateFeedback v-else-if="!data" state="loading"/>
      <template v-else>
        <div class="panel-head">
          <div>
            <h3>{{data.items.length}} 个核心词 · {{data.children.length}} 款子体</h3>
            <p class="helper">
              <span data-rank-period>{{rankPeriod(data.through,data.next_day)}}</span>
              <InfoTip text="最佳位仅比较最新已结日已取得排名的款式。查询时间与最近有排名日取当前可查看款式中的最近记录，点击款式可看各自历史。"/>
            </p>
          </div>
          <div class="toolbar">
            <input v-if="data.items.length>6" type="search" v-model="search" placeholder="搜索核心词" aria-label="搜索核心词"/>
            <button v-if="editable" class="btn primary" :disabled="busy||!data.children.length"
                    data-distribute-open @click="distributing=active">批量分发</button>
          </div>
        </div>
        <table v-if="items.length" class="kb-table family" aria-label="父体核心词集合">
          <thead>
            <tr>
              <th class="word-col">核心词 / 覆盖款式</th>
              <th>最佳自然位</th><th>最佳广告位</th><th>西柚 ABA</th>
              <th v-if="showAds">近 7 日花费 / 订单
                <InfoTip text="仅包含能单独归属到监控该词的子体的记录，共享广告组不拆分。"/>
              </th>
              <th v-if="editable||showAds" class="trailing">操作</th>
            </tr>
          </thead>
          <tbody>
            <template v-for="item in items" :key="item.term">
              <tr :class="{selected:item.term===active}">
                <td>
                  <button class="btn ghost sm term" :data-keyword="item.term" :aria-expanded="item.term===active"
                          @click="select(item)">
                    <Icon class="word-arrow" name="down" :size="15"/>{{item.term}}
                  </button>
                  <small>{{item.children.length}} 款监控中</small>
                  <RankTimes :row="item"/>
                </td>
                <td v-for="k in channels" :key="k" :data-channel="k" :data-label="k==='organic'?'最佳自然位':'最佳广告位'">
                  <RankBadge v-bind="winner(item,k)"/>
                  <button v-if="item[k]" class="btn sm ghost lead" @click="leaderHistory(item,k)"
                          :title="item[k]?.child_asin+' · '+item[k]?.day">
                    {{item[k]?.finish||item[k]?.child_asin}}
                  </button>
                </td>
                <td data-label="西柚 ABA">
                  {{format('orders',item.quote?.aba)}}
                  <small v-if="item.quote?.period_end">截至 {{item.quote.period_end}}{{item.quote.stale?' · 上次记录':''}}</small>
                </td>
                <td v-if="showAds" data-label="近 7 日花费 / 订单">
                  {{format('spend',item.seven?.spend)}} / {{format('ad_orders',item.seven?.orders)}}
                  <small v-if="item.seven">近 7 日 <InfoTip :text="'其中有 '+item.seven.coverage_days+' 日可单独核对。'"/></small>
                </td>
                <td v-if="editable||showAds" class="trailing">
                  <button v-if="editable" class="btn sm" :disabled="busy" @click="distributing=item.term">分发</button>
                  <button v-if="showAds" class="btn ghost sm link" @click="terms(item.term)">看广告表现 ›</button>
                </td>
              </tr>
              <tr v-if="active===item.term" class="keyword-detail">
                <td class="details" :colspan="4+Number(showAds)+Number(showAds||editable)">
                  <div class="toolbar head">
                    <SegmentedControl v-model="view" :options="choices" label="核心词详情"/>
                    <select v-if="view==='history'" :value="variant?.child_asin" aria-label="对比款式"
                            @change="pick=($event.target as HTMLSelectElement).value">
                      <option v-for="v in item.children" :key="v.child_asin" :value="v.child_asin">
                        {{v.finish||'子体'}} · {{v.child_asin}}
                      </option>
                    </select>
                    <button v-if="view==='history'&&variant" class="btn ghost sm" :disabled="busy"
                            @click="detail(variant.child_asin)">{{editable?'维护该款':'查看该款'}} ›</button>
                  </div>
                  <div v-if="view==='compare'" class="table-wrap compare" tabindex="0" aria-label="子体排名对比">
                    <table>
                      <thead><tr><th>子体 / 款式</th><th>查询记录</th><th>自然位</th><th>广告位</th>
                        <th v-if="showAds" class="num">近 7 日花费</th><th>操作</th></tr></thead>
                      <tbody>
                        <tr v-for="v in item.children" :key="v.child_asin" :data-child="v.child_asin">
                          <td>{{v.finish||'—'}} <span class="mono">{{v.child_asin}}</span></td>
                          <td><RankTimes :row="v"/></td>
                          <td v-for="k in channels" :key="k" :data-channel="k" :data-label="k==='organic'?'自然位':'广告位'">
                            <RankBadge v-bind="position(v.latest,k)"/>
                            <span v-if="v.child_asin===item[k]?.child_asin" class="badge success">最佳</span>
                          </td>
                          <td v-if="showAds" data-label="近 7 日花费" class="num">{{format('spend',v.seven?.spend)}}</td>
                          <td class="options">
                            <button class="btn ghost sm" @click="childHistory(v.child_asin)">查看历史</button>
                            <button class="btn sm" :disabled="busy" @click="detail(v.child_asin)">{{editable?'维护':'查看'}}核心词</button>
                          </td>
                        </tr>
                      </tbody>
                    </table>
                  </div>
                  <template v-else-if="variant">
                    <RankTimes class="variant-times" :row="variant"/>
                    <KeywordHistory :history="variant.history" :asin="variant.child_asin"
                                    :term="item.term" :through="data.through"/>
                  </template>
                </td>
              </tr>
            </template>
          </tbody>
        </table>
        <p v-else-if="search" class="muted">没有匹配的核心词。</p>
        <p v-else class="notice">{{editable?'该父体还未设置核心词。可以批量分发新词，或选择下方子体单独维护。':'该父体暂未设置核心词。'}}</p>
        <details class="variants" :open="!data.items.length">
          <summary>全部子体 · {{data.children.length}} 款</summary>
          <div class="members">
            <button v-for="v in data.children" :key="v.child_asin" :title="v.title||v.child_asin"
                    :disabled="busy" @click="active='';detail(v.child_asin)">
              <span>{{v.finish||'子体'}} · {{v.child_asin}}</span>
              <span class="badge">{{v.keywords.length}} / 5</span>
            </button>
          </div>
        </details>
      </template>
    </div>
  </dialog>
  <CoreKeywords v-if="selected" :asin="selected.child_asin" :title="selected.title"
                :parent-asin="parent" :initial-term="active" @saved="saved" @close="selected=undefined"/>
  <Distribution v-if="distributing!=null&&data" :data="data" :initial="distributing"
                @saved="saved" @close="distributing=undefined"/>
</template>

<style scoped>
.parent-keywords .panel-head{margin:0}
.family .lead{display:block;min-height:22px;margin-top:4px;padding:3px 4px;line-height:1.2}
.family .trailing{width:157px}
.head{margin-bottom:12px}
.compare{max-height:286px;animation:surface-in var(--t-fast) var(--ease-out)}
.family .compare :is(td,th){white-space:normal;padding:8px;overflow-wrap:anywhere}
.compare .rank-times{margin:0;white-space:normal}
.compare :is(.mono,button){white-space:nowrap}
.variant-times{display:flex;flex-wrap:wrap;gap:4px 16px;margin-bottom:10px}
.compare .badge{margin-left:6px}
.variants summary{font-size:13px;cursor:pointer;color:var(--accent)}
.members{display:grid;grid-template-columns:repeat(auto-fill,minmax(min(214px,100%),1fr));gap:8px;padding-top:10px;max-height:198px;overflow:auto}
.members button{justify-content:space-between;padding:8px 10px;gap:4px;font-size:12px}
@media(max-width:850px){
  .family .trailing{width:auto;display:flex;flex-wrap:wrap;gap:10px}
  .head select{max-width:100%}
  .compare table{display:block}
  .compare thead{position:absolute;clip-path:inset(50%);width:1px;height:1px;overflow:hidden}
  .compare tbody{display:block}
  .compare tr{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));border-bottom:1px solid var(--line)}
  .family .compare td{border:none;padding:5px 9px;text-align:left;min-width:0}
  .compare td:nth-child(-n+2),.compare .options{grid-column:1/-1}
  .compare .rank-times{display:flex;flex-wrap:wrap;gap:3px 14px}
  .compare .options{display:flex;flex-wrap:wrap;gap:5px}
  .compare .badge{margin:0 0 0 3px}
}
@media(min-width:640px) and (max-width:850px){
  .compare tr{grid-template-columns:repeat(3,minmax(0,1fr))}
}
</style>
