<template>
  <section class="slide" :class="['s-' + slide.id, { preview }]">
    <!-- ───────── 封面 ───────── -->
    <template v-if="slide.id === 'title'">
      <div class="bleed">
        <PanoSphere :src="A('pano/S11.jpg')" :preview="preview" :active="active" :auto-rotate="2" :lon="30" :lat="8" :fov="78" />
      </div>
      <div class="bleed shade-left"></div>
      <div class="cover">
        <div class="cover-kicker">{{ t(meta.kicker) }} · {{ meta.date }}</div>
        <h1>{{ t(meta.title) }}</h1>
        <p class="cover-sub">{{ t(meta.subtitle) }}</p>
      </div>
      <div class="cover-credit">{{ t(sceneById.S11) }} —{{ lang === 'ja' ? '予備計測で使用した AI 生成 360° 刺激' : '预备计测所用的 AI 生成 360° 刺激' }}</div>
    </template>

    <template v-else>
      <template v-if="slide.id === 'summary'">
        <div class="bleed">
          <PanoSphere :src="A('pano/S22.jpg')" :preview="preview" :active="active" :auto-rotate="1.6" :interactive="false" :lat="6" />
        </div>
        <div class="bleed shade-all"></div>
      </template>
      <header class="hd">
        <div v-if="sec" class="kicker">{{ sec.no }} · {{ t(sec) }}</div>
        <h2>{{ t(slide.title) }}</h2>
      </header>

      <!-- 研究背景 -->
      <div v-if="slide.id === 'bg'" class="body">
        <div class="grid3">
          <div v-for="(p, i) in slide.points" :key="i" class="card">
            <div class="tk-tag">{{ t(p.head) }}</div>
            <p class="pt-body">{{ t(p.body) }}</p>
          </div>
        </div>
        <div class="rbar">
          <div class="rbar-title">{{ t(slide.barTitle) }}</div>
          <div class="rbar-track">
            <div v-for="r in slide.bar" :key="r.key" class="rbar-seg" :style="{ flex: r.n, background: REGION_STYLE[r.key].color }">{{ t(r.n >= 20 ? REGION_STYLE[r.key] : REGION_STYLE[r.key].short) }} {{ r.n }}</div>
          </div>
        </div>
        <div class="callout bg-take">{{ t(slide.takeaway) }}</div>
      </div>

      <!-- 研究目的 -->
      <div v-else-if="slide.id === 'aim'" class="body">
        <p class="statement aim-st">{{ t(slide.statement) }}</p>
        <div class="aim-scope">
          <span v-for="(s, i) in slide.scope" :key="i"><b>{{ t(s.k) }}</b>{{ t(s.v) }}</span>
        </div>
        <div class="grid3 mt aim-grid">
          <div v-for="(q, i) in slide.qs" :key="i" class="card">
            <div class="tk-tag">{{ '①②③'[i] }} {{ t(q.head) }}</div>
            <p class="pt-body">{{ t(q.body) }}</p>
          </div>
        </div>
        <div class="callout bg-take">{{ t(slide.rule) }}</div>
      </div>

      <!-- 研究的意义与应用 -->
      <div v-else-if="slide.id === 'apps'" class="body">
        <div class="app-values">
          <div v-for="(v, i) in slide.values" :key="i" class="callout app-val"><b>{{ '①②'[i] }}</b>{{ t(v) }}</div>
        </div>
        <div class="grid3 app-grid">
          <div v-for="(c, i) in slide.cards" :key="i" class="card app-card">
            <div class="tk-tag">{{ t(c.head) }}</div>
            <p>{{ t(c.body) }}</p>
          </div>
        </div>
        <p class="caveat app-premise">{{ t(slide.premise) }}</p>
      </div>

      <!-- 前回以降的进展 -->
      <div v-else-if="slide.id === 'recap'" class="body">
        <div class="recap">
          <div class="card">
            <h3 class="card-title muted-title">{{ t(slide.last.head) }}</h3>
            <ul class="dots">
              <li v-for="(it, i) in slide.last.items" :key="i">{{ t(it) }}</li>
            </ul>
          </div>
          <div class="recap-arrow">→</div>
          <div class="card hl">
            <h3 class="card-title">{{ t(slide.today.head) }}</h3>
            <ul class="plain-list">
              <li v-for="(it, i) in slide.today.items" :key="i">{{ t(it) }}</li>
            </ul>
          </div>
        </div>
      </div>

      <!-- 最近的相关研究 -->
      <div v-else-if="slide.id === 'related'" class="body">
        <table class="rw">
          <thead><tr><th v-for="c in t(slide.cols)" :key="c">{{ c }}</th></tr></thead>
          <tbody>
            <tr v-for="(r, i) in slide.rows" :key="i">
              <td class="rw-name"><b>{{ r.name }}</b><small>{{ r.cite }}</small></td>
              <td v-for="(c, j) in t(r.cells)" :key="j" :class="{ 'rw-find': j === 2 }">{{ c }}</td>
            </tr>
          </tbody>
        </table>
        <div class="callout rw-ours mt-s">{{ t(slide.ours) }}</div>
      </div>

      <!-- 改进一览 -->
      <div v-else-if="slide.id === 'changes'" class="body">
        <table class="chg">
          <thead>
            <tr><th>{{ t(slide.cols)[0] }}</th><th></th><th>{{ t(slide.cols)[1] }}</th><th>{{ t(slide.cols)[2] }}</th></tr>
          </thead>
          <tbody>
            <tr v-for="(r, i) in slide.rows" :key="i">
              <td class="chg-before">{{ t(r.before) }}</td>
              <td class="chg-arrow">→</td>
              <td class="chg-after">{{ t(r.after) }}</td>
              <td><span class="badge" :class="r.state">{{ t(slide.states[r.state]) }}</span></td>
            </tr>
          </tbody>
        </table>
      </div>

      <!-- 短流程 -->
      <div v-else-if="slide.id === 'flow'" class="body">
        <div class="len">
          <div v-for="(f, k) in { before: slide.before, after: slide.after }" :key="k" class="len-row" :class="k">
            <div class="len-head">{{ t(f.head) }}</div>
            <div class="len-track">
              <div class="len-bar" :style="{ width: (f.minutes / 40) * 100 + '%' }">
                <span class="len-label">{{ t(f.label) }}</span>
              </div>
              <div v-if="f.cap" class="len-cap" :style="{ left: (f.cap / 40) * 100 + '%' }">
                <span>{{ t(slide.capLabel) }} {{ f.cap }} {{ t(slide.unit) }}</span>
              </div>
            </div>
            <div class="len-val"><b>{{ f.minutes }}</b> {{ t(slide.unit) }}<small>{{ t(slide.expected) }}</small></div>
          </div>
          <div class="len-axis">
            <span v-for="m in [0, 10, 20, 30, 40]" :key="m" :style="{ left: (m / 40) * 100 + '%' }">{{ m }}</span>
          </div>
        </div>
        <div class="flow-low mt">
          <div class="card">
            <h3 class="card-title">{{ t(slide.trialHead) }}</h3>
            <div class="tbar">
              <div v-for="p in slide.trial" :key="p.k" class="tseg" :class="p.k" :style="{ flex: p.s }">
                <span>{{ t(p) }}</span>
              </div>
            </div>
            <div class="tbar-axis"><span style="left: 3.2%">2 s</span><span style="left: 19.4%">12 s</span><span style="left: 100%">60 s</span></div>
          </div>
          <ul class="dots">
            <li v-for="(p, i) in slide.points" :key="i">{{ t(p) }}</li>
          </ul>
        </div>
      </div>

      <!-- DEMO -->
      <div v-else-if="slide.id === 'demo'" class="body demo">
        <div class="demo-view">
          <template v-if="liveOn">
            <img v-if="liveSrc" v-stop-stream :src="liveSrc" class="live-img" alt="" @error="link && link.reconnect()" />
            <div v-if="liveState !== 'live'" class="live-wait">{{ t(slide.states[liveState]) }}</div>
            <div class="demo-tag"><i class="dot-live" :class="{ on: liveState === 'live' }"></i>{{ t(slide.live) }}</div>
          </template>
          <template v-else>
            <PanoSphere :src="A('pano/S11.jpg')" :video="A('video/S11.mp4')" :preview="preview" :active="active" :auto-rotate="4" :fov="82" />
            <div class="demo-tag">{{ t(slide.preview) }} · {{ t(sceneById.S11) }}</div>
            <div class="demo-hint">{{ ui.dragHint }}</div>
          </template>
        </div>
        <div class="demo-side">
          <ol class="demo-steps">
            <li v-for="(s, i) in slide.steps" :key="i"><span class="num">{{ i + 1 }}</span>{{ t(s) }}</li>
          </ol>
          <div class="demo-actions">
            <button class="btn" @click="toggleLive">{{ liveOn ? t(slide.liveOff) : t(slide.liveOn) }}</button>
            <a class="btn ghost" :href="consoleHref" target="_blank" rel="noopener">{{ ui.openConsole }} ↗</a>
          </div>
        </div>
      </div>

      <!-- 结果：概况 -->
      <div v-else-if="slide.id === 'res-overview'" class="body">
        <template v-if="data">
          <div class="tiles">
            <div class="tile"><b>{{ data.totals.sessions }}</b><span>{{ t(slide.tiles.sessions) }}</span></div>
            <div class="tile"><b>{{ data.totals.stim_trials }}</b><span>{{ t(slide.tiles.stim) }}</span></div>
            <div class="tile"><b>{{ data.totals.rated }}</b><span>{{ t(slide.tiles.rated) }}</span></div>
            <div class="tile wide"><b>{{ data.totals.sensor_hz?.median }}<small> Hz</small></b><span>{{ t(slide.tiles.hz) }}</span></div>
            <div class="tile"><b>{{ data.totals.auto_pauses }}</b><span>{{ t(slide.tiles.pauses) }}</span></div>
            <div class="tile"><b>{{ data.totals.voice }}</b><span>{{ t(slide.tiles.voice) }}</span></div>
          </div>
          <table class="sess mt">
            <thead><tr><th v-for="c in t(slide.cols)" :key="c">{{ c }}</th></tr></thead>
            <tbody>
              <tr v-for="(s, i) in data.sessions" :key="i">
                <td class="mono-num">{{ i + 1 }}</td>
                <td>{{ t(slide.startSrc[s.start_src] || slide.startSrc.web) }}</td>
                <td class="mono-num">{{ s.stimulus_s }} s × {{ s.n_planned }}</td>
                <td class="mono-num">{{ s.est_expected_s ? Math.round(s.est_expected_s / 60) + (lang === 'ja' ? ' 分' : ' 分钟') : '—' }}</td>
                <td>{{ fill(t(slide.trialsWord), { n: s.n_stim, r: s.n_rated }) }}</td>
                <td><span class="badge" :class="s.end === 'done' ? 'device' : 'stop'">{{ s.end === 'done' ? t(slide.done) : t(slide.stopped) }}</span></td>
              </tr>
            </tbody>
          </table>
          <p class="caveat mt-s">{{ t(slide.caveat) }}</p>
        </template>
        <div v-else class="loading">…</div>
      </div>

      <!-- 结果①：时间精度 -->
      <div v-else-if="slide.id === 'res-timing'" class="body">
        <svg v-if="data" viewBox="0 0 1440 400" class="strip">
          <line v-for="g in [0, 100, 200, 300, 400]" :key="g" :x1="sx(g)" :x2="sx(g)" y1="20" y2="350" class="grid" />
          <text v-for="g in [0, 100, 200, 300, 400]" :key="'a' + g" :x="sx(g)" y="378" class="ax" text-anchor="middle">{{ g }}</text>
          <text :x="sx(400) + 10" y="378" class="ax">{{ t(slide.axis) }}</text>
          <g v-for="(r, i) in slide.rows" :key="r.key" :transform="`translate(0, ${60 + i * 110})`">
            <text x="0" y="6" class="row-l">{{ t(r) }}</text>
            <text x="0" y="34" class="row-s">n = {{ data.timing[r.key]?.n }} · {{ t(slide.median) }} {{ data.timing[r.key]?.median }} ms · {{ t(slide.max) }} {{ data.timing[r.key]?.max }} ms</text>
            <line :x1="sx(0)" :x2="sx(400)" y1="0" y2="0" class="track" />
            <circle
              v-for="(v, j) in data.timing[r.key]?.values || []"
              :key="j"
              :cx="sx(v)"
              :cy="jitter(j)"
              r="8"
              class="dot"
            ><title>{{ v }} ms</title></circle>
            <line :x1="sx(data.timing[r.key]?.median)" :x2="sx(data.timing[r.key]?.median)" y1="-26" y2="26" class="med" />
          </g>
        </svg>
        <div v-else class="loading">…</div>
        <div class="grid2 mt-s">
          <div v-for="(k, i) in slide.takeaways" :key="i" class="card take">{{ t(k) }}</div>
        </div>
      </div>

      <!-- 结果②：区域占比 -->
      <div v-else-if="slide.id === 'res-regions'" class="body">
        <div v-if="data" class="reg">
          <div>
            <h3 class="col-title">{{ t(slide.barsTitle) }}</h3>
            <div class="legend">
              <span v-for="(r, k) in REGION_STYLE" :key="k"><i :style="{ background: r.color }"></i>{{ t(r) }}</span>
            </div>
            <div v-for="b in slide.bars" :key="b.key" class="sbar-row">
              <div class="sbar-name">{{ t(b) }}</div>
              <div class="sbar">
                <div
                  v-for="(r, k) in REGION_STYLE"
                  :key="k"
                  class="seg"
                  :style="{ flex: data.regions[b.key]?.[k] || 0, background: r.color }"
                  :title="`${t(r)} ${pct(data.regions[b.key]?.[k])}`"
                >
                  <span v-if="(data.regions[b.key]?.[k] || 0) >= 0.06">{{ pct(data.regions[b.key]?.[k]) }}</span>
                </div>
              </div>
            </div>
            <ul class="dots mt-s">
              <li v-for="(m, i) in slide.implications" :key="i">{{ t(m) }}</li>
            </ul>
          </div>
          <div class="card smile">
            <h3 class="card-title small-t">{{ t(slide.smileTitle) }}</h3>
            <div class="hero">
              <div><b>{{ data.smile.posed_happy?.toFixed(2) }}</b><span>{{ t(slide.smilePosed) }}</span></div>
              <div>
                <b>{{ data.smile.spont_p95?.median?.toFixed(2) }}</b>
                <span>{{ t(slide.smileSpont) }} · {{ t(slide.median) }}</span>
                <small>{{ t(slide.max) }} {{ data.smile.spont_p95?.max?.toFixed(2) }} · n = {{ data.smile.spont_p95?.n }}</small>
              </div>
            </div>
            <svg viewBox="0 0 420 118" class="mini">
              <line v-for="g in [0, 0.2, 0.4, 0.6]" :key="g" :x1="mx(g)" :x2="mx(g)" y1="4" y2="92" class="grid" />
              <text v-for="g in [0, 0.2, 0.4, 0.6]" :key="'m' + g" :x="mx(g)" y="112" class="ax-s" text-anchor="middle">{{ g }}</text>
              <rect :x="mx(0)" y="14" :width="mx(data.smile.posed_happy || 0) - mx(0)" height="22" rx="4" class="mini-bar"><title>{{ data.smile.posed_happy }}</title></rect>
              <circle v-for="(v, j) in data.smile.spont_p95?.values || []" :key="j" :cx="mx(v)" :cy="66 + ((j % 3) - 1) * 9" r="6" class="mini-dot"><title>{{ v }}</title></circle>
            </svg>
            <p class="caveat">{{ t(slide.caveat) }}</p>
          </div>
        </div>
        <div v-else class="loading">…</div>
      </div>

      <!-- 结果③：各试次时序 -->
      <div v-else-if="slide.id === 'res-trials'" class="body">
        <div v-if="data" class="multi">
          <div v-for="(tr, i) in data.trials.slice(-7)" :key="i" class="panel">
            <div class="panel-h">
              <b>{{ t(sceneById[tr.scene]) || '—' }}</b>
            </div>
            <svg viewBox="0 0 340 214" class="trace">
              <line v-for="g in [-0.2, 0, 0.2, 0.4]" :key="g" x1="28" x2="336" :y1="ty(g)" :y2="ty(g)" :class="g === 0 ? 'zero' : 'grid'" />
              <text v-for="g in [-0.2, 0, 0.2, 0.4]" :key="'y' + g" x="24" :y="ty(g) + 4" class="ax-s" text-anchor="end">{{ g }}</text>
              <line :x1="tx(0)" :x2="tx(0)" y1="6" y2="194" class="onset" />
              <line v-if="tr.rating_open_s != null" :x1="tx(tr.rating_open_s)" :x2="tx(tr.rating_open_s)" y1="6" y2="194" class="ropen" />
              <path v-for="(st, k) in TRACE_STYLE" :key="k" :d="tracePath(tr, k)" class="tline" :style="{ stroke: REGION_STYLE[st.region].color }" />
              <text v-for="s in [0, 10, 20, 30]" :key="'x' + s" :x="tx(s)" y="210" class="ax-s" text-anchor="middle">{{ s }}{{ s === 30 ? ' s' : '' }}</text>
            </svg>
          </div>
          <div class="panel legend-panel">
            <div v-for="(st, k) in TRACE_STYLE" :key="k" class="lg"><i :style="{ background: REGION_STYLE[st.region].color }"></i>{{ t(st) }}</div>
            <div class="lg"><i class="vl"></i>{{ t(slide.onset) }}（0 {{ t(slide.sec) }}）</div>
            <div class="lg"><i class="vl dash"></i>{{ t(slide.ratingOpen) }}</div>
          </div>
        </div>
        <div v-else class="loading">…</div>
      </div>

      <!-- 模拟数据的解析示例 -->
      <div v-else-if="slide.id === 'res-sim'" class="body">
        <template v-if="data?.sim_demo">
          <div class="sim-head">
            <p class="caveat">{{ fill(t(slide.caveat), { s: data.sim_demo.subjects, r: Math.round(data.sim_demo.sessions / data.sim_demo.subjects), n: data.sim_demo.trials, u: data.sim_demo.n_used }) }}</p>
          </div>
          <div class="sim-grid">
            <div class="sim-left">
              <div class="legend">
                <span v-for="(g, k) in SIM_GROUP" :key="k"><i :style="{ background: g.color }"></i>{{ t(g) }}（{{ data.sim_demo.n_group[k] }}）</span>
              </div>
              <div v-for="ch in slide.channels" :key="ch.key" class="card sim-card">
                <h3 class="card-title small-t">{{ t(ch) }}</h3>
                <svg viewBox="0 0 560 150" class="sim-svg">
                  <line v-for="g in ch.ticks" :key="g" x1="46" x2="540" :y1="cy(g, ch)" :y2="cy(g, ch)" :class="g === 0 ? 'zero' : 'grid'" />
                  <text v-for="g in ch.ticks" :key="'y' + g" x="40" :y="cy(g, ch) + 4" class="ax-s" text-anchor="end">{{ g }}</text>
                  <line :x1="cx(0)" :x2="cx(0)" y1="8" y2="124" class="onset" />
                  <text v-for="x in [0, 10, 20, 30]" :key="'x' + x" :x="cx(x)" y="144" class="ax-s" text-anchor="middle">{{ x }}{{ x === 30 ? ' s' : '' }}</text>
                  <g v-for="(g, k) in SIM_GROUP" :key="k">
                    <path :d="simPath(data.sim_demo.curves[k][ch.key], ch)" class="sline" :style="{ stroke: g.color }" />
                    <path :d="simPath(data.sim_demo.curves[k][ch.key], ch)" class="hit"><title>{{ t(g) }}：{{ simPeak(data.sim_demo.curves[k][ch.key]) }}</title></path>
                  </g>
                </svg>
              </div>
              <div class="sim-x">{{ t(slide.xLabel) }}</div>
            </div>
            <div class="card sim-right">
              <h3 class="card-title small-t">{{ t(slide.earlyTitle) }}</h3>
              <div class="legend small-legend">
                <span v-for="(e, k) in EARLY_STYLE" :key="k"><i :class="{ dash: e.dash }" :style="{ background: e.color }"></i>{{ t(e) }}</span>
              </div>
              <svg viewBox="0 0 640 380" class="sim-svg">
                <line v-for="g in [0.4, 0.6, 0.8, 1.0]" :key="g" x1="64" x2="520" :y1="ey(g)" :y2="ey(g)" class="grid" />
                <text v-for="g in [0.4, 0.6, 0.8, 1.0]" :key="'y' + g" x="56" :y="ey(g) + 5" class="ax" text-anchor="end">{{ g.toFixed(1) }}</text>
                <text v-for="(e, i) in data.sim_demo.early" :key="'k' + i" :x="ex(i)" y="352" class="ax" text-anchor="middle">{{ e.k ?? t(slide.allLabel) }}</text>
                <text x="292" y="376" class="ax-s" text-anchor="middle">{{ t(slide.kLabel) }}</text>
                <g v-for="(st, key) in EARLY_STYLE" :key="key">
                  <polyline :points="earlyPoints(key)" fill="none" class="eline" :class="{ ref: st.dash }" :style="{ stroke: st.color }" />
                  <template v-if="!st.dash">
                    <circle v-for="(e, i) in data.sim_demo.early" :key="i" :cx="ex(i)" :cy="ey(e[key])" r="6" class="mk" :style="{ fill: st.color }">
                      <title>{{ t(st) }} · k = {{ e.k ?? t(slide.allLabel) }}：{{ e[key] }}</title>
                    </circle>
                  </template>
                  <circle :cx="530" :cy="ey(lastOf(key))" r="4" :style="{ fill: st.color }" />
                  <text x="540" :y="ey(lastOf(key)) + 5" class="dlab">{{ t(st.short) }}</text>
                </g>
              </svg>
            </div>
          </div>
        </template>
        <div v-else class="loading">…</div>
      </div>

      <!-- 今后 -->
      <div v-else-if="slide.id === 'plan'" class="body">
        <ol class="road">
          <li v-for="(s, i) in slide.steps" :key="i">
            <span class="road-when">{{ t(s.when) }}</span>
            <span class="road-dot"></span>
            <div><b>{{ t(s) }}</b><small>{{ t(s.sub) }}</small></div>
          </li>
        </ol>
      </div>

      <!-- 总结 -->
      <div v-else-if="slide.id === 'summary'" class="body">
        <div class="grid3 rel">
          <div v-for="(k, i) in slide.takeaways" :key="i" class="card glass">
            <div class="tk-tag">{{ i + 1 }} · {{ t(k.head) }}</div>
            <p>{{ t(k.body) }}</p>
          </div>
        </div>
        <div class="thanks rel">{{ t(slide.thanks) }}</div>
      </div>
    </template>

    <footer v-if="slide.id !== 'title'" class="ft">
      <span>{{ t(meta.kicker) }} · {{ t(meta.title) }}</span>
      <span class="pg">{{ index + 1 }} / {{ total }}</span>
    </footer>
  </section>
</template>

<script setup>
// 第 2 回デモ発表的版式（deck_demo2.js 的 slide.id 分支）。公共样式在 slide-base.css（与 PresentationSlide 共用）。
// 「結果」页的数字来自 public/presentation/demo2/results.json（tools/build_demo2_assets.py），经 data 传入。
// DEMO 页可切换为头显实时画面：经 USB → 本机网页 /m1view/stream（见 api/headsetView.js），离开该页即关闭，
// 头显没人看时不渲染编码。
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import PanoSphere from './PanoSphere.vue'
import { createHeadsetViewLink, vStopStream } from '../../api/headsetView.js'
import {
  ASSET, DECK_META, EARLY_STYLE, REGION_STYLE, SECTIONS, SIM_GROUP, TRACE_STYLE, UI, sceneById,
  tr as trText,
} from '../../presentation/deck_demo2.js'

const props = defineProps({
  slide: { type: Object, required: true },
  lang: { type: String, default: 'zh' },
  index: { type: Number, default: 0 },
  total: { type: Number, default: 1 },
  data: { type: Object, default: null },
  preview: { type: Boolean, default: false },
  active: { type: Boolean, default: true },
})
defineEmits(['pano'])

const meta = DECK_META
const A = ASSET
const t = (v) => trText(v, props.lang)
const ui = computed(() => UI[props.lang] || UI.zh)
const sec = computed(() => SECTIONS[props.slide.section])
const consoleHref = computed(() => (props.lang === 'ja' ? '/jp' : '/cn') + '/experiment')

const pct = (v) => (v == null ? '—' : `${Math.round(v * 100)}%`)
const fill = (s, o) => s.replace(/\{(\w+)\}/g, (_, k) => o[k] ?? '')

// ── 时间精度点图（0–400 ms）──
const sx = (ms) => 360 + (Math.max(0, Math.min(ms ?? 0, 420)) / 400) * 1000
const jitter = (j) => ((j * 7) % 5 - 2) * 4
// 嘴角幅度小图（0–0.4）
const mx = (v) => 14 + (Math.max(0, Math.min(v ?? 0, 0.6)) / 0.6) * 392

// ── 试次时序小图：x −3…30 s，y −0.3…0.45 ──
const X0 = -3, X1 = 30, Y0 = -0.3, Y1 = 0.45
const tx = (s) => 28 + ((s - X0) / (X1 - X0)) * 306
const ty = (v) => 194 - ((Math.max(Y0, Math.min(Y1, v)) - Y0) / (Y1 - Y0)) * 186
function tracePath(trial, key) {
  const ys = trial.series?.[key] || []
  let d = ''
  trial.t.forEach((s, i) => {
    if (s > X1 || ys[i] == null) return
    d += `${d ? 'L' : 'M'}${tx(s).toFixed(1)},${ty(ys[i]).toFixed(1)}`
  })
  return d
}

// ── 模拟页：快 / 不快平均时序（x −2…30 s，每个通道各自一条 y 轴）与前 k 秒曲线（y 0.3…1.0）──
const clamp = (v, lo, hi) => Math.max(lo, Math.min(hi, v))
const cx = (s) => 46 + ((s + 2) / 32) * 494
const cy = (v, ch) => 124 - ((clamp(v, ch.lo, ch.hi) - ch.lo) / (ch.hi - ch.lo)) * 114
function simPath(c, ch) {
  if (!c) return ''
  return c.t.map((s, i) => `${i ? 'L' : 'M'}${cx(s).toFixed(1)},${cy(c.y[i], ch).toFixed(1)}`).join('')
}
const simPeak = (c) => (c && c.y.length ? `max ${Math.max(...c.y).toFixed(3)}` : '—')
const ex = (i) => 64 + i * (456 / Math.max(1, (props.data?.sim_demo?.early?.length || 2) - 1))
const ey = (v) => 330 - ((clamp(v ?? 0.3, 0.3, 1) - 0.3) / 0.7) * 310
const earlyPoints = (key) => (props.data?.sim_demo?.early || []).map((e, i) => `${ex(i)},${ey(e[key])}`).join(' ')
const lastOf = (key) => {
  const e = props.data?.sim_demo?.early || []
  return e.length ? e[e.length - 1][key] : null
}

// ── DEMO：头显实时画面（只在当前页、非预览时打开）──
const liveOn = ref(false)
const liveSrc = ref('')
const liveState = ref('idle')
let link = null
function toggleLive() {
  if (props.preview) return
  liveOn.value = !liveOn.value
}
watch([liveOn, () => props.active], ([on, act]) => {
  if (on && act && !props.preview) {
    if (!link) link = createHeadsetViewLink({ onSrc: (s) => { liveSrc.value = s }, onState: (s) => { liveState.value = s } })
    link.start()
  } else if (link) {
    link.stop()
  }
})
onBeforeUnmount(() => link?.stop())
</script>

<style scoped src="./slide-base.css"></style>

<style scoped>
.mt-s { margin-top: 18px; }
.statement {
  font-size: 28px; line-height: 1.65; color: var(--p-text);
  border-left: 4px solid var(--p-accent); padding: 6px 0 6px 28px; max-width: 1420px;
}
.dots { padding-left: 24px; display: flex; flex-direction: column; gap: 12px; }
.dots li { font-size: 22px; line-height: 1.55; color: var(--p-text-2); }
.dots li::marker { color: var(--p-accent); }
.caveat { font-size: 18px; line-height: 1.55; color: var(--p-muted); }
.loading { color: var(--p-muted); font-size: 30px; }
.grid2 { display: grid; grid-template-columns: 1fr 1fr; gap: 22px; }
.badge { display: inline-block; padding: 4px 12px; border-radius: 999px; font-size: 16px; font-weight: 600; white-space: nowrap; border: 1px solid; }
.badge.device { color: #4cc79a; border-color: rgba(25, 158, 112, 0.6); background: rgba(25, 158, 112, 0.12); }
.badge.sim { color: var(--p-accent); border-color: rgba(127, 178, 255, 0.5); background: rgba(127, 178, 255, 0.1); }
.badge.stop { color: #e8b04a; border-color: rgba(201, 133, 0, 0.55); background: rgba(201, 133, 0, 0.1); }
.mono-num { font-variant-numeric: tabular-nums; white-space: nowrap; }
.muted { color: var(--p-muted); }
.small-t { font-size: 19px; color: var(--p-text-2); }

/* 回顾 */
.recap { display: grid; grid-template-columns: 1.4fr 60px 1fr; align-items: stretch; }
.recap .dots { gap: 10px; }
.recap .dots li { font-size: 20px; line-height: 1.45; }
.recap .plain-list li { font-size: 21px; }
.recap-arrow { align-self: center; text-align: center; color: var(--p-accent); font-size: 40px; }
.card.hl { border-color: rgba(127, 178, 255, 0.55); background: rgba(127, 178, 255, 0.06); }
.muted-title { color: var(--p-muted); }
.plain-list { list-style: none; display: flex; flex-direction: column; gap: 16px; }
.plain-list li { font-size: 23px; line-height: 1.5; color: var(--p-text); }

/* 改进一览 / 问题表 */
.pt-body { font-size: 23px; line-height: 1.6; color: var(--p-text-2); }
.bg-take { font-size: 25px; font-weight: 600; padding: 20px 28px; margin-top: 44px; }
.rbar { margin-top: 44px; }
.aim-st { font-size: 34px; font-weight: 700; line-height: 1.5; }
.aim-scope { display: flex; flex-wrap: wrap; gap: 14px 40px; margin-top: 18px; padding-left: 32px; font-size: 21px; color: var(--p-text-2); }
.aim-scope b { color: var(--p-accent); font-weight: 700; margin-right: 12px; }
/* 研究目的：三张卡片放大，填满下半部分 */
.aim-grid { margin-top: 40px; }
.aim-grid .card { padding: 28px 30px; }
.aim-grid .tk-tag { font-size: 26px; margin-bottom: 14px; }
.aim-grid .pt-body { font-size: 25px; line-height: 1.65; }
.app-values { display: grid; grid-template-columns: 1fr 1fr; gap: 22px; }
.app-val { font-size: 23px; font-weight: 600; padding: 16px 24px; }
.app-val b { color: var(--p-accent); margin-right: 10px; }
.app-grid { margin-top: 26px; }
.app-card { padding: 20px 24px; }
.app-card p { font-size: 20px; line-height: 1.5; color: var(--p-text-2); }
.app-premise { margin-top: 22px; }
.rbar-title { font-size: 18px; color: var(--p-muted); margin-bottom: 10px; }
.rbar-track { display: flex; gap: 3px; height: 54px; border-radius: 8px; overflow: hidden; }
.rbar-seg { display: flex; align-items: center; padding: 0 12px; color: #0b0c0f; font-size: 18px; font-weight: 700; white-space: nowrap; overflow: hidden; }
.rw { width: 100%; border-collapse: collapse; font-size: 20px; }
.rw th { text-align: left; color: var(--p-muted); font-weight: 600; font-size: 16px; padding: 8px 14px; border-bottom: 1px solid var(--p-border); }
.rw td { padding: 14px 14px; border-bottom: 1px solid #1f2128; vertical-align: top; line-height: 1.42; color: var(--p-text-2); }
.rw-name { width: 250px; white-space: nowrap; }
.rw-name b { display: block; color: var(--p-text); }
.rw-name small { color: var(--p-muted); font-size: 15px; }
.rw td.rw-find { color: var(--p-text); width: 38%; }
.rw-ours { font-size: 20px; padding: 14px 22px; }
.chg { width: 100%; border-collapse: collapse; }
.chg th { text-align: left; color: var(--p-muted); font-weight: 600; font-size: 18px; padding: 10px 14px; border-bottom: 1px solid var(--p-border); }
.chg td { padding: 17px 14px; border-bottom: 1px solid #1f2128; vertical-align: middle; font-size: 21px; line-height: 1.45; }
.chg-before { color: var(--p-muted); width: 36%; }
.chg-arrow { color: var(--p-accent); font-size: 24px; width: 40px; text-align: center; }
.chg-after { color: var(--p-text); font-weight: 600; }

/* 短流程 */
.len { position: relative; padding-bottom: 34px; }
.len-row { display: grid; grid-template-columns: 220px 1fr 150px; align-items: center; gap: 20px; margin-bottom: 22px; }
.len-head { font-size: 22px; font-weight: 650; text-align: right; color: var(--p-text-2); }
.len-track { position: relative; height: 64px; background: rgba(255, 255, 255, 0.03); border-radius: 8px; }
.len-bar { position: absolute; left: 0; top: 0; bottom: 0; border-radius: 0 6px 6px 0; display: flex; align-items: center; }
.before .len-bar { background: #3a3d47; }
.after .len-bar { background: #3987e5; }
.len-label { position: absolute; left: 16px; white-space: nowrap; font-size: 18px; color: #fff; }
.len-cap { position: absolute; top: -8px; bottom: -8px; border-left: 2px dashed #e8b04a; }
.len-cap span { position: absolute; left: 8px; bottom: -28px; font-size: 15px; color: #e8b04a; white-space: nowrap; }
.len-val { font-size: 18px; color: var(--p-muted); display: flex; align-items: baseline; gap: 6px; }
.len-val b { font-size: 40px; color: var(--p-text); font-variant-numeric: tabular-nums; }
.len-val small { font-size: 14px; }
.len-axis { position: absolute; left: 240px; right: 170px; bottom: 0; height: 20px; }
.len-axis span { position: absolute; transform: translateX(-50%); font-size: 14px; color: var(--p-faint); }
.flow-low { display: grid; grid-template-columns: 760px 1fr; gap: 40px; align-items: start; }
.tbar { display: flex; gap: 3px; height: 58px; }
.tseg { display: flex; align-items: center; justify-content: center; border-radius: 6px; font-size: 16px; font-weight: 600; white-space: nowrap; overflow: visible; }
.tseg.fix { background: #3a3c42; min-width: 26px; }
.tseg.fix span { writing-mode: horizontal-tb; font-size: 0; }
.tseg.view { background: rgba(57, 135, 229, 0.55); }
.tseg.rate { background: rgba(57, 135, 229, 0.28); border: 1px dashed rgba(127, 178, 255, 0.6); }
.tbar-axis { position: relative; height: 22px; margin-top: 6px; }
.tbar-axis span { position: absolute; transform: translateX(-50%); font-size: 15px; color: var(--p-muted); white-space: nowrap; }
.tbar-axis span:last-child { transform: translateX(-100%); }

/* 模拟页 */
.sim-head { display: flex; align-items: center; gap: 20px; margin-bottom: 14px; }
.sim-head .caveat { font-size: 16px; line-height: 1.45; }
.sim-grid { display: grid; grid-template-columns: 1fr 1fr; gap: 28px; }
.sim-left { display: flex; flex-direction: column; gap: 12px; }
.sim-left .legend { margin-bottom: 0; }
.sim-card, .sim-right { padding: 12px 18px 8px; }
.sim-svg { width: 100%; display: block; }
.sim-svg .zero { stroke: #3a3d47; }
.sim-x { text-align: center; font-size: 15px; color: var(--p-muted); margin-top: -4px; }
.sline { fill: none; stroke-width: 2.5; stroke-linejoin: round; }
.hit { fill: none; stroke: transparent; stroke-width: 14; }
.eline { stroke-width: 2.5; stroke-linejoin: round; }
.eline.ref { stroke-width: 2; stroke-dasharray: 7 6; }
.mk { stroke: var(--p-surface); stroke-width: 2; }
.dlab { fill: var(--p-text); font-size: 16px; font-weight: 650; }
.small-legend { display: grid; grid-template-columns: 1fr 1fr; font-size: 15px; gap: 6px 16px; margin-bottom: 4px; }
.legend i.dash { height: 3px; width: 18px; vertical-align: 4px; border-radius: 0; }

/* 问题表的结论 / 坐标轴 */
.grid { stroke: #23252c; stroke-width: 1; }
.ax { fill: var(--p-muted); font-size: 15px; }

/* DEMO */
.demo { display: grid; grid-template-columns: 1040px 1fr; gap: 26px; }
.demo-view { position: relative; height: 600px; border-radius: 14px; overflow: hidden; border: 1px solid var(--p-border); background: #000; }
.live-img { width: 100%; height: 100%; object-fit: contain; display: block; }
.live-wait { position: absolute; inset: 0; display: grid; place-items: center; color: var(--p-muted); font-size: 22px; }
.demo-tag { position: absolute; left: 16px; top: 14px; display: flex; align-items: center; gap: 8px; padding: 6px 12px; border-radius: 8px; background: rgba(0, 0, 0, 0.6); font-size: 16px; pointer-events: none; }
.dot-live { width: 10px; height: 10px; border-radius: 50%; background: #5d606b; display: inline-block; }
.dot-live.on { background: #e66767; box-shadow: 0 0 8px #e66767; }
.demo-hint { position: absolute; right: 16px; bottom: 12px; padding: 4px 10px; border-radius: 6px; background: rgba(0, 0, 0, 0.55); font-size: 14px; color: #ccc; pointer-events: none; }
.demo-side { display: flex; flex-direction: column; gap: 14px; }
.demo-steps { list-style: none; display: flex; flex-direction: column; gap: 12px; }
.demo-steps li { display: flex; gap: 12px; font-size: 20px; line-height: 1.45; color: var(--p-text); background: var(--p-surface); border: 1px solid var(--p-border); border-radius: 10px; padding: 12px 14px; }
.num { color: var(--p-accent); font-weight: 700; }
.demo-actions { display: flex; flex-direction: column; gap: 10px; margin-top: auto; }
.btn {
  padding: 12px 12px; border-radius: 10px; border: 1px solid var(--p-accent);
  background: rgba(127, 178, 255, 0.14); color: var(--p-text); font-size: 17px; font-family: inherit;
  cursor: pointer; text-align: center; text-decoration: none;
}
.btn.ghost { background: transparent; border-color: #3a3d47; }

/* 概况 */
.tiles { display: grid; grid-template-columns: repeat(3, 1fr) 1.5fr repeat(2, 1fr); gap: 16px; }
.tile { display: flex; flex-direction: column; border-left: 3px solid var(--p-accent); padding: 4px 0 4px 16px; }
.tile b { font-size: 44px; font-weight: 750; font-variant-numeric: tabular-nums; line-height: 1.1; }
.tile b small { font-size: 22px; font-weight: 600; color: var(--p-text-2); }
.tile span { font-size: 16px; color: var(--p-muted); margin-top: 4px; }
.sess { width: 100%; border-collapse: collapse; font-size: 21px; }
.sess th { text-align: left; color: var(--p-muted); font-weight: 600; font-size: 16px; padding: 8px 12px; border-bottom: 1px solid var(--p-border); }
.sess td { padding: 14px 12px; border-bottom: 1px solid #1f2128; color: var(--p-text-2); }

/* 时间精度 */
.strip { width: 100%; }
.track { stroke: #2a2d36; stroke-width: 2; }
.dot { fill: #3987e5; stroke: var(--p-bg); stroke-width: 2; opacity: 0.9; }
.med { stroke: #e8b04a; stroke-width: 3; }
.row-l { fill: var(--p-text); font-size: 22px; font-weight: 650; }
.row-s { fill: var(--p-muted); font-size: 15px; }
.take { font-size: 20px; line-height: 1.6; color: var(--p-text-2); padding: 18px 22px; }

/* 区域占比 */
.reg { display: grid; grid-template-columns: 1fr 470px; gap: 40px; }
.legend { display: flex; gap: 22px; flex-wrap: wrap; font-size: 18px; color: var(--p-text-2); margin-bottom: 22px; }
.legend i { display: inline-block; width: 14px; height: 14px; border-radius: 3px; margin-right: 8px; vertical-align: -2px; }
.sbar-row { display: grid; grid-template-columns: 250px 1fr; gap: 18px; align-items: center; margin-bottom: 22px; }
.sbar-name { font-size: 21px; color: var(--p-text-2); text-align: right; }
.sbar { display: flex; gap: 2px; height: 84px; }
.seg { display: flex; align-items: center; justify-content: center; min-width: 0; }
.seg:first-child { border-radius: 6px 0 0 6px; }
.seg:last-child { border-radius: 0 6px 6px 0; }
.seg span { font-size: 22px; font-weight: 700; color: #fff; text-shadow: 0 1px 2px rgba(0, 0, 0, 0.5); }
.smile .hero { display: grid; grid-template-columns: 1fr 1fr; gap: 16px; }
.hero div { display: flex; flex-direction: column; }
.hero b { font-size: 52px; font-weight: 750; font-variant-numeric: tabular-nums; }
.hero span { font-size: 16px; color: var(--p-text-2); line-height: 1.4; }
.hero small { font-size: 14px; color: var(--p-muted); margin-top: 4px; }
.mini { width: 100%; margin: 16px 0 10px; }
.mini .grid { stroke: #2a2d36; }
.mini-bar { fill: #d95926; }
.mini-dot { fill: #d95926; stroke: var(--p-surface); stroke-width: 2; }

/* 试次小图 */
.multi { display: grid; grid-template-columns: repeat(4, 1fr); gap: 14px 18px; }
.panel { background: var(--p-surface); border: 1px solid var(--p-border); border-radius: 12px; padding: 10px 12px 6px; }
.panel-h { display: flex; flex-direction: column; gap: 2px; margin-bottom: 2px; }
.panel-h b { font-size: 18px; }
.trace { width: 100%; display: block; }
.trace .grid { stroke: #23252c; }
.trace .zero { stroke: #3a3d47; }
.ax-s { fill: var(--p-muted); font-size: 12px; }
.onset { stroke: #8b8d94; stroke-width: 1.5; }
.ropen { stroke: #8b8d94; stroke-width: 1.5; stroke-dasharray: 4 4; }
.tline { fill: none; stroke-width: 2; stroke-linejoin: round; }
.legend-panel { display: flex; flex-direction: column; gap: 10px; justify-content: center; padding: 16px 18px; }
.lg { display: flex; align-items: center; gap: 10px; font-size: 17px; color: var(--p-text-2); }
.lg i { width: 22px; height: 3px; border-radius: 2px; display: inline-block; }
.lg i.vl { width: 2px; height: 18px; background: #8b8d94; margin: 0 10px; }
.lg i.vl.dash { background: repeating-linear-gradient(#8b8d94 0 4px, transparent 4px 8px); }

/* 今后 */
.road { list-style: none; display: flex; flex-direction: column; gap: 2px; max-width: 1300px; }
.road li { display: grid; grid-template-columns: 250px 40px 1fr; align-items: center; gap: 14px; padding: 30px 0; position: relative; }
.road li:not(:last-child)::after { content: ''; position: absolute; left: 283px; top: 50%; height: 100%; border-left: 2px solid #30333c; }
.road-when { text-align: right; font-size: 22px; color: var(--p-muted); font-variant-numeric: tabular-nums; }
.road-dot { width: 18px; height: 18px; border-radius: 50%; border: 3px solid var(--p-accent); justify-self: center; background: var(--p-bg); z-index: 1; }
.road b { font-size: 26px; margin-right: 16px; }
.road small { font-size: 19px; color: var(--p-muted); }

/* 总结 */
.card.glass { background: rgba(18, 19, 24, 0.72); backdrop-filter: blur(6px); }
.card.glass p { color: var(--p-text); font-size: 21px; }
.tk-tag { color: var(--p-accent); font-weight: 700; font-size: 20px; margin-bottom: 8px; letter-spacing: 0.04em; }
.thanks { margin-top: 70px; text-align: center; font-size: 46px; font-weight: 700; letter-spacing: 0.04em; }

.preview .btn { pointer-events: none; }
</style>
