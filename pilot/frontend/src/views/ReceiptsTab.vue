<script setup lang="ts">
import Icon from '../components/Icon.vue'
import { computed, ref } from 'vue'
import { api, can } from '../api'
import StateFeedback from '../components/StateFeedback.vue'
import MonitorJobs from './MonitorJobs.vue'
import { auditPath, stamp, useAuditRead, type LogItem, type Receipts } from './monitor'

const emptyTip='领星接口正常返回，当日无对应业务记录。'
const { data, status, issue, load, pending } = useAuditRead<Receipts>('receipts')
const chosenDay = ref('')
const search = ref('')
const filter = ref('all')
const modal = ref<HTMLDialogElement>()
const sending = ref(false)
const sent = ref(false)
const result = ref('')
const failed = ref(false)

const groups: Record<string, string> = {
  campaigns: '广告活动', adGroups: '广告组', productAds: '推广商品', keywords: '关键词',
  targets: '商品定向', negativeKeywords: '否定关键词', negativeTargets: '否定商品',
}
const reports: Record<string, string> = {
  normal_empty: '已拉取 · 无数据', temporary_rejection: '接口暂拒', recovered_after_rejection: '已恢复 · 已补收',
  empty: '已拉取 · 无数据', captured: '已收到', received: '已收到', missing: '未收到', unverified: '待核实',
  needs_close: '等待当天结束后同步',
}
const labels: Record<string, string> = {
  observed: '有明细', empty: '已拉取 · 无数据', extracted: '从已有数据提取', partial: '部分收到',
  quarantine: '数据异常 · 待核实', unverified: '待核实',
}
const reasons: Record<string, string> = {
  parameter: '请求参数异常', permission: '权限不足', authentication: '身份验证失败',
  rate_limit: '请求过于频繁', quota: '调用额度不足', day_not_ready: '当日数据尚未生成',
  today_excluded: '暂不支持查询当天', date_argument: '日期参数异常', date_range: '日期范围异常',
  unclassified: '原因待核实', conflicting: '返回原因不一致',
}
const observed = computed(() => data.value?.coverage?.items.filter(x => x.status === 'observed').length)
const empty = computed(() => data.value?.coverage?.items.filter(x => x.status === 'empty').length)
const visible = computed(() => {
  const term = search.value.trim().toLowerCase()
  return data.value?.coverage?.items.filter(x =>
    [x.group, x.name, '#' + x.id].join(' ').toLowerCase().includes(term)
    && (filter.value === 'all' || (filter.value === 'review'
      ? !['observed', 'empty'].includes(x.status) : x.status === filter.value))) ?? []
})
const gated = computed(() => !can('audit:supplement') || !data.value?.supplement?.may_request
  || pending.value || sending.value || sent.value)

function problem(item: LogItem) {
  const note = item.latest_failed_refresh ?? item.rejection ?? item.recovered_after_rejection
  return note ? [stamp(note.at), '102', reasons[note.reason] ?? '待核原因', '第 ' + note.page + ' 页'].join(' · ') : '—'
}

function refresh(day = chosenDay.value) {
  if (sending.value) return
  chosenDay.value = day
  sent.value = false
  return load(day ? '?log_day=' + encodeURIComponent(day) : '')
}

async function requestOnce() {
  modal.value?.close()
  if (gated.value || !data.value) return
  const { store_id, release_id } = data.value
  const params = new URLSearchParams({ store_id, release_id: String(release_id) })
  sending.value = true
  failed.value = false
  result.value = ''
  try {
    const reply = await api<{ status: string; matched_campaigns?: number }>(
      auditPath + '/supplement?' + params, { method: 'POST' })
    if (reply.status === 'no_verified_gap') result.value = '未证实存在收件缺口，已停止。'
    else if (reply.status === 'observed') result.value = '已收到 ' + reply.matched_campaigns + ' 个试点活动的模板绑定。'
    else if (reply.status === 'empty_for_pilot') result.value = '已拉取 · 无数据，未见试点活动的模板绑定。'
    else throw new Error('未能确认本次结果，请先核对收件记录。')
  } catch (error) {
    failed.value = true
    result.value = error instanceof Error ? error.message : '补查结果待核。'
  } finally {
    sent.value = true
    sending.value = false
  }
}
</script>

<template>
  <StateFeedback v-if="!data" :state="status" :message="issue" @retry="refresh()" />
  <div v-else class="stack" :aria-busy="pending">
    <div class="toolbar">
      <span class="muted">美西时间 · 观察于 {{ stamp(data.observed) }}</span>
      <button class="btn sm" :disabled="pending || sending" @click="refresh()">{{ pending ? '读取中…' : '刷新收件' }}</button>
    </div>
    <div class="stat-grid">
      <div class="stat">已核验接口字段<strong>{{ data.coverage ? data.coverage.verified + ' / ' + data.coverage.items.length : '待核实' }}</strong></div>
      <div class="stat">已有明细<strong>{{ observed ?? '—' }}</strong></div>
      <div class="stat" :title="emptyTip">已拉取 · 无数据<strong>{{ empty ?? '—' }}</strong></div>
      <div class="stat">分时模板补查<strong>{{ !data.supplement ? '待核' : data.supplement.paused ? '已暂停' : data.supplement.may_request ? '需许可' : '暂缓' }}</strong></div>
    </div>

    <MonitorJobs :jobs="data.jobs" />

    <section class="panel stack">
      <div class="panel-head">
        <div>
          <h3>换日操作日志 · R27</h3>
          <p>美西 {{ data.log_day }}。接口返回空表和拒绝请求分开列示。</p>
        </div>
        <form class="toolbar" @submit.prevent="refresh()">
          <input aria-label="操作日志业务日" type="date" :value="chosenDay || data.log_day"
                 :min="data.first" :max="data.last" required :disabled="pending || sending"
                 @input="chosenDay = ($event.target as HTMLInputElement).value" />
          <button class="btn sm" :disabled="pending || sending">查看当日</button>
          <button class="btn sm ghost" type="button" :disabled="pending || sending" @click="refresh('')">最新</button>
        </form>
      </div>
      <template v-if="data.operations">
        <p v-if="!data.operations.diagnostics" class="notice warning">拒绝日志暂不可核实，仅显示收件情况。</p>
        <p v-else-if="data.operations.diagnostics.count" class="notice warning">
          当日已核实 {{ data.operations.diagnostics.count }} 次 102 拒绝。
          首次 {{ stamp(data.operations.diagnostics.first) }}，最近 {{ stamp(data.operations.diagnostics.last) }}。
        </p>
        <p v-else class="muted">截至该版本，没有查到该业务日可核实的 102 拒绝记录。</p>
        <div class="table-wrap">
          <table aria-label="七类操作日志">
            <thead><tr><th>操作类型</th><th>收件状态</th><th>实际收件时间</th><th>最近拒绝记录</th></tr></thead>
            <tbody>
              <tr v-for="item in data.operations.items" :key="item.part">
                <td>{{ groups[item.part] ?? '操作类型待核实' }}</td>
                <td>
                  <span class="badge" :title="item.status==='empty'||item.receipt_state==='normal_empty'?emptyTip:undefined" :class="item.received_at ? 'success' : 'warning'">
                    {{ reports[item.receipt_state ?? item.status] ?? '待核实' }}
                  </span>
                  <small :title="emptyTip" v-if="item.recovered_after_rejection && item.status === 'empty'"> 已拉取 · 无数据</small>
                  <small v-if="item.latest_failed_refresh"> 后续刷新被拒，保留上次数据</small>
                </td>
                <td>{{ stamp(item.received_at) }}</td>
                <td>{{ problem(item) }}</td>
              </tr>
            </tbody>
          </table>
        </div>
        <p class="muted">广告数据截至 {{ stamp(data.operations.as_of) }}。单次拒绝不能说明每天该时段都无法同步。</p>
      </template>
      <StateFeedback v-else state="empty" title="该日没有可核实的操作日志" message="请确认当天是否已有试点版本。" />
    </section>

    <section class="panel stack">
      <div class="panel-head">
        <div>
          <h3>辅助查询 · R01</h3>
          <p>单次最多 7 个请求，间隔至少 15 秒。两次任务至少相隔 6 小时，滚动 24 小时最多 2 次。</p>
        </div>
        <button v-if="can('audit:supplement')" class="btn primary" :disabled="gated" @click="modal?.showModal()">
          {{ sending ? '核验与补查中…' : '单次补查分时模板' }}
        </button>
      </div>
      <template v-if="data.supplement">
        <div class="toolbar muted">
          <span>上次请求 {{ stamp(data.supplement.last_request_at) }}</span>
          <span>上次限流 {{ stamp(data.supplement.limited_at) }}</span>
          <span>最早可复核 {{ stamp(data.supplement.retry_at) }}</span>
        </div>
        <p class="notice" :class="{warning: data.supplement.reason}">
          {{ data.supplement.reason ?? '后台还会核验最新版本、当日缺口、滚动限额和一次性许可。' }}
        </p>
      </template>
      <p v-else class="notice warning">未能核实共享冷却记录，暂不可补查。</p>
      <p v-if="result" role="status" class="notice" :class="failed ? 'warning' : 'success'">
        {{ result }} 请核对收件后再操作，系统不会自动重试。
      </p>
      <dialog ref="modal" aria-labelledby="supplement-heading">
        <form class="stack" @submit.prevent="requestOnce">
          <div class="panel-head"><h3 id="supplement-heading">确认补查分时模板？</h3>
            <button type="button" aria-label="关闭" class="btn sm ghost" @click="modal?.close()"><Icon name="x"/></button></div>
          <p>仅核查美西 {{ data.last }} 最新试点版本的模板缺口。失败也可能消耗额度，执行中请保持此页打开。</p>
          <div class="toolbar">
            <button type="button" autofocus @click="modal?.close()">取消</button>
            <button class="btn primary" :disabled="gated">确认单次补查</button>
          </div>
        </form>
      </dialog>
    </section>

    <section class="panel stack">
      <div class="panel-head">
        <div>
          <h3>数据接口接入情况</h3>
          <p>按接口统计已收到的数据批次。已拉取 · 无数据表示领星返回空表，不能据此认定业务数值为零。</p>
        </div>
        <div v-if="data.coverage" class="toolbar">
          <input v-model="search" type="search" aria-label="搜索接口" placeholder="输入编号、分组或接口名" />
          <select v-model="filter" aria-label="筛选回执状态">
            <option value="all">全部状态</option><option value="observed">有明细</option>
            <option value="empty">已拉取 · 无数据</option><option value="review">其他待核实</option>
          </select>
        </div>
      </div>
      <template v-if="data.coverage">
        <div class="toolbar muted">
          <span>共 {{ visible.length }} 项 · {{ data.coverage.version }} · 截至 {{ stamp(data.coverage.as_of) }}</span>
          <span v-if="!data.coverage.complete" class="badge warning">接口字段待核实</span>
        </div>
        <div v-if="visible.length" class="table-wrap contracts">
          <table aria-label="数据接口接入情况">
            <thead><tr><th>编号与接口名</th><th>分组</th><th>字段核验</th><th>数据状态</th>
              <th>已取得数据的日期范围</th><th class="num">收到数据的批次</th>
              <th class="num" :title="emptyTip">已拉取 · 无数据</th><th class="num">从已有数据提取</th>
              <th class="num">待核实批次</th></tr></thead>
            <tbody>
              <tr v-for="x in visible" :key="x.id">
                <td><span class="mono muted">#{{ x.id }}</span> {{ x.name }}</td>
                <td>{{ x.group }}</td>
                <td>{{ x.contract_verified ? x.field_count + ' 字段' : '未核验' }}</td>
                <td><span class="badge" :title="x.status==='empty'?emptyTip:undefined" :class="x.status === 'observed' ? 'success' : x.status === 'empty' ? 'info' : 'warning'">
                  {{ x.catalog_only ? '未接入' : labels[x.status] ?? '待核实' }}</span></td>
                <td>{{ x.first && x.last ? x.first + ' 至 ' + x.last : '—' }}</td>
                <td class="num">{{ x.observed }}</td><td class="num">{{ x.empty }}</td>
                <td class="num">{{ x.extracted }}</td><td class="num">{{ x.invalid + x.quarantined + x.partial }}</td>
              </tr>
            </tbody>
          </table>
        </div>
        <StateFeedback v-else state="empty" title="没有匹配的接口" message="请调整状态或关键词。" />
      </template>
      <StateFeedback v-else state="error" title="未能核实数据接口接入情况" @retry="refresh()" />
    </section>
  </div>
</template>

<style scoped>
.contracts { max-height: 480px }
.contracts td:first-child { white-space: normal; min-width: 200px; overflow-wrap: anywhere }
.toolbar > span + span { margin-left: 5px }
</style>
