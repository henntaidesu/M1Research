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
 *  重新生成视频后自动失效。和 setQc（整对剔除，图片线视频线都不能用）互不影响。 */
export const setVideoReview = (pairId, verdict, note = '') =>
  call(`/api/stimlib/items/${enc(pairId)}/video_review`, { method: 'POST', body: { verdict, note } })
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
 *  est_minutes（名义）, est_expected_minutes, est_upper_minutes}。 */
export const preflight = (subjectId = '') =>
  call(`/api/stimlib/preflight?subject_id=${enc(subjectId || '')}`)
/** body：{kind, subject_id, seed, consent_tier2, force, pilot, subject_info, resume_session?, ...}。 */
export const seqStart = (params) => call('/api/stimlib/sequence/start', { method: 'POST', body: params })
export const seqSkip = () => call('/api/stimlib/sequence/skip', { method: 'POST' })
export const seqItems = () => call('/api/stimlib/sequence/items')
/** 操作员代评（受试者手柄失灵时）：{stimulus_id, valence, arousal, label7, src: 'operator', ...}。 */
export const submitRating = (body) => call('/api/stimlib/rating', { method: 'POST', body })

// ⑥ 数据
export const listSessions = () => call('/api/stimlib/sessions')
export const sessionDetail = (subject, session) => call(`/api/stimlib/sessions/${enc(subject)}/${enc(session)}`)
/** 会话复核（合并写入 review.json）：{exclude?, exclude_reason?, pilot?, notes?, questionnaires?}。返回合并后的结果。 */
export const saveReview = (subject, session, body) =>
  call(`/api/stimlib/sessions/${enc(subject)}/${enc(session)}/review`, { method: 'POST', body })
export const compareLines = (includeManual = false) => call(`/api/stimlib/compare?include_manual=${includeManual}`)
