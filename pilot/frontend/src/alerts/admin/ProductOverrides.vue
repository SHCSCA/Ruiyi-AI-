<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { useAlerts } from '../store'
import { api } from '../../api'
import { read } from '../../rbac/model'
import { categories } from '../../products/metrics'
import AlertProduct from '../AlertProduct.vue'
import { endpoint,type AlertParent } from '../model'
import Pager from '../../rbac/Pager.vue'
import { useEditGuard } from '../../products/useEditGuard'
import UnsavedPrompt from '../../products/UnsavedPrompt.vue'
import { changeable, description, fields, type Metric, type Override, type RuleValues } from './rules'

const entries=defineModel<Override[]>({required:true})
const props=defineProps<{rules:RuleValues;locked:boolean}>()
const emit=defineEmits<{editing:[active:boolean]}>()
type ProductList={items:AlertParent[];total:number}
const alerts=useAlerts()
const query=ref('')
const category=ref('')
const page=ref(1)
const listPage=ref(1)
const filter=ref('')
const draft=ref<Override>()
const original=ref('')
const created=ref(false)
const catalog=ref(new Map<string,AlertParent>())
const pending=ref(new Set<string>())
const panel=ref<HTMLDialogElement>()
const {asking,guard,keep,discard}=useEditGuard(()=>!!draft.value&&JSON.stringify(draft.value)!==original.value)
const existing=computed(()=>new Set(entries.value.map(r=>r.parent_asin)))
const filtered=computed(()=>entries.value.filter(r=>[r.parent_asin,r.reason,catalog.value.get(r.parent_asin)?.name||'']
  .join(' ').toLowerCase().includes(filter.value.trim().toLowerCase())))
const shown=computed(()=>filtered.value.slice(10*(listPage.value-1),10*listPage.value))
watch(filter,()=>{listPage.value=1})
watch(()=>filtered.value.length,n=>{listPage.value=Math.min(listPage.value,Math.max(1,Math.ceil(n/10)))})
watch([query,category],()=>{page.value=1},{flush:'sync'})
const {data,loading,problem,denied,reload}=read<ProductList>(()=>{
  if(!draft.value||draft.value.parent_asin)return ''
  const args=new URLSearchParams({q:query.value.trim(),page:String(page.value),page_size:'5'})
  if(category.value)args.set('category',category.value)
  return endpoint+'parents?'+args
},220)
function remember(rows:AlertParent[]){
  for(const row of rows)catalog.value.set(row.asin,row)
}
watch(data,value=>{if(value)remember(value.items)})
// Only resolve the displayed exceptions. An initial directory page covers the small pilot,
// and later pages look up only missing, authorized parent IDs, two requests at a time.
watch(()=>shown.value.map(row=>row.parent_asin).join(','),async(ids,_,cleanup)=>{
  const request=new AbortController()
  const missing=ids.split(',').filter(id=>id&&!catalog.value.has(id))
  pending.value=new Set(missing)
  cleanup(()=>request.abort())
  if(!missing.length)return
  async function lookup(q:string){
    const args=new URLSearchParams({q,page:'1',page_size:'20'})
    const result=await api<ProductList>(endpoint+'parents?'+args,{signal:request.signal})
    if(!request.signal.aborted)remember(result.items)
  }
  try{
    if(!catalog.value.size&&missing.length>1)await lookup('')
    async function resolve(){
      while(!request.signal.aborted&&missing.length){
        const asin=missing.shift()
        if(asin&&!catalog.value.has(asin))await lookup(asin)
      }
    }
    await Promise.all([resolve(),resolve()])
  }catch{
    // Keep the actual stored ID visible when product details are unavailable.
  }finally{
    if(!request.signal.aborted)pending.value.clear()
  }
},{immediate:true})

function open(row?:Override){
  created.value=!row
  query.value=''
  category.value=''
  page.value=1
  const initial=row??{parent_asin:'',patch:{},start_date:alerts.summary?.today||'',end_date:null,reason:''}
  original.value=JSON.stringify(initial)
  draft.value=JSON.parse(original.value)
  emit('editing',true)
  panel.value?.showModal()
}
function choose(item:AlertParent){
  if(!draft.value||existing.value.has(item.asin))return
  remember([item])
  draft.value.parent_asin=item.asin
}
function close(){guard(()=>panel.value?.close())}
function include(metric:Metric,on:boolean){
  if(!draft.value)return
  if(on)draft.value.patch[metric]=props.rules[metric]
  else delete draft.value.patch[metric]
}
function commit(remove=false){
  const value=draft.value
  if(!value?.parent_asin||props.locked)return
  const rest=entries.value.filter(row=>row.parent_asin!==value.parent_asin)
  if(!remove){
    if(!value.reason.trim()||!Object.keys(value.patch).length)return
    rest.push({...value,reason:value.reason.trim(),end_date:value.end_date||null})
  }
  entries.value=rest.sort((a,b)=>a.parent_asin.localeCompare(b.parent_asin))
  original.value=JSON.stringify(value)
  filter.value=''
  if(!remove)listPage.value=1+Math.floor(rest.findIndex(r=>r.parent_asin===value.parent_asin)/10)
  panel.value?.close()
}
</script>

<template>
  <section class="panel stack">
    <div class="panel-head">
      <div><h3>个别产品特殊阈值</h3><p>只调整选中的提醒条件，其他设置继承全店规则。保存规则后生效。</p></div>
      <div class="toolbar">
        <input v-if="entries.length>10||filter" v-model="filter" type="search" placeholder="搜索父 ASIN 或备注" aria-label="查找产品例外"/>
        <button type="button" class="btn sm" data-add-special :disabled="locked" @click="open()">＋ 添加特殊产品</button>
      </div>
    </div>
    <div v-if="shown.length" class="table-wrap">
      <table>
        <thead><tr><th>产品</th><th>特殊提醒参数</th><th>有效期（美西）</th><th>备注</th><th>操作</th></tr></thead>
        <tbody>
          <tr v-for="item in shown" :key="item.parent_asin">
            <td class="product-cell">
              <AlertProduct :asin="item.parent_asin" :item="catalog.get(item.parent_asin)"
                            :pending="pending.has(item.parent_asin)"/>
            </td>
            <td class="wrap">
              <span v-for="s in description(item.patch)" class="badge" :key="s">{{s}}</span>
            </td>
            <td>{{item.start_date}} 至 {{item.end_date||'长期'}}</td><td class="wrap">{{item.reason}}</td>
            <td><button type="button" class="btn sm ghost" :disabled="locked" @click="open(item)">编辑</button></td>
          </tr>
        </tbody>
      </table>
    </div>
    <p v-else class="muted">{{filter?'没有找到匹配的产品。':'目前所有产品都使用全店规则。'}}</p>
    <Pager v-if="filtered.length>10" :total="filtered.length" :page="listPage" :size="10" @page="listPage=$event"/>
    <dialog ref="panel" aria-labelledby="override-title" @cancel.prevent="close" @close="draft=undefined;emit('editing',false)">
      <form v-if="draft" class="stack" @submit.prevent="commit()">
        <div class="panel-head">
          <h2 id="override-title">{{created?'添加':'编辑'}}特殊产品</h2>
          <button type="button" class="btn sm ghost" aria-label="关闭" @click="close">关闭</button>
        </div>
        <template v-if="!draft.parent_asin">
          <div class="toolbar filters">
            <input v-model="query" type="search" placeholder="搜索产品名称或父 ASIN" aria-label="选择产品" maxlength="140" @keydown.enter.prevent/>
            <select v-model="category" aria-label="筛选特殊产品品类">
              <option value="">全部品类</option>
              <option v-for="(label,code) in categories" :key="code" :value="code">{{label}}</option>
            </select>
          </div>
          <p v-if="loading" class="muted" role="status">正在查找…</p>
          <div v-else-if="problem" class="notice danger" role="alert">{{problem}}
            <button type="button" v-if="!denied" class="btn sm" @click="reload">重试</button>
          </div>
          <template v-else-if="data">
            <div v-if="data.items.length" class="choices">
              <button v-for="p in data.items" :key="p.asin" class="choice" type="button" :disabled="existing.has(p.asin)" @click="choose(p)">
                <AlertProduct :asin="p.asin" :item="p"/>
                <span v-if="existing.has(p.asin)" class="badge">已设置</span>
              </button>
            </div>
            <p v-else class="muted">未找到匹配的产品。</p>
            <Pager :page="page" :total="data.total" :size="5" @page="page=$event"/>
          </template>
        </template>
        <template v-else>
          <div class="toolbar selected">
            <AlertProduct :asin="draft.parent_asin" :item="catalog.get(draft.parent_asin)"
                          :pending="pending.has(draft.parent_asin)"/>
            <button v-if="created" type="button" class="btn sm ghost" @click="draft.parent_asin=''">重新选择</button>
          </div>
          <label v-for="key in changeable" :key="key" class="pair">
            <span><input type="checkbox" :checked="key in draft.patch"
                  @change="include(key,($event.target as HTMLInputElement).checked)"/> {{fields[key].name}}</span>
            <input v-if="key in draft.patch" type="number" :aria-label="fields[key].name" required
              v-model.number="draft.patch[key]" :min="fields[key].min" :max="fields[key].max" :step="fields[key].step"/>
            <small v-else class="muted">沿用 {{rules[key]}}{{fields[key].suffix}}</small>
          </label>
          <div class="dates">
            <label class="field">开始日期（美西）<input type="date" required v-model="draft.start_date"/></label>
            <label class="field">结束日期（留空长期有效）<input type="date" :min="draft.start_date" v-model="draft.end_date"/></label>
          </div>
          <label class="field">备注<input type="text" v-model="draft.reason" required maxlength="300" placeholder="例如新品推广期"/></label>
        </template>
        <UnsavedPrompt v-if="asking" @keep="keep" @discard="discard"/>
        <div v-else class="toolbar buttons">
          <button type="button" v-if="!created" class="btn ghost" @click="commit(true)">改回全店规则</button>
          <button type="button" @click="close">取消</button>
          <button type="submit" v-if="draft.parent_asin" class="btn primary"
            :disabled="locked||!Object.keys(draft.patch).length||!draft.reason.trim()">加入本次修改</button>
        </div>
      </form>
    </dialog>
  </section>
</template>
<style scoped>
.wrap{max-width:300px;white-space:normal;overflow-wrap:anywhere}
.wrap .badge{margin:2px}
dialog{width:min(580px,94vw);max-height:90dvh}
.product-cell{width:330px;min-width:290px;max-width:360px;white-space:normal}
.filters input{flex:1 1 180px;min-width:0}
.choices{border:1px solid var(--line);border-radius:9px;overflow:auto;max-height:min(345px,46dvh)}
.choice{width:100%;min-width:0;border:0;border-radius:0;padding:9px 12px;border-bottom:1px solid var(--line)}
.choice:last-child{border-bottom:0}
.choice:focus-visible{outline-offset:-3px}
.selected{padding:10px;background:var(--subtle);border:1px solid var(--line);border-radius:9px}
.selected .alert-product{flex:1 1 240px}
.choice,.pair{display:flex;gap:8px;align-items:center;justify-content:space-between;text-align:left;overflow-wrap:anywhere}
.choice .badge{flex:none}
.pair input[type=number]{width:110px}
.buttons{justify-content:flex-end}.buttons .ghost{margin-right:auto}
.dates{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(175px,100%),1fr));gap:9px}
</style>
