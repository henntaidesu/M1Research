<template>
  <div class="heat">
    <table>
      <thead>
        <tr>
          <th></th>
          <th v-for="h in rows" :key="h.emotion" :class="{ flagged: h.paused }">
            {{ tr(emotions[h.emotion], lang) }}<sup v-if="h.paused">*</sup>
          </th>
        </tr>
      </thead>
      <tbody>
        <tr v-for="c in cols" :key="c">
          <th class="rowh">{{ tr(channels[c], lang) }}</th>
          <td
            v-for="h in rows"
            :key="h.emotion + c"
            :style="cellStyle(h.values[c])"
            :title="`${tr(emotions[h.emotion], lang)} · ${channels[c].en}: ${fmt(h.values[c])}`"
          >{{ fmt(h.values[c]) }}</td>
        </tr>
      </tbody>
    </table>
    <div class="scale">
      <span>0</span>
      <i :style="{ background: `linear-gradient(90deg, ${RAMP.join(',')})` }"></i>
      <span>{{ VMAX.toFixed(1) }}+</span>
    </div>
  </div>
</template>

<script setup>
// 表演表情 × 面部通道的平均激活。顺序色阶：单一蓝色，深 → 浅（深色底上接近 0 的值退向底色）。
import { computed } from 'vue'
import { tr } from '../../presentation/deck.js'

const props = defineProps({
  data: { type: Object, required: true },
  channels: { type: Object, required: true },
  emotions: { type: Object, required: true },
  lang: { type: String, default: 'zh' },
  cols: { type: Array, default: () => ['smile', 'cheek', 'lid_tight', 'brow_lower', 'upper_lip', 'nose', 'lip_depress', 'brow_raise'] },
})

const RAMP = ['#161c27', '#173a66', '#1c5cab', '#3987e5', '#86b6ef', '#cde2fb']
const VMAX = 0.5
const rows = computed(() => props.data.heatmap)

function hex(h) { return [1, 3, 5].map((i) => parseInt(h.slice(i, i + 2), 16)) }
function color(v) {
  const t = Math.max(0, Math.min(1, v / VMAX)) * (RAMP.length - 1)
  const i = Math.min(Math.floor(t), RAMP.length - 2)
  const f = t - i
  const a = hex(RAMP[i]), b = hex(RAMP[i + 1])
  return `rgb(${a.map((x, n) => Math.round(x + (b[n] - x) * f)).join(',')})`
}
function cellStyle(v) {
  if (v == null) return { background: 'repeating-linear-gradient(45deg,#1a1b20 0 6px,#22242a 6px 12px)', color: '#8b8d94' }
  return { background: color(v), color: v / VMAX > 0.62 ? '#0b0c0f' : '#e8e8ea' }
}
function fmt(v) { return v == null ? '—' : v.toFixed(2).replace(/^0/, '') }
</script>

<style scoped>
.heat { font-size: 15px; color: var(--p-text); }
table { border-collapse: separate; border-spacing: 2px; width: 100%; }
th { font-weight: 600; font-size: 15px; padding: 4px 2px; color: var(--p-text); }
th.flagged { color: #e8b04a; }
.rowh { text-align: right; padding-right: 10px; white-space: nowrap; font-weight: 500; color: var(--p-muted); }
td {
  height: 34px;
  min-width: 54px;
  text-align: center;
  border-radius: 4px;
  font-variant-numeric: tabular-nums;
}
.scale { display: flex; align-items: center; gap: 8px; justify-content: flex-end; margin-top: 8px; color: var(--p-muted); font-size: 13px; }
.scale i { width: 160px; height: 8px; border-radius: 4px; display: inline-block; }
</style>
