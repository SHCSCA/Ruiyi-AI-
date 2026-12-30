<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import StateFeedback from '../components/StateFeedback.vue'
import EvidenceExcel from './EvidenceExcel.vue'
import EvidenceCompare from './EvidenceCompare.vue'
import { label, time, useEvidence, version, type Ledger } from './EvidenceData'

const { data, busy, denied, problem, load } = useEvidence<Ledger>()
const release = ref('')
const choice = ref<'compare' | 'excel' | 'archive'>('compare')
const clean = computed(() => release.value.trim().replace(/^F-?/i, ''))
const invalid = computed(() => clean.value !== '' && !/^[1-9]\d{0,8}$/.test(clean.value))
const archive = computed(() => data.value?.archive)
const conflicts = computed(() => archive.value?.filter(item => item.issue === 'conflict').length ?? 0)

async function reload() {
  if (invalid.value) return
  await load('', clean.value ? {release_id: 1_000_000_000 + Number(clean.value)} : {})
}
onMounted(reload)
</script>

<template>
  <section class="stack">
    <div class="panel stack">
      <div class="panel-head">
        <div>
          <h2>原件核对与导出对账</h2>
          <p class="muted">按选定版本核对美西业务日，金额单位为美元。此处的操作不会修改原账。</p>
        </div>
        <form class="toolbar" @submit.prevent="reload">
          <input v-model="release" class="release" placeholder="最新版本" aria-label="版本编号，如 F-153" maxlength="11" />
          <button class="btn" :disabled="busy || invalid">读取版本</button>
        </form>
      </div>
      <p v-if="invalid" class="notice warning">请输入 F- 开头的版本号或数字，留空读取最新版本。</p>
      <div v-if="data" class="toolbar">
        <span class="badge info">商品版本 {{ version(data.release_id) }}</span>
        <span>广告数据截至 {{ time(data.published_at) }}</span>
        <span class="muted">{{ data.first }} 至 {{ data.last }} · 仅限试点</span>
      </div>
      <nav class="toolbar" aria-label="原件核对方式">
        <button class="btn" :class="{primary: choice==='compare'}" :aria-pressed="choice==='compare'"
                @click="choice='compare'">广告组来源与配置</button>
        <button class="btn" :class="{primary: choice==='excel'}" :aria-pressed="choice==='excel'"
                @click="choice='excel'">Excel 对账</button>
        <button class="btn" :class="{primary: choice==='archive'}" :aria-pressed="choice==='archive'"
                @click="choice='archive'">历史异常原件 {{ archive?.length ?? '' }}</button>
      </nav>
    </div>
    <StateFeedback v-if="busy" state="loading"/>
    <StateFeedback v-else-if="problem" :state="denied ? 'forbidden' : 'error'" :message="problem" @retry="reload"/>
    <template v-else-if="data">
      <EvidenceCompare v-if="choice==='compare'" :ledger="data" :key="data.release_id"/>
      <EvidenceExcel v-else-if="choice==='excel'" :ledger="data" :key="data.release_id"/>
      <section v-else class="panel stack">
        <h3>历史异常原件</h3>
        <StateFeedback v-if="!archive" state="error" message="未能读取历史原件登记。请检查授权与归档状态。" @retry="reload"/>
        <StateFeedback v-else-if="!archive.length" state="empty" message="截至当前版本，未查到异常原件登记。"/>
        <template v-else>
          <div class="notice warning">品牌冲突 {{ conflicts }} 份，汇总字段不全 {{ archive.length-conflicts }} 份。仅展示原件位置与接收凭证，不将异常汇总计入试点金额。</div>
          <div class="table-wrap">
            <table>
              <thead><tr><th>美西日</th><th>渠道</th><th>异常</th><th>最后登记</th><th>已归档原件</th></tr></thead>
              <tbody>
                <tr v-for="item in archive" :key="item.day+item.feed+item.issue">
                  <td>{{ item.day }}<div v-if="!item.in_release" class="muted">版本日期外</div></td>
                  <td>{{ item.feed==='sp' ? '商品推广' : '品牌推广' }}</td>
                  <td><span class="badge" :class="item.issue==='conflict' ? 'danger' : 'warning'">
                    {{ item.issue==='conflict' ? '两份日报冲突' : '汇总字段不全' }}
                  </span></td>
                  <td>{{ time(item.attempted_at) }}</td>
                  <td>
                    <details v-if="item.files.length">
                      <summary>{{ item.files.length }} 页 · 查看收件凭证</summary>
                      <div v-for="(file,i) in item.files" :key="file.sha256+i" class="file">
                        {{ label(file.source) }} · {{ time(file.at) }}
                        <div class="mono muted">SHA-256 {{ file.sha256 }}</div>
                      </div>
                    </details>
                    <span v-else class="muted">仅有异常登记</span>
                  </td>
                </tr>
              </tbody>
            </table>
          </div>
        </template>
      </section>
    </template>
  </section>
</template>

<style scoped>
.release { width:125px }
summary { cursor:pointer; color:var(--accent); font-weight:550 }
.file { max-width:380px; white-space:normal; overflow-wrap:anywhere; margin-top:9px }
</style>
