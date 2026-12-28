<script setup lang="ts">
import { computed, defineAsyncComponent, ref, watch } from 'vue'
import { can } from '../api'
import StateFeedback from '../components/StateFeedback.vue'
import MetricFilters from '../ops/MetricFilters.vue'
import { useOps } from '../ops/context'
import { alerts, format, labels, type Alert, type Field, type Product, type Report } from '../products/metrics'
import { useReport } from '../products/report'
import { useColumns } from '../products/matrixColumns'
import MatrixTable from '../products/MatrixTable.vue'
import ReportPager from '../products/ReportPager.vue'

const CoreKeywords = defineAsyncComponent(()=>import('./CoreKeywords.vue'))
const ColumnPicker = defineAsyncComponent(()=>import('../products/ColumnPicker.vue'))
const Editor = defineAsyncComponent(()=>import('../products/ProductEditor.vue'))
const ops = useOps()
const view = ref<'parent'|'child'>('parent')
const { dense,picked,columns,warning,save } = useColumns()
const choosing = ref(false)
const editing = ref<Product>()
const words = ref<Product>()
const params = ref<Record<string,string>>({})
const sortBy = ref<Field>('spend')
const order = ref<'desc'|'asc'>('desc')
const drawer = ref(false)
const draft = ref(ops.selection.child_asin || ops.selection.parent_asin || '')
const search = ref(draft.value)
const alert = ref(ops.selection.alert || '')
const alertKeys = Object.keys(alerts) as Alert[]
const announcement = ref('')
const totals: Field[] = ['sales','orders','units','spend','ad_sales','acos','tacos','roas']
const filterDirty = computed(() => drawer.value || draft.value!==search.value)
const {data,issue,denied,busy,dirty,disabled,pageSize,page,exportIssue,download,exporting,load,refresh,stale}
  = useReport<Report<Product>>('matrix',()=>({
    view:view.value, ...params.value, sort_by:sortBy.value, order:order.value, alert:alert.value, q:search.value,
  }), '父子体归因矩阵',()=>filterDirty.value)

watch(()=>ops.range, () => {
  words.value=editing.value=undefined
  announcement.value=''
}, {deep:true})
function sort(field:Field) {
  order.value = sortBy.value===field && order.value==='desc' ? 'asc' : 'desc'
  sortBy.value = field
}
function apply() {
  draft.value = draft.value.trim().replace(/([a-z0-9]{10})\s+(?=[a-z0-9]{10}(?:\s|$))/gi,'$1,')
  search.value = draft.value
  void load()
}
function reset() {
  if (ops.range.category) { ops.setCategory(null); return }
  draft.value = search.value = alert.value = ''
  params.value = {}
  sortBy.value='spend'
  order.value='desc'
  void load()
}
function changeSlice(value:string) {
  if (alert.value!==value) alert.value=value
}
function reload() {
  editing.value=words.value=undefined
  announcement.value='修改已保存，正在刷新指标。'
  void load().then(()=> { announcement.value=issue.value?'修改已保存，请重查当前范围。':'修改已保存。' })
}
async function updateContext() {
  editing.value=undefined
  try { await ops.refresh() }
  catch { announcement.value='暂时无法刷新商品，请稍后重试。' }
}
</script>
<template>
  <section class="stack ops-report">
    <div class="panel stack">
      <div class="section-head">
        <h2>父子体归因矩阵</h2>
        <div class="toolbar">
          <div class="segments">
            <button :aria-pressed="view==='parent'" @click="view='parent'">父体展开</button>
            <button :aria-pressed="view==='child'" @click="view='child'">子体平铺</button>
          </div>
          <div class="segments">
            <button :aria-pressed="dense" @click="dense=true">紧凑复合列</button>
            <button :aria-pressed="!dense" @click="dense=false">全量展开 18 列</button>
          </div>
          <button @click="choosing=true">自定义列</button>
          <button v-if="can('export:csv')" :disabled="disabled || !data?.items.length"
                  :title="dirty ? '修改筛选后请重新查询' : '按标准列导出全部筛选结果'" class="btn primary"
                  @click="download">{{ exporting?'正在导出…':'导出 CSV' }}</button>
        </div>
      </div>
      <div class="section-head">
        <div class="toolbar">
          <input v-model="draft" type="search" class="search" maxlength="1500" aria-label="批量搜索商品"
                 placeholder="商品名称或多个 ASIN，用逗号分隔" @keydown.enter.prevent="apply" />
          <MetricFilters v-model="params" product @editing="flag => drawer=flag" />
          <button class="btn primary" :disabled="drawer" @click="apply">查询</button>
          <button @click="reset">重置</button>
        </div>
        <div class="toolbar">
          <button class="pill" :aria-pressed="alert===''" @click="changeSlice('')">全部</button>
          <button class="pill" v-for="key in alertKeys" :key="key" :aria-pressed="alert===key"
                  @click="changeSlice(key)">{{ alerts[key] }}</button>
        </div>
      </div>
      <div class="toolbar" v-if="Object.keys(params).length || filterDirty || warning">
        <span v-if="Object.keys(params).length" class="badge info">已选 {{ Object.keys(params).length }} 项数值条件</span>
        <span v-if="filterDirty" class="badge warning" role="status">筛选未生效，请先查询再翻页或导出。</span>
        <small v-if="warning">浏览器无法保存列设置，本次选择仍有效。</small>
      </div>
      <div v-if="exportIssue" class="toolbar notice warning recheck" role="alert">
        {{ exportIssue }} <button v-if="stale" class="btn sm" @click="refresh">刷新</button>
      </div>
      <p v-if="announcement" class="muted" role="status">{{ announcement }}</p>
      <StateFeedback v-if="issue" :state="denied?'forbidden':'error'" :message="issue" @retry="refresh" />
      <StateFeedback v-else-if="!data || (dirty && !filterDirty)" state="loading" />
      <StateFeedback v-else-if="!data.items.length" state="empty" message="没有商品符合当前条件。">
        <button @click="reset">重置筛选</button>
      </StateFeedback>
      <template v-else>
        <div class="summary">
          <span v-for="key in totals" :key="key">{{ labels[key] }} <b>{{ format(key,data.summary[key]) }}</b></span>
        </div>
        <div class="section-head">
          <small class="muted">
            {{ view==='parent'?'点父体行查看子体明细。':'每行显示单款子体的独立数据。' }}
            按{{ labels[sortBy] }}{{ order==='desc'?'降序':'升序' }}排列
          </small>
          <span v-if="data.summary.reason" class="muted">{{ data.summary.reason }}</span>
        </div>
        <div class="progress" :class="{pending:busy}"></div>
        <MatrixTable :items="data.items" :columns="columns" :flat="view==='child'" :compact="dense"
                     :inactive="disabled" :sort-by="sortBy" :order="order" :aria-busy="busy"
                     @edit="item=>editing=item" @words="item=>words=item" @sort="sort"/>
        <ReportPager :total="data.total" :page="data.page" :page-size="data.page_size" :disabled="disabled"
                     @page="page" @resize="n=>pageSize=n" />
      </template>
    </div>
    <ColumnPicker v-if="choosing" :picked="picked" @apply="save" @close="choosing=false" />
    <Editor v-if="editing && data" :item="editing" :release="data.release_id"
            @close="editing=undefined" @saved="reload" @reload="updateContext"/>
    <CoreKeywords v-if="words?.child_asin" :asin="words.child_asin" :title="words.title || words.child_asin"
                  @close="words=undefined" @saved="reload"/>
  </section>
</template>
<style scoped>
.panel.stack{gap:11px}
.search{width:260px}
.summary{display:flex;align-items:center;gap:5px 20px;flex-wrap:wrap;
  background:var(--subtle);color:var(--muted);font-size:12px;border-radius:8px;padding:11px 12px}
.summary b{color:var(--text);margin-left:2px}
</style>
