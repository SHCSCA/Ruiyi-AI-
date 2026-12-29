<script setup lang="ts">
import { stamp, type Job } from './monitor'

defineProps<{ jobs: Job[]; schedule?: boolean }>()
const states: Record<string, string> = {
  active: '已启用', activating: '启动中', inactive: '未启用', failed: '异常',
}
const reviews: Record<string, string> = {
  none: '暂无申请', queued: '已排队', running: '执行中', preview: '待确认', confirmed: '已确认',
  applied: '已修订', cancelled: '已取消', failed: '失败', expired: '已过期', unchanged: '无变化',
}
function dates(values: string[], manual: boolean) {
  if (manual && values.length === 2) return values[0] === values[1] ? values[0] : values.join(' 至 ')
  return values.join(' · ') || '—'
}
function progress(job: Job) {
  const proof=job.proof
  if(!proof || !proof.expected.length || proof.review_state)return ''
  if(job.key==='focus-recheck')return proof.received.length?'有复核记录':'未见修订记录'
  if(job.key==='focus-group-hours')return proof.received_at?'已收到报表，分组状态见广告详情':'暂未收到'
  if(job.key!=='openapi-ads' && job.key!=='focus-product')return proof.received_at?'已收到数据，完整性待核实':'暂未收到'
  if(proof.expected.every(day=>proof.received.includes(day)))return '全部收齐'
  return proof.received_at?'部分收到':'暂未收到'
}
</script>

<template>
  <section class="panel stack">
    <div class="panel-head">
      <div>
        <h3>{{ schedule ? '任务调度' : '开放接口收件监控' }}</h3>
        <p>按美西时间展示。定时器已触发不代表数据已收齐。</p>
      </div>
      <span v-if="jobs.every(j => j.heartbeat?.timer)" class="badge info">
        已启用 {{ jobs.filter(j => j.heartbeat?.timer === 'active').length }} / {{ jobs.length }}
      </span>
      <span v-else class="badge warning">状态待核实 {{ jobs.filter(j => !j.heartbeat?.timer).length }} / {{ jobs.length }}</span>
    </div>
    <p v-if="jobs.some(j => !j.heartbeat?.timer)" class="notice warning">
      部分任务的运行状态暂时无法读取，可单独核对收件记录。
    </p>
    <div class="table-wrap">
      <table :aria-label="schedule ? '定时任务计划' : '任务实际收件'">
        <thead>
          <tr>
            <th>任务</th><th>定时器</th><th>最近触发</th>
            <template v-if="schedule"><th>下一次触发</th><th>最近退出</th><th>服务结果</th></template>
            <template v-else><th>计划同步日期</th><th>收件进度与日期</th><th>最近收件</th></template>
          </tr>
        </thead>
        <tbody>
          <tr v-for="job in jobs" :key="job.key">
            <td><strong :title="'ruiyi-' + job.key + '.timer'">{{ job.name }}</strong><div class="muted">{{ job.schedule }}</div></td>
            <td><span class="badge" :class="job.heartbeat?.timer === 'active' ? 'success' : 'warning'">
              {{ states[job.heartbeat?.timer ?? ''] ?? '未知' }}
            </span></td>
            <td :title="job.heartbeat?.last_trigger ?? ''">{{ stamp(job.heartbeat?.last_trigger) }}</td>
            <template v-if="schedule">
              <td :title="job.heartbeat?.next_trigger ?? ''">{{ stamp(job.heartbeat?.next_trigger) }}</td>
              <td :title="job.heartbeat?.last_exit ?? ''">{{ stamp(job.heartbeat?.last_exit) }}</td>
              <td>{{ job.heartbeat?.success == null ? '待核' : job.heartbeat.success ? '正常退出' : '异常退出' }}</td>
            </template>
            <template v-else-if="job.proof">
              <td class="dates">{{ dates(job.proof.expected, !!job.proof.review_state) }}</td>
              <td class="dates">
                <div v-if="progress(job)" :class="{'muted':progress(job)!=='部分收到'}">{{ progress(job) }}</div>
                <span v-if="job.key==='openapi-ads' && job.proof.received.length">已收齐日期 </span>
                {{ dates(job.proof.received, !!job.proof.review_state) }}
                <div v-if="job.proof.review_state" class="muted">
                  {{ reviews[job.proof.review_state] ?? '待核' }}
                  <template v-if="job.proof.reviewed_days"> · 已核 {{ job.proof.reviewed_days }} 天</template>
                </div>
              </td>
              <td :title="job.proof.received_at ?? ''">{{ stamp(job.proof.received_at) }}</td>
            </template>
            <td v-else colspan="3" class="muted">收件依据未能核实</td>
          </tr>
        </tbody>
      </table>
    </div>
    <p v-if="!schedule" class="muted">广告日报与设置按日期核对全部分项，返回空表也算已收到。自动复核只在金额变化时记录修订。管理员复核按最近一次申请列示。</p>
  </section>
</template>

<style scoped>
.dates { white-space: normal; min-width: 125px; max-width: 250px; text-wrap: pretty }
td strong { color: var(--text); font-weight: 600 }
</style>
