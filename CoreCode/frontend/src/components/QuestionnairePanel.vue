<template>
  <section class="qn sec">
    <div class="row">
      <div class="sec-title">{{ T.qnTitle }}</div>
      <button class="icon-btn" :disabled="!subject" @click="loadSubject">↻</button>
    </div>
    <p class="hint">{{ T.qnIntro }}</p>
    <p v-if="unsupported" class="warn">⚠ {{ T.qnNoBackend }}</p>
    <template v-else>
      <div class="grid4">
        <label class="field"><span class="field-label">{{ T.qnSubject }}</span>
          <input v-model="subjectRaw" class="ctrl" list="qn-subjects" placeholder="p01" />
          <datalist id="qn-subjects"><option v-for="s in subjects" :key="s" :value="s" /></datalist></label>
        <label class="field"><span class="field-label">{{ T.qnPhase }}</span>
          <select v-model="phase" class="ctrl">
            <option v-for="(label, k) in T.qnPhases" :key="k" :value="k">{{ label }}</option>
          </select></label>
        <label class="field"><span class="field-label">{{ T.qnInstrument }}</span>
          <select v-model="instId" class="ctrl">
            <option value="">–</option>
            <option v-for="it in instruments" :key="it.id" :value="it.id">{{ instTitle(it) }}</option>
          </select></label>
        <label class="field"><span class="field-label">{{ T.qnSession }}</span>
          <select v-model="sessionId" class="ctrl">
            <option value="">{{ T.qnNoSession }}</option>
            <option v-for="s in subjectSessions" :key="s.session_id" :value="s.session_id">{{ s.session_id }}</option>
          </select></label>
        <label class="field"><span class="field-label">{{ T.qnSource }}</span>
          <select v-model="source" class="ctrl">
            <option v-for="(label, k) in T.qnSources" :key="k" :value="k">{{ label }}</option>
          </select></label>
        <label class="field"><span class="field-label">{{ T.qnEnteredBy }}</span>
          <input v-model="enteredBy" class="ctrl" maxlength="40" /></label>
        <label class="field"><span class="field-label">{{ T.qnAdministered }}</span>
          <input v-model="administered" type="datetime-local" class="ctrl" /></label>
      </div>
      <p v-if="subjectRaw.trim() && !subject" class="bad small">{{ T.idInvalid }}</p>
      <p v-if="loadErr" class="bad small">{{ loadErr }}</p>

      <!-- 本受试者的问卷完整性（protocol.questionnaires_required） -->
      <div v-if="subject && required.length" class="row tight">
        <span class="field-label">{{ T.qnRequired }}</span>
        <span v-for="r in requiredTags" :key="r.key" class="tag" :class="r.cls" :title="r.title">{{ r.text }}</span>
      </div>

      <template v-if="inst">
        <p v-if="inst.translation_status === 'draft'" class="warn small">⚠ {{ T.qnDraft }}</p>
        <p v-if="instNote" class="hint">{{ instNote }}</p>
        <p v-if="existing" class="warn small">{{ T.qnReplaceNote.replace('{t}', fmtTime(existing.ts_ms)) }}</p>
        <div class="row">
          <span class="field-label">{{ T.qnScale }}</span>
          <span v-for="(v, i) in scaleVals" :key="v" class="muted small">{{ v }}<template v-if="scaleLabels[i]"> = {{ scaleLabels[i] }}</template>{{ i < scaleVals.length - 1 ? ' ·' : '' }}</span>
        </div>
        <div v-if="quickOk" class="row">
          <span class="field-label">{{ T.qnQuick }}</span>
          <input v-model="quick" class="ctrl quick mono" :placeholder="T.qnQuickPh" @keydown.enter.prevent="applyQuick" />
          <button class="mini" :disabled="!quick.trim()" @click="applyQuick">{{ T.qnQuickApply }}</button>
          <span v-if="quickErr" class="bad small">{{ quickErr }}</span>
        </div>
        <table class="tbl">
          <tbody>
            <tr v-for="(item, idx) in instItems" :key="item.code" :class="{ miss: values[item.code] == null }">
              <td class="nowrap muted small">{{ idx + 1 }}<div class="mono">{{ item.code }}</div></td>
              <td class="item-text">{{ itemText(item) }}
                <span v-if="item.reverse" class="tag warn" :title="T.qnReverseHint">{{ T.qnReverse }}</span>
                <div v-if="itemText(item) !== item.en && item.en" class="muted small">{{ item.en }}</div></td>
              <td class="nowrap">
                <button v-for="(v, i) in scaleVals" :key="v" class="val-btn" :class="{ on: values[item.code] === v }"
                        :title="scaleLabels[i] || ''" @click="setVal(item.code, v)">{{ v }}</button>
              </td>
            </tr>
          </tbody>
        </table>
        <div class="row">
          <button class="btn-primary" :disabled="busy || !subject" @click="submit">{{ T.qnSubmit }}</button>
          <button class="btn-ghost" :disabled="busy" @click="clearVals">{{ T.qnClear }}</button>
          <span :class="missing.length ? 'warn' : 'good'">{{ missing.length ? T.qnMissing.replace('{n}', missing.length) : T.qnAllDone }}</span>
          <span v-if="savedMsg" class="good">✓ {{ savedMsg }}</span>
          <span v-if="err" class="bad">{{ err }}</span>
        </div>
        <p v-if="lastScores" class="small">{{ T.qnScores }}：{{ lastScores }}</p>
      </template>

      <details v-if="entries.length" class="fold">
        <summary>{{ T.qnEntries }}（{{ entries.length }}）</summary>
        <table class="tbl">
          <thead><tr><th>{{ T.qnPhase }}</th><th>{{ T.qnInstrument }}</th><th>{{ T.qnSession }}</th><th>{{ T.qnComplete }}</th>
            <th>{{ T.qnScores }}</th><th>{{ T.qnSource }}</th><th>{{ T.qnTime }}</th></tr></thead>
          <tbody>
            <tr v-for="e in entriesSorted" :key="e.entry_id || e.ts_ms" :class="{ superseded: e.superseded }">
              <td>{{ T.qnPhases[e.phase] || e.phase }}</td>
              <td>{{ e.instrument }}<span v-if="e.version" class="muted small"> {{ e.version }}</span></td>
              <td class="mono">{{ e.session_id || '–' }}</td>
              <td><span class="tag" :class="e.complete ? 'good-tag' : 'warn'">{{ e.complete ? T.qnComplete : T.qnIncomplete }}</span>
                <span v-if="e.superseded" class="tag muted-tag">{{ T.qnSuperseded }}</span></td>
              <td class="small">{{ scoresText(e.scores) }}</td>
              <td class="small">{{ T.qnSources[e.source] || e.source || '' }}<span v-if="e.entered_by" class="muted"> · {{ e.entered_by }}</span></td>
              <td class="small">{{ fmtTime(e.ts_ms) }}</td>
            </tr>
          </tbody>
        </table>
      </details>
    </template>
  </section>
</template>

<script setup>
// ⑥ 问卷逐题录入（规格 v3 F）：GET /instruments → 量表定义；GET / POST /questionnaires/{subject}。
// 同一 (phase, instrument, session_id) 再提交时后端把旧条目标 superseded；这里选中已有条目时预填它的作答。
import { computed, onMounted, reactive, ref, watch } from 'vue'
import * as api from '../api/stimlib.js'

const props = defineProps({
  T: { type: Object, required: true },
  lang: { type: String, default: 'ja' },
  subjects: { type: Array, default: () => [] },
  sessions: { type: Array, default: () => [] },
  required: { type: Array, default: () => [] },
  target: { type: Object, default: null },        // {subject_id, phase, session_id, n}：⑤ 结束横幅「录入问卷」跳过来
  operator: { type: String, default: '' },
})
const emit = defineEmits(['saved'])

const fmtTime = (ms) => (ms ? new Date(ms).toLocaleString() : '')
const normId = (s) => String(s || '').normalize('NFKC').replace(/[^A-Za-z0-9_-]/g, '').toLowerCase()

const instruments = ref([])
const unsupported = ref(false)
const subjectRaw = ref('')
const subject = computed(() => normId(subjectRaw.value))
const phase = ref('pre')
const instId = ref('')
const sessionId = ref('')
const source = ref('paper')
const enteredBy = ref(props.operator || '')
const administered = ref('')
const values = reactive({})
const data = ref({ entries: [], summary: {} })
const loadErr = ref('')
const busy = ref(false)
const err = ref('')
const savedMsg = ref('')
const lastScores = ref('')
const quick = ref('')
const quickErr = ref('')

const inst = computed(() => instruments.value.find((x) => x.id === instId.value) || null)
const instItems = computed(() => (Array.isArray(inst.value?.items) ? inst.value.items : []))
const instTitle = (it) => it?.title?.[props.lang] || it?.title?.en || it?.id || ''
const instNote = computed(() => inst.value?.note?.[props.lang] || '')
const scaleVals = computed(() => {
  const lo = Number(inst.value?.scale?.min ?? 0)
  const hi = Number(inst.value?.scale?.max ?? 0)
  if (!Number.isFinite(lo) || !Number.isFinite(hi) || hi < lo || hi - lo > 20) return []
  return Array.from({ length: hi - lo + 1 }, (_, i) => lo + i)
})
const scaleLabels = computed(() => {
  const l = inst.value?.scale?.labels || {}
  const arr = l[props.lang] || l.en || []
  return Array.isArray(arr) ? arr : []
})
const quickOk = computed(() => scaleVals.value.length && scaleVals.value[0] >= 0 && scaleVals.value[scaleVals.value.length - 1] <= 9)
const itemText = (item) => item?.[props.lang] || item?.en || item?.code || ''
const missing = computed(() => instItems.value.filter((x) => values[x.code] == null).map((x) => x.code))

const subjectSessions = computed(() => props.sessions
  .filter((s) => String(s.subject_id || '').toLowerCase() === subject.value)
  .slice().sort((a, b) => (b.created_ms || 0) - (a.created_ms || 0)))
const entries = computed(() => (Array.isArray(data.value?.entries) ? data.value.entries : []))
const entriesSorted = computed(() => entries.value.slice().sort((a, b) => (b.ts_ms || 0) - (a.ts_ms || 0)))
const existing = computed(() => entries.value.find((e) => !e.superseded && e.phase === phase.value
  && e.instrument === instId.value && (e.session_id || '') === (sessionId.value || '')) || null)

function scoresText(sc) {
  if (!sc || typeof sc !== 'object') return ''
  return Object.entries(sc).filter(([, v]) => v != null && v !== '')
    .map(([k, v]) => `${k} ${Number.isFinite(Number(v)) ? Math.round(Number(v) * 100) / 100 : v}`).join(' · ')
}
const requiredTags = computed(() => {
  const t = props.T
  const sum = data.value?.summary || {}
  return props.required.map((key) => {
    const s = sum[key]
    if (s?.complete) return { key, text: `✓ ${key}`, cls: 'good-tag', title: `${scoresText(s.scores)} ${fmtTime(s.ts_ms)}`.trim() }
    if (s) return { key, text: `⚠ ${key}`, cls: 'warn', title: t.qnIncomplete }
    return { key, text: `✗ ${key}`, cls: 'bad-tag', title: t.qnMissingTag }
  })
})

function clearVals() {
  for (const k of Object.keys(values)) delete values[k]
  quick.value = ''
  quickErr.value = ''
}
function setVal(code, v) { values[code] = values[code] === v ? null : v }
function applyQuick() {
  const t = props.T
  quickErr.value = ''
  const s = quick.value.replace(/[\s,，、]/g, '')
  const lo = scaleVals.value[0]
  const hi = scaleVals.value[scaleVals.value.length - 1]
  const out = []
  for (let i = 0; i < s.length; i++) {
    const c = s[i]
    if (c === '-' || c === '?' || c === '－') { out.push(null); continue }
    const v = Number(c)
    if (!/^[0-9]$/.test(c) || v < lo || v > hi) {
      quickErr.value = t.qnQuickErr.replace('{i}', i + 1).replace('{c}', c).replace('{min}', lo).replace('{max}', hi)
      return
    }
    out.push(v)
  }
  instItems.value.forEach((item, i) => { if (i < out.length) values[item.code] = out[i] })
  if (out.length !== instItems.value.length) quickErr.value = t.qnQuickLen.replace('{n}', out.length).replace('{m}', instItems.value.length)
}
// 选到已录入过的 (阶段, 量表, 会话)：预填它的作答，便于更正
function prefill() {
  clearVals()
  const e = existing.value
  if (e && e.items && typeof e.items === 'object') {
    for (const item of instItems.value) {
      const v = e.items[item.code]
      if (v != null && v !== '' && Number.isFinite(Number(v))) values[item.code] = Number(v)
    }
  }
  savedMsg.value = ''
  err.value = ''
  lastScores.value = e ? scoresText(e.scores) : ''
}
watch([phase, instId, sessionId], prefill)
watch(() => data.value, prefill)

async function loadInstruments() {
  try {
    instruments.value = await api.listInstruments()
    unsupported.value = false
  } catch (e) {
    if (e.status === 404 || e.status === 405) unsupported.value = true
  }
}
let loadSeq = 0
async function loadSubject() {
  const sid = subject.value
  const n = ++loadSeq
  loadErr.value = ''
  if (!sid) { data.value = { entries: [], summary: {} }; return }
  try {
    const r = await api.getQuestionnaires(sid)
    if (n !== loadSeq) return
    data.value = { entries: Array.isArray(r?.entries) ? r.entries : [], summary: r?.summary || {} }
  } catch (e) {
    if (n !== loadSeq) return
    if (e.status === 404 && !instruments.value.length) unsupported.value = true
    data.value = { entries: [], summary: {} }
    if (e.status !== 404) loadErr.value = e.message
  }
}
let subjTimer = null
watch(subject, (sid) => {
  // 后测缺省关联这名受试者最近的会话；前测在实验前录入，缺省不关联
  sessionId.value = phase.value === 'pre' ? '' : (subjectSessions.value[0]?.session_id || '')
  clearTimeout(subjTimer)
  subjTimer = setTimeout(loadSubject, sid ? 300 : 0)
})
watch(phase, (p) => {
  if (p === 'pre') sessionId.value = ''
  else if (!sessionId.value) sessionId.value = subjectSessions.value[0]?.session_id || ''
})
watch(() => props.operator, (op) => { if (!enteredBy.value) enteredBy.value = op || '' })
watch(() => props.target?.n, () => {
  const tg = props.target
  if (!tg) return
  subjectRaw.value = tg.subject_id || ''
  if (tg.phase) phase.value = tg.phase
  setTimeout(() => { if (tg.session_id != null) sessionId.value = tg.session_id }, 0)   // 等 subject watcher 设完缺省值
}, { immediate: true })

async function submit() {
  const t = props.T
  const sid = subject.value
  if (!sid || !inst.value) return
  if (missing.value.length) {
    const list = missing.value.slice(0, 10).join(', ') + (missing.value.length > 10 ? '…' : '')
    if (!window.confirm(t.qnIncompleteConfirm.replace('{n}', missing.value.length).replace('{list}', list))) return
  }
  const items = {}
  for (const item of instItems.value) if (values[item.code] != null) items[item.code] = values[item.code]
  const adm = administered.value ? new Date(administered.value).getTime() : null
  const body = { phase: phase.value, instrument: inst.value.id, items, source: source.value,
    session_id: sessionId.value || '', entered_by: String(enteredBy.value || '').trim().slice(0, 40),
    administered_ms: Number.isFinite(adm) ? adm : null }
  busy.value = true
  err.value = ''
  savedMsg.value = ''
  try {
    const r = await api.submitQuestionnaire(sid, body)
    const entry = r?.entry || r || {}
    await loadSubject()
    lastScores.value = scoresText(entry.scores)
    savedMsg.value = `${t.qnSaved}（${entry.complete ? t.qnComplete : t.qnIncomplete}）`
    emit('saved', sid, data.value.summary)
  } catch (e) { err.value = e.message } finally { busy.value = false }
}

onMounted(loadInstruments)
</script>

<style scoped>
.sec {
  border: 1px solid var(--color-border); border-radius: var(--radius); background: var(--color-surface-2);
  padding: 10px 12px; display: flex; flex-direction: column; gap: 8px;
}
.sec-title { font-size: 0.8rem; font-weight: 700; letter-spacing: 0.04em; }
.hint { font-size: 0.76rem; color: var(--color-text-muted); line-height: 1.6; }
.muted { color: var(--color-text-muted); font-size: 0.78rem; }
.small { font-size: 0.7rem; }
.bad { color: #ff6b6b; font-size: 0.8rem; }
.good { color: #2ecc71; font-size: 0.8rem; }
.warn { color: #f0b43c; font-size: 0.8rem; }
.mono { font-family: Consolas, monospace; font-size: 0.72rem; }
.nowrap { white-space: nowrap; }
.row { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
.row.tight { gap: 4px; }
.grid4 { display: grid; grid-template-columns: repeat(auto-fill, minmax(160px, 1fr)); gap: 8px; align-items: end; }
.field { display: flex; flex-direction: column; gap: 4px; }
.field-label { font-size: 0.72rem; font-weight: 600; color: var(--color-text-muted); }
.fold > summary { cursor: pointer; font-size: 0.78rem; color: var(--color-text-muted); }
.ctrl {
  background: var(--color-surface); border: 1px solid var(--color-border); border-radius: 8px;
  color: var(--color-text); font-size: 0.82rem; padding: 6px 9px; outline: none; width: 100%; font-family: inherit;
}
.ctrl.quick { width: auto; min-width: 260px; flex: 1; }
.btn-primary {
  padding: 8px 18px; border: none; border-radius: 8px; background: #2563eb; color: #fff;
  font-size: 0.85rem; font-weight: 700; cursor: pointer;
}
.btn-ghost {
  padding: 7px 14px; border: 1px solid var(--color-border); border-radius: 8px; background: transparent;
  color: var(--color-text); font-size: 0.8rem; cursor: pointer;
}
.mini {
  padding: 3px 8px; border-radius: 5px; border: 1px solid var(--color-border); background: transparent;
  color: var(--color-text-muted); font-size: 0.72rem; cursor: pointer;
}
.btn-primary:disabled, .btn-ghost:disabled, .mini:disabled, .icon-btn:disabled { opacity: 0.4; cursor: not-allowed; }
.icon-btn { background: transparent; border: 1px solid var(--color-border); border-radius: 6px; color: var(--color-text); cursor: pointer; padding: 2px 8px; }
.tbl { width: 100%; border-collapse: collapse; font-size: 0.78rem; }
.tbl th, .tbl td { padding: 5px 8px; border-bottom: 1px solid var(--color-border); text-align: left; vertical-align: middle; }
.tbl th { color: var(--color-text-muted); font-weight: 600; }
.tbl tr.miss td { background: rgba(240, 180, 60, 0.06); }
.tbl tr.superseded td { opacity: 0.5; }
.item-text { line-height: 1.5; }
.val-btn {
  min-width: 30px; padding: 4px 6px; margin-right: 3px; border-radius: 6px; border: 1px solid var(--color-border);
  background: transparent; color: var(--color-text); font-size: 0.8rem; cursor: pointer;
}
.val-btn.on { background: #2563eb; border-color: #2563eb; color: #fff; font-weight: 700; }
.tag { font-size: 0.7rem; padding: 1px 7px; border-radius: 4px; background: rgba(37, 99, 235, 0.18); color: #8fb0ff; }
.tag.warn { background: rgba(240, 180, 60, 0.18); color: #f0b43c; }
.tag.good-tag { background: rgba(46, 204, 113, 0.16); color: #2ecc71; }
.tag.bad-tag { background: rgba(255, 107, 107, 0.18); color: #ff6b6b; }
.tag.muted-tag { background: transparent; border: 1px dashed var(--color-border); color: var(--color-text-muted); }
</style>
