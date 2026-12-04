<template>
  <div
    class="present"
    :class="{ 'ui-idle': idle && !isPresenter }"
    :lang="lang === 'ja' ? 'ja' : 'zh-CN'"
    @mousemove="poke"
  >
    <!-- ───────── 观众视图（投影）───────── -->
    <template v-if="!isPresenter">
      <div class="viewport" :class="{ 'with-notes': showNotes }">
        <SlideFrame
          :slide="slide"
          :lang="lang"
          :index="index"
          :total="total"
          :fea="fea" :data="data" :deck="deck"
          :active="!overview && !pano"
          animate
          @pano="pano = $event"
        />
      </div>
      <div v-if="showNotes" class="notes-dock">
        <div class="notes-head">
          <span>{{ ui.notesTitle }} · {{ index + 1 }}/{{ total }}</span>
          <span class="muted">{{ ui.planned }} {{ fmt(slide.seconds * 1000) }}</span>
        </div>
        <p>{{ tr(slide.notes, notesLang) }}</p>
      </div>
      <div class="progress"><i :style="{ width: ((index + 1) / total) * 100 + '%' }"></i></div>
      <div class="bar">
        <button class="b" :title="ui.exit" @click="exit">✕</button>
        <span class="sep"></span>
        <button class="b" :title="ui.prev" :disabled="index === 0" @click="go(index - 1)">‹</button>
        <span class="count">{{ index + 1 }} / {{ total }}</span>
        <button class="b" :title="ui.next" :disabled="index === total - 1" @click="go(index + 1)">›</button>
        <span class="sep"></span>
        <button class="timer" :class="timerClass" :title="ui.timer" @click="toggleTimer">{{ fmt(elapsed) }} <small>/ {{ fmt(target) }}</small></button>
        <span class="sep"></span>
        <button class="b txt" :class="{ on: showNotes }" @click="showNotes = !showNotes">{{ ui.notes }}</button>
        <button class="b txt" @click="openPresenter">{{ ui.presenter }}</button>
        <button class="b txt" @click="overview = true">{{ ui.overview }}</button>
        <button class="b txt" @click="toggleFullscreen">{{ ui.fullscreen }}</button>
        <button class="b txt" @click="switchLang">{{ ui.lang }}</button>
      </div>
    </template>

    <!-- ───────── 演讲者视图（另开窗口，与观众视图同步）───────── -->
    <template v-else>
      <div class="pv">
        <div class="pv-top">
          <button class="timer big" :class="timerClass" :title="ui.timer" @click="toggleTimer">{{ fmt(elapsed) }}</button>
          <div class="pv-plan">
            <div>{{ ui.plannedTotal }} {{ fmt(plannedUpTo * 1000) }} / {{ fmt(target) }}</div>
            <div :class="drift > 15000 ? 'late' : drift < -15000 ? 'early' : 'ok'">
              {{ drift >= 0 ? ui.behind : ui.ahead }} {{ fmt(Math.abs(drift)) }}
            </div>
          </div>
          <div class="pv-count">{{ index + 1 }} / {{ total }}</div>
          <div class="pv-clock">{{ clock }}</div>
          <div class="pv-btns">
            <button class="b" :disabled="index === 0" @click="go(index - 1)">‹</button>
            <button class="b" :disabled="index === total - 1" @click="go(index + 1)">›</button>
            <button class="b txt" @click="resetTimer">T</button>
          </div>
        </div>
        <div class="pv-main">
          <div class="pv-current">
            <SlideFrame :slide="slide" :lang="lang" :index="index" :total="total" :fea="fea" :data="data" :deck="deck" @pano="pano = $event" />
          </div>
          <div class="pv-side">
            <div class="pv-label">{{ ui.nextSlide }}</div>
            <div class="pv-next">
              <SlideFrame
                v-if="index < total - 1"
                :slide="slides[index + 1]"
                :lang="lang"
                :index="index + 1"
                :total="total"
                :fea="fea" :data="data" :deck="deck"
                preview
                :active="false"
              />
              <div v-else class="pv-end">{{ ui.end }}</div>
            </div>
            <div class="pv-label">
              {{ ui.notesTitle }} · {{ ui.planned }} {{ fmt(slide.seconds * 1000) }}
              <button class="lang-mini" @click="notesLang = notesLang === 'ja' ? 'zh' : 'ja'">{{ ui.notesLang }}：{{ notesLang === 'ja' ? '日本語' : '中文' }}</button>
            </div>
            <div class="pv-notes">{{ tr(slide.notes, notesLang) }}</div>
          </div>
        </div>
      </div>
    </template>

    <!-- ───────── 总览 ───────── -->
    <div v-if="overview" class="overview" @click.self="overview = false">
      <div class="ov-grid">
        <button v-for="(s, i) in slides" :key="s.id" class="ov-item" :class="{ cur: i === index }" @click="go(i); overview = false">
          <SlideFrame :slide="s" :lang="lang" :index="i" :total="total" :fea="fea" :data="data" :deck="deck" preview :active="false" />
          <span class="ov-cap">{{ i + 1 }}. {{ tr(s.title, lang) }}</span>
        </button>
      </div>
    </div>

    <PanoramaViewer
      v-if="pano"
      :src="pano.src"
      :caption="pano.caption"
      :enter-vr-label="ui.enterVr"
      :download-label="ui.download"
      :hint="ui.dragHint + ' · Esc'"
      @close="pano = null"
    />
  </div>
</template>

<script setup>
// 项目介绍演示（类 PPT）：1600×900 固定画布等比缩放；←/→ 翻页，F 全屏，N 备注，P 演讲者视图（新窗口，
// BroadcastChannel 同步页码与计时），G 总览，T 重置计时。页码写在 URL hash（#3），刷新不丢。
// 文字在 presentation/deck.js，素材由 tools/build_presentation_assets.py 生成到 public/presentation/。
import { computed, defineAsyncComponent, onBeforeUnmount, onMounted, reactive, ref, watch, watchEffect } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import SlideFrame from './presentation/SlideFrame.vue'
import * as INTRO from '../presentation/deck.js'
import * as DEMO2 from '../presentation/deck_demo2.js'
import { ASSET, UI, tr } from '../presentation/deck.js'

const PanoramaViewer = defineAsyncComponent(() => import('./PanoramaViewer.vue'))

const props = defineProps({
  lang: { type: String, default: 'zh' },
  // intro = 研究紹介（/cn/present，deck.js）；demo2 = 第 2 回デモ発表（/cn/demo2，deck_demo2.js，结果数据 demo2/results.json）
  deck: { type: String, default: 'intro' },
})
const DECKS = {
  intro: { mod: INTRO, data: 'fea_pilot.json', path: 'present' },
  demo2: { mod: DEMO2, data: 'demo2/results.json', path: 'demo2' },
}
const D = DECKS[props.deck] || DECKS.intro
const DECK_META = D.mod.DECK_META

const route = useRoute()
const router = useRouter()
const isPresenter = computed(() => route.query.presenter === '1')
const ui = computed(() => UI[props.lang] || UI.zh)
const slides = D.mod.SLIDES
const total = slides.length
const target = DECK_META.targetSeconds * 1000

function indexFromHash() {
  const n = parseInt((window.location.hash || '').replace('#', ''), 10)
  return Number.isFinite(n) ? Math.min(Math.max(n - 1, 0), total - 1) : 0
}
const index = ref(indexFromHash())
const slide = computed(() => slides[index.value])

const showNotes = ref(false)
const overview = ref(false)
const pano = ref(null)
const notesLang = ref(props.lang)
const fea = ref(null)   // intro：表演表情段的 blendshape
const data = ref(null)  // demo2：预备计测结果

// ── 计时：elapsed = acc + (running ? now - start : 0)；两个窗口共用 Date.now()，同步 start 即可 ──
const timer = reactive({ running: false, start: 0, acc: 0 })
const now = ref(Date.now())
const elapsed = computed(() => timer.acc + (timer.running ? now.value - timer.start : 0))
const timerClass = computed(() => ({
  paused: !timer.running && elapsed.value > 0,
  warn: elapsed.value > target - 2 * 60 * 1000 && elapsed.value <= target,
  over: elapsed.value > target,
}))
const plannedUpTo = computed(() => slides.slice(0, index.value).reduce((a, s) => a + s.seconds, 0))
const drift = computed(() => elapsed.value - plannedUpTo.value * 1000)
const clock = computed(() => new Date(now.value).toTimeString().slice(0, 5))

function fmt(ms) {
  const s = Math.max(0, Math.floor(ms / 1000))
  return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, '0')}`
}
function toggleTimer() {
  if (timer.running) {
    timer.acc += Date.now() - timer.start
    timer.running = false
  } else {
    timer.start = Date.now()
    timer.running = true
  }
  sync()
}
function resetTimer() {
  timer.running = false
  timer.acc = 0
  timer.start = 0
  sync()
}

// ── 翻页 ──
function go(i) {
  const n = Math.min(Math.max(i, 0), total - 1)
  if (n === index.value) return
  if (!timer.running && timer.acc === 0 && n > index.value) {
    timer.start = Date.now()
    timer.running = true
  }
  index.value = n
}
watch(index, (n) => {
  window.history.replaceState(window.history.state, '', `${window.location.pathname}${window.location.search}#${n + 1}`)
  sync()
})

// ── 两个窗口同步（观众视图 ↔ 演讲者视图）──
let bc = null
let applying = false
function sync() {
  if (applying || !bc) return
  bc.postMessage({ type: 'state', index: index.value, timer: { ...timer } })
}
function onMessage(e) {
  const m = e.data || {}
  if (m.type === 'hello') { sync(); return }
  if (m.type !== 'state') return
  applying = true
  index.value = m.index
  Object.assign(timer, m.timer)
  applying = false
}
function openPresenter() {
  const url = `${window.location.pathname}?presenter=1#${index.value + 1}`
  window.open(url, `m1-presenter-${props.deck}`, 'width=1400,height=860')
}

// ── 键盘 ──
function onKey(e) {
  if (e.ctrlKey || e.metaKey || e.altKey) return
  if (pano.value) {
    if (e.key === 'Escape') pano.value = null
    return
  }
  if (overview.value && (e.key === 'Escape' || e.key === 'g' || e.key === 'G')) { overview.value = false; return }
  switch (e.key) {
    case 'ArrowRight': case 'ArrowDown': case 'PageDown': case ' ': case 'Enter':
      go(index.value + 1); break
    case 'ArrowLeft': case 'ArrowUp': case 'PageUp': case 'Backspace':
      go(index.value - 1); break
    case 'Home': go(0); break
    case 'End': go(total - 1); break
    case 'f': case 'F': toggleFullscreen(); break
    case 'n': case 'N': showNotes.value = !showNotes.value; break
    case 'p': case 'P': if (!isPresenter.value) openPresenter(); break
    case 'g': case 'G': overview.value = true; break
    case 't': case 'T': resetTimer(); break
    default: return
  }
  e.preventDefault()
}

function toggleFullscreen() {
  if (document.fullscreenElement) document.exitFullscreen?.()
  else document.documentElement.requestFullscreen?.().catch(() => {})
}
function exit() {
  if (document.fullscreenElement) document.exitFullscreen?.()
  router.push(`${props.lang === 'ja' ? '/jp' : '/cn'}/experiment`)
}
function switchLang() {
  const p = `${props.lang === 'ja' ? '/cn' : '/jp'}/${D.path}`
  router.replace({ path: p, hash: `#${index.value + 1}` })
}

// ── 鼠标静止时隐藏底栏与指针 ──
const idle = ref(false)
let idleT = 0
function poke() {
  idle.value = false
  clearTimeout(idleT)
  idleT = setTimeout(() => { idle.value = true }, 2600)
}

let tick = 0
function onHash() {
  index.value = indexFromHash()
}

onMounted(async () => {
  window.addEventListener('keydown', onKey)
  window.addEventListener('hashchange', onHash)
  if ('BroadcastChannel' in window) {
    bc = new BroadcastChannel(`m1-present-${props.deck}`)
    bc.onmessage = onMessage
    bc.postMessage({ type: 'hello' })
  }
  tick = setInterval(() => { now.value = Date.now() }, 250)
  poke()
  try {
    const r = await fetch(ASSET(D.data), { cache: 'no-store' })
    if (r.ok) (props.deck === 'demo2' ? data : fea).value = await r.json()
  } catch { /* 素材缺失时数据页显示占位 */ }
})
onBeforeUnmount(() => {
  window.removeEventListener('keydown', onKey)
  window.removeEventListener('hashchange', onHash)
  clearInterval(tick)
  clearTimeout(idleT)
  bc?.close()
})

watch(() => props.lang, (l) => { notesLang.value = l })
watchEffect(() => {
  document.title = `${tr(DECK_META.title, props.lang)}${isPresenter.value ? ' · Presenter' : ''}`
}, { flush: 'post' })
</script>

<style scoped>
.present {
  --p-bg: #0f1014;
  --p-surface: #17191f;
  --p-border: #282a32;
  --p-text: #eceef1;
  --p-text-2: #c9cbd2;
  --p-muted: #9a9ca5;
  --p-faint: #5d606b;
  --p-accent: #7fb2ff;
  position: fixed;
  inset: 0;
  z-index: 50;
  background: #000;
  color: var(--p-text);
  font-family: 'Segoe UI', 'Microsoft YaHei', 'PingFang SC', 'Noto Sans SC', sans-serif;
  user-select: none;
}
.present:lang(ja) { font-family: 'Segoe UI', 'Yu Gothic UI', 'Meiryo', 'Hiragino Sans', 'Noto Sans JP', sans-serif; }
.present.ui-idle { cursor: none; }

.viewport { position: absolute; inset: 0; }
.viewport.with-notes { bottom: 26%; }

.notes-dock {
  position: absolute; left: 0; right: 0; bottom: 0; height: 26%;
  background: #121318; border-top: 1px solid #2a2c33;
  padding: 14px 28px 56px; overflow-y: auto;
}
.notes-head { display: flex; justify-content: space-between; font-size: 13px; color: var(--p-accent); margin-bottom: 8px; }
.notes-dock p { font-size: 18px; line-height: 1.65; color: var(--p-text); user-select: text; }
.muted { color: var(--p-muted); }

.progress { position: absolute; left: 0; right: 0; bottom: 0; height: 3px; background: rgba(255, 255, 255, 0.06); z-index: 3; }
.progress i { display: block; height: 100%; background: var(--p-accent); transition: width 0.3s; }

.bar {
  position: absolute; left: 50%; bottom: 14px; transform: translateX(-50%);
  display: flex; align-items: center; gap: 4px;
  padding: 6px 8px; border-radius: 12px;
  background: rgba(20, 21, 26, 0.88); border: 1px solid #2c2e36;
  backdrop-filter: blur(8px);
  transition: opacity 0.3s, transform 0.3s;
  z-index: 4;
}
.ui-idle .bar { opacity: 0; transform: translate(-50%, 8px); pointer-events: none; }
.b {
  min-width: 34px; height: 32px; padding: 0 8px;
  border: none; border-radius: 8px; background: transparent;
  color: var(--p-text-2); font-size: 18px; font-family: inherit; cursor: pointer;
  white-space: nowrap;
}
.b.txt { font-size: 13px; }
.b:hover:not(:disabled) { background: rgba(255, 255, 255, 0.08); color: #fff; }
.b:disabled { opacity: 0.3; cursor: default; }
.b.on { background: rgba(127, 178, 255, 0.16); color: #fff; }
.count { font-size: 13px; color: var(--p-text-2); min-width: 52px; text-align: center; font-variant-numeric: tabular-nums; }
.sep { width: 1px; height: 18px; background: #33363f; margin: 0 4px; }
.timer {
  border: none; background: transparent; font-family: inherit; cursor: pointer;
  font-size: 15px; font-weight: 600; color: var(--p-text); font-variant-numeric: tabular-nums;
  padding: 0 8px; height: 32px; border-radius: 8px; white-space: nowrap;
}
.timer small { color: var(--p-muted); font-weight: 400; }
.timer.paused { color: var(--p-muted); }
.timer.warn { color: #e8b04a; }
.timer.over { color: #e66767; }

/* 演讲者视图 */
.pv { position: absolute; inset: 0; display: flex; flex-direction: column; background: #0b0c0f; padding: 14px 18px; gap: 12px; }
.pv-top { display: flex; align-items: center; gap: 28px; }
.timer.big { font-size: 46px; font-weight: 700; height: auto; padding: 0; }
.pv-plan { font-size: 14px; color: var(--p-muted); line-height: 1.5; }
.pv-plan .late { color: #e66767; font-weight: 700; font-size: 18px; }
.pv-plan .early { color: #e8b04a; font-weight: 700; font-size: 18px; }
.pv-plan .ok { color: #199e70; font-weight: 700; font-size: 18px; }
.pv-count { font-size: 24px; font-weight: 600; font-variant-numeric: tabular-nums; }
.pv-clock { font-size: 20px; color: var(--p-muted); }
.pv-btns { margin-left: auto; display: flex; gap: 6px; }
.pv-btns .b { background: #1a1c22; border: 1px solid #2c2e36; }
.pv-main { flex: 1; min-height: 0; display: grid; grid-template-columns: 1.55fr 1fr; gap: 16px; }
.pv-current { position: relative; background: #000; border-radius: 8px; overflow: hidden; }
.pv-side { display: flex; flex-direction: column; gap: 8px; min-height: 0; }
.pv-label { font-size: 13px; color: var(--p-accent); display: flex; align-items: center; gap: 10px; }
.lang-mini { margin-left: auto; border: 1px solid #2c2e36; background: #1a1c22; color: var(--p-text-2); border-radius: 6px; font-size: 12px; padding: 2px 8px; cursor: pointer; font-family: inherit; }
.pv-next { position: relative; aspect-ratio: 16 / 9; background: #000; border-radius: 8px; overflow: hidden; opacity: 0.9; }
.pv-end { display: grid; place-items: center; height: 100%; color: var(--p-muted); font-size: 20px; }
.pv-notes {
  flex: 1; min-height: 0; overflow-y: auto; padding: 14px 16px;
  background: #121318; border: 1px solid #23252c; border-radius: 8px;
  font-size: 21px; line-height: 1.7; color: var(--p-text); user-select: text;
}

/* 总览 */
.overview { position: absolute; inset: 0; z-index: 20; background: rgba(5, 6, 8, 0.94); overflow-y: auto; padding: 36px 48px; }
.ov-grid { display: grid; grid-template-columns: repeat(4, 1fr); gap: 22px; }
.ov-item { border: none; background: none; padding: 0; cursor: pointer; text-align: left; font-family: inherit; }
.ov-item :deep(.frame) { aspect-ratio: 16 / 9; height: auto; border-radius: 8px; outline: 2px solid #23252c; }
.ov-item.cur :deep(.frame) { outline: 3px solid var(--p-accent); }
.ov-item:hover :deep(.frame) { outline-color: #6b6e78; }
.ov-cap { display: block; margin-top: 8px; font-size: 13px; color: var(--p-text-2); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
</style>
