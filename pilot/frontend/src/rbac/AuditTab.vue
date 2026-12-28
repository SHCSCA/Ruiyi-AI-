<script setup lang="ts">
import { computed, ref } from 'vue'
import { path, read, bj, scopes, category, type Entry, type Mode, type Page } from './model'
import StateFeedback from '../components/StateFeedback.vue'
import Pager from './Pager.vue'

const blank=()=>({start_date:'',end_date:'',actor:'',target:'',outcome:''})
const filters=ref(blank())
const search=ref({...blank(),page:1})
const expanded=ref<number>()
const invalid=computed(()=>!!(filters.value.start_date&&filters.value.end_date&&filters.value.start_date>filters.value.end_date))
const endpoint=()=>path('/audit-logs',{...search.value,page_size:20})
const {data,loading,problem,reload,denied}=read<Page<Entry>>(endpoint)
function update(page=1,reset=false) {
  if(reset)filters.value=blank()
  if(page===1&&invalid.value)return
  const old=endpoint()
  search.value={...filters.value,page}
  expanded.value=undefined
  if(old===endpoint())reload()
}
function turn(page:number) {
  if(Object.keys(filters.value).some(key=>{
    const field=key as keyof ReturnType<typeof blank>
    return search.value[field]!==filters.value[field]
  }))return update()
  expanded.value=undefined
  search.value.page=page
}
const names:Record<string,string>={
  username:'登录账号',display_name:'姓名',active:'启用状态',role:'角色代码',scope_mode:'数据范围',
  scope_keys:'范围明细',auth_version:'授权版本',code:'角色代码',name:'角色名称',revision:'角色版本',
  user_count:'关联账号数',permissions:'权限码',category:'父体品类',add:'新增可见账号',remove:'不再可见账号',
}
const actions:Record<string,string>={
  'user.create':'创建账号','user.update':'更新账号','user.scope':'调整数据范围','user.reset':'重置密码',
  'user.retire':'删除账号','role.create':'创建角色','role.update':'更新角色','role.retire':'删除角色',
  'product.category':'变更父体品类','product.target_acos':'调整目标 ACOS','product.keywords':'调整关键词',
  'category.scope':'调整品类授权','audit/settings':'修改审计设置','audit/supplement':'补采数据',
  'audit/product-review':'商品复核',denied:'权限拦截',write:'写入请求',login:'登录',logout:'退出登录',password:'修改密码',
}
function actionName(key:string) {
  return Object.hasOwn(actions,key)?actions[key]:key
}
function format(key:string,value:unknown) {
  if(typeof value==='boolean')return value?'是':'否'
  if(typeof value==='string'&&key==='category')return category(value)
  if(typeof value==='string'&&key==='scope_mode'&&Object.hasOwn(scopes,value))return scopes[value as Mode]
  if(Array.isArray(value))return value.filter(v=>typeof v==='string').map(v=>key==='scope_keys'?category(v):v).join('、')||'—'
  return typeof value==='string'||typeof value==='number'?String(value):'—'
}
function differences(item:Entry) {
  return Object.keys(names)
    .filter(key=>Object.hasOwn(item.before??{},key)||Object.hasOwn(item.after??{},key))
    .map(key=>({key,label:names[key],old:format(key,item.before?.[key]),now:format(key,item.after?.[key])}))
}
</script>
<template>
  <section class="panel stack" aria-labelledby="rb-logs">
    <div class="panel-head">
      <div>
        <h2 class="rb-title" id="rb-logs">权限审计日志 <span v-if="data" class="badge">{{data.total}}</span></h2>
        <p>按北京时间查询。展开记录可核对请求 ID、拒绝原因和脱敏变更明细。</p>
      </div>
    </div>
    <form class="rb-filters" @submit.prevent="update()">
      <label class="field">开始日期
        <input type="date" name="start_date" v-model="filters.start_date" :max="filters.end_date||undefined"/>
      </label>
      <label class="field">结束日期
        <input type="date" name="end_date" v-model="filters.end_date" :min="filters.start_date||undefined"/>
      </label>
      <label class="field">操作者
        <input type="search" name="actor" v-model.trim="filters.actor" maxlength="64" placeholder="登录账号"/>
      </label>
      <label class="field">操作目标
        <input type="search" name="target" v-model.trim="filters.target" maxlength="128" placeholder="账号、角色或商品"/>
      </label>
      <label class="field">结果
        <select v-model="filters.outcome" name="outcome">
          <option value="">全部结果</option><option value="200">200 成功</option><option value="401">401 未认证</option>
          <option value="403">403 拦截</option><option value="409">409 版本冲突</option>
          <option value="422">422 校验失败</option><option value="429">429 限流</option>
          <option value="503">503 服务不可用</option>
        </select>
      </label>
      <button class="btn primary" type="submit" data-query :disabled="invalid||loading">查询</button>
      <button type="button" @click="update(1,true)">重置</button>
    </form>
    <p v-if="invalid" class="notice warning" role="alert">结束日期不能早于开始日期。</p>
    <StateFeedback v-if="loading" state="loading" title="正在查询审计日志"/>
    <StateFeedback v-else-if="problem" :state="denied?'forbidden':'error'" :message="problem" @retry="reload"/>
    <template v-else-if="data">
      <div v-if="data.items.length" class="table-wrap rb-list">
        <table aria-label="权限变更与越权拦截日志">
          <thead><tr>
            <th>时间 · 北京时间</th><th>操作者</th><th>操作</th><th>目标</th><th>权限码</th><th>结果</th><th>详情</th>
          </tr></thead>
          <tbody>
            <template v-for="item in data.items" :key="item.id">
              <tr :data-rbac-log="item.id" :data-outcome="item.outcome">
                <td>{{bj(item.created_at)}}</td>
                <td class="wrap rb-name">{{item.actor||'—'}}</td>
                <td class="wrap">{{actionName(item.action)}}</td>
                <td class="wrap">{{item.target||'—'}}</td>
                <td class="rb-code">{{item.permission||'—'}}</td>
                <td>
                  <span class="badge" :class="item.outcome===403?'danger':item.outcome<300?'success':'warning'">
                    {{item.outcome}} {{item.outcome===403?'拦截':item.outcome<300?'成功':'未通过'}}
                  </span>
                </td>
                <td><button class="btn sm" :aria-expanded="expanded===item.id"
                            @click="expanded=expanded===item.id?undefined:item.id">{{expanded===item.id?'收起':'展开'}}</button></td>
              </tr>
              <tr v-if="expanded===item.id">
                <td colspan="7" class="details">
                  <div class="rb-box">
                    <p>请求 ID　<span class="mono">{{item.request_id||'—'}}</span></p>
                    <p v-if="item.reason||item.outcome===403" class="reason">拒绝原因　{{item.reason||'未记录'}}</p>
                    <div v-if="differences(item).length" class="diff">
                      <div><b>变更字段</b><b>变更前</b><b>变更后</b></div>
                      <div v-for="d in differences(item)" :key="d.key" :class="{changed:d.old!==d.now}">
                        <span>{{d.label}}</span><span>{{d.old}}</span><span>{{d.now}}</span>
                      </div>
                    </div>
                    <span v-else class="muted">无可展示的变更明细。</span>
                  </div>
                </td>
              </tr>
            </template>
          </tbody>
        </table>
      </div>
      <StateFeedback v-else state="empty" title="当前条件下没有审计记录" message="可以放宽筛选条件后再查询。"/>
      <Pager :page="data.page" :size="data.page_size" :total="data.total" @page="turn"/>
    </template>
  </section>
</template>
<style scoped>
input[type=search]{width:145px}
.details{white-space:normal;max-width:0;vertical-align:top}
.rb-box{animation:surface-in var(--fast);font-size:12px}
.reason{color:var(--danger)}
.diff{display:grid;max-height:30vh;overflow:auto;overscroll-behavior:contain}
.diff>div{display:grid;grid-template-columns:120px 1fr 1fr;gap:14px;padding:7px 10px;
  background:var(--surface);border-bottom:1px solid var(--line)}
.diff>div:first-child{position:sticky;top:0}
.diff .changed{background:var(--tint);color:var(--accent)}
</style>
