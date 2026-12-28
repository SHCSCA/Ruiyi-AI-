<script setup lang="ts">
import { shallowRef, ref } from 'vue'
import StateFeedback from '../components/StateFeedback.vue'
import { useEvidence, version, type Ledger, type Slice } from './EvidenceData'

type Amount = string | number | null
interface Difference {
  day: string
  child: string
  field: string
  status: 'different' | 'unavailable'
  workbook: Amount
  published: Amount
  delta: Amount
  line: number
  source_page: number | null
  source_row: number | null
}
interface Counts { matched: number; different: number; unavailable: number }
interface Result extends Slice<Difference>, Counts {
  release_id: number
  rows: number
  columns: number
  first_day: string
  last_day: string
  sha256: string
  fields: (Counts & {label: string})[]
}

const props = defineProps<{ledger: Ledger}>()
const {data, busy, problem, denied, reset, load} = useEvidence<Result>()
const file = shallowRef<File>()
const validation = ref('')
const wanted = ref(1)

function choose(event: Event) {
  reset()
  validation.value = ''
  file.value = undefined
  const picked = (event.target as HTMLInputElement).files?.[0]
  if (!picked) return
  if (!/\.xlsx$/i.test(picked.name) || !picked.size || picked.size > 24 * 1024 ** 2) {
    validation.value = '请选取非空的 .xlsx 原件，文件不能超过 24 MiB。'
    return
  }
  file.value = picked
}
async function compare(page = 1) {
  if (!file.value || busy.value) return
  wanted.value = page
  await load('/excel', {release_id: props.ledger.release_id, page}, {
    method: 'POST', body: file.value,
    headers: {'Content-Type': 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'},
  })
}
</script>

<template>
  <section class="panel stack">
    <h3>领星产品表现 · 子体逐日核对</h3>
    <p class="muted">请选取领星后台按日、ASIN 导出的本店美站产品表现原始 Excel，保留所有列。仅含试点子体，日期截至 {{ ledger.closed_through }}，最大 24 MiB。</p>
    <div class="toolbar">
      <input type="file" accept=".xlsx" aria-label="选择领星 Excel 原件" @change="choose"/>
      <button class="btn primary" :disabled="busy || !file" @click="compare()">
        {{ busy ? '正在核对…' : '与 ' + version(ledger.release_id) + ' 核对' }}
      </button>
    </div>
    <p class="muted">文件只在本次请求中读取，不入库。翻页会用同一文件重新核对，范围仅含表内子体日。</p>
    <p v-if="validation" class="notice warning" role="alert">{{ validation }}</p>
    <StateFeedback v-if="busy" state="loading"/>
    <StateFeedback v-else-if="problem" :state="denied ? 'forbidden' : 'error'" :message="problem" @retry="compare(wanted)"/>
    <template v-else-if="data">
      <div class="stat-grid">
        <div class="stat">已核子体日<strong>{{ data.rows }}</strong></div>
        <div class="stat">一致字段<strong>{{ data.matched }}</strong></div>
        <div class="stat">差异字段<strong>{{ data.different }}</strong></div>
        <div class="stat">无法核对<strong>{{ data.unavailable }}</strong></div>
      </div>
      <div class="notice" :class="data.total ? 'warning' : 'success'">
        {{ data.first_day }} 至 {{ data.last_day }} · 每行 {{ data.columns }} 个字段。
        {{ data.total ? '差额为 Excel 减发布值。任一侧缺数时不计算差额。' : '表内所有可核字段一致。' }}
        ACOS 和 TACOS 比较原始小数。
      </div>
      <details>
        <summary>查看逐字段统计及文件摘要</summary>
        <p class="mono muted digest">SHA-256 {{ data.sha256 }}</p>
        <div class="table-wrap">
          <table>
            <thead><tr><th>字段</th><th class="num">一致</th><th class="num">差异</th><th class="num">无法核对</th></tr></thead>
            <tbody><tr v-for="field in data.fields" :key="field.label">
              <td>{{ field.label }}</td><td class="num">{{ field.matched }}</td>
              <td class="num">{{ field.different }}</td><td class="num">{{ field.unavailable }}</td>
            </tr></tbody>
          </table>
        </div>
      </details>
      <template v-if="data.total">
        <div class="panel-head">
          <h3>差异及缺失明细</h3>
          <div class="toolbar">
            <button class="btn sm" :disabled="data.page===1" @click="compare(data.page-1)">上一页</button>
            <span>{{ data.page }} / {{ Math.ceil(data.total / data.page_size) }}</span>
            <button class="btn sm" :disabled="data.page * data.page_size >= data.total" @click="compare(data.page+1)">下一页</button>
          </div>
        </div>
        <div class="table-wrap">
          <table>
            <thead><tr><th>日期</th><th>子 ASIN</th><th>字段</th><th>Excel 行</th><th>原件页 / 行</th>
              <th class="num">Excel 值</th><th class="num">发布值</th><th class="num">差额</th></tr></thead>
            <tbody><tr v-for="row in data.items" :key="row.line+row.field">
              <td>{{ row.day }}</td><td class="mono">{{ row.child }}</td><td>{{ row.field }}</td>
              <td>{{ row.line }}</td><td>{{ row.source_page ?? '—' }} / {{ row.source_row ?? '—' }}</td>
              <td class="num">{{ row.workbook ?? '—' }}</td><td class="num">{{ row.published ?? '—' }}</td>
              <td class="num"><span class="badge" :class="row.status==='different' ? 'danger' : 'warning'">
                {{ row.delta ?? '无法核对' }}</span></td>
            </tr></tbody>
          </table>
        </div>
      </template>
    </template>
  </section>
</template>

<style scoped>
summary { cursor:pointer; color:var(--accent); font-weight:550 }
.digest { overflow-wrap:anywhere; margin:10px 0 }
input[type=file] { max-width:100% }
</style>
