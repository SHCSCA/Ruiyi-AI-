<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref } from 'vue'
import { api, can, ApiError } from '../api'
import { root, shift, edition, pacific, fieldText, type Calendar, type Checkpoint } from '../reviews'
import StateFeedback from '../components/StateFeedback.vue'
import ManualReview from '../components/ManualReview.vue'
import Icon from '../components/Icon.vue'

type View = 'run_day' | 'report_date'
const view = ref<View>('run_day')
const source = ref<Calendar | null>(null)
const selected = ref('')
const busy = ref(false)
const problem = ref('')
const denied = ref(false)
const detail = ref<number | null>(null)
const current = computed(() => source.value?.items.find(row => row.checkpoint === detail.value))
const changeDay = '2026-12-29'
const schedule = computed(() => {
  const data = source.value
  const days = data?.run_day ? [data.run_day] : (data?.items ?? []).flatMap(row => row.run_day ? [row.run_day] : [])
  return {
    previous: days.some(day => day < changeDay),
    current: days.some(day => day >= changeDay),
    first: days.includes(changeDay),
  }
})
const statuses: Record<string, string> = {
  scheduled: '尚未到期', pending: '等待回执', no_record: '缺少回执', outside: '超出版本范围',
  revised: '已修订', unchanged: '核对一致', unverified: '待核实', no_revision: '未见修订',
}
const badges: Record<string, string> = {
  pending: 'warning', no_record: 'danger', revised: 'info', unchanged: 'success', unverified: 'warning',
}
const controller = new AbortController()

function query(days?: string, version?: number) {
  const params = new URLSearchParams()
  if (days) params.set(view.value, days)
  if (version) params.set('release_id', String(version))
  return root + '/reviews' + (params.size ? '?' + params : '')
}
async function load(day?: string, version?: number) {
  if (busy.value) return
  problem.value = ''
  denied.value = false
  busy.value = true
  detail.value = null
  try {
    const data = await api<Calendar>(query(day, version), { signal: controller.signal })
    source.value = data
    view.value = data.report_date ? 'report_date' : 'run_day'
    selected.value = data.report_date ?? data.run_day ?? ''
  } catch (error) {
    if (controller.signal.aborted) return
    denied.value = error instanceof ApiError && error.status === 403
    source.value = null
    problem.value = error instanceof Error ? error.message : '暂时无法获取复核记录。'
  } finally {
    busy.value = false
  }
}
function changeView(next: View) {
  const data = source.value
  if (!data || busy.value || view.value === next) return
  view.value = next
  // Take the first in-range milestone, preserving the currently inspected publication.
  const day = next === 'report_date'
    ? data.items.find(row => row.status !== 'outside')?.day ?? data.last_day
    : data.items.find(row => row.run_day && row.run_day <= data.last_day &&
      row.run_day >= shift(data.last_day, -364))?.run_day ?? data.last_day
  void load(day, data.release_id)
}
function openEdition(side: 'from_id' | 'to_id') {
  const item = current.value
  const id = item?.[side]
  if (busy.value || !item || !id) return
  view.value = 'report_date'
  void load(item.day, id)
}
function versionPair(row: Checkpoint) {
  if (!row.from_id || !row.to_id) return '—'
  return row.from_id === row.to_id ? edition(row.to_id) : edition(row.from_id) + ' → ' + edition(row.to_id)
}
function money(value: string | undefined) {
  if (value == null) return '—'
  return (value.startsWith('-') ? '−' : /[1-9]/.test(value) ? '+' : '') + '$' + value.replace(/^-/, '')
}
onMounted(() => { void load() })
onUnmounted(() => controller.abort())
</script>

<template>
  <div class="stack">
    <StateFeedback v-if="busy" state="loading" title="正在核对发布记录" />
    <StateFeedback v-else-if="problem" :state="denied ? 'forbidden' : 'error'" :message="problem"
      @retry="load()" />
    <template v-else-if="source">
      <section class="panel stack">
        <div class="panel-head">
          <div>
            <h2>自动复核日历</h2>
            <p v-if="schedule.current">自美西 2026-12-29 起，每日复核近 14 个已结日及第 30、60 天。计划于次日北京时间 07:00 启动，对应美西冬令时 15:00、夏令时 16:00。</p>
            <p v-if="schedule.previous">美西 2026-12-29 之前，计划于美西 18:35 复核第 3、8、15、30、60 天。</p>
            <p v-if="schedule.first">切换首日（美西 2026-12-29）安排在上线后手动补跑。</p>
            <p>美西时间 · {{ edition(source.release_id) }} 于 {{ pacific(source.published_at) }} 发布</p>
          </div>
          <button class="btn" @click="load()">
            <Icon name="refresh" />{{ source.release_id === source.latest_id ? '刷新最新版本' : '返回最新版本' }}
          </button>
        </div>
        <form class="toolbar" @submit.prevent="load(selected, source?.release_id)">
          <div class="toggle" role="group" aria-label="日期口径">
            <button type="button" :aria-pressed="view === 'run_day'" @click="changeView('run_day')">按执行日</button>
            <button type="button" :aria-pressed="view === 'report_date'" @click="changeView('report_date')">按业务日</button>
          </div>
          <input v-model="selected" type="date" :aria-label="view === 'run_day' ? '执行日' : '业务日'"
            :min="source.first_day" :max="source.last_day" required />
          <button class="btn primary" type="submit">查询台账</button>
          <span class="muted">{{ view === 'run_day' ? '查看当天到期的复核' : '跟踪同一业务日的全部复核节点' }}</span>
        </form>
        <div v-if="source.run_days?.length && view === 'run_day'" class="toolbar">
          <span class="muted">最近有回执的日期</span>
          <button v-for="day in source.run_days.slice(0,5)" :key="day" class="btn sm"
            :class="{ ghost: day === source.run_day }" @click="load(day, source?.release_id)">{{ day }}</button>
        </div>
        <div v-if="source.items.length" class="table-wrap">
          <table>
            <thead><tr>
              <th>节点</th><th>业务日</th><th>执行日</th><th>状态</th><th>复核时间（美西）</th>
              <th class="num">销售额变动</th><th class="num">广告花费变动</th><th class="num">广告销售变动</th>
              <th>发布版本</th><th>差异明细</th>
            </tr></thead>
            <tbody>
              <tr v-for="row in source.items" :key="row.checkpoint" :class="{ inspected: detail === row.checkpoint }">
                <td><strong>D+{{ row.checkpoint }}</strong></td>
                <td>{{ row.day }}</td>
                <td>{{ row.run_day || source.run_day }}
                  <div v-if="row.planned_at" class="muted">计划 {{ pacific(row.planned_at).slice(11, 16) }} 美西</div>
                </td>
                <td><span class="badge" :class="badges[row.status]">{{ statuses[row.status] || '待核实' }}</span></td>
                <td>{{ pacific(row.checked_at) }}</td>
                <td class="num">{{ money(row.net?.amount) }}</td>
                <td class="num">{{ money(row.net?.spend) }}</td>
                <td class="num">{{ money(row.net?.ad_sales_amount) }}</td>
                <td class="mono">{{ versionPair(row) }}</td>
                <td>
                  <button v-if="row.changes.length" class="btn ghost sm" :aria-expanded="detail === row.checkpoint"
                    @click="detail = detail === row.checkpoint ? null : row.checkpoint">
                    {{ detail === row.checkpoint ? '收起' : '查看 ' + row.changes.length + ' 款' }}
                  </button>
                  <span v-else class="muted">{{ row.status === 'unchanged' ? '无差异' : '—' }}</span>
                </td>
              </tr>
            </tbody>
          </table>
        </div>
        <StateFeedback v-else state="empty" title="当前日期暂无复核记录" />
        <p class="muted">金额为美元，变动值为复核后减复核前。仅展示当前版本已收到的证据。<span v-if="schedule.current">新计划下金额有变化才留修订记录，无修订记录不代表已复核。</span></p>
      </section>
      <section v-if="current" class="panel stack detail">
        <div class="panel-head">
          <h2>{{ current.day }} · D+{{ current.checkpoint }} 修订明细</h2>
          <div class="toolbar">
            <button v-if="current.from_id" class="btn sm" @click="openEdition('from_id')">
              修订前 {{ edition(current.from_id) }}
            </button>
            <button v-if="current.to_id" class="btn sm" @click="openEdition('to_id')">
              修订后 {{ edition(current.to_id) }}
            </button>
            <button class="btn ghost sm" @click="detail = null">收起</button>
          </div>
        </div>
        <div class="table-wrap">
          <table>
            <thead><tr>
              <th>父 ASIN</th><th>子 ASIN</th><th>变动指标</th><th class="num">修订前</th><th class="num">修订后</th>
            </tr></thead>
            <tbody>
              <template v-for="entry in current.changes" :key="entry.child_asin">
                <tr v-for="field in entry.fields" :key="field.key">
                  <td class="mono">{{ entry.parent_asin }}</td><td class="mono">{{ entry.child_asin }}</td>
                  <td>{{ field.label }}</td><td class="num">{{ fieldText(field, field.before) }}</td>
                  <td class="num"><strong>{{ fieldText(field, field.after) }}</strong></td>
                </tr>
              </template>
            </tbody>
          </table>
        </div>
      </section>
      <ManualReview v-if="can('audit:recheck')" :calendar="source" @latest="load()" />
    </template>
  </div>
</template>

<style scoped>
.toggle { display:inline-flex; border-radius:9px; padding:3px; background:var(--canvas) }
.toggle button { background:transparent; color:var(--muted); border:none; min-height:29px; padding:5px 12px }
.toggle button[aria-pressed=true] { background:var(--surface); color:var(--accent); box-shadow:var(--shadow) }
.inspected td { background:var(--tint) }
.detail { animation:surface-in var(--fast) }
.detail .table-wrap { max-height:420px }
</style>
