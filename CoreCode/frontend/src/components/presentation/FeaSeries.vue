<template>
  <div class="fea-series">
    <div class="legend">
      <span v-for="(k, i) in keys" :key="k" class="lg">
        <i :style="{ background: COLORS[i] }"></i>{{ tr(channels[k], lang) }}
        <small>{{ channels[k].en }}</small>
      </span>
    </div>
    <svg
      ref="svg"
      :viewBox="`0 0 ${W} ${H}`"
      class="plot"
      @pointermove="onMove"
      @pointerleave="hover = null"
    >
      <!-- 表情段底色 + 段名 -->
      <g v-for="s in data.segments" :key="s.emotion">
        <rect :x="x(s.t0)" :y="M.t" :width="x(s.t1) - x(s.t0)" :height="H - M.t - M.b" class="seg" />
        <text :x="(x(s.t0) + x(s.t1)) / 2" :y="M.t - 10" class="seg-label">{{ tr(emotions[s.emotion], lang) }}</text>
      </g>
      <!-- 网格与 y 轴 -->
      <g v-for="v in yTicks" :key="'y' + v">
        <line :x1="M.l" :x2="W - M.r" :y1="y(v)" :y2="y(v)" class="grid" />
        <text :x="M.l - 10" :y="y(v) + 5" class="tick" text-anchor="end">{{ v.toFixed(1) }}</text>
      </g>
      <g v-for="v in xTicks" :key="'x' + v">
        <text :x="x(v)" :y="H - M.b + 24" class="tick" text-anchor="middle">{{ v }}</text>
      </g>
      <text :x="W - M.r" :y="H - 6" class="axis-name" text-anchor="end">{{ lang === 'ja' ? '時間（秒）' : '时间（秒）' }}</text>
      <line :x1="M.l" :x2="W - M.r" :y1="y(0)" :y2="y(0)" class="baseline" />
      <!-- 曲线 -->
      <path
        v-for="(k, i) in keys"
        :key="k"
        :d="paths[k]"
        :stroke="COLORS[i]"
        class="line"
      />
      <!-- 悬停：十字线 + 各序列取值 -->
      <g v-if="hover">
        <line :x1="x(hover.t)" :x2="x(hover.t)" :y1="M.t" :y2="H - M.b" class="cross" />
        <circle
          v-for="(k, i) in keys"
          :key="'d' + k"
          :cx="x(hover.t)"
          :cy="y(data.series[k][hover.i])"
          r="5"
          :fill="COLORS[i]"
          class="dot"
        />
      </g>
    </svg>
    <div v-if="hover" class="tip" :style="tipStyle">
      <div class="tip-t">{{ hover.t.toFixed(1) }} s</div>
      <div v-for="row in hoverRows" :key="row.k" class="tip-row">
        <i :style="{ background: row.c }"></i><span>{{ row.name }}</span><b>{{ row.v.toFixed(2) }}</b>
      </div>
    </div>
  </div>
</template>

<script setup>
// pilot01 表演表情段的 blendshape 时序（tools/build_presentation_assets.py → fea_pilot.json）。
// 颜色取深色分类色板前 5 槽（dataviz validate_palette：深色底 #121317 全部通过）；5 条线 → 图例常驻 + 悬停十字线。
import { computed, ref } from 'vue'
import { tr } from '../../presentation/deck.js'

const props = defineProps({
  data: { type: Object, required: true },
  channels: { type: Object, required: true },
  emotions: { type: Object, required: true },
  lang: { type: String, default: 'zh' },
})

const COLORS = ['#3987e5', '#d95926', '#199e70', '#c98500', '#d55181']
const W = 900
const H = 400
const M = { l: 52, r: 16, t: 40, b: 40 }

const svg = ref(null)
const hover = ref(null)

const keys = computed(() => Object.keys(props.data.series))
const tMax = computed(() => props.data.t[props.data.t.length - 1] || 1)
const yMax = computed(() => {
  let m = 0
  for (const k of keys.value) for (const v of props.data.series[k]) m = Math.max(m, v)
  return Math.max(0.1, Math.ceil(m * 10) / 10)
})
const x = (t) => M.l + (t / tMax.value) * (W - M.l - M.r)
const y = (v) => H - M.b - (v / yMax.value) * (H - M.t - M.b)
const yTicks = computed(() => {
  const out = []
  for (let v = 0; v <= yMax.value + 1e-9; v += 0.1) out.push(Math.round(v * 10) / 10)
  return out
})
const xTicks = computed(() => {
  const out = []
  for (let v = 0; v <= tMax.value; v += 5) out.push(v)
  return out
})
const paths = computed(() => {
  const t = props.data.t
  const out = {}
  for (const k of keys.value) {
    out[k] = props.data.series[k].map((v, i) => `${i ? 'L' : 'M'}${x(t[i]).toFixed(1)},${y(v).toFixed(1)}`).join('')
  }
  return out
})

function onMove(e) {
  const el = svg.value
  if (!el) return
  const pt = el.createSVGPoint()
  pt.x = e.clientX
  pt.y = e.clientY
  const p = pt.matrixTransform(el.getScreenCTM().inverse())
  if (p.x < M.l || p.x > W - M.r) { hover.value = null; return }
  const tt = ((p.x - M.l) / (W - M.l - M.r)) * tMax.value
  const ts = props.data.t
  let lo = 0, hi = ts.length - 1
  while (hi - lo > 1) {
    const mid = (lo + hi) >> 1
    if (ts[mid] < tt) lo = mid
    else hi = mid
  }
  const i = Math.abs(ts[lo] - tt) < Math.abs(ts[hi] - tt) ? lo : hi
  hover.value = { i, t: ts[i] }
}

const hoverRows = computed(() => {
  if (!hover.value) return []
  return keys.value
    .map((k, n) => ({ k, c: COLORS[n], name: tr(props.channels[k], props.lang), v: props.data.series[k][hover.value.i] }))
    .sort((a, b) => b.v - a.v)
})
const tipStyle = computed(() => {
  if (!hover.value) return {}
  const px = (x(hover.value.t) / W) * 100
  return px > 60 ? { right: `${100 - px + 2}%` } : { left: `${px + 2}%` }
})
</script>

<style scoped>
.fea-series { position: relative; }
.legend {
  display: flex;
  flex-wrap: wrap;
  gap: 6px 22px;
  margin-bottom: 6px;
  font-size: 17px;
  color: var(--p-text);
}
.lg { display: inline-flex; align-items: center; gap: 8px; }
.lg i { width: 18px; height: 4px; border-radius: 2px; display: inline-block; }
.lg small { color: var(--p-muted); font-size: 13px; }
.plot { width: 100%; height: auto; display: block; overflow: visible; }
.seg { fill: rgba(255, 255, 255, 0.045); }
.seg-label { fill: var(--p-text); font-size: 17px; text-anchor: middle; font-weight: 600; }
.grid { stroke: #262830; stroke-width: 1; }
.baseline { stroke: #4a4d57; stroke-width: 1; }
.tick { fill: var(--p-muted); font-size: 14px; }
.axis-name { fill: var(--p-muted); font-size: 14px; }
.line { fill: none; stroke-width: 2; stroke-linejoin: round; stroke-linecap: round; }
.cross { stroke: #8b8d94; stroke-width: 1; stroke-dasharray: 3 3; }
.dot { stroke: var(--p-bg); stroke-width: 2; }
.tip {
  position: absolute;
  top: 70px;
  min-width: 200px;
  padding: 10px 12px;
  background: rgba(20, 21, 26, 0.96);
  border: 1px solid #33363f;
  border-radius: 8px;
  font-size: 15px;
  color: var(--p-text);
  pointer-events: none;
}
.tip-t { color: var(--p-muted); margin-bottom: 4px; }
.tip-row { display: flex; align-items: center; gap: 8px; line-height: 1.6; }
.tip-row i { width: 10px; height: 10px; border-radius: 50%; display: inline-block; }
.tip-row span { flex: 1; }
.tip-row b { font-weight: 600; font-variant-numeric: tabular-nums; }
</style>
