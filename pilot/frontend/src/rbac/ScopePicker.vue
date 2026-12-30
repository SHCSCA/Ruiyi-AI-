<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { path, read, scopes, category, type Catalog, type Scope, type Mode } from './model'
import { can } from '../api'
import ThumbImage from '../ops/ThumbImage.vue'
import SegmentedControl from '../components/SegmentedControl.vue'
import Pager from './Pager.vue'

const props=defineProps<{admin:boolean}>()
const selection=defineModel<Scope>({required:true})
const query=ref('')
const page=ref(1)
const mode=computed(()=>selection.value.scope_mode)
const chosen=computed({
  get:()=>selection.value.scope_keys,
  set:(keys:string[])=>{selection.value={scope_mode:mode.value,scope_keys:keys}},
})
const drafts:Record<Mode,string[]>={ALL_PILOT:[],CATEGORY:[],CUSTOM_ASIN:[]}
function select(next:Mode) {
  if(mode.value===next)return
  drafts[mode.value]=chosen.value
  selection.value={scope_mode:next,scope_keys:drafts[next]}
}
let previousMode:Mode='CUSTOM_ASIN'
watch(()=>props.admin,(admin,wasAdmin)=>{
  if(admin){
    if(!wasAdmin&&mode.value!=='ALL_PILOT')previousMode=mode.value
    select('ALL_PILOT')
  }else if(wasAdmin)select(previousMode)
},{immediate:true,flush:'sync'})
const filter=ref('')
const picked=ref('all')
const categories=ref<Catalog['categories']>([])
const missing=ref(new Set<string>())
const cleared=ref<string[]>([])
const hints:Record<Mode,string>={
  ALL_PILOT:'管理层或全店权限组',CATEGORY:'品类新增产品自动纳入',CUSTOM_ASIN:'勾选该运营负责的父体',
}
watch([query,filter,picked],()=>{page.value=1},{flush:'sync'})
watch(mode,()=>{cleared.value=[]})
const {data,loading,problem,reload,denied}=read<Catalog>(()=>{
  if(mode.value==='ALL_PILOT')return ''
  const search=mode.value==='CUSTOM_ASIN'
  return path('/parents',{q:search?query.value.trim():'',page:search?page.value:1,page_size:search?20:1,
    category:search?filter.value:undefined,
    selected:search&&picked.value==='picked'?chosen.value.join('.')||'-':undefined})
},250)
watch(data,value=>{
  if(!value)return
  categories.value=value.categories
  if(mode.value==='CUSTOM_ASIN')page.value=Math.min(page.value,Math.max(1,Math.ceil(value.total/value.page_size)))
})
const selected=computed(()=>new Set(chosen.value))
const allVisible=computed(()=>data.value?.items.every(item=>selected.value.has(item.parent_asin)))
function pickPage(){
  const ids=data.value?.items.map(item=>item.parent_asin)??[]
  chosen.value=[...new Set([...chosen.value,...ids])]
}
function clear(){
  cleared.value=chosen.value
  chosen.value=[]
}
</script>
<template>
  <fieldset>
    <legend>可见产品范围 · 同时用于业务报表与异常预警</legend>
    <div class="modes">
      <button v-for="(label,id) in scopes" :key="id" type="button" :data-mode="id" :aria-pressed="id===mode"
              :disabled="admin&&id!=='ALL_PILOT'" @click="select(id)">
        <strong>{{label}}</strong><span>{{hints[id]}}</span>
      </button>
    </div>
    <p v-if="mode==='ALL_PILOT'" class="notice scope-note">
      {{admin?'超级管理员固定为全部产品。':''}}包含当前及后续纳入授权的所有父体及其子体。
    </p>
    <div v-else class="scope-note group">
      <div v-if="mode==='CUSTOM_ASIN'" class="toolbar tools">
        <input type="search" v-model="query" placeholder="搜产品名称或父 ASIN…" aria-label="搜索父 ASIN、标题或品类"
               data-parent-search maxlength="80" @keydown.enter.prevent/>
        <select v-model="filter" aria-label="筛选产品品类">
          <option value="">全部品类</option>
          <option v-for="c in categories" :key="c.code" :value="c.code">{{c.label}}</option>
        </select>
        <SegmentedControl v-model="picked" label="按选择状态筛选" :options="[
          {value:'all',label:'全部'},{value:'picked',label:'已选 '+chosen.length}]"/>
      </div>
      <p v-else class="rb-hint tools">至少选择一个品类。产品品类调整后，可见范围会自动更新。</p>
      <p v-if="loading" role="status" class="muted empty">正在读取范围…</p>
      <div v-else-if="problem" class="notice danger rb-alert" role="alert">
        {{problem}}<button v-if="!denied" type="button" class="btn sm" @click="reload">重新加载</button>
      </div>
      <template v-else-if="data">
        <div v-if="mode==='CATEGORY'" class="categories">
          <label v-for="item in data.categories" :key="item.code" class="rb-label">
            <input class="rb-check" type="checkbox" v-model="chosen" :value="item.code" :data-category="item.code"/>
            {{item.label}}<span class="muted">{{item.count}} 款</span>
          </label>
        </div>
        <template v-else>
          <div v-if="data.items.length" class="parent-list">
            <label v-for="item in data.items" :key="item.parent_asin" class="rb-label product">
              <input class="rb-check" type="checkbox" v-model="chosen" :value="item.parent_asin"
                     :data-parent="item.parent_asin" :data-remove-parent="selected.has(item.parent_asin)?item.parent_asin:undefined"/>
              <span class="thumb">
                <ThumbImage v-if="can('matrix:read')&&!missing.has(item.parent_asin)" :asin="item.parent_asin"
                  :size="44" @unavailable="missing.add(item.parent_asin)"/>
                <span v-else class="muted">暂无图</span>
              </span>
              <span class="caption">
                <strong :title="item.title||undefined">{{item.title||'暂无商品标题'}}</strong>
                <span class="meta"><span class="mono">{{item.parent_asin}}</span>
                  <span class="badge">{{category(item.category)}}</span>{{item.child_count}} 个子体
                </span>
              </span>
              <span v-if="selected.has(item.parent_asin)" class="badge success">已选</span>
            </label>
          </div>
          <div v-else role="status" class="rb-hint empty">{{picked==='picked'&&!chosen.length
            ?'暂未选择产品，可以返回“全部”勾选。':'没有符合条件的产品，试试更换关键词或品类。'}}</div>
          <div class="toolbar tools foot">
            <Pager :page="data.page" :size="data.page_size" :total="data.total" @page="page=$event"/>
            <div class="toolbar">
              <button type="button" class="btn sm ghost" :disabled="allVisible" @click="pickPage">全选本页</button>
              <button v-if="!chosen.length&&cleared.length" type="button" class="btn sm" @click="chosen=cleared">撤销清空</button>
              <button v-else type="button" class="btn sm ghost" :disabled="!chosen.length" @click="clear">清空已选</button>
            </div>
          </div>
        </template>
      </template>
    </div>
  </fieldset>
</template>
<style scoped>
.scope-note{margin-top:9px}
.modes,.categories{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:8px}
.modes button,.categories label{min-width:0;padding:10px 12px;border:1px solid var(--line);border-radius:9px}
.modes button{flex-direction:column;text-align:left;align-items:flex-start;gap:2px;background:var(--subtle)}
.modes button span{font-size:11px;font-weight:400;color:var(--muted)}
.modes button[aria-pressed=true],.categories label:has(:checked){border-color:var(--brand);color:var(--accent);background:var(--tint)}
.modes button[aria-pressed=true]{box-shadow:0 0 0 1px color-mix(in srgb,var(--brand) 25%,transparent)}
.group{border:1px solid var(--line);border-radius:10px;overflow:hidden;background:var(--surface)}
.categories{padding:12px}.categories span{margin-left:auto}
.tools{padding:9px 12px;background:var(--subtle);border-bottom:1px solid var(--line)}
.foot{border-bottom:0;border-top:1px solid var(--line);justify-content:space-between}
input[type=search]{min-width:0;flex:1 1 170px}
.parent-list{max-height:min(310px,32dvh);overflow:auto;overscroll-behavior:contain}
.empty{text-align:center;padding:26px 14px}
.product{padding:9px 12px;border-bottom:1px solid var(--line);gap:12px}
.product:hover{background:var(--subtle)}.product:last-child{border:none}
.product:has(:checked){background:color-mix(in srgb,var(--tint) 64%,var(--surface))}
.thumb{display:grid;place-items:center;width:46px;height:46px;flex:none;overflow:hidden;border:1px solid var(--line);
  border-radius:8px;background:var(--subtle)}
.thumb img{width:44px;height:44px;object-fit:contain}
.caption{flex:1;min-width:0}
.caption strong{display:block;overflow:hidden;white-space:nowrap;text-overflow:ellipsis}
.meta{display:flex;align-items:center;flex-wrap:wrap;gap:7px;font-size:12px;color:var(--muted)}
@media(max-width:620px){.modes,.categories{grid-template-columns:1fr}.modes button{flex-direction:row;justify-content:space-between}}
</style>
