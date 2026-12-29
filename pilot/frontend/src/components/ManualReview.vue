<script setup lang="ts">
import Icon from './Icon.vue'
import { computed, onUnmounted, ref, watch } from 'vue'
import { api, ApiError } from '../api'
import { amountText, edition, fieldNames, pacific, root, shift, stateLabels, validJob } from '../reviews'
import type { Calendar, Job } from '../reviews'
import ReviewPicker from './ReviewPicker.vue'

const props = defineProps<{ calendar: Calendar }>()
const emit = defineEmits<{ latest: [] }>()
const endpoint = root + '/product-review'
const parent = ref(false)
const asin = ref('')
const options = computed(() => parent.value ? props.calendar.parents : props.calendar.children)
const minimum = computed(() => [shift(props.calendar.server_today, -365), props.calendar.first_business_day].sort()[1])
const maximum = computed(() => props.calendar.closed_through)
const first = ref(maximum.value)
const last = ref(maximum.value)
const job = ref<Job | null>(null)
const problem = ref('')
const busy = ref(false)
const blocked = ref(false)
const status = ref('')
const page = ref(0)
const batchSize = 12
const request = new AbortController()
const dialog = ref<HTMLDialogElement>()
const pending = computed(() => job.value && ['queued', 'running', 'preview', 'confirmed'].includes(job.value.state))
const impact = computed(() => job.value?.changes.filter(c => c.can_apply) ?? [])
const impactDays = computed(() => new Set(impact.value.map(c => c.day)).size)
const impactChildren = computed(() => new Set(impact.value.map(c => c.child_asin)).size)
const rows = computed(() => job.value?.changes.slice(page.value * batchSize, (page.value + 1) * batchSize) ?? [])
const canStart = computed(() => asin.value && options.value.includes(asin.value) && !busy.value && !blocked.value &&
  !pending.value && minimum.value <= first.value && first.value <= last.value && last.value <= maximum.value &&
  props.calendar.release_id === props.calendar.latest_id)
const canConfirm = computed(() => job.value?.state === 'preview' && job.value.token && !busy.value
  && !blocked.value && impact.value.length > 0 && props.calendar.latest_id === props.calendar.release_id)

watch(parent, () => { asin.value = '' })
watch(asin, () => {
  job.value = null
  problem.value = status.value = ''
  blocked.value = false
  if (asin.value) void run('active')
})
onUnmounted(() => request.abort())

type Action = 'active' | 'create' | 'status' | 'cancel' | 'confirm'
async function run(action: Action) {
  const current = job.value
  if (!asin.value || busy.value || !options.value.includes(asin.value)) return
  if (action === 'create' && !canStart.value || action === 'confirm' && !canConfirm.value) return
  if (!current && !['active', 'create'].includes(action)) return
  const key = current?.job_id
  const suffix = action === 'create' ? '' : action === 'active' ? '/active/' + asin.value
    : '/' + key + (action === 'status' ? '' : '/' + action)
  const body = action === 'create' ? {
    release_id: props.calendar.release_id,
    [parent.value ? 'parent_asin' : 'child_asin']: asin.value,
    start_date: first.value, end_date: last.value,
  } : action === 'confirm' ? { token: current?.token } : action === 'cancel' ? {} : null
  busy.value = true
  problem.value = status.value = ''
  dialog.value?.close()
  try {
    const result = await api<Job>(endpoint + suffix, {
      method: body ? 'POST' : 'GET', body: body ? JSON.stringify(body) : undefined, signal: request.signal,
    })
    if (action === 'active' && result.state === 'none') {
      job.value = null
      status.value = '当前商品没有进行中的复核。'
    } else {
      if (!validJob(result, asin.value, props.calendar) ||
          (action === 'create' && (result.first_day !== first.value || result.last_day !== last.value ||
            result.base_release_id !== props.calendar.release_id)) ||
          (action !== 'active' && action !== 'create' && result.job_id !== key)) {
        throw new Error('复核回执与当前选择不一致，请重新载入后再核对。')
      }
      job.value = result
      first.value = result.first_day
      last.value = result.last_day
    }
    page.value = 0
    blocked.value = false
  } catch (error) {
    if (request.signal.aborted) return
    blocked.value = true
    if (current) current.token = null
    problem.value = error instanceof Error ? error.message : '无法读取复核任务。'
    if (error instanceof ApiError && error.status === 409) {
      problem.value += ' 请核对最新版本或读取已有任务，旧预览已停止提交。'
    }
  } finally {
    busy.value = false
  }
}
</script>

<template>
  <section class="panel stack">
    <div class="panel-head">
      <div>
        <h2>手动复核</h2>
        <p>仅复核近一年已结束的美西业务日。预览不会改动已发布金额。</p>
      </div>
      <div class="scope" role="group" aria-label="复核范围">
        <button :disabled="busy" :aria-pressed="!parent" @click="parent = false">单个子体</button>
        <button :disabled="busy" :aria-pressed="parent" @click="parent = true">整个父体</button>
      </div>
    </div>
    <div v-if="calendar.release_id !== calendar.latest_id" class="notice">
      历史版本仅供查看。
      <button class="btn sm" @click="emit('latest')">返回最新版本</button>
    </div>
    <template v-else>
      <div class="toolbar align">
        <ReviewPicker v-model="asin" :values="options" :disabled="busy" />
        <label class="field">开始日
          <input v-model="first" type="date" :min="minimum" :max="maximum" :disabled="busy || !!pending" />
        </label>
        <label class="field">结束日
          <input v-model="last" type="date" :min="first || minimum" :max="maximum" :disabled="busy || !!pending" />
        </label>
        <button class="btn primary" :disabled="!canStart" @click="run('create')">生成差异预览</button>
        <button v-if="asin" :disabled="busy" @click="run(job ? 'status' : 'active')">
          {{ busy ? '处理中…' : job ? '刷新进度' : '读取已有任务' }}
        </button>
      </div>
      <p v-if="status" role="status" class="muted">{{ status }}</p>
      <p v-if="asin && parent" class="muted">复核该父体下的 {{ calendar.pairs[asin]?.length }} 个已授权子体。</p>
      <div v-if="problem" class="notice danger" role="alert">
        {{ problem }}
        <button :disabled="busy" class="btn sm" @click="run('active')">重新读取任务</button>
        <button :disabled="busy" class="btn sm" @click="emit('latest')">加载最新版本</button>
      </div>
      <div v-if="job" class="stack result" aria-live="polite">
        <div class="toolbar">
          <strong>{{ stateLabels[job.state] }}</strong>
          <span class="mono">{{ job.parent_asin || job.child_asin }}</span>
          <span>依据 {{ edition(job.base_release_id) }}</span>
          <span>已核 {{ job.checked_days }} / {{ job.total_days }} 天</span>
          <span v-if="job.valid_until_pt" class="muted">预览有效至美西 {{ job.valid_until_pt }}</span>
          <button v-if="job.state === 'applied' && job.result_release_id" class="btn sm" @click="emit('latest')">
            已发布 {{ edition(job.result_release_id) }} · 刷新台账
          </button>
        </div>
        <p v-if="['queued','running','confirmed'].includes(job.state)" class="muted">
          任务由服务端处理，稍后可刷新查看进度。切换页签不会取消任务。
        </p>
        <p v-if="['expired','failed'].includes(job.state)" class="notice warning">
          请核对最新版本和日期，重新发起复核。
        </p>
        <template v-if="job.changes.length && !blocked">
          <div class="table-wrap">
            <table>
              <thead><tr>
                <th>业务日</th><th>子 ASIN</th><th>指标</th><th>原值</th><th>复核值</th><th>核对时间（美西）</th><th>修订范围</th>
              </tr></thead>
              <tbody>
                <template v-for="row in rows" :key="row.day + row.child_asin">
                  <tr v-for="(values, field) in row.fields" :key="field">
                    <td>{{ row.day }}</td><td class="mono">{{ row.child_asin }}</td><td>{{ fieldNames[field] }}</td>
                    <td>{{ amountText(field, values[0]) }}</td><td>{{ amountText(field, values[1]) }}</td>
                    <td>{{ pacific(row.checked_at) }}</td>
                    <td>{{ row.can_apply ? '纳入修订' : '滚动期仅对照' }}</td>
                  </tr>
                </template>
              </tbody>
            </table>
          </div>
          <div v-if="job.changes.length > batchSize" class="toolbar">
            <span>{{ page + 1 }} / {{ Math.ceil(job.changes.length / batchSize) }} 页</span>
            <button class="btn sm" :disabled="page === 0" @click="page--">上一页</button>
            <button class="btn sm" :disabled="(page+1)*batchSize >= job.changes.length" @click="page++">下一页</button>
          </div>
        </template>
        <div v-if="['queued','running','preview'].includes(job.state)" class="toolbar">
          <button :disabled="busy || blocked" @click="run('cancel')">取消本次复核</button>
          <button v-if="canConfirm" class="btn primary" @click="dialog?.showModal()">核对修订范围</button>
          <span v-else-if="!blocked && job.state === 'preview'" class="muted">差异均在滚动期，无需手动修订。</span>
        </div>
      </div>
    </template>
    <dialog ref="dialog" aria-labelledby="manual-title">
      <div v-if="job" class="stack">
        <div class="panel-head"><h2 id="manual-title">确认提交修订？</h2>
          <button type="button" class="btn ghost sm" aria-label="关闭" @click="dialog?.close()"><Icon name="x"/></button></div>
        <p>{{ parent ? '父体' : '子体' }} {{ asin }} · {{ job.first_day }} 至 {{ job.last_day }}</p>
        <p>将提交当前预览所有页中 {{ impactChildren }} 个子体、{{ impactDays }} 个业务日的差异。滚动期数据和其他商品保持不变。</p>
        <div class="toolbar">
          <button autofocus @click="dialog?.close()">返回核对</button>
          <button class="btn danger" :disabled="!canConfirm" @click="run('confirm')">确认提交修订</button>
        </div>
      </div>
    </dialog>
  </section>
</template>

<style scoped>
.scope { display:flex; background:var(--canvas); border-radius:9px; padding:3px }
.scope button { background:transparent; border:none; color:var(--muted); min-height:28px; padding:4px 10px }
.scope button[aria-pressed=true] { color:var(--accent); background:var(--surface); box-shadow:var(--shadow) }
.align { align-items:flex-end }
.result { border-top:1px solid var(--line); padding-top:14px }
.result .table-wrap { max-height:400px }
dialog .toolbar { justify-content:flex-end }
</style>
