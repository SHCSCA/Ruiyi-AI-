import { computed, onScopeDispose, ref, shallowRef, watch } from 'vue'
import { ApiError, can } from '../api'
import { holdPublication, useOps } from '../ops/context'
import { readPublished, versionOnly } from '../ops/publishedRead'
import {toast} from '../motion'
import type { Report } from './metrics'
import './reports.css'

type Params = Record<string, string | number | undefined | null>
function encode(values: Params) {
  const q = new URLSearchParams()
  for (const k of Object.keys(values).sort()) {
    const v = values[k]
    if (v != null && v !== '') q.set(k, String(v))
  }
  return q.toString()
}

/** A page or export can only reuse the exact successful request and its server-side digest. */
export function useReport<T extends Report<unknown>>(
  path: string, options: () => Params, title: string, editing: () => boolean = () => false,
) {
  const ops = useOps()
  const prefix = '/api/v2/' + path
  const pageable = path !== 'overview/trend'
  const pageSize = ref(20)
  const latest = shallowRef<T>()
  const applied = ref('')
  const busy = ref(false)
  const exporting = ref(false)
  holdPublication(()=>editing()||exporting.value)
  const issue = ref('')
  const denied = ref(false)
  const stale = ref(false)
  const exportIssue = ref('')
  const query = computed(() => encode({ ...ops.range, ...options(), page_size: pageable ? pageSize.value : undefined }))
  const dirty = computed(() => editing() || query.value !== applied.value)
  const disabled = computed(() => dirty.value || busy.value || exporting.value || !latest.value?.query_id || stale.value)
  let reader: AbortController | undefined
  let writer: AbortController | undefined
  let timer: number | undefined
  function cancel() {
    window.clearTimeout(timer)
    reader?.abort()
    writer?.abort()
    reader = writer = undefined
    busy.value = exporting.value = false
  }
  function url(snapshot: string, page: number, pin?: string, csv = false) {
    const params = new URLSearchParams(snapshot)
    if (pageable) params.set('page', String(page))
    if (pin) params.set('query_id', pin)
    if (csv) params.set('export', 'csv')
    return prefix + '?' + params
  }
  async function load(page = 1, paging = false) {
    if (editing() || (paging && disabled.value)) return
    const pin = paging ? latest.value?.query_id : undefined
    const snapshot = query.value
    if(pageable && !paging && latest.value && versionOnly(url(snapshot,1),url(applied.value,1))) {
      page=latest.value.page
    }
    cancel()
    busy.value = true
    exportIssue.value = issue.value = ''
    denied.value = stale.value = false
    const task = reader = new AbortController()
    try {
      const data = await readPublished<T>(url(snapshot,page,pin),task.signal)
      if (reader !== task || snapshot !== query.value) return
      latest.value = data
      applied.value = snapshot
    } catch (error) {
      if (task.signal.aborted) return
      latest.value = undefined
      denied.value = error instanceof ApiError && error.status === 403
      stale.value = error instanceof ApiError && error.status === 409
      issue.value = error instanceof Error ? error.message : '请稍后重试。'
    } finally {
      if (reader === task) busy.value = false
    }
  }
  async function refresh() {
    if (!stale.value) return load()
    try { await ops.refresh(); await load() }
    catch { issue.value = '无法获取最新数据，请稍后重试。' }
  }
  async function download() {
    const data = latest.value
    if (disabled.value || !data || !can('export:csv')) return
    const task = writer = new AbortController()
    const timeout = window.setTimeout(() => task.abort(), 120000)
    exporting.value = true
    exportIssue.value = ''
    try {
      const r = await fetch(url(applied.value, data.page, data.query_id, true), {
        signal:task.signal, mode:'same-origin', credentials:'same-origin', redirect:'error', cache:'no-store',
      })
      if (r.status === 401) { location.replace('/login'); return }
      if (r.status === 409) { stale.value = true; throw new Error('数据已变化，请刷新后再导出。') }
      if (r.status === 403) throw new Error('没有此范围的导出权限。')
      if (!r.ok || !r.headers.get('content-type')?.includes('text/csv')) throw new Error('导出未完成，请稍后重试。')
      const content = await r.blob()
      if (writer !== task || dirty.value || data !== latest.value || task.signal.aborted) return
      const a = document.createElement('a')
      a.href = URL.createObjectURL(content)
      a.download = [title, data.start_date, data.end_date].join('-') + '.csv'
      a.click()
      toast(title+'已导出')
      window.setTimeout(() => URL.revokeObjectURL(a.href), 5000)
    } catch (e) {
      if (writer === task) exportIssue.value = task.signal.aborted ? '导出超时，请稍后重试。'
        : e instanceof Error && !(e instanceof TypeError) ? e.message : '下载未完成，请检查连接。'
    } finally {
      window.clearTimeout(timeout)
      if (writer === task) exporting.value = false
    }
  }
  function schedule() {
    cancel()
    if (!editing()) timer = window.setTimeout(() => { void load() }, 280)
  }
  watch(query, schedule, { flush: 'sync' })
  watch(editing, active => {
    if (active) cancel()
    else if (dirty.value || !latest.value) schedule()
  }, {flush:'sync'})
  onScopeDispose(cancel)
  void load()
  return { data: latest, busy, issue, denied, stale, dirty, disabled, pageSize,
    exporting, exportIssue, download, load, refresh, page: (n:number) => load(n,true) }
}
