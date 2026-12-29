<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, ref, useId, watch } from 'vue'
import { api, ApiError, can } from '../api'
import Icon from '../components/Icon.vue'
import StateFeedback from '../components/StateFeedback.vue'
import { useOps, type Entity } from './context'
import { entityAdName } from './adLabels'
import ThumbImage from './ThumbImage.vue'

const props = defineProps<{
  label: string
  kind: 'product'|'category'|'campaign'|'group'
  value?: string|null
  selectedId?: string
  params?: Record<string,string|number|undefined>
  disabled?: boolean
  placeholder?: string
}>()
const emit = defineEmits<{pick:[item: Entity|null]}>()
const ops = useOps()
const listId = useId()
const anchor = ref<HTMLButtonElement>()
const dropdown = ref<HTMLElement>()
const input = ref<HTMLInputElement>()
const open = ref(false)
const busy = ref(false)
const focus = ref(-1)
const keyword = ref('')
const items = ref<Entity[]>([])
const unavailable = ref('')
const restricted = ref(false)
const labels: Record<string,string> = {
  ENABLED:'投放中', PAUSED:'已暂停', ARCHIVED:'已归档', ACTIVE:'启用', DISABLED:'未启用',
  shower:'淋浴花洒', faucet:'面盆龙头', tub:'浴缸龙头', unclassified:'未分类',
}
const options = computed(() => {
  const query = new URLSearchParams()
  const params:Record<string,string|number|undefined> = { ...ops.range, ...props.params, kind:props.kind, q:keyword.value.trim() }
  if (props.kind==='category') delete params.category
  for (const [key,value] of Object.entries(params)) if (value != null && (value!=='' || key==='q')) query.set(key,String(value))
  return '/api/v2/entities?' + query
})
function display(value?:string|null) {
  if(!value)return ''
  if(props.kind==='campaign'||props.kind==='group'){
    return /^\d+$/.test(value.trim()) ? (props.kind==='campaign'?'广告活动 ':'广告组 ')+value : value
  }
  return Object.hasOwn(labels,value)?labels[value]:value
}
function caption(item:Entity) {
  return props.kind==='campaign'||props.kind==='group'
    ? entityAdName(item,props.kind) : display(item.label || item.name || item.id)
}
const imageAsin = (item: Entity) => item.asin || item.child_asin || item.parent_asin
let latest: AbortController | undefined
let timer:number
function cancel() {
  clearTimeout(timer)
  latest?.abort()
}
async function request() {
  cancel()
  const current = new AbortController()
  latest = current
  busy.value = true
  unavailable.value = ''
  focus.value = -1
  items.value = []
  try {
    const data = await api<{release_id:number;items:Entity[]}>(options.value,{signal:current.signal})
    if (current.signal.aborted) return
    if (data.release_id !== ops.range.release_id) throw new Error('数据已更新，请刷新工作台。')
    items.value = data.items.slice(0,20)
  } catch(e) {
    if (!current.signal.aborted) {
      restricted.value=e instanceof ApiError && e.status===403
      unavailable.value=e instanceof Error ? e.message : '暂时无法获取列表。'
    }
  } finally { if (!current.signal.aborted) busy.value=false }
}
function close(restore=false) {
  open.value=false
  cancel()
  if (dropdown.value?.matches(':popover-open')) dropdown.value.hidePopover()
  keyword.value=''
  document.removeEventListener('pointerdown',outside,true)
  document.removeEventListener('focusin',outside,true)
  window.removeEventListener('resize',reposition)
  window.removeEventListener('scroll',reposition,true)
  if (restore) anchor.value?.focus()
}
function outside(e:Event) {
  const target=e.target as Node
  if (!dropdown.value?.contains(target) && !anchor.value?.contains(target)) close()
}
function reposition() {
  const box=anchor.value?.getBoundingClientRect()
  if (!box || !dropdown.value) return
  const width=Math.min(390,window.innerWidth-24)
  const above=window.innerHeight-box.bottom<355 && box.top>window.innerHeight-box.bottom
  Object.assign(dropdown.value.style,{
    transformOrigin:above?'bottom left':'top left',
    width:width+'px',
    left:Math.max(12,Math.min(box.left,window.innerWidth-width-12))+'px',
    top:above?'auto':box.bottom+6+'px',
    bottom:above?window.innerHeight-box.top+6+'px':'auto',
    maxHeight:Math.max(140,(above?box.top:window.innerHeight-box.bottom)-18)+'px',
  })
}
async function toggle() {
  if (open.value) { close();return }
  open.value=true
  void request()
  await nextTick()
  if (!open.value) return
  reposition()
  dropdown.value?.showPopover?.()
  input.value?.focus()
  document.addEventListener('pointerdown',outside,true)
  document.addEventListener('focusin',outside,true)
  window.addEventListener('resize',reposition)
  window.addEventListener('scroll',reposition,true)
}
function choose(item:Entity|null) {
  if(item?.has_activity===false)return
  close(true)
  emit('pick',item)
}
function escape(event:KeyboardEvent){
  if(!open.value)return
  event.stopPropagation()
  event.preventDefault()
  close(true)
}
function step(delta:number) {
  focus.value=Math.max(-1,Math.min(focus.value+delta,items.value.length-1))
  document.getElementById(listId+'-'+focus.value)?.scrollIntoView({block:'nearest'})
}
function commit() {
  if (focus.value>=0) choose(items.value[focus.value])
  else if (!keyword.value.trim()) choose(null)
  else if (items.value.length===1) choose(items.value[0])
}
watch(options,() => {
  cancel()
  if (!open.value) return
  busy.value=true
  items.value=[]
  focus.value=-1
  timer=window.setTimeout(request,250)
})
watch(()=>[ops.range.start_date,ops.range.end_date,props.disabled],()=>close())
onBeforeUnmount(()=>close())
</script>

<template>
  <div class="picker" @keydown.esc="escape">
    <button ref="anchor" type="button" class="trigger" :class="{active:!!value}" aria-haspopup="listbox"
      :aria-controls="listId" :aria-expanded="open" :disabled="disabled" @click="toggle" @keydown.down.prevent="!open && toggle()">
      <small>{{ label }}</small><strong :title="display(value)">{{ display(value) || '全部' }}</strong><Icon class="caret" name="down" :size="13"/>
    </button>
    <div ref="dropdown" popover="manual" class="options">
      <input ref="input" role="combobox" :aria-controls="listId" :aria-expanded="true" :aria-label="'搜索'+label"
        :aria-activedescendant="listId+'-'+focus" aria-autocomplete="list" maxlength="120"
        type="search" v-model="keyword" :placeholder="placeholder || '输入编号、名称或关键词'" autocomplete="off"
        @keydown.down.prevent="step(1)" @keydown.up.prevent="step(-1)" @keydown.enter.prevent="commit" />
      <div :id="listId" role="listbox" :aria-label="label" class="list">
        <button :id="listId+'--1'" type="button" role="option" :aria-selected="!value" class="choice" :class="{focus:focus===-1}" @click="choose(null)">全部{{ label }}</button>
        <StateFeedback v-if="busy" state="loading" />
        <StateFeedback v-else-if="unavailable" :state="restricted?'forbidden':'error'" :message="unavailable" @retry="request" />
        <div v-else-if="!items.length" class="none">暂无匹配项<button class="btn ghost sm" @click="keyword=''">重置搜索</button></div>
        <button type="button" v-for="(item,index) in items" :key="item.id" :id="listId+'-'+index"
          role="option" :disabled="item.has_activity===false" :aria-selected="item.id===(selectedId||value)" class="choice" :class="{focus:index===focus}" @click="choose(item)">
          <ThumbImage v-if="can('matrix:read') && imageAsin(item)" :asin="imageAsin(item) || ''" :size="44" width="32" height="32" />
          <span class="caption"><strong>{{ caption(item) }}</strong>
            <small v-if="item.has_activity===false">仅配置 · 期间无表现记录</small>
            <small class="mono" v-if="kind!=='category' && caption(item)!==item.id">{{item.id}}</small>
          </span>
          <span v-if="item.status" class="badge" :class="{warning:item.status==='PAUSED'}"
            :title="item.observed_day ? '配置核准于 '+item.observed_day : undefined">{{ labels[item.status] || '状态待核' }}</span>
          <span v-if="item.spend!=null" class="cost">{{ Number(item.spend).toLocaleString('en-US',{style:'currency',currency:'USD'}) }}</span>
        </button>
      </div>
      <small v-if="items.length===20" class="hint">已显示前 20 项，输入更具体的关键词可缩小范围。</small>
    </div>
  </div>
</template>

<style scoped>
.picker{min-width:0;display:inline-flex}
.trigger{padding:5px 10px;gap:7px;max-width:min(100%,250px);min-height:32px}
.trigger small{color:var(--muted);white-space:nowrap}
.trigger strong{font-weight:600;font-size:12px;overflow:hidden;white-space:nowrap;text-overflow:ellipsis}
.trigger.active,.trigger[aria-expanded=true]{background:var(--tint);color:var(--accent);border-color:var(--aqua)}
.options{position:fixed;inset:auto;margin:0;z-index:100;width:380px;max-width:96vw;padding:9px;border:1px solid var(--line);border-radius:12px;background:var(--surface);color:var(--text);box-shadow:var(--pop);overflow:auto}
.options input{width:100%}
.list{margin-top:6px;max-height:min(340px,48vh);overflow:auto;overscroll-behavior:contain}
.choice{width:100%;justify-content:flex-start;gap:8px;text-align:left;border:0;padding:8px 9px;background:transparent}
.choice[aria-selected=true],.choice.focus,.choice:hover:enabled{background:var(--tint);color:var(--accent)}
.caption{display:grid;flex:1;min-width:0;gap:3px}
.caption strong{font-size:12px;line-height:1.5;overflow-wrap:anywhere;white-space:normal;display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical;overflow:hidden}
.caption small,.hint,.none{font-size:11px;color:var(--muted)}
.none{padding:12px;text-align:center}.hint{display:block;padding:8px 8px 0}
.choice img{border-radius:6px;object-fit:contain;border:1px solid var(--line)}
.cost{color:var(--info);font-size:12px;font-variant-numeric:tabular-nums}
</style>
