<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import StateFeedback from '../components/StateFeedback.vue'
import { adName } from '../ops/adLabels'
import EvidenceSnapshots from './EvidenceSnapshots.vue'
import { fields, label, time, useEvidence, type GroupRow, type Ledger, type Slice, type SourceReport } from './EvidenceData'

const props = defineProps<{ledger: Ledger}>()
const day = ref(props.ledger.closed_through)
const parent = ref(props.ledger.parents[0] ?? '')
const needle = ref('')
const parents = computed(() => props.ledger.parents.filter(key => key.includes(needle.value.trim().toUpperCase())))
const emptyTip='领星接口正常返回，当日无对应业务记录。'
function receipt(state:string|null){return state==='empty'||state==='empty_terms'?emptyTip:undefined}
const hints = [
  ['2026-07-20', 'R06 销售差额'], ['2025-12-19', 'R07 原词已拉取 · 无数据'],
  ['2026-12-21', 'R28 关键词差额'], ['2026-12-22', '配置观测'],
].filter(([date]) => date >= props.ledger.first && date <= props.ledger.last)
const {data, busy, problem, denied, load, reset} = useEvidence<Slice<GroupRow>>()
const {data: report, busy: reading, problem: reportError, denied: restricted,
  load: read, reset: clear} = useEvidence<SourceReport>()
const chosen = ref<GroupRow>()
const detail = ref<'reports' | 'snapshots'>('reports')
const attribution = ref(7)
const wanted = ref(1)
const selection = computed(() => ({release_id: props.ledger.release_id, day: day.value, parent_asin: parent.value}))
const groupParams = computed(() => ({
  ...selection.value, campaign_id: chosen.value?.campaign_id ?? '', group_id: chosen.value?.group_id ?? '',
}))

function close() {
  chosen.value = undefined
  clear()
}
watch([parent,day], () => { close(); reset() }, {flush:'sync'})
function find(page = 1) {
  if (!day.value || !parent.value) return
  close()
  wanted.value = page
  void load('/groups', {...selection.value, page})
}
function getReports(days = attribution.value) {
  attribution.value = days
  void read('/reports', {...groupParams.value, window:days})
}
function select(row: GroupRow, mode: 'reports' | 'snapshots') {
  if (chosen.value?.group_id===row.group_id && chosen.value?.campaign_id===row.campaign_id && mode===detail.value) {
    close()
    return
  }
  clear()
  chosen.value = row
  detail.value = mode
  if (mode === 'reports') getReports()
}
</script>

<template>
  <section class="panel stack">
    <div class="panel-head">
      <h3>推广商品与客户搜索词 · 整组核对</h3>
      <span class="badge info">领星默认归因</span>
    </div>
    <form class="stack" @submit.prevent="find()">
      <div class="toolbar">
        <label class="field">美西业务日<input v-model="day" type="date" required :min="ledger.first" :max="ledger.last"/></label>
        <label v-if="ledger.parents.length>10" class="field">搜索父体
          <input v-model="needle" type="search" maxlength="10" placeholder="输入父 ASIN"/>
        </label>
        <div class="field">选择父体
          <select v-if="ledger.parents.length>10" v-model="parent" aria-label="选择父体">
            <option v-if="!parents.includes(parent)" disabled :value="parent">{{parents.length?'请选择':'没有匹配项'}}</option>
            <option v-for="asin in parents" :key="asin" :value="asin">{{asin}}</option>
          </select>
          <div v-else class="toolbar" role="group" aria-label="选择父体">
            <button v-for="asin in parents" :key="asin" type="button" class="btn mono"
                    :aria-pressed="parent === asin" @click="parent = asin">{{ asin }}</button>
            <span v-if="!parents.length" class="muted">未找到该父体</span>
          </div>
        </div>
        <button class="btn primary submit" :disabled="busy || !parent || !day || !parents.includes(parent)">查看来源组</button>
      </div>
      <div v-if="hints.length" class="toolbar">
        <span class="muted">历史核对日</span>
        <button v-for="hint in hints" :key="hint[0]" class="btn sm ghost" type="button"
                :aria-pressed="day===hint[0]" @click="day=hint[0]">{{ hint[1] }} · {{ hint[0] }}</button>
      </div>
    </form>
    <p class="muted">仅列出当日已核实全部商品归属的广告组。差额按推广商品减原词计算，<span :title="emptyTip">已拉取 · 无数据</span>和未收到均留空，不拆分共享组金额。</p>
    <StateFeedback v-if="busy" state="loading"/>
    <StateFeedback v-else-if="problem" :state="denied ? 'forbidden' : 'error'" :message="problem" @retry="find(wanted)"/>
    <StateFeedback v-else-if="data && !data.total" state="empty" message="当前父体和日期未找到完整归属证据，请更换范围。"/>
    <template v-else-if="data">
      <div class="table-wrap">
        <table>
          <thead><tr>
            <th>广告组 / 活动</th><th>推广商品 / 原词收件</th><th class="num">点击</th><th class="num">花费</th>
            <th class="num">订单</th><th class="num">销售额</th><th>核对结果</th><th>查看原件</th>
          </tr></thead>
          <tbody>
            <template v-for="item in data.items" :key="item.campaign_id+'-'+item.group_id">
              <tr :class="{selected:chosen?.group_id===item.group_id && chosen?.campaign_id===item.campaign_id}">
                <td class="group-label"><b>{{adName(item.group_name,item.group_id,'广告组')}}</b>
                  <div class="muted">{{adName(item.campaign_name,item.campaign_id,'广告活动')}}</div>
                  <small class="muted mono">组 {{item.group_id}} · 活动 {{item.campaign_id}}</small>
                  <span v-if="item.shared" class="badge info">共享组</span></td>
                <td>
                  <div :title="receipt(item.product.status)">商品 · {{ time(item.product.received_at) }} · {{ label(item.product.status) }}</div>
                  <div :title="receipt(item.terms.status)">原词 · {{ time(item.terms.received_at) }} · {{ label(item.terms.status) }}</div>
                  <strong>差额</strong>
                </td>
                <td v-for="field in ['clicks','cost','orders','sales']" :key="field" class="num">
                  <div>{{ item.product.values?.[field] ?? '—' }}</div>
                  <div>{{ item.terms.values?.[field] ?? '—' }}</div>
                  <strong :class="{delta:item.difference[field]!=null && Number(item.difference[field])!==0}">
                    {{ item.difference[field] ?? '—' }}</strong>
                </td>
                <td><span class="badge" :title="receipt(item.reconciliation.status)" :class="item.reconciliation.status==='matched' ? 'success' : 'warning'">
                  {{ label(item.reconciliation.status) }}</span></td>
                <td><div class="toolbar">
                  <button class="btn sm" :aria-expanded="chosen?.group_id===item.group_id && chosen?.campaign_id===item.campaign_id && detail==='reports'"
                          @click="select(item,'reports')">六路来源</button>
                  <button class="btn sm" :aria-expanded="chosen?.group_id===item.group_id && chosen?.campaign_id===item.campaign_id && detail==='snapshots'"
                          @click="select(item,'snapshots')">配置快照</button>
                </div></td>
              </tr>
            </template>
          </tbody>
        </table>
      </div>
      <div class="toolbar">
        <span class="muted">共 {{ data.total }} 组</span>
        <button class="btn sm" :disabled="data.page===1" @click="find(data.page-1)">上一页</button>
        <span>{{ data.page }} / {{ Math.ceil(data.total / data.page_size) }}</span>
        <button class="btn sm" :disabled="data.page*data.page_size>=data.total" @click="find(data.page+1)">下一页</button>
      </div>
    </template>
  </section>
  <section v-if="chosen" class="panel stack" aria-live="polite">
    <div class="panel-head">
      <div>
        <h3>{{ detail==='reports' ? '六路原件与跨报表差额' : '原始配置快照' }}</h3>
        <p class="group-label"><b>{{adName(chosen.group_name,chosen.group_id,'广告组')}}</b> · {{adName(chosen.campaign_name,chosen.campaign_id,'广告活动')}}</p>
        <p class="muted">{{ day }} · 广告组 {{ chosen.group_id }} · 活动 {{ chosen.campaign_id }}</p>
      </div>
      <button class="btn sm" @click="close">收起</button>
    </div>
    <EvidenceSnapshots v-if="detail==='snapshots'" :key="chosen.campaign_id+':'+chosen.group_id" :params="groupParams"/>
    <template v-else>
      <div class="toolbar">
        <span>OpenAPI 归因窗</span>
        <button v-for="days in [1,7,14,30]" :key="days" class="btn sm"
                :aria-pressed="attribution===days" @click="getReports(days)">{{ days }} 天</button>
      </div>
      <StateFeedback v-if="reading" state="loading"/>
      <StateFeedback v-else-if="reportError" :state="restricted ? 'forbidden' : 'error'" :message="reportError" @retry="getReports()"/>
      <template v-else-if="report">
        <div class="table-wrap">
          <table>
            <thead><tr><th>来源</th><th>收件状态</th><th>美西接收时间</th><th class="num">本组行</th>
              <th v-for="f in fields" :key="f" class="num">{{ label(f) }}</th></tr></thead>
            <tbody>
              <tr v-for="row in report.sources" :key="row.role">
                <td>{{ label(row.role) }}</td><td :title="receipt(row.status)">{{ label(row.status) }}</td>
                <td>{{ time(row.received_at) }}</td><td class="num">{{ row.rows ?? '—' }}</td>
                <td v-for="f in fields" :key="f" class="num">{{ row.values?.[f] ?? '—' }}</td>
              </tr>
              <tr class="selected"><th colspan="4">推广商品 − 两类原词合计</th>
                <td v-for="f in fields" :key="f" class="num">{{ report.difference[f] ?? '—' }}</td></tr>
            </tbody>
          </table>
        </div>
        <p class="muted">各报表保留原值。原词只记录有点击的搜索，不与推广曝光对差。缺任一原词分表时不推算合计。</p>
        <div v-if="report.issues.length" class="table-wrap">
          <table>
            <thead><tr><th>差额来源</th><th>指标</th><th class="num">差额</th><th class="num">同项减推广商品</th></tr></thead>
            <tbody>
              <tr v-for="row in report.issues" :key="row.field+row.source+row.against">
                <td>{{ label(row.source) }} − {{ label(row.against) }}</td><td>{{ label(row.field) }}</td>
                <td class="num delta">{{ row.delta }}</td><td class="num">{{ row.versus_product ?? '—' }}</td>
              </tr>
            </tbody>
          </table>
        </div>
        <p v-else class="notice">额外跨报表检查未发现可判定的差异，缺报和盘中数据不作一致性结论。</p>
      </template>
    </template>
  </section>
</template>

<style scoped>
.group-label{white-space:normal;overflow-wrap:anywhere}
td.group-label{min-width:208px;max-width:340px}
.submit { align-self:flex-end }
[aria-pressed=true], [aria-expanded=true] { color:var(--accent); background:var(--subtle); border-color:var(--brand) }
.selected td, .selected th { background:var(--subtle) }
.delta { color:var(--danger); font-weight:650 }
td div { line-height:1.7 }
</style>
