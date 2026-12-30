<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { can } from '../../api'
import { toast } from '../../motion'
import StateFeedback from '../../components/StateFeedback.vue'
import Modal from '../../rbac/Modal.vue'
import Pager from '../../rbac/Pager.vue'
import { mutation, read } from '../../rbac/model'
import ThumbImage from '../../ops/ThumbImage.vue'
import { label, modes, post, root, type Channel, type Route, type Routes } from './model'

const props=defineProps<{channel:Channel}>()
const emit=defineEmits<{close:[];saved:[]}>()
const modal=ref<InstanceType<typeof Modal>>()
const {data,loading,denied,problem,reload}=read<Routes>(()=>root+'routes')
const {busy,locked,issue,save}=mutation()
const term=ref('')
const who=ref('')
const custom=ref(false)
const picked=ref<string[]>([])
const enabled=ref(false)
const search=ref('')
const selected=ref(false)
const page=ref(1)
const size=8
const missing=ref(new Set<string>())
const choices=computed(()=>{
  const stored=new Map((data.value?.items??[]).map(r=>[r.key,r]))
  return props.channel.targets.filter(t=>t.kind===props.channel.max_mode)
    .map(t=>stored.get(t.key)??{...t,enabled:false,parents:[]})
})
const visible=computed(()=>choices.value.filter(o=>
  o.label.toLowerCase().includes(term.value.trim().toLowerCase())||o.key===who.value))
const route=computed(()=>choices.value.find(c=>c.key===who.value))
function setRoute(row?:Route){
  who.value=row?.key??''
  picked.value=row?.parents.slice()??[]
  custom.value=!!picked.value.length
  enabled.value=!!row?.enabled
  selected.value=false
  search.value=''
  page.value=1
  issue.value=''
}
watch(data,v=>{if(v)setRoute(choices.value[0])},{immediate:true})
const changed=computed(()=>!!data.value&&data.value.revision!==props.channel.revision)
const readonly=computed(()=>props.channel.mode!=='OFF'||!props.channel.ready||changed.value)
const editable=computed(()=>!readonly.value&&!busy.value&&!locked.value)
const parents=computed(()=>data.value?.parents??[])
const chosen=computed(()=>new Set(picked.value))
const visibleProducts=computed(()=>{
  const q=search.value.toLowerCase().trim()
  return parents.value.filter(p=>(!selected.value||chosen.value.has(p.asin))&&
    (p.name.toLowerCase().includes(q)||p.asin.toLowerCase().includes(q)))
})
const products=computed(()=>visibleProducts.value.slice((page.value-1)*size,page.value*size))
watch([selected,search],()=>{page.value=1})
watch(visibleProducts,rows=>{page.value=Math.max(1,Math.min(page.value,Math.ceil(rows.length/size)))})
const dirty=computed(()=>{
  const current=route.value
  return !!current&&(enabled.value!==current.enabled||custom.value!==!!current.parents.length||
    custom.value&&(chosen.value.size!==current.parents.length||current.parents.some(p=>!chosen.value.has(p))))
})
const invalid=computed(()=>custom.value&&(!picked.value.length||
  picked.value.some(asin=>!parents.value.some(p=>p.asin===asin))))
function submit(){
  if(!dirty.value||!editable.value||!route.value||!data.value||invalid.value)return
  const item={key:route.value.key,enabled:enabled.value,parents:custom.value?picked.value.slice():[]}
  void save(signal=>post<Routes>('routes',data.value!.revision,{items:[item]},signal),()=>{
    toast('接收范围已保存，开启通知后生效')
    emit('saved')
  })
}
</script>

<template>
  <Modal ref="modal" wide title="公司接收范围" :subtitle="modes[channel.max_mode]+' · 只能选用已批准的接收人'"
    :dirty="dirty" :busy="busy" @close="emit('close')">
    <StateFeedback v-if="loading" state="loading"/>
    <StateFeedback v-else-if="problem" :state="denied?'forbidden':'error'" title="无法载入接收范围" @retry="reload"/>
    <StateFeedback v-else-if="!choices.length" state="empty" title="暂无可选的公司接收人"/>
    <div v-else-if="data" class="stack body" data-company>
      <div v-if="issue" role="alert" class="notice warning">{{label(issue,'接收范围未保存，请重新打开核对。')}}</div>
      <p v-if="changed" class="notice warning">通知设置已变化，请重新载入最新设置后再打开。</p>
      <p v-else-if="readonly" class="notice">当前仅可查看。需要更改时，请先关闭通知。</p>
      <div class="targets">
        <label v-if="choices.length>8" class="field">查找接收人
          <input type="search" v-model="term" maxlength="64" placeholder="输入接收名称" :disabled="dirty||busy"/>
        </label>
        <label class="field">接收人
          <select aria-label="接收人" :value="who" :disabled="dirty||busy"
            @change="setRoute(choices.find(t=>t.key===($event.target as HTMLSelectElement).value))">
            <option v-for="item in visible" :key="item.key" :value="item.key">
              {{label(item.label,'已批准的接收人')}}{{item.enabled?' · 已选用':''}}
            </option>
          </select>
        </label>
        <label class="choice"><input type="checkbox" v-model="enabled" data-route-enabled :disabled="!editable"/>选用此接收人</label>
      </div>
      <template v-if="route">
        <div class="scope">
          <h3>可接收的产品</h3>
          <p class="muted">只会发送接收人有权查看的内容。共同投放的活动需要同时拥有全部关联产品的权限。</p>
          <div class="toolbar">
            <label class="choice"><input type="radio" v-model="custom" :value="false" :disabled="!editable"/>全部授权产品</label>
            <label class="choice"><input type="radio" v-model="custom" :value="true" data-route-custom
              :disabled="!editable"/>按具体产品选择</label>
          </div>
        </div>
        <template v-if="custom">
          <div class="toolbar">
            <input type="search" aria-label="查找产品" placeholder="搜索标题或父 ASIN" maxlength="160" v-model="search"/>
            <label class="choice"><input type="checkbox" v-model="selected"/>只看已选 {{picked.length}}</label>
          </div>
          <div class="products">
            <label v-for="p in products" :key="p.asin" class="product">
              <input type="checkbox" v-model="picked" :value="p.asin" :disabled="!editable"/>
              <span class="thumb">
                <ThumbImage v-if="can('matrix:read')&&!missing.has(p.asin)" :asin="p.asin"
                  :size="44" @unavailable="missing.add(p.asin)"/>
                <small v-else class="muted">暂无图</small>
              </span>
              <span class="info"><b :title="p.name">{{p.name}}</b><span class="mono muted">{{p.asin}}</span></span>
            </label>
            <p v-if="!products.length" class="muted empty">暂无符合条件的产品</p>
          </div>
          <Pager :page="page" :size="size" :total="visibleProducts.length" @page="page=$event"/>
          <p v-if="invalid" class="notice warning">请选择至少一个已授权的产品，或改为全部授权产品。</p>
        </template>
        <div class="example" data-company-preview>
          <b>消息示例</b>
          <p>有一项紧急异常待处理，请登录查看。</p>
          <span class="muted">公司通知中不显示商品、活动名和金额。</span>
        </div>
      </template>
    </div>
    <template #footer>
      <div class="toolbar actions">
        <button type="button" :disabled="busy" @click="modal?.close()">{{readonly?'返回':'取消'}}</button>
        <button v-if="!readonly" type="button" class="btn primary" :disabled="!dirty||!editable||invalid"
          data-route-save @click="submit">{{busy?'正在保存…':'保存接收范围'}}</button>
      </div>
    </template>
  </Modal>
</template>

<style scoped>
.body{gap:13px}
.targets{display:flex;align-items:end;flex-wrap:wrap;gap:12px}
.targets .field{flex:1 1 145px}
.targets>.choice{min-height:34px}
.choice,.product{display:flex;align-items:center;gap:7px;cursor:pointer}
.choice input,.product input{margin:0;flex:none}
.scope{border-top:1px solid var(--line);padding-top:12px}
.scope p{margin:5px 0 11px}
.scope .toolbar{column-gap:18px}
.products{max-height:240px;overflow:auto;overscroll-behavior:contain;border:1px solid var(--line);border-radius:9px}
.product{gap:12px;padding:9px 12px;color:var(--secondary)}
.product+.product{border-top:1px solid var(--line)}
.product:hover{background:var(--subtle)}
.product:has(input:checked){background:var(--tint)}
.thumb{width:40px;height:40px;flex:none;display:grid;place-items:center;border-radius:6px;
  overflow:hidden;border:1px solid var(--line);background:var(--surface)}
.thumb img{width:38px;height:38px;object-fit:contain}
.info{display:grid;gap:3px;min-width:0}
.info b{white-space:nowrap;overflow:hidden;text-overflow:ellipsis;font-weight:550}
.example,.empty{padding:12px;background:var(--subtle);border-radius:8px}
.example p{margin-top:6px}
.actions{justify-content:flex-end}
</style>
