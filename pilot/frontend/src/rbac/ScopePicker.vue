<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { path, read, scopes, category, type Catalog, type Scope, type Mode } from './model'
import Icon from '../components/Icon.vue'
import Pager from './Pager.vue'

const props=defineProps<{admin:boolean}>()
const selection=defineModel<Scope>({required:true})
const query=ref('')
const page=ref(1)
watch(query,()=>{page.value=1})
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
const {data,loading,problem,reload,denied}=read<Catalog>(()=>{
  if(mode.value==='ALL_PILOT')return ''
  const search=mode.value==='CUSTOM_ASIN'
  return path('/parents',{q:search?query.value.trim():'',page:search?page.value:1,page_size:search?20:1})
},250)
</script>
<template>
  <fieldset>
    <legend>行级商品数据范围</legend>
    <div class="rb-choices">
      <button v-for="(label,id) in scopes" :key="id" type="button" :data-mode="id" :aria-pressed="id===mode"
              :disabled="admin&&id!=='ALL_PILOT'" @click="select(id)">{{label}}</button>
    </div>
    <p v-if="mode==='ALL_PILOT'" class="rb-hint scope-note">
      {{admin?'超级管理员固定使用全部试点。':''}}包含当前和将来纳入试点的所有父体及其子体。
    </p>
    <div v-else class="rb-box scope-note">
      <template v-if="mode==='CUSTOM_ASIN'">
        <div class="panel-head">
          <input type="search" v-model="query" placeholder="搜索父 ASIN、标题或品类" aria-label="搜索父 ASIN、标题或品类"
                 data-parent-search maxlength="80" @keydown.enter.prevent/>
          <span class="badge" :class="{success:chosen.length}" role="status">已选 {{chosen.length}} 个父体</span>
        </div>
        <div v-if="chosen.length" class="rb-chips selected">
          <button v-for="asin in chosen" :key="asin" class="btn sm mono" type="button" :aria-label="'移除 '+asin"
                  :data-remove-parent="asin" @click="chosen=chosen.filter(key=>key!==asin)">
            {{asin}} <Icon name="x" :size="13"/>
          </button>
        </div>
        <p v-else class="rb-hint">至少勾选一个父体。勾选结果在搜索和翻页时保留。</p>
      </template>
      <p v-else class="rb-hint">至少选择一个品类。父体品类调整后，可见范围会自动更新。</p>
      <p v-if="loading" role="status" class="muted">正在读取范围…</p>
      <div v-else-if="problem" class="notice danger rb-alert" role="alert">
        {{problem}}<button v-if="!denied" type="button" class="btn sm" @click="reload">重新加载</button>
      </div>
      <template v-else-if="data">
        <div v-if="mode==='CATEGORY'" class="rb-choices">
          <label v-for="item in data.categories" :key="item.code" class="rb-label">
            <input class="rb-check" type="checkbox" v-model="chosen" :value="item.code" :data-category="item.code"/>
            {{item.label}}
          </label>
        </div>
        <template v-else>
          <div v-if="data.items.length" class="rb-limited parent-list">
            <label v-for="item in data.items" :key="item.parent_asin" class="rb-label">
              <input class="rb-check" type="checkbox" v-model="chosen" :value="item.parent_asin"
                     :data-parent="item.parent_asin"/>
              <span class="mono rb-name">{{item.parent_asin}}</span>
              <span class="badge">{{category(item.category)}}</span>
              <span class="title" :title="item.title||undefined">{{item.title||'暂无商品标题'}}</span>
            </label>
          </div>
          <div v-else role="status" class="rb-hint">没有找到匹配的父体，试试其他关键词。</div>
          <Pager :page="data.page" :size="data.page_size" :total="data.total" @page="page=$event"/>
        </template>
      </template>
    </div>
  </fieldset>
</template>
<style scoped>
.scope-note{margin-top:9px}
.panel-head{margin-bottom:0}
input[type=search]{width:clamp(200px,65%,380px)}
.rb-choices .rb-label{padding:8px 14px}
.rb-label{padding:8px 10px;border-radius:7px;background:var(--surface);border:1px solid var(--line);
  transition:background var(--fast),border-color var(--fast)}
.rb-label:hover{border-color:var(--control)}
.rb-label:has(:checked){background:var(--tint);border-color:var(--aqua)}
.parent-list{display:grid;grid-template-columns:minmax(0,1fr);gap:6px}
.title{font-size:12px;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;color:var(--secondary)}
.badge,.rb-name{flex:none}
.selected{max-height:90px;overflow:auto}
.selected button{color:var(--accent);border-color:var(--aqua);background:var(--tint)}
.selected button:hover{color:var(--danger);border-color:var(--danger);background:var(--danger-tint)}
</style>
