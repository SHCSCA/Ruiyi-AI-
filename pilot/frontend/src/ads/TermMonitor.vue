<script setup lang="ts">
import { computed, ref } from 'vue'
import { api, can } from '../api'
import { toast } from '../motion'
import { holdPublication } from '../ops/context'
import type { Term } from './model'

type Outcome={release_id:number; child_asin:string; revision:number; status:'saved'|'unchanged'|'full'|'conflict'}
const props=defineProps<{row:Term;release:number;locked:boolean}>()
const emit=defineEmits<{refresh:[result:Outcome,word:string]}>()
const pending=ref(false)
holdPublication(()=>pending.value)
const eligible=computed(()=>can('keywords:write') && props.row.child_asin && !props.row.shared &&
  props.row.profile_revision!=null && props.row.term.trim() && Array.from(props.row.term).length<=160 &&
  !/[\x00-\x1f\x7f]/.test(props.row.term))
async function monitor() {
  const {term,child_asin,profile_revision,keyword_count,monitored}=props.row
  if(pending.value || props.locked || monitored || !eligible.value || !child_asin) return
  if(keyword_count!=null && keyword_count>=5){
    toast('该子体已有 5 个核心词，请先在商品矩阵中移除一个。')
    return
  }
  pending.value=true
  const release=props.release
  try{
    const result=await api<Outcome>('/api/v2/products/'+encodeURIComponent(child_asin)+'/core-keywords/monitor',{
      method:'POST',body:JSON.stringify({term,revision:profile_revision,release_id:release}),
    })
    if(result.release_id!==release || result.child_asin!==child_asin)throw new Error('商品信息已变化，请刷新后核对。')
    toast({
      saved:'已加入该商品的核心词监控',
      unchanged:'该词已在监控中',
      conflict:'商品信息已变化，列表已刷新，请核对后重试。',
      full:'该子体已有 5 个核心词，请先移除一个。',
    }[result.status])
    emit('refresh',result,term)
  }catch(e){
    toast(e instanceof Error?e.message:'加入监控失败，请稍后重试。')
  }finally{ pending.value=false }
}
</script>
<template>
  <button v-if="eligible" type="button" class="btn sm ghost star" :class="{saved:row.monitored}"
     :aria-pressed="!!row.monitored" :disabled="!!row.monitored||pending||locked" :aria-busy="pending"
     :title="(row.monitored?'已监控':'加入核心词监控')+' · '+row.child_asin" @click="monitor">
    <span :key="String(!!row.monitored)">{{row.monitored?'★':'☆'}}</span>{{pending?'加入中':row.monitored?'已监控':'监控'}}
  </button>
</template>
<style scoped>
.star{min-width:72px;padding-inline:4px}
.star span{font-size:15px;line-height:1}
.star.saved{color:var(--success);background:var(--success-tint);opacity:1;cursor:default}
.star.saved span{animation:star-in var(--t-fast) var(--ease-spring)}
@keyframes star-in{from{transform:scale(.65)}}
</style>
