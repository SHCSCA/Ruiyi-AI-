<script setup lang="ts">
import { computed, ref } from 'vue'
import { api } from '../api'
import { useAlerts } from '../alerts/store'
import { toast } from '../motion'
import { mutation, read, type Role } from './model'

type CapRow={role_code:string;revision:number;capabilities:string[]}
type CapList={items:CapRow[]}
const endpoint='/api/v2/admin/alerts/role-capabilities'
const props=defineProps<{role:Role;inactive:boolean}>()
const alerts=useAlerts()
const {data,loading,problem,denied,reload}=read<CapList>(()=>alerts.admin?endpoint:'')
const {busy,issue,locked,save}=mutation()
const action=ref('')
const chosen=computed(()=>data.value?.items.find(r=>r.role_code===props.role.code))
const options=[
  {code:'alerts:read',label:'查看异常预警',hint:'仅查看账号负责的产品'},
  {code:'alerts:handle',label:'处理异常预警',hint:'标记处理、复查或暂停提醒'},
  {code:'alerts:admin',label:'配置全店预警规则与分时',hint:'仅超级管理员'},
]
function change(code:string, event:Event){
  const box=event.target as HTMLInputElement
  const allow=box.checked
  const capabilities=new Set(chosen.value?.capabilities??[])
  box.checked=capabilities.has(code)
  if(!data.value||busy.value||locked.value)return
  if(allow)capabilities.add(code)
  else capabilities.delete(code)
  if(code==='alerts:handle'&&allow)capabilities.add('alerts:read')
  if(code==='alerts:read'&&!allow)capabilities.delete('alerts:handle')
  const role=props.role
  action.value=role.name
  const body={role_code:role.code,capabilities:[...capabilities],revision:chosen.value?.revision??0}
  void save(signal=>api<CapList>(endpoint,{method:'PUT',body:JSON.stringify(body),signal}),result=>{
    data.value=result
    toast('已更新「'+role.name+'」的预警权限')
    void alerts.reload()
  })
}
function refresh(){
  locked.value=false
  issue.value=''
  reload()
}
</script>

<template>
  <section v-if="alerts.admin" class="caps stack">
    <div class="toolbar">
      <h3>异常预警权限</h3>
      <span class="muted" role="status">{{busy?'正在保存「'+action+'」的权限…':'调整后单独保存，不改变业务权限'}}</span>
    </div>
    <p v-if="loading" class="muted">正在读取预警权限…</p>
    <template v-if="data">
      <label v-for="item in options" :key="item.code">
        <input type="checkbox" class="rb-check" :checked="chosen?.capabilities.includes(item.code)"
               :disabled="busy||inactive||locked||item.code==='alerts:admin'||(role.code==='viewer'&&item.code==='alerts:handle')"
               :data-alert-cap="item.code" @change="change(item.code,$event)"/>
        <strong>{{item.label}}</strong>
        <span class="muted">{{role.code==='viewer'&&item.code==='alerts:handle'?'只读访客不可处理':item.hint}}</span>
      </label>
    </template>
    <div v-if="problem||issue" role="alert" class="notice danger toolbar">
      {{issue?'「'+action+'」'+issue:problem}}
      <button v-if="!denied" class="btn sm" type="button" @click="refresh">重新核对</button>
    </div>
  </section>
</template>

<style scoped>
.caps{border-radius:10px;border:1px solid var(--aqua);background:var(--tint);padding:14px;gap:10px}
.caps h3{color:var(--accent)}
.caps label{display:flex;flex-wrap:wrap;align-items:center;gap:4px 9px;font-size:12px;cursor:pointer}
.caps label:has(:disabled){cursor:default}
</style>
