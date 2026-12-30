<script setup lang="ts">
import { ref, shallowRef, watch } from 'vue'
import { api } from '../api'
import { endpoint, statuses, type AlertPage } from './model'
import { showIncident } from './overlay'
import StateFeedback from '../components/StateFeedback.vue'
const props=defineProps<{source:string}>()
const page=ref(1)
const retry=ref(0)
const result=shallowRef<AlertPage>()
const failed=ref(false)
watch([()=>props.source,page,retry],async(_,__,cleanup)=>{
  const controller=new AbortController()
  cleanup(()=>controller.abort())
  const params=new URLSearchParams(props.source)
  params.set('page',String(page.value))
  params.set('page_size','10')
  result.value=undefined
  failed.value=false
  try{
    const value=await api<AlertPage>(endpoint+'incidents?'+params,{signal:controller.signal})
    if(!controller.signal.aborted)result.value=value
  }catch{if(!controller.signal.aborted)failed.value=true}
},{immediate:true})
</script>

<template>
  <div class="body">
    <StateFeedback v-if="failed" state="error" message="暂时无法读取关联活动。" @retry="retry++"/>
    <StateFeedback v-else-if="!result" state="loading"/>
    <template v-else>
      <p class="muted">共 {{result.total}} 个活动，选择具体活动查看详情和处理记录。</p>
      <button class="member" v-for="member in result.items" :key="member.public_id" @click="showIncident(member.public_id)">
        <b>{{member.object}}</b>
        <span>{{member.product}} · {{member.title}}</span>
        <small>当前 {{member.actual}}　参考 {{member.standard}}　{{statuses[member.status]}} ›</small>
      </button>
      <nav class="toolbar" v-if="page>1||result.total>10">
        <button class="btn sm" :disabled="page===1" @click="page--">上一页</button>
        <small>第 {{page}} 页</small>
        <button class="btn sm" :disabled="page*10>=result.total" @click="page++">下一页</button>
      </nav>
    </template>
  </div>
</template>

<style scoped>
.body{overflow-y:auto;padding:15px 18px}
.member{display:grid;justify-content:start;gap:4px;text-align:left;width:100%;margin:10px 0;overflow-wrap:anywhere;padding:12px}
.member small{color:var(--accent)}
nav{justify-content:center}
</style>
