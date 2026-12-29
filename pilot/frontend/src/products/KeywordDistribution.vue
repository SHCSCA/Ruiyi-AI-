<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, shallowRef } from 'vue'
import { api, ApiError, can } from '../api'
import Icon from '../components/Icon.vue'
import { toast } from '../motion'
import { useEditGuard } from './useEditGuard'
import { batchStatus, parentPath, type Batch, type Family, type Target } from './keywordData'
import UnsavedPrompt from './UnsavedPrompt.vue'

const props=defineProps<{data:Family;initial:string}>()
const emit=defineEmits<{close:[];saved:[]}>()
const snapshot=props.data
const panel=ref<HTMLDialogElement>()
const chosen=ref<string[]>([])
const selected=ref<string[]>(props.initial?[props.initial]:[])
const input=ref('')
const search=ref('')
const saving=ref(false)
const stale=ref(false)
const problem=ref('')
const results=shallowRef<Batch>()
const controller=new AbortController()
const offered=computed(()=>[...new Set([...snapshot.items.map(k=>k.term),...selected.value])])
const filtered=computed(()=>{
  const query=search.value.trim().toLowerCase()
  return snapshot.children.filter(v=>!query||[v.finish,v.child_asin,v.title].some(s=>s?.toLowerCase().includes(query)))
})
const picked=computed(()=>snapshot.children.filter(v=>chosen.value.includes(v.child_asin)))
const canDo=computed(()=>!!selected.value.length&&picked.value.some(t=>added(t)>0&&!over(t)))
const allOn=computed(()=>filtered.value.length>0&&filtered.value.every(t=>chosen.value.includes(t.child_asin)))
const {asking,guard,keep,discard}=useEditGuard(()=>!results.value&&!!(
  chosen.value.length||input.value.trim()||selected.value.join(',')!==props.initial),()=>saving.value)
onMounted(()=>panel.value?.showModal())
onBeforeUnmount(()=>controller.abort())

function added(child:Target){return selected.value.filter(k=>!child.keywords.includes(k)).length}
function over(child:Target){return child.keywords.length+added(child)>5}
function close(){guard(()=>panel.value?.close())}
function all(){
  const next=new Set(chosen.value)
  for(const item of filtered.value){
    if(allOn.value)next.delete(item.child_asin)
    else next.add(item.child_asin)
  }
  chosen.value=[...next]
}
function add(){
  const term=input.value.trim().toLowerCase()
  if(!term||term.length>160||selected.value.includes(term)){
    problem.value='请填写一个尚未选中的词。'
    return
  }
  if(selected.value.length>=5){problem.value='每款最多监控 5 个词。';return}
  selected.value.push(term)
  input.value=problem.value=''
}
async function distribute(){
  if(!canDo.value||stale.value||saving.value||results.value||!can('keywords:write'))return
  if(input.value.trim()){problem.value='请先添加输入框内的词，或清空输入框。';return}
  saving.value=true
  problem.value=''
  try{
    const result=await api<Batch>(parentPath(snapshot.parent_asin)+'/core-keywords/distribute',{
      method:'POST',signal:controller.signal,
      body:JSON.stringify({release_id:snapshot.release_id,keywords:selected.value,
        children:picked.value.map(({child_asin,revision})=>({child_asin,revision}))}),
    })
    if(controller.signal.aborted)return
    results.value=result
    const count=result.items.filter(v=>v.status==='saved').length
    toast(count?'已更新 '+count+' 款子体的核心词':'没有子体发生变化')
    emit('saved')
  }catch(e){
    stale.value=e instanceof ApiError&&e.status===409
    problem.value=e instanceof Error?e.message:'未能分发，请核对后再试。'
  }finally{saving.value=false}
}
</script>

<template>
  <dialog ref="panel" class="keyword-sheet distribute" aria-labelledby="distribution-title"
          @cancel.prevent="close" @close="emit('close')">
    <header class="toolbar">
      <h2 id="distribution-title">批量分发核心词</h2>
      <span class="muted mono">{{snapshot.parent_asin}}</span>
      <button class="btn ghost sm closing" :disabled="saving" aria-label="关闭" @click="close"><Icon name="x"/></button>
    </header>
    <div class="stack sheet-body">
      <template v-if="results">
        <h3>分发结果</h3>
        <div v-for="row in results.items" :key="row.child_asin" class="section-head outcome">
          <span class="mono">{{row.child_asin}}</span>
          <span class="badge" :class="{success:row.status==='saved',warning:row.status==='full'||row.status==='conflict'}">
            {{batchStatus[row.status]}}
          </span>
        </div>
      </template>
      <template v-else>
        <fieldset :disabled="saving||asking">
          <legend>选择关键词 · {{selected.length}} / 5</legend>
          <div v-if="offered.length" class="toolbar terms">
            <label v-for="term in offered" :key="term">
              <input type="checkbox" v-model="selected" :value="term"
                     :disabled="selected.length>=5&&!selected.includes(term)"/>{{term}}
            </label>
          </div>
          <form class="toolbar" @submit.prevent="add">
            <input v-model="input" maxlength="160" placeholder="也可输入新词" aria-label="新关键词"/>
            <button :disabled="selected.length>=5||!input.trim()">添加</button>
          </form>
        </fieldset>
        <fieldset :disabled="saving||asking">
          <legend>选择子体 · 已选 {{chosen.length}} / {{snapshot.children.length}}</legend>
          <div class="toolbar">
            <button class="btn ghost sm" @click="all" :disabled="!filtered.length">
              {{allOn?'取消全选':'全选'}}{{search?'匹配项':''}}
            </button>
            <input v-if="snapshot.children.length>8" type="search" v-model="search" placeholder="搜索款式或 ASIN" aria-label="搜索子体"/>
          </div>
          <p class="muted">只追加未监控的关键词。每款最多 5 个词，超出时保留该款原有设置。</p>
          <div class="members">
            <label v-for="item in filtered" :key="item.child_asin">
              <input type="checkbox" :value="item.child_asin" v-model="chosen"/>
              <span>{{item.finish||'子体'}} · {{item.child_asin}}</span>
              <small v-if="selected.length&&over(item)" class="badge warning">剩余 {{5-item.keywords.length}} 个位置，无法全部添加</small>
              <small v-else-if="selected.length&&!added(item)" class="muted">已监控</small>
              <small v-else class="muted">{{item.keywords.length}} / 5 {{added(item)?' · 新增 '+added(item):''}}</small>
            </label>
            <p class="muted" v-if="!filtered.length">未找到匹配的子体。</p>
          </div>
        </fieldset>
        <div v-if="problem" role="alert" class="notice warning">{{problem}}</div>
      </template>
    </div>
    <footer class="toolbar">
      <UnsavedPrompt v-if="asking" @keep="keep" @discard="discard"/>
      <button v-else-if="results" class="btn primary closing" @click="close">完成</button>
      <template v-else>
        <button class="closing" @click="close" :disabled="saving">取消</button>
        <button class="btn primary" data-distribute :disabled="!canDo||saving||stale" @click="distribute">
          {{saving?'正在分发…':'分发至选定子体'}}
        </button>
      </template>
    </footer>
  </dialog>
</template>
<style scoped>
.distribute{width:min(650px,96vw)}
fieldset{padding:0;margin:0;border:0;min-width:0}
legend{font-size:14px;color:var(--text);font-weight:650;padding:0;margin-bottom:9px}
label{display:flex;gap:6px;align-items:center;cursor:pointer;overflow-wrap:anywhere}
label:has(:checked){border-color:var(--aqua);color:var(--accent);background:var(--tint)}
label:has(:disabled){cursor:default}
.terms{margin-bottom:10px;max-height:140px;overflow:auto}
.terms label{border:1px solid var(--line);border-radius:8px;padding:5px 9px}
.members{display:grid;gap:6px;margin-top:9px;max-height:36vh;overflow:auto}
.members label{border:1px solid var(--line);border-radius:7px;padding:8px;flex-wrap:wrap}
.members small{margin-left:auto}
input:not([type=checkbox]){flex:1}
fieldset p{margin-top:6px}
.outcome{display:flex;gap:10px;flex-wrap:wrap;justify-content:space-between}
</style>
