// 图片刺激实验流程：场景预设 → 生成 → 选图 → 实验流程 → 运行 → 数据（后端 use_stimlib）。
// 接口约定见 Docs/采集链路真机化_接口约定_2026-11-22.md 第 2、3 节。

async function call(path, { method = 'GET', body } = {}) {
  const res = await fetch(path, {
    method,
    headers: body ? { 'Content-Type': 'application/json' } : undefined,
    body: body ? JSON.stringify(body) : undefined,
  })
  let data = null
  try { data = await res.json() } catch { /* 空响应 */ }
  if (!res.ok) {
    const detail = typeof data?.detail === 'string' ? data.detail : ''
    const err = new Error(data?.error || detail || `[${res.status}]`)
    err.status = res.status          // 调用方据此区分「旧后端没有这个接口」（404）和其他错误
    err.data = data                  // 错误体的其他字段（如开始失败时的 failed_checks；审查 2026-11-26）
    throw err
  }
  return data
}

const enc = encodeURIComponent

export const getOptions = () => call('/api/stimlib/options')

// ① 场景预设
export const listScenes = () => call('/api/stimlib/scenes')
export const createScene = (body) => call('/api/stimlib/scenes', { method: 'POST', body })
export const updateScene = (id, body) => call(`/api/stimlib/scenes/${enc(id)}`, { method: 'PUT', body })
export const deleteScene = (id) => call(`/api/stimlib/scenes/${enc(id)}`, { method: 'DELETE' })
export const reorderScenes = (ids) => call('/api/stimlib/scenes/reorder', { method: 'POST', body: { ids } })
export const selectPair = (id, pairId) =>
  call(`/api/stimlib/scenes/${enc(id)}/select`, { method: 'POST', body: { pair_id: pairId } })

// ② 生成 / ③ 刺激库
export const listItems = () => call('/api/stimlib/items')
export const setQc = (pairId, qc, note = '') =>
  call(`/api/stimlib/items/${enc(pairId)}`, { method: 'PATCH', body: { qc, note } })
export const deletePair = (pairId) => call(`/api/stimlib/items/${enc(pairId)}`, { method: 'DELETE' })
/** 视频线逐个复核（接口约定 2.11）：verdict 'ok' / 'reject' / ''（清除）。只在 sha == meta.sha.video 时有效，
 *  重新生成视频后自动失效。和 setQc（整对剔除，图片线视频线都不能用）互不影响。
 *  sha（审查 2026-11-26，必填）：页面上显示的那个视频的 meta.sha.video；与后端当前视频不一致、
 *  或该对正在替换文件（meta.replacing）→ 409（err.message 是中文说明），缺 sha → 400。 */
export const setVideoReview = (pairId, verdict, note = '', sha = '') =>
  call(`/api/stimlib/items/${enc(pairId)}/video_review`, { method: 'POST', body: { verdict, note, sha } })
export const genStatus = () => call('/api/stimlib/generate/status')
export const genStart = (params) => call('/api/stimlib/generate', { method: 'POST', body: params })
export const genStop = () => call('/api/stimlib/generate/stop', { method: 'POST' })
/** 为已有的图片对生成 / 重新生成视频（不出新全景，同一个生成线程，进度看 genStatus）。
 *  target：{pair_ids: [...]} 或 {selected: true, scene_ids: [...]}（scene_ids 为空 = 所有场景的已选图）；
 *  overrides：可选 {video: {...}, output: {...}}，不给的项用后端默认。成功后 still/thumb 换成视频第 0 帧。 */
export const genVideo = (target, overrides = {}) =>
  call('/api/stimlib/generate', { method: 'POST', body: { ...overrides, ...target, mode: 'video' } })
export const genVideoForPairs = (pairIds, overrides) => genVideo({ pair_ids: pairIds }, overrides)
export const genVideoForSelected = (sceneIds = [], overrides) => genVideo({ selected: true, scene_ids: sceneIds }, overrides)

// ④ 实验流程
export const getProtocol = () => call('/api/stimlib/protocol')
export const saveProtocol = (p) => call('/api/stimlib/protocol', { method: 'PUT', body: p })

// 统一刺激清单（事件场景 / 模仿片段 / 带常模视频）
export const listCatalog = () => call('/api/stimlib/catalog')
export const patchCatalog = (id, body) => call(`/api/stimlib/catalog/${enc(id)}`, { method: 'PATCH', body })

// ⑤ 运行
export const playbackState = () => call('/api/stimlib/playback')
export const headsetStatus = () => call('/api/stimlib/playback/headset')
/** cmd 'resume' 在 app_unfocused / user_absent 且头显 3 秒内的回报仍显示该状况时返回 409（err.status）；
 *  确认后可带 {force: true} 强制继续（记为 resume 事件 detail「<原因> forced」）。 */
export const playbackCmd = (cmd, extra = {}) =>
  call('/api/stimlib/playback/cmd', { method: 'POST', body: { cmd, ...extra } })
export const prefetch = (ids) => call('/api/stimlib/playback/prefetch', { method: 'POST', body: { ids } })
/** 开始前检查：{ok, checks:[{key, ok, level, msg}], subject_sessions, planned_trials, min_trials,
 *  est_minutes（名义）, est_expected_minutes, est_upper_minutes}。
 *  purpose：formal（缺省）/ pilot / norming —— formal 时 consent / screening / prox / battery 等是 error 级（规格 v3 D）。
 *  旧后端不认识 purpose 参数，忽略即可。
 *  solo：单人模式——佩戴相关的项推迟到头显里读完指导语后核对（记为通过，deferred = 'headset'）。 */
export const preflight = (subjectId = '', purpose = '', resumeSession = '', solo = false) =>
  call(`/api/stimlib/preflight?subject_id=${enc(subjectId || '')}` + (purpose ? `&purpose=${enc(purpose)}` : '')
    + (resumeSession ? `&resume_session=${enc(resumeSession)}` : '') + (solo ? '&solo=1' : ''))
/** body：{kind, subject_id, seed, consent_tier2, force, force_keys, purpose, pilot, cb_index?, subject_info,
 *  resume_session?, resume_override_reason?, ...}。
 *  purpose：formal / pilot / norming（pilot 字段照旧发 = purpose != formal，旧后端只认 pilot）。
 *  force_keys：操作员在确认框里看到并确认强制越过的检查项 key；后端只越过这些，剩下的不通过项仍 400，
 *  错误体带 failed_checks [{key, level, msg}]（err.data.failed_checks；审查 2026-11-26）。 */
export const seqStart = (params) => call('/api/stimlib/sequence/start', { method: 'POST', body: params })
/** 跳过：seen = {phase, index, phase_started_ms}（网页显示并让操作员确认的状态）；与后端当前状态不一致 → 409，不跳过。 */
export const seqSkip = (seen = {}) => call('/api/stimlib/sequence/skip', { method: 'POST', body: seen })
export const seqItems = () => call('/api/stimlib/sequence/items')
/** 操作员代评（受试者手柄失灵时）：{stimulus_id, valence, arousal, label7, src: 'operator', trial, ...}。
 *  trial = 网页确认时显示的试次号；已不是当前试次 → 409（审查 2026-11-26）。 */
export const submitRating = (body) => call('/api/stimlib/rating', { method: 'POST', body })
/** 运行中标注（规格 v3 B2）：{kind: talk|cough|laugh|adjust|noise|sickness|fms|other, text?, value?}。
 *  kind=fms 时 value 为 0–20 的整数。没有在运行的实验 → 409；旧后端没有该接口 → 404。返回 {ok, ts_ms}。 */
export const seqNote = (body) => call('/api/stimlib/sequence/note', { method: 'POST', body })
/** 停止一场实验并记原因（规格 v3 B1）：reason ∈ participant_request|sickness|distress|technical|operator|other，note ≤ 500 字。
 *  旧后端忽略 reason / note。 */
export const stopWithReason = (reason, note = '') => playbackCmd('stop', { reason, note })

// ⑥ 数据
export const listSessions = () => call('/api/stimlib/sessions')
export const sessionDetail = (subject, session) => call(`/api/stimlib/sessions/${enc(subject)}/${enc(session)}`)
/** 会话复核（合并写入 review.json）：{exclude?, exclude_reason?, pilot?, notes?, questionnaires?, withdrawn?, withdrawn_reason?}。
 *  返回合并后的结果。withdrawn = 受试者撤回同意（数据脚本当作 exclude，skip 原因 withdrawn）。 */
export const saveReview = (subject, session, body) =>
  call(`/api/stimlib/sessions/${enc(subject)}/${enc(session)}/review`, { method: 'POST', body })
export const compareLines = (includeManual = false) => call(`/api/stimlib/compare?include_manual=${includeManual}`)

// ⑥ 问卷（规格 v3 F：逐题录入 + 自动计分，存 Capture/<受试者>/questionnaires.json）
/** 量表定义列表：[{id, version, title{ja,zh,en}, note?, scale{min,max,labels}, items[{code,en,ja,zh,sub,reverse}],
 *  scoring, translation_status?}]（兼容 {instruments: [...]} 包一层的返回）。 */
export const listInstruments = async () => {
  const r = await call('/api/stimlib/instruments')
  return Array.isArray(r) ? r : (r?.instruments || r?.items || [])
}
/** {entries: [...], summary: {"pre:ssq": {complete, scores, ts_ms}, ...}} */
export const getQuestionnaires = (subject) => call(`/api/stimlib/questionnaires/${enc(subject)}`)
/** body：{phase: pre|post|other, instrument, items: {code: 值}, source?, session_id?, administered_ms?, entered_by?}。
 *  同一 (phase, instrument, session_id) 再提交 → 旧条目 superseded；session_id 为空（前测）时只取代同一施测日
 *  （administered_ms，没有用 ts_ms）的，别的日子（上一次来访）的保留（审查 2026-11-26）。越界 400。返回新条目。 */
export const submitQuestionnaire = (subject, body) =>
  call(`/api/stimlib/questionnaires/${enc(subject)}`, { method: 'POST', body })

// ⑥ 备份（规格 v3 G）：后台线程复制 Capture / Stimulus / Logs 到 conf.ini [backup] targets，按 manifest 校验
export const backupStart = () => call('/api/stimlib/backup', { method: 'POST' })
export const backupStatus = () => call('/api/stimlib/backup/status')
