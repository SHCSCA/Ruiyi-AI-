<script setup lang="ts">
import { number, usd, pct, label, stamp, original, type Target, type Filters } from './model'
import RankBadge from '../components/RankBadge.vue'
import SortHead from './SortHead.vue'
defineProps<{mode:'targetings'|'negatives';rows:Target[];filters:Filters}>()
defineEmits<{sort:[field:string]}>()
function difference(row:Target) {
  if (!original(row.bid)||!original(row.suggested_bid)) return null
  const d=Number(row.bid)-Number(row.suggested_bid)
  return d===0?'与建议价相同':(d>0?'高于建议价 ':'低于建议价 ')+usd(Math.abs(d))
}
</script>

<template>
  <section class="stack">
    <p class="muted" v-if="mode==='targetings'">建议竞价仅供关键词投放参考。排名为明确归属该商品的最近一次记录。</p>
    <p class="muted" v-else>活动级否定适用于该活动下所有组，组级否定只适用于当前组。</p>
    <div class="table-wrap">
      <table v-if="mode==='targetings'" aria-label="投放词与商品定向">
        <thead>
          <tr>
            <th>投放对象 / 类型</th><th>匹配 / 状态</th>
            <SortHead :filters="filters" :fields="{bid:'当前竞价'}" @sort="$emit('sort',$event)"/>
            <SortHead :filters="filters" :fields="{suggested_bid:'西柚建议竞价'}" @sort="$emit('sort',$event)"/>
            <SortHead :filters="filters" :fields="{aba:'ABA',weekly:'周搜索量'}" @sort="$emit('sort',$event)"/>
            <SortHead :filters="filters" :fields="{difficulty:'竞争难度'}" @sort="$emit('sort',$event)"/>
            <SortHead :filters="filters" :fields="{impressions:'曝光',clicks:'点击'}" @sort="$emit('sort',$event)"/>
            <SortHead :filters="filters" :fields="{cpc:'CPC'}" @sort="$emit('sort',$event)"/>
            <SortHead :filters="filters" :fields="{spend:'花费'}" @sort="$emit('sort',$event)"/>
            <SortHead :filters="filters" :fields="{orders:'订单',sales:'销售额'}" @sort="$emit('sort',$event)"/>
            <SortHead :filters="filters" :fields="{acos:'ACOS'}" @sort="$emit('sort',$event)"/>
          </tr>
        </thead>
        <tbody>
          <tr v-for="(row,i) in rows" :key="i">
            <td><strong>{{ row.text || '—' }}</strong><small>{{ label(row.kind) }}</small></td>
            <td>{{ label(row.match_type) }}<small>{{ label(row.status) }}</small></td>
            <td class="num">{{usd(row.bid)}}</td>
            <td class="num">
              <b>{{usd(row.suggested_bid)}}</b><small v-if="difference(row)">{{ difference(row) }}</small>
              <div v-if="row.rank" class="ranks">
                <small>自然 <RankBadge :rank="row.rank.organic" :page="row.rank.organic_page"
                  :page-rank="row.rank.organic_page_rank" :status="row.rank.status"/></small>
                <small>广告 <RankBadge :rank="row.rank.advertising" :page="row.rank.ad_page"
                  :page-rank="row.rank.ad_page_rank" :status="row.rank.status"/></small>
              </div>
              <small v-if="row.observed_at">采样 {{ stamp(row.observed_at) }}</small>
              <small v-else-if="row.bid_status==='failed'">查询失败</small>
            </td>
            <td class="num">{{ number(row.aba) }}<small>{{ number(row.weekly) }}</small></td><td class="num">{{ number(row.difficulty,2) }}</td>
            <td class="num">{{number(row.impressions)}}<small>{{number(row.clicks)}} 点击</small></td>
            <td class="num">{{usd(row.cpc)}}</td><td class="num">{{usd(row.spend)}}</td>
            <td class="num">{{number(row.orders)}} 单<small>{{usd(row.sales)}}</small></td><td class="num">{{pct(row.acos)}}</td>
          </tr>
        </tbody>
      </table>
      <table v-else aria-label="已生效否定词">
        <thead><tr><th>否定对象</th><th>类型</th><th>作用层级</th><th>来源</th><th>生效时间（美西）</th><th>观测于（美西）</th></tr></thead>
        <tbody>
          <tr v-for="(row,i) in rows" :key="i">
            <td><strong>{{ row.text || '—' }}</strong></td>
            <td><span class="badge danger">{{ label(row.match_type || row.kind) }}</span></td>
            <td>{{ label(row.level) }}</td><td>{{ label(row.source) }}</td><td>{{ stamp(row.effective_at) }}</td>
            <td>{{ stamp(row.observed_at) }}</td>
          </tr>
        </tbody>
      </table>
    </div>
  </section>
</template>
<style scoped>
.table-wrap{max-height:max(420px,calc(100vh - 415px))}
th,td{font-size:12px;padding:9px}
th:first-child,td:first-child{position:sticky;left:0;box-shadow:3px 0 7px -5px #0f172a44}
th:first-child{z-index:2}
strong{white-space:normal;overflow-wrap:anywhere;display:block;min-width:135px;max-width:240px}
b{color:var(--accent)}
small{display:block;color:var(--muted)}
.ranks{display:flex;gap:6px;justify-content:flex-end;margin-block:3px}
</style>
