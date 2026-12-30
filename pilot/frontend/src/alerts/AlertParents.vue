<script setup lang="ts">
import { ref,shallowRef,watch,nextTick,onBeforeUnmount } from 'vue'
import { api } from '../api'
import Icon from '../components/Icon.vue'
import { endpoint,type AlertParent } from './model'
import { categories } from '../products/metrics'
import AlertProduct from './AlertProduct.vue'

const props=defineProps<{selected:string[];multiple?:boolean}>()
const emit=defineEmits<{pick:[ids:string[]]}>()
const button=ref<HTMLButtonElement>()
const search=ref<HTMLInputElement>()
const root=ref<HTMLElement>()
const expanded=ref(!!props.multiple)
const term=ref('')
const category=ref('')
const page=ref(1)
const problem=ref(false)
const retry=ref(0)
const options=shallowRef<{items:AlertParent[];total:number}>()
watch([term,category],()=>{page.value=1},{flush:'sync'})
watch([expanded,term,page,category,retry],([visible,q,n,cat],old,cleanup)=>{
  options.value=undefined
  problem.value=false
  if(!visible)return
  const request=new AbortController()
  const delay=old?.[1]!==q&&q?250:0
  const timer=window.setTimeout(async()=>{
    try{
      const args=new URLSearchParams({q:q.trim(),page:String(n),page_size:'20'})
      if(cat)args.set('category',cat)
      const value=await api<{items:AlertParent[];total:number}>(endpoint+'parents?'+args,{signal:request.signal})
      if(!request.signal.aborted)options.value=value
    }catch{if(!request.signal.aborted)problem.value=true}
  },delay)
  cleanup(()=>{clearTimeout(timer);request.abort()})
},{immediate:true})
function close(restore=false){
  if(props.multiple)return
  expanded.value=false
  document.removeEventListener('pointerdown',outside,true)
  document.removeEventListener('focusin',outside,true)
  if(restore)button.value?.focus()
}
function outside(e:Event){
  if(!root.value?.contains(e.target as Node))close()
}
function escape(event:KeyboardEvent){
  if(props.multiple)return
  event.stopPropagation()
  close(true)
}
async function toggle(){
  if(expanded.value){close(true);return}
  term.value=''
  category.value=''
  page.value=1
  expanded.value=true
  await nextTick()
  if(!expanded.value)return
  search.value?.focus()
  document.addEventListener('pointerdown',outside,true)
  document.addEventListener('focusin',outside,true)
}
function select(id:string){
  if(!id)emit('pick',[])
  else if(!props.multiple)emit('pick',[id])
  else emit('pick',props.selected.includes(id)?props.selected.filter(v=>v!==id):[...props.selected,id])
  close(true)
}
onBeforeUnmount(()=>close())
</script>
<template>
  <div ref="root" class="parents">
    <button v-if="!multiple" ref="button" type="button" class="btn sm" data-parent-toggle :aria-expanded="expanded" @click="toggle">
      产品　{{selected[0]||'全部负责产品'}}<Icon name="down" class="caret" :size="13"/>
    </button>
    <Transition name="anchor">
      <div v-if="expanded" class="options" :class="{popup:!multiple}" @keydown.esc="escape">
        <div class="toolbar filters">
          <input ref="search" type="search" aria-label="检索负责产品" placeholder="输入 ASIN 或品名搜索" maxlength="160"
                 v-model="term" @keydown.enter.prevent>
          <select v-model="category" aria-label="筛选负责产品品类">
            <option value="">全部品类</option>
            <option v-for="(label,code) in categories" :key="code" :value="code">{{label}}</option>
          </select>
        </div>
        <div class="line">
          <button type="button" class="btn sm ghost" :aria-pressed="!selected.length" @click="select('')">全部负责产品</button>
          <span class="muted" v-if="multiple&&selected.length">已选 {{selected.length}} 款</span>
        </div>
        <div v-if="multiple&&selected.length" class="picked">
          <button v-for="id in selected.slice(0,12)" :key="id" class="btn sm mono" type="button" @click="select(id)">{{id}} ×</button>
          <small v-if="selected.length>12">另有 {{selected.length-12}} 款，搜索可移除</small>
        </div>
        <button v-if="problem" class="btn sm" type="button" @click="retry++">暂时无法加载，点击重试</button>
        <p class="muted" v-else-if="!options" role="status">正在查找产品…</p>
        <p class="muted" v-else-if="!options.items.length">没有匹配的负责产品</p>
        <div class="list" v-else>
          <button type="button" class="entry" v-for="row in options.items" :key="row.asin"
                  :aria-pressed="selected.includes(row.asin)" @click="select(row.asin)">
            <AlertProduct :asin="row.asin" :item="row"/>
            <span v-if="selected.includes(row.asin)" class="badge success">已选</span>
          </button>
        </div>
        <div class="line" v-if="options&&options.total>20">
          <button type="button" class="btn sm" :disabled="page<=1" @click="page--">上一页</button>
          <small>{{page}} / {{Math.ceil(options.total/20)}}</small>
          <button type="button" class="btn sm" :disabled="page*20>=options.total" @click="page++">下一页</button>
        </div>
      </div>
    </Transition>
  </div>
</template>
<style scoped>
.parents{position:relative;min-width:0}
.options{padding:9px;border:1px solid var(--line);border-radius:10px;background:var(--surface)}
.popup{position:absolute;top:calc(100% + 6px);left:0;width:min(448px,calc(100vw - 76px));z-index:11;box-shadow:var(--pop);
 max-height:70dvh;overflow-y:auto;overscroll-behavior:contain}
.filters input{flex:1 1 155px;min-width:0}
.filters select{font-size:12px;min-width:0}
.list{max-height:min(310px,36dvh);overflow:auto;overscroll-behavior:contain;border:1px solid var(--line);border-radius:8px}
.entry{min-width:0;text-align:left;gap:6px;width:100%;border:0;border-bottom:1px solid var(--line);
  border-radius:0;padding:9px 10px;white-space:normal}
.entry:last-child{border-bottom:0}
.entry:focus-visible{outline-offset:-3px}
.entry>.badge{flex:none}
[aria-pressed=true]{background:var(--tint);color:var(--accent)}
.line{display:flex;justify-content:space-between;align-items:center;gap:6px;margin:7px 0}
.picked{display:flex;gap:5px;flex-wrap:wrap;max-height:82px;overflow:auto;margin-bottom:7px}
</style>
