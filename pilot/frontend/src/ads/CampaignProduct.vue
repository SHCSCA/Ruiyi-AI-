<script setup lang="ts">
import { computed } from 'vue'
import InfoTip from '../components/InfoTip.vue'
import ProductIdentity from '../ops/ProductIdentity.vue'
import { isBrand } from '../ops/adLabels'
import type { Campaign, CampaignGroup } from './model'

const props=defineProps<{campaign:Campaign;group?:CampaignGroup;selected?:string}>()
const portfolio=computed(()=>{
  const name=props.campaign.portfolio_name?.trim()
  if(name && !/^\d+$/.test(name))return name
  return props.campaign.portfolio_id ? '组合名称待核实' : '关联试点商品'
})
const members=computed(()=>props.group ? props.group.asins??[] : props.campaign.asins??[])
const asin=computed(()=>props.selected && members.value.includes(props.selected) ? props.selected : members.value[0])
</script>
<template>
  <div v-if="isBrand(campaign.ad_type)" class="portfolio">
    <strong :title="[portfolio,campaign.portfolio_id].filter(Boolean).join(' · ')">{{portfolio}}</strong>
    <div class="brand-note">
      <span class="brand-tag">品牌整活动 · 不拆单品</span>
      <InfoTip text="品牌广告可推广多款商品或链接至旗舰店。这里统计整项活动的花费，不分摊到单个子体。领星的品牌销售额固定按 14 天归因。"/>
    </div>
  </div>
  <div v-else-if="asin && (campaign.ad_type==='SD' || !group)" class="promoted"
       :title="members.length>1?members.join(' · '):undefined">
    <ProductIdentity :asin="asin" :size="32" :subtitle="members.length>1?'共 '+members.length+' 款':''"/>
  </div>
  <span v-else-if="members.length" class="badge" :title="members.join(' · ')">
    {{members.length>1?'整组 ':'推广 '}}{{members.length}} 款
  </span>
  <span v-else class="muted">—</span>
</template>
<style scoped>
.portfolio{display:grid;gap:5px;width:clamp(156px,12.5vw,208px)}
.portfolio strong{font-weight:600;white-space:normal;line-height:1.45;overflow-wrap:anywhere;
  display:-webkit-box;-webkit-box-orient:vertical;-webkit-line-clamp:2;overflow:hidden}
.brand-note{display:flex;align-items:center;gap:3px}
.brand-tag{font-size:11px;border-radius:5px;padding:2px 6px;color:var(--info);background:var(--info-tint)}
.promoted{width:147px}
@media(max-width:1490px){.portfolio{width:154px}}
@media(max-width:1350px){.portfolio{width:147px}}
</style>
