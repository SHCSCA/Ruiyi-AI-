<script setup lang="ts">
import { onMounted, ref } from 'vue'
import StateFeedback from '../components/StateFeedback.vue'
import { label, layers, time, useEvidence, type Slots, type Observation } from './EvidenceData'

const props = defineProps<{params: Record<string, string | number>}>()
const {data, busy, problem, denied, load} = useEvidence<Slots>()
const pin = ref('')
function inspect(page = 1) {
  const previous: Record<string, string> = page === 1 ? {} : {evidence_id: pin.value}
  void load('/snapshots', {...props.params, page, ...previous}).then(res => {
    if (res) pin.value = res.evidence_id
  })
}
function summary(row: Observation) {
  const parts: string[] = []
  if (row.asin) parts.push(row.asin)
  if (row.text) parts.push(row.text)
  if (row.match) parts.push(row.match)
  if (row.strategy) parts.push(row.strategy)
  if (row.placements) for (const [k,v] of Object.entries(row.placements)) {
    if (v != null) parts.push((k === 'product' ? '商品页' : label(k)) + ' ' + v + '%')
  }
  return parts.join(' · ') || '—'
}
onMounted(() => inspect())
</script>

<template>
  <p class="muted">逐轮查看已核实的原始对象字段。轮次按当日实际小时列示，观测时间不代表操作发生时间。缺少同轮推广商品证据时不展示其余对象。</p>
  <StateFeedback v-if="busy" state="loading" title="正在核实各轮原件"/>
  <StateFeedback v-else-if="problem" :state="denied ? 'forbidden' : 'error'" :message="problem" @retry="inspect()"/>
  <StateFeedback v-else-if="!data?.items.length" state="empty" message="所选日期没有可展示的配置观测。"/>
  <template v-else>
    <div class="toolbar">
      <span>共 {{ data.total }} 个小时</span>
      <button class="btn sm" :disabled="data.page===1" @click="inspect(data.page-1)">上一页</button>
      <span>{{ data.page }} / {{ Math.ceil(data.total / data.page_size) }}</span>
      <button class="btn sm" :disabled="data.page * data.page_size>=data.total" @click="inspect(data.page+1)">下一页</button>
    </div>
    <details v-for="slot in data.items" :key="slot.start" :open="slot.round===(data.page-1)*data.page_size+1">
      <summary>
        第 {{ slot.round }} 轮 · {{ time(slot.start) }}
        <span v-for="layer in layers" :key="layer" class="badge" :class="!slot[layer] ? 'warning' : 'info'">
          {{ label(layer) }} {{ slot[layer]?.length ?? '待核' }}
        </span>
      </summary>
      <div v-if="slot.products" class="table-wrap">
        <table>
          <thead><tr><th>类型</th><th>对象 ID</th><th>美西接收时间</th><th>状态</th><th>商品或投放配置</th>
            <th class="num">日预算</th><th class="num">竞价</th></tr></thead>
          <tbody>
            <template v-for="layer in layers" :key="layer">
              <tr v-for="row in slot[layer] ?? []" :key="layer+row.id">
                <td>{{ label(layer) }}</td><td class="mono">{{ row.id }}</td>
                <td>{{ time(row.at) }}</td><td :title="row.serving || ''">{{ label(row.state) }}</td>
                <td class="description">{{ summary(row) }}</td>
                <td class="num">{{ row.budget ?? '—' }}</td><td class="num">{{ row.bid ?? '—' }}</td>
              </tr>
            </template>
          </tbody>
        </table>
      </div>
      <p v-else class="notice warning">本轮没有完整的商品归属证明。</p>
    </details>
  </template>
</template>

<style scoped>
details { min-width:0; border:1px solid var(--line); border-radius:9px; padding:12px }
summary { cursor:pointer; font-weight:550 }
summary span { margin:3px 0 3px 7px }
.table-wrap, .notice { margin-top:12px }
.description { white-space:normal; overflow-wrap:anywhere; min-width:180px; max-width:360px }
</style>
