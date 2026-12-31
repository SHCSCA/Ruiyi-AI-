<script setup lang="ts">
import type { RankTimes } from './keywordData'
import { queryTime } from './rankDisplay'
defineProps<{row:RankTimes}>()
</script>
<template>
  <dl class="rank-times">
    <div>
      <dt>最近查询</dt>
      <dd :data-last-query="row.last_query_at||''">
        <time v-if="row.last_query_at" :datetime="row.last_query_at">{{queryTime(row.last_query_at)}}</time>
        <template v-else>尚未查询</template>
      </dd>
    </div>
    <div>
      <dt>最近有排名日</dt>
      <dd :data-last-ranked="row.last_ranked_day||''">
        <time v-if="row.last_ranked_day" :datetime="row.last_ranked_day">{{row.last_ranked_day}}</time>
        <template v-else>近 30 天暂无排名</template>
      </dd>
    </div>
  </dl>
</template>
<style scoped>
.rank-times{display:grid;gap:2px;color:var(--muted);font-size:11.5px;line-height:1.45;margin-top:5px}
.rank-times div{display:flex;align-items:baseline;flex-wrap:wrap;gap:0 6px}
.rank-times dd{color:var(--secondary);margin:0;overflow-wrap:anywhere}
</style>
