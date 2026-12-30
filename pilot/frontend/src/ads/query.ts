import { computed, onScopeDispose, ref, shallowRef, watch, type ComputedRef } from 'vue'
import { api, ApiError, can } from '../api'
import { toast } from '../motion'
import { holdPublication } from '../ops/context'
import { readPublished, versionOnly } from '../ops/publishedRead'
import type { Page, TermDayStatus } from './model'

type Parameters = Record<string,string|number|null|undefined>
export function endpoint(path:string, parameters:Parameters) {
  if (!path) return ''
  const query = new URLSearchParams()
  for (const [k,value] of Object.entries(parameters)) {
    if (value!=null && value!=='') query.set(k,String(value))
  }
  return '/api/v2/ads/'+path+'?'+query
}
export function useRead<T extends {release_id:number;query_id?:string}>(
  source: ComputedRef<string>, delay=180, awaitingGroup?: ComputedRef<boolean>,
) {
  const data = shallowRef<T>()
  const busy = ref(false)
  const issue = ref('')
  const denied = ref(false)
  const completed = ref('')
  const current = computed(() => !!data.value && !!source.value && completed.value===source.value && !busy.value)
  let task:AbortController | undefined
  let timer:number
  function cancel(keep=false) {
    task?.abort()
    clearTimeout(timer)
    completed.value=''
    if(!keep)data.value=undefined
    issue.value=''
    busy.value=false
    denied.value=false
  }
  async function load() {
    const url=source.value
    cancel(!!url || !!awaitingGroup?.value)
    if (!url) return
    const request = new AbortController()
    task=request
    busy.value=true
    try {
      const value = await readPublished<T>(url,request.signal)
      if (request.signal.aborted || url!==source.value) return
      data.value=value
      completed.value=url
    } catch(e) {
      if (request.signal.aborted || url!==source.value) return
      data.value=undefined
      issue.value=e instanceof Error ? e.message : '暂无查询结果。'
      denied.value=e instanceof ApiError && e.status===403
    } finally { if (!request.signal.aborted) busy.value=false }
  }
  watch(()=>[source.value,awaitingGroup?.value] as const,([url,pending],old)=>{
    cancel(!!url || !!pending)
    if (!url) return
    busy.value=true
    if (old?.[0] && delay>0) timer=window.setTimeout(load,delay)
    else void load()
  },{immediate:true})
  onScopeDispose(()=>cancel())
  return {data,busy,issue,denied,current,load}
}

export function useRows<T>(path:ComputedRef<string>, params:ComputedRef<Parameters>, initialSize=20,
                           awaitingGroup?:ComputedRef<boolean>) {
  const page = ref(1)
  const size = ref(initialSize)
  const base = computed(()=>endpoint(path.value,params.value))
  const queryKey=ref('')
  let previousBase=base.value
  watch([base,size] as const,([url,limit],[,oldLimit])=>{
    queryKey.value=''
    if(!url && awaitingGroup?.value)return
    if(limit!==oldLimit || !versionOnly(url,previousBase))page.value=1
    previousBase=url
  },{flush:'sync'})
  const source=computed(()=>{
    if (!base.value) return ''
    const url = new URL(base.value,location.origin)
    url.searchParams.set('page',String(page.value))
    url.searchParams.set('page_size',String(size.value))
    if (queryKey.value) url.searchParams.set('query_id',queryKey.value)
    return url.pathname+url.search
  })
  const read=useRead<Page<T>>(source,180,awaitingGroup)
  const downloading=ref(false)
  holdPublication(()=>downloading.value)
  const resyncing=ref(false)
  const error=ref('')
  const exporting=computed(()=>can('export:csv') && !!read.data.value?.query_id && !!read.data.value?.items.length &&
      read.current.value && !downloading.value && !resyncing.value)
  let download:AbortController | undefined
  let sync:AbortController | undefined
  function stop() {
    download?.abort()
    download=undefined
    downloading.value=false
    error.value=''
  }
  function go(n:number,limit:number) {
    if (!read.current.value || !read.data.value?.query_id) return
    selectAfterLocate(n,limit,read.data.value?.query_id)
  }
  function selectAfterLocate(n:number,limit:number,pin?:string) {
    size.value=limit
    queryKey.value=pin||''
    page.value=n
  }
  async function save(filename:string, selection?:{dayStatus:TermDayStatus; matches:(page:Page<T>)=>boolean}) {
    if (!exporting.value) return
    const request = new AbortController()
    const pinned = new URL(base.value,location.origin)
    if (read.data.value?.query_id) pinned.searchParams.set('query_id',read.data.value.query_id)
    for (const k of ['locate_campaign','locate_group']) pinned.searchParams.delete(k)
    stop()
    download=request
    downloading.value=true
    const timeout=window.setTimeout(()=>request.abort(),120000)
    try {
      if (selection) {
        // Local filters are instant. A narrower download must first acquire its own server cursor.
        pinned.searchParams.delete('query_id')
        pinned.searchParams.set('day_status',selection.dayStatus)
        const check=new URL(pinned)
        check.searchParams.set('page','1')
        check.searchParams.set('page_size',String(size.value))
        const page=await readPublished<Page<T>>(check.href,request.signal)
        if (request.signal.aborted || !read.current.value) return
        if (!page.query_id || !selection.matches(page)) throw new Error('日期或数据已变化，请重新查询后导出。')
        pinned.searchParams.set('query_id',page.query_id)
      }
      pinned.searchParams.set('export','csv')
      const res=await fetch(pinned, {signal:request.signal,credentials:'same-origin',mode:'same-origin',cache:'no-store',redirect:'error'})
      if (res.status===401) {
        location.replace('/login')
        return
      }
      if (!res.ok || !res.headers.get('content-type')?.includes('text/csv')) {
        throw new Error(res.status===403?'当前账号无导出权限。':res.status===409?'数据已变化，请重新查询后导出。':'导出暂时不可用，请稍后重试。')
      }
      const csv=await res.blob()
      if (request.signal.aborted || !read.current.value) return
      const a=document.createElement('a')
      a.href=URL.createObjectURL(csv)
      a.download=filename+'-'+pinned.searchParams.get('start_date')+'-'+pinned.searchParams.get('end_date')+'.csv'
      a.click()
      toast('已导出'+filename)
      window.setTimeout(()=>URL.revokeObjectURL(a.href),1000)
    } catch(e) {
      if (request===download) error.value=request.signal.aborted?'导出超时，请重试。':e instanceof Error?e.message:'导出失败。'
    } finally {
      clearTimeout(timeout)
      if (request===download) downloading.value=false
    }
  }
  watch(source,stop,{flush:'sync'})
  onScopeDispose(stop)
  function stopSync() {
    sync?.abort()
    sync=undefined
    resyncing.value=false
  }
  watch(source,stopSync,{flush:'sync'})
  onScopeDispose(stopSync)
  function reload() {
    if (queryKey.value || page.value!==1) {
      queryKey.value=''
      page.value=1
    } else void read.load()
  }
  // Preference writes invalidate the cursor. Re-pin from page one without
  // showing that page to somebody who was editing a later one.
  async function resync(){
    if(!read.current.value)return
    if(page.value===1){reload();return}
    stopSync()
    const request=new AbortController()
    sync=request
    resyncing.value=true
    const url=new URL(base.value,location.origin)
    url.searchParams.set('page','1')
    url.searchParams.set('page_size',String(size.value))
    try{
      const first=await api<Page<T>>(url.pathname+url.search,{signal:request.signal})
      if(request.signal.aborted)return
      if(!first.query_id||String(first.release_id)!==url.searchParams.get('release_id')){
        reload();return
      }
      if(first.query_id===queryKey.value){void read.load();return}
      selectAfterLocate(Math.max(1,Math.min(page.value,Math.ceil(first.total/size.value))),size.value,first.query_id)
    }catch{
      if(!request.signal.aborted)reload()
    }finally{
      if(sync===request)stopSync()
    }
  }
  return {...read,load:reload,source,size,go,selectAfterLocate,save,exporting,downloading,error,stopDownload:stop,resync,resyncing}
}
