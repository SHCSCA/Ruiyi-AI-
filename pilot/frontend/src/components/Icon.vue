<script setup lang="ts">
const paths = {
  workspace: 'M3 3h7v7H3z M14 3h7v7h-7z M3 14h7v7H3z M14 14h7v7h-7z',
  folder: 'M3 7V4h6l3 3h9v13H3z M3 10h18',
  shield: 'M12 2 3.5 5.5v5c0 6.5 5.2 10 8.5 11.5 3.3-1.5 8.5-5 8.5-11.5v-5z M8 12l2.5 2.5L16 9',
  arrow: 'M5 12h14 M13 6l6 6-6 6',
  upRight: 'M6 18 18 6 M6 6h12v12',
  down: 'm6 9 6 6 6-6',
  user: 'M8 8a4 4 0 1 1 8 0 4 4 0 1 1-8 0M4 21a8 7 0 0 1 16 0',
  lock: 'M5 10h14v11H5z M8 10V7a4 4 0 1 1 8 0v3 M12 15v2',
  logout: 'M10 4H4v16h6 M9 12h12 M16 7l5 5-5 5',
  x: 'M6 6l12 12 M18 6 6 18',
  error: 'M21 12a9 9 0 1 1-18 0 9 9 0 1 1 18 0 M12 7v6 M12 17h.01',
  eye: 'M2 12Q12-3 22 12 12 27 2 12 M15 12a3 3 0 1 1-6 0 3 3 0 1 1 6 0',
  eyeOff: 'M3 3l18 18 M3 12q2-3 4-4 M3 12q6 9 14 5 M11 5q6-1 11 7l-2 3',
  clock: 'M21 12a9 9 0 1 1-18 0 9 9 0 1 1 18 0 M12 7v6l4 2',
  refresh: 'M19 9a8 8 0 1 0 0 7 M19 4v5h-5',
}
defineProps<{ name: keyof typeof paths; size?: number }>()
</script>

<template>
  <svg :width="size ?? 17" :height="size ?? 17" viewBox="0 0 24 24" fill="none" stroke="currentColor"
    stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
    <path :d="paths[name]" />
  </svg>
</template>
