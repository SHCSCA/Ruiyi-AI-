<script setup lang="ts">
import StateFeedback from '../components/StateFeedback.vue'
import MonitorJobs from './MonitorJobs.vue'
import { stamp, useAuditRead, type Capacity } from './monitor'

const { data, status, issue, load, pending } = useAuditRead<Capacity>('capacity')
const alert: Record<string, string> = {
  blocked: '已触及暂停线', near: '接近暂停线', ok: '高于安全余量', unknown: '待核实',
}
const level: Record<string, string> = { ok: 'success', near: 'warning', blocked: 'danger' }
const mib = 1024 ** 2
const number = new Intl.NumberFormat('zh-CN', { maximumFractionDigits: 1 })
const amount = (bytes: number | null) => bytes == null ? '待核实' : number.format(bytes / mib) + ' MiB'
const percent = (used: number, total: number) => Math.max(0, Math.min(100, 100 * used / total))
</script>

<template>
  <StateFeedback v-if="!data" :state="status" :message="issue" @retry="load()" />
  <div v-else class="stack" :aria-busy="pending">
    <div class="toolbar">
      <span class="muted">美西时间 · 观察于 {{ stamp(data.observed) }}</span>
      <button class="btn sm" :disabled="pending" @click="load()">{{ pending ? '测量中…' : '刷新容量' }}</button>
    </div>
    <div class="gauges">
      <section class="panel stack">
        <div class="panel-head">
          <h3>业务库 · PostgreSQL 18</h3>
          <span class="badge" :class="level[data.history.state]">{{ alert[data.history.state] }}</span>
        </div>
        <div>
          <p class="muted">距历史采集暂停线的余量</p>
          <strong class="value">{{ amount(data.history.remaining_bytes) }}</strong>
        </div>
        <div class="meter" :class="data.history.state" aria-hidden="true">
          <span :style="{ transform: 'scaleX('+percent(data.database_bytes, data.history.limit_mib * mib)/100+')' }"></span>
        </div>
        <div class="panel-head metrics">
          <span>已用 {{ amount(data.database_bytes) }}</span>
          <span>暂停线 {{ number.format(data.history.limit_mib) }} MiB</span>
        </div>
        <p class="muted">端口 5432 · 库容量达到暂停线即暂停历史采集。</p>
      </section>
      <section class="panel stack">
        <div class="panel-head">
          <h3>数据盘 · /data</h3>
          <span class="badge" :class="level[data.disk.state]">{{ alert[data.disk.state] }}</span>
        </div>
        <template v-if="data.disk.free_bytes != null && data.disk.total_bytes">
          <div>
            <p class="muted">文件系统可用空间</p>
            <strong class="value">{{ amount(data.disk.free_bytes) }}</strong>
          </div>
          <div class="meter" :class="data.disk.state" aria-hidden="true">
            <span :style="{ transform: 'scaleX('+percent(data.disk.total_bytes - data.disk.free_bytes, data.disk.total_bytes)/100+')' }"></span>
            <i :style="{ right: percent(data.disk.reserve_mib * mib, data.disk.total_bytes) + '%' }"></i>
          </div>
          <div class="panel-head metrics">
            <span>总量 {{ amount(data.disk.total_bytes) }}</span>
            <span>保留 {{ number.format(data.disk.reserve_mib) }} MiB</span>
          </div>
          <p class="muted">扣除保留空间后可用 {{ amount(data.disk.remaining_bytes) }}。低于保留线暂停写入。</p>
        </template>
        <p v-else class="notice warning">未能核实服务器数据盘，请确认挂载和监控权限。保留线 {{ number.format(data.disk.reserve_mib) }} MiB。</p>
      </section>
    </div>

    <section class="panel stack">
      <div class="panel-head">
        <h3>全店封存状态</h3>
        <span class="badge warning">暂缓清理 · 零删除</span>
      </div>
      <div class="stat-grid">
        <div class="stat">全店封存范围
          <strong>{{ number.format(data.archive.parents) }} 父体 / {{ number.format(data.archive.children) }} 子体</strong>
          <p>按 {{ data.archive.recorded_on }} 归档清单，统计日 {{ data.archive.counted_on }}</p>
        </div>
        <div class="stat">当前开放试点
          <strong>{{ number.format(data.roster.parents) }} 父体 / {{ number.format(data.roster.children) }} 子体</strong>
          <p>{{ data.store_id }} · 仅限批准的试点名单</p>
        </div>
      </div>
      <p class="notice">保留历史发布目录、旧 SQLite、端口 55471 的旧数据库及已封存的历史表。容量警戒仅用于判断采集条件。</p>
    </section>
    <MonitorJobs :jobs="data.jobs" schedule />
  </div>
</template>

<style scoped>
.gauges { display:grid; grid-template-columns:repeat(auto-fit,minmax(min(365px,100%), 1fr)); gap:16px }
.metrics { color:var(--secondary); font-size:13px }
.value { display:block; font-size:clamp(23px,2vw,29px); line-height:1.5; font-variant-numeric:tabular-nums }
.meter { height:9px; background:var(--line); border-radius:6px; position:relative }
.meter span { display:block; height:100%; border-radius:inherit; background:var(--brand); transform-origin:left; transition:transform var(--t-data) var(--ease-out) }
.meter.near span { background:var(--warning) }
.meter.blocked span { background:var(--danger) }
.meter i { position:absolute; top:-3px; bottom:-3px; width:2px; border-radius:2px; background:var(--danger) }
.stat p { margin-top:8px }
</style>
