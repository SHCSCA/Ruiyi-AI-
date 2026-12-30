<script setup lang="ts">
import { defineAsyncComponent, ref, watch } from 'vue'
import { read } from '../../rbac/model'
import Pager from '../../rbac/Pager.vue'
import StateFeedback from '../../components/StateFeedback.vue'
import { fields, type PlanSummary } from './intervals'
import { root } from './rules'
import BidPreview from './BidPreview.vue'
const ScheduleDrawer=defineAsyncComponent(()=>import('./ScheduleDrawer.vue'))
const emit=defineEmits<{editing:[value:boolean]}>()
const filter=ref('all')
const page=ref(1)
const query=ref('')
const selected=ref<PlanSummary>()
const size=20
watch([query,filter],()=>{page.value=1},{flush:'sync'})
const {data,loading,problem,denied,reload}=read<{items:PlanSummary[];total:number}>(()=>
  root+'templates?'+new URLSearchParams({q:query.value.trim(),status:filter.value,
    page:String(page.value),page_size:String(size)}),225)
watch(data,value=>{
  if(value)page.value=Math.min(page.value,Math.max(1,Math.ceil(value.total/size)))
})
function close(saved:boolean){
  emit('editing',false)
  selected.value=undefined
  if(saved)reload()
}
</script>
<template>
  <section class="panel stack">
    <div class="panel-head">
      <div><h3>分时策略模板列表</h3>
        <p>有分时操作记录的活动优先显示。没有模板名称时，可按活动核对并登记时段。</p>
      </div>
      <div class="toolbar">
        <input v-model="query" type="search" maxlength="150" aria-label="搜索分时模板" placeholder="搜模板、活动或父 ASIN"/>
        <select v-model="filter" aria-label="筛选时段">
          <option value="all">全部状态</option>
          <option value="configured">已设时段</option>
          <option value="empty">未设时段</option>
        </select>
      </div>
    </div>
    <StateFeedback v-if="loading" state="loading"/>
    <StateFeedback v-else-if="problem" :state="denied?'forbidden':'error'" :message="problem" @retry="reload"/>
    <template v-else-if="data?.items.length">
      <div class="table-wrap">
        <table>
          <thead><tr><th>模板或活动</th><th>类型</th><th>关联活动</th>
            <th>时段（美西时间）</th><th>最近核对</th><th>操作</th></tr></thead>
          <tbody>
            <tr v-for="row in data.items" :key="row.plan_key">
              <td class="name"><strong>{{row.name}}</strong>
                <p class="muted" v-if="row.manual">{{row.last_action?'最近分时调整 '+row.last_action:'在投活动 · 未查到近期分时操作'}}</p>
              </td><td>{{fields[row.field]}}</td>
              <td>{{row.manual?'按活动登记':row.bound+' 个'}}</td><td>{{row.summary}}</td><td class="muted">{{row.observed_day}}</td>
              <td><button type="button" class="btn sm" :data-plan="row.plan_key" :data-registration="row.manual?row.plan_key:undefined"
                @click="selected=row">{{row.field==='bid'?'预演竞价':row.manual&&!row.revision?'登记时段':'配置分时时段'}}</button></td>
            </tr>
          </tbody>
        </table>
      </div>
      <Pager :page="page" :size="size" :total="data.total" @page="page=$event"/>
    </template>
    <StateFeedback v-else-if="query||filter!=='all'" state="empty" title="未找到符合条件的模板">
      <button type="button" class="btn sm" @click="query='';filter='all'">清除筛选</button>
    </StateFeedback>
    <StateFeedback v-else state="empty" title="暂时没有可核对的活动" message="在投活动和近期有分时调整的活动将在同步后显示。"/>
    <BidPreview/>
    <ScheduleDrawer v-if="selected" :key="selected.plan_key" :summary="selected"
      @editing="emit('editing',$event)" @close="close"/>
  </section>
</template>
<style scoped>
.name{max-width:320px;white-space:normal;overflow-wrap:anywhere}
</style>
