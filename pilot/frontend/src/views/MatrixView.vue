<script setup lang="ts">
import { computed, defineAsyncComponent, onBeforeUnmount, ref, shallowRef, watch } from 'vue'
import { can } from '../api'
import StateFeedback from '../components/StateFeedback.vue'
import InfoTip from '../components/InfoTip.vue'
import SegmentedControl from '../components/SegmentedControl.vue'
import MetricFilters from '../ops/MetricFilters.vue'
import { holdPublication, useOps } from '../ops/context'
import { alerts, format, labels, valueFor, type Alert, type Field, type Product, type Report } from '../products/metrics'
import { useReport } from '../products/report'
import { useColumns } from '../products/matrixColumns'
import MatrixTable from '../products/MatrixTable.vue'
import ReportPager from '../products/ReportPager.vue'
import { toast } from '../motion'

const CoreKeywords = defineAsyncComponent(()=>import('./CoreKeywords.vue'))
const ParentKeywords = defineAsyncComponent(()=>import('../products/ParentKeywords.vue'))
const ColumnPicker = defineAsyncComponent(()=>import('../products/ColumnPicker.vue'))
const Editor = defineAsyncComponent(()=>import('../products/ProductEditor.vue'))
const ops = useOps()
const view = ref<'parent'|'child'>(ops.selection.initialTerm?'child':'parent')
const { dense,picked,columns,warning,save } = useColumns()
const choosing = ref(false)
const editing = shallowRef<{item:Product;bulk:boolean;release:number}>()
const words = shallowRef<Product>()
const initialTerm=ref<string>()
holdPublication(()=>!!editing.value||!!words.value||choosing.value)
const params = ref<Record<string,string>>({})
const sortBy = ref<Field>('spend')
const order = ref<'desc'|'asc'>('desc')
const drawer = ref(false)
const draft = ref(ops.selection.child_asin || ops.selection.parent_asin || '')
const search = computed(()=>draft.value.trim().replace(/([a-z0-9]{10})\s+(?=[a-z0-9]{10}(?:\s|$))/gi,'$1,'))
const alert = ref(ops.selection.alert || '')
const filters = [{value:'',label:'全部'}, ...(Object.keys(alerts) as Alert[]).map(key=>({value:key,label:alerts[key]}))]
const totals: Field[] = ['sales','orders','units','spend','ad_sales','acos','tacos','roas']
const {data,issue,denied,busy,dirty,disabled,pageSize,page,exportIssue,download,exporting,load,refresh,stale}
  = useReport<Report<Product>>('matrix',()=>({
    view:view.value, ...params.value, sort_by:sortBy.value, order:order.value, alert:alert.value, q:search.value,
  }), '父子体归因矩阵',()=>drawer.value)
const initial=ops.selection.initialTerm
let located=false
watch(data,result=>{
  if(!result||located||!initial||!ops.selection.child_asin||ops.selection.incidentId)return
  const row=result.items.find(r=>r.child_asin===ops.selection.child_asin&&
    (!ops.selection.parent_asin||r.parent_asin===ops.selection.parent_asin))
  located=true
  delete ops.selection.initialTerm
  if(!row){toast('当前范围内未找到对应子体。');return}
  initialTerm.value=initial
  words.value=row
})
const filtered=computed(()=>!!(ops.range.category||search.value||alert.value||
  Object.keys(params.value).length||sortBy.value!=='spend'||order.value!=='desc'))
const expanded=ref(new Set<string>(ops.selection.parent_asin?[ops.selection.parent_asin]:[]))
const closing=ref(new Set<string>())
const flat=computed(()=>!!data.value?.items[0]?.child_asin)
const refreshing=computed(()=>!!data.value&&(busy.value||(dirty.value&&!drawer.value)))
// A modal already blocks the page. Merely drafting a filter must not disable and
// repaint every matrix button. Keep the read/export lock during an actual request.
const matrixLocked=computed(()=>disabled.value&&(!drawer.value||busy.value||exporting.value||stale.value))
const roots=computed(()=>data.value?.items.filter(p=>!p.child_asin&&p.children?.length).map(p=>p.parent_asin)??[])
const open=(key:string)=>expanded.value.has(key)&&!closing.value.has(key)
const allExpanded=computed(()=>roots.value.length>0&&roots.value.every(open))
const leave=new Map<string,number>()
const reduced=window.matchMedia('(prefers-reduced-motion: reduce)')
function expand(keys:string[],show:boolean){
  const out=show||reduced.matches?0:150
  keys.forEach(key=>{
    const timer=leave.get(key)
    if(timer!=null)window.clearTimeout(timer)
    closing.value.delete(key)
    leave.delete(key)
    if(show){expanded.value.add(key);return}
    function finish(){
      expanded.value.delete(key)
      closing.value.delete(key)
      leave.delete(key)
    }
    if(!out){finish();return}
    closing.value.add(key)
    leave.set(key,window.setTimeout(finish,out))
  })
}
onBeforeUnmount(()=>{leave.forEach(timer=>window.clearTimeout(timer))})
watch(roots,values=>{
  for(const key of expanded.value)if(!values.includes(key))expanded.value.delete(key)
})
function sort(field:Field) {
  order.value = sortBy.value===field && order.value==='desc' ? 'asc' : 'desc'
  sortBy.value = field
  void load()
}
function reset() {
  draft.value = alert.value = ''
  params.value = {}
  sortBy.value='spend'
  order.value='desc'
  if (ops.range.category) { ops.setCategory(null); return }
  void load()
}
function reload() {void load()}
async function updateContext() {
  try { await ops.refresh(); await load() }
  catch { toast('暂时无法刷新商品，请稍后重试。') }
}
function saveColumns(keys:string[]){save(keys);toast(warning.value?'已应用，当前浏览器无法保留设置':'列设置已保存')}
const trafficHelp='父体会话和浏览使用领星的父体数据。日期或商品与当前报表未对齐时留空，不累加子体访问次数。'
</script>
<template>
  <section class="stack ops-report">
    <div class="panel stack">
      <div class="section-head">
        <h2>父子体归因矩阵</h2>
        <div class="toolbar">
          <SegmentedControl :model-value="view" :options="[{value:'parent',label:'父体展开'},{value:'child',label:'子体平铺'}]"
                            @update:model-value="v=>view=v==='child'?'child':'parent'"/>
          <SegmentedControl :model-value="dense?'compact':'wide'" :options="[{value:'compact',label:'紧凑复合列'},{value:'wide',label:'独立指标列'}]"
                            @update:model-value="v=>dense=v==='compact'"/>
          <button @click="choosing=true">自定义列</button>
          <button v-if="can('export:csv')" :disabled="disabled || !data?.items.length"
                  :title="dirty?'数据更新后可导出':'按标准列导出全部筛选结果'" class="btn primary"
                  @click="download">{{ exporting?'正在导出…':'导出 CSV' }}</button>
        </div>
      </div>
      <div class="section-head">
        <div class="toolbar controls">
          <input v-model="draft" type="search" class="search" maxlength="1500" aria-label="批量搜索商品"
                 placeholder="商品名称或多个 ASIN，用逗号分隔" @keydown.enter.prevent="load()" />
          <MetricFilters v-model="params" product @editing="flag=>drawer=flag" @apply="load()"/>
          <Transition name="reset"><button v-if="filtered" @click="reset">重置</button></Transition>
        </div>
        <SegmentedControl :model-value="alert" :options="filters" @update:model-value="v=>alert=String(v)"/>
      </div>
      <div class="toolbar" v-if="Object.keys(params).length || warning">
        <span v-if="Object.keys(params).length" class="badge info">已选 {{ Object.keys(params).length }} 项数值条件</span>
        <small v-if="warning">浏览器无法保存列设置，本次选择仍有效。</small>
      </div>
      <div v-if="exportIssue" class="toolbar notice warning recheck" role="alert">
        {{ exportIssue }} <button v-if="stale" class="btn sm" @click="refresh">刷新</button>
      </div>
      <StateFeedback v-if="issue" :state="denied?'forbidden':'error'" :message="issue" @retry="refresh" />
      <StateFeedback v-else-if="!data" state="loading" />
      <div v-else class="stack frame" :class="{'is-refreshing':refreshing}" :aria-busy="refreshing">
        <StateFeedback v-if="!data.items.length" state="empty" message="没有商品符合当前条件。">
          <button v-if="filtered" @click="reset">重置筛选</button>
        </StateFeedback>
        <template v-else>
          <div class="summary">
            <span v-for="key in totals" :key="key">{{ labels[key] }} <b>{{ format(key,valueFor(key,data.summary)) }}</b></span>
          </div>
          <div class="section-head">
            <div class="toolbar">
              <button v-if="!flat && roots.length" data-expand-all class="btn sm" :disabled="disabled"
                      @click="expand(roots,!allExpanded)">{{allExpanded?'全部收起':'全部展开'}}</button>
              <small class="muted">按{{ labels[sortBy] }}{{ order==='desc'?'降序':'升序' }}排列</small>
            </div>
            <span v-if="data.summary.reason||data.items.some(row=>row.metrics.reason)" class="muted toolbar">
              部分流量数据暂缺 <InfoTip :text="trafficHelp"/>
            </span>
          </div>
          <MatrixTable :items="data.items" :columns="columns" :flat="flat" :compact="dense"
                       :expanded="expanded" :closing="closing" @toggle="key=>expand([key],!open(key))"
                       :inactive="matrixLocked" :sort-by="sortBy" :order="order"
                         @edit="item=>editing={item,bulk:false,release:ops.range.release_id}"
                         @targets="item=>editing={item,bulk:true,release:ops.range.release_id}"
                       @words="item=>words=item" @sort="sort"/>
          <ReportPager :total="data.total" :page="data.page" :page-size="data.page_size" :disabled="disabled"
                       @page="page" @resize="n=>pageSize=n" />
        </template>
      </div>
    </div>
    <ColumnPicker v-if="choosing" :picked="picked" @apply="saveColumns" @close="choosing=false" />
    <Editor v-if="editing" :item="editing.item" :release="editing.release" :bulk="editing.bulk"
            @close="editing=undefined" @saved="reload" @reload="updateContext"/>
    <CoreKeywords v-if="words?.child_asin" :asin="words.child_asin" :parent-asin="words.parent_asin"
                  :title="words.title || words.child_asin" :initial-term="initialTerm" @close="words=undefined;initialTerm=undefined" @saved="reload"/>
    <ParentKeywords v-else-if="words" :parent="words.parent_asin" :title="words.title"
                    @close="words=undefined" @saved="reload"/>
  </section>
</template>
<style scoped>
.panel.stack,.frame{gap:11px}
.search{width:260px}
.summary{display:flex;align-items:center;gap:5px 20px;flex-wrap:wrap;
  background:var(--subtle);color:var(--muted);font-size:12px;border-radius:8px;padding:11px 12px}
.summary b{color:var(--text);margin-left:2px}
.reset-enter-active,.reset-leave-active{transition:opacity var(--t-fast) var(--ease-out)}
.reset-leave-active{transition:opacity var(--t-instant) var(--ease-in)}
.reset-enter-from,.reset-leave-to{opacity:0}
@media(max-width:600px){.controls{width:100%}.controls .search{width:100%}}
</style>
