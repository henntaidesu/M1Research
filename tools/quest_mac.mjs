#!/usr/bin/env node
// tools/quest_mac.mjs — macOS（也能在 Linux 上跑）版的 quest.ps1 USB / 中继子集（2026-12-04）。
//
// quest.ps1 是 Windows PowerShell 5.1 脚本，Mac 上用不了。Mac 只做中继笔记本：
//   头显 →（USB，adb reverse tcp:9500）→ Mac 网页 9500（start_relay.sh）→ 服务器网页 → 后端
// 所以这里只实现中继需要的部分；build / install / backup 仍在 Windows 上用 quest.ps1。
//
// 用法（仓库根目录）：
//   node tools/quest_mac.mjs up        整场开着：等头显和网页 → 授权 → 隧道 → 启动 App → watch（自动重启）
//   node tools/quest_mac.mjs doctor    检查 adb / 设备 / App / 权限 / 网页中继 / DNS / 服务器 / 隧道 / 头显回报
//   node tools/quest_mac.mjs status    头显回报 + 后端运行状态
//   node tools/quest_mac.mjs tunnel    adb reverse tcp:9500 tcp:9500，并从头显侧验证
//   node tools/quest_mac.mjs launch    （调试用）建隧道 + 启动 App，不守护
//   node tools/quest_mac.mjs watch     守护：隧道丢了重建、App 崩溃时自动重启（实验运行中）
//   node tools/quest_mac.mjs grant     授予面部 / 眼动追踪权限
//   node tools/quest_mac.mjs stop      force-stop App（watch 不会再把它拉起来）
//   node tools/quest_mac.mjs prox off|on   停用 / 恢复距离传感器（桌面调试用）
// 选项：--serial <s>  --force  --no-relaunch  --seconds <n>  --log <file>
// 环境变量：ADB_PATH；M1_USER / M1_PASSWORD（服务器网页开了登录时用来取中继令牌，用户名缺省 admin）
//
// 和 quest.ps1 保持一致的约定（接口约定 §1.2 / §1.9，tools/README.md）：
//   * 只走 USB：launch 一律 --es backend_url http://127.0.0.1:9500 --es failover off；
//   * 后端正在跑实验、App 还活着时 launch 拒绝（am start -S 会中断试次），--force 强制；
//   * watch 自动重启：只在 mode=sequence 时；10 分钟内最多 3 次、间隔 ≥ 30 秒；先存 logcat 到 QuestProScene/Logs/crash_*.txt；
//     操作员 stop 留下的 Logs/app_stop.json 比 watch 开始 / 最后看到 App 活着 / 本场开始都新时不重启；
//   * 中继模式下 Mac 没有后端令牌：向服务器取「中继令牌」（POST /api/stimlib/headset/relay_token，要登录）推到头显
//     m1_local_token.txt，头显内「実験を開始」经中继也能用（2026-12-04，约定 §2.17）；取不到时删掉头显上的旧令牌。
//     watch 事件只记屏幕和本地日志（中继令牌只能开始实验，不能写会话标注）；
//   * prox off|on 的记录写 QuestProScene/Logs/prox_state.json（格式同 quest.ps1）。
// 与 Windows 版的差别：Mac 上连没人监听的本机端口会立刻被拒（Windows 要等约 2 秒，会把 adb 服务堵住），
// 所以网页停了也保留隧道，网页回来立即可用；防睡眠用 caffeinate（合盖仍会睡眠）。

import { spawnSync, spawn } from 'node:child_process'
import fs from 'node:fs'
import os from 'node:os'
import path from 'node:path'
import net from 'node:net'
import dns from 'node:dns'
import { fileURLToPath } from 'node:url'

const PKG = 'com.DefaultCompany.webFaceEmotionRec2'
const ACTIVITY = 'com.unity3d.player.UnityPlayerActivity'
const PORT = 9500
const WEB = `http://127.0.0.1:${PORT}`
const APP_URL = `http://127.0.0.1:${PORT}`
const PERM_FACE = 'com.oculus.permission.FACE_TRACKING'
const PERM_EYE = 'com.oculus.permission.EYE_TRACKING'
const DEV_TOKEN = `/sdcard/Android/data/${PKG}/files/m1_local_token.txt`
const RELAUNCH_MAX = 3
const RELAUNCH_WINDOW_MIN = 10
const RELAUNCH_GAP_S = 30

const REPO = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..')
const LOG_DIR = path.join(REPO, 'QuestProScene', 'Logs')
const PROX_FILE = path.join(LOG_DIR, 'prox_state.json')
const STOP_FILE = path.join(LOG_DIR, 'app_stop.json')
const BACKEND_CONFIG = path.join(REPO, 'QuestProScene', 'webFaceEmotionRec2', 'Assets', 'Scripts', 'BackendConfig.cs')

// ── 参数 ──────────────────────────────────────────────────────────────
const argv = process.argv.slice(2)
const opt = { cmd: '', arg: '', serial: process.env.ANDROID_SERIAL || '', force: false, relaunch: true, seconds: 0, log: '' }
for (let i = 0; i < argv.length; i++) {
  const a = argv[i]
  if (a === '--serial' || a === '-s') opt.serial = argv[++i] || ''
  else if (a === '--force' || a === '-f') opt.force = true
  else if (a === '--no-relaunch') opt.relaunch = false
  else if (a === '--seconds') opt.seconds = Number(argv[++i] || 0) || 0
  else if (a === '--log') opt.log = argv[++i] || ''
  else if (a === '-h' || a === '--help') opt.cmd = 'help'
  else if (!opt.cmd) opt.cmd = a.toLowerCase()
  else if (!opt.arg) opt.arg = a.toLowerCase()
}

// ── 输出 ──────────────────────────────────────────────────────────────
const TTY = process.stdout.isTTY
const COL = { ok: '32', warn: '33', error: '31', title: '36', dim: '90' }
let logFile = ''
const pad = (n, w = 2) => String(n).padStart(w, '0')
const stamp = (d = new Date()) => `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`
const hms = (d = new Date()) => `${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`
function msg(text, kind = '') {
  const c = COL[kind]
  console.log(TTY && c ? `\x1b[${c}m${text}\x1b[0m` : text)
}
function appendLog(line) {
  if (!logFile) return
  try { fs.appendFileSync(logFile, line + '\n') } catch { /* 写不进只影响日志 */ }
}
function event(text, level = 'warn') {
  // watch 事件：屏幕 + 日志（中继模式下 Mac 没有后端令牌，不写进会话 events.csv）
  msg(`${hms()}  ${text}`, level)
  appendLog(`${stamp()} [${level}] ${text}`)
}
let checkErr = 0, checkWarn = 0
function check(level, label, text) {
  const tag = { ok: '[通过]', warn: '[警告]', error: '[错误]', dim: '[信息]' }[level] || '[信息]'
  if (level === 'error') checkErr++
  if (level === 'warn') checkWarn++
  msg(`${tag} ${label}：${text}`, level === 'dim' ? '' : level)
}
const sleep = ms => new Promise(r => setTimeout(r, ms))

// ── adb ───────────────────────────────────────────────────────────────
function run(exe, args, timeoutMs = 15000) {
  const r = spawnSync(exe, args, { encoding: 'utf8', timeout: timeoutMs, maxBuffer: 64 * 1024 * 1024 })
  const out = r.stdout || ''
  const errText = r.stderr || ''
  return { code: r.error ? -1 : r.status, out, err: errText + (r.error ? String(r.error.message || r.error) : ''), text: (out + errText).trim(), timedOut: !!(r.error && r.error.code === 'ETIMEDOUT') }
}
function findAdb() {
  const cands = []
  if (process.env.ADB_PATH) cands.push(process.env.ADB_PATH)
  const w = run(process.platform === 'win32' ? 'where' : 'which', ['adb'], 5000)
  if (w.code === 0 && w.out.trim()) cands.push(w.out.trim().split(/\r?\n/)[0])
  const home = os.homedir()
  cands.push(path.join(home, 'Library', 'Android', 'sdk', 'platform-tools', 'adb'), '/opt/homebrew/bin/adb', '/usr/local/bin/adb',
    path.join(home, 'Android', 'Sdk', 'platform-tools', 'adb'))
  for (const c of cands) { try { if (c && fs.existsSync(c)) return c } catch { } }
  return ''
}
const ADB = findAdb()
let serial = opt.serial
function adb(args, timeoutMs = 15000) {
  return run(ADB, serial ? ['-s', serial, ...args] : args, timeoutMs)
}
const shell = (cmd, timeoutMs = 15000) => adb(['shell', cmd], timeoutMs)
function devices() {
  const r = run(ADB, ['devices'], 10000)
  const list = []
  for (const line of r.out.split(/\r?\n/).slice(1)) {
    const m = line.trim().match(/^(\S+)\s+(\S+)/)
    if (m) list.push({ serial: m[1], state: m[2] })
  }
  return { list, r }
}
function selectDevice(quiet = false) {
  // 返回 '' 并说明原因；只连一台时自动选中
  const { list } = devices()
  if (opt.serial) {
    const d = list.find(x => x.serial === opt.serial)
    if (d && d.state === 'device') { serial = d.serial; return serial }
    if (!quiet) msg(`设备 ${opt.serial} ${d ? '状态 ' + d.state : '没连上'}。`, 'error')
    return ''
  }
  const ready = list.filter(x => x.state === 'device')
  if (ready.length === 1) { serial = ready[0].serial; return serial }
  if (!quiet) {
    if (ready.length > 1) msg(`连着多台设备（${ready.map(x => x.serial).join(', ')}），用 --serial 指定。`, 'error')
    else if (list.some(x => x.state === 'unauthorized')) msg('设备未授权：戴上头显，在「允许 USB 调试」对话框里点允许（勾选「始终允许」）。', 'error')
    else if (list.some(x => x.state === 'offline')) msg('设备 offline：拔插一次 USB 线，或在 Mac 上 adb kill-server 后重试。', 'error')
    else msg('没有连着的设备：用 USB 线把头显接到这台 Mac，并确认头显已开启开发者模式。', 'error')
  }
  return ''
}
function deviceState() {
  const r = adb(['get-state'], 5000)
  return r.code === 0 ? r.out.trim() : ''
}
function appPid() {
  const r = shell(`pidof ${PKG}`, 8000)
  return r.code === 0 ? (r.out.trim().split(/\s+/)[0] || '') : ''
}
const appInstalled = () => /package:/.test(shell(`pm path ${PKG}`, 10000).out)
const reverseOk = () => new RegExp(`tcp:${PORT}\\s+tcp:${PORT}\\b`).test(adb(['reverse', '--list'], 8000).out)
function addReverse() { adb(['reverse', `tcp:${PORT}`, `tcp:${PORT}`], 10000); return reverseOk() }
function wake() {
  const r = shell('dumpsys power | grep -m1 mWakefulness=', 8000)
  if (!/Awake/.test(r.out)) {
    shell('input keyevent KEYCODE_WAKEUP', 8000)
    msg('头显处于休眠，已发送唤醒键。', 'dim')
  }
}
function permState(dump, perm) {
  const m = dump.match(new RegExp(perm.replace(/\./g, '\\.') + ':\\s*granted=(true|false)'))
  return m ? m[1] : ''
}
function battery() {
  const out = shell('dumpsys battery', 8000).out
  const lv = out.match(/^\s*level:\s*(\d+)/m)
  const st = out.match(/^\s*status:\s*(\d+)/m)
  // status 2 = 充电中，5 = 已充满
  return { level: lv ? Number(lv[1]) : null, charging: st ? ['2', '5'].includes(st[1]) : null }
}
function deviceHttp() {
  // 从头显侧（adb shell 的 toybox nc）请求 127.0.0.1:9500/health，返回响应首行
  const cmd = `(printf 'GET /health HTTP/1.0\\r\\nHost: 127.0.0.1:${PORT}\\r\\nConnection: close\\r\\n\\r\\n'; sleep 2) | nc -w 3 127.0.0.1 ${PORT} 2>&1 | head -1`
  return shell(cmd, 12000).out.trim()
}

// ── HTTP / 网页 ───────────────────────────────────────────────────────
async function http(url, timeoutMs = 3000) {
  try {
    const res = await fetch(url, { signal: AbortSignal.timeout(timeoutMs), headers: { 'Cache-Control': 'no-cache' } })
    const text = await res.text()
    let data = null
    try { data = JSON.parse(text) } catch { }
    return { ok: res.ok, status: res.status, data, text }
  } catch (e) {
    return { ok: false, status: 0, data: null, text: '', err: (e && (e.cause?.code || e.name || e.message)) || String(e) }
  }
}
function webListening() {
  return new Promise(resolve => {
    const s = net.connect({ host: '127.0.0.1', port: PORT })
    const done = v => { s.destroy(); resolve(v) }
    s.setTimeout(2500, () => done(false))
    s.once('connect', () => done(true))
    s.once('error', () => done(false))
  })
}
const healthOk = r => !!(r.ok && r.data && r.data.status === 'ok')
function serverUrl() {
  try {
    const src = fs.readFileSync(BACKEND_CONFIG, 'utf8')
    const m = src.match(/\bServerUrl\s*=\s*"([^"]+)"/)
    if (m) return m[1].replace(/\/+$/, '')
  } catch { }
  return 'http://nas.makurochan.com:9500'
}
const SERVER = serverUrl()
// /m1web.json 的 target 是 "host:port"（没有 scheme），BackendConfig 的是完整 URL：都换成 host:port 再比
const authority = u => {
  const s = String(u || '').trim()
  try { const x = new URL(/^[a-z][a-z0-9+.-]*:\/\//i.test(s) ? s : `http://${s}`); return `${x.hostname}:${x.port || (x.protocol === 'https:' ? 443 : 80)}`.toLowerCase() } catch { return s.toLowerCase() }
}
async function webInfo() {
  // /m1web.json：{relay, target, name}；mode = relay | local | unknown
  const w = await http(`${WEB}/m1web.json`, 2000)
  if (w.ok && w.data && w.data.m1web != null) return { mode: w.data.relay === true ? 'relay' : 'local', target: String(w.data.target || ''), name: String(w.data.name || '') }
  if ((await http(`${WEB}/health`, 5000)).ok) return { mode: 'relay', target: '', name: '' }
  return { mode: 'unknown', target: '', name: '' }
}
async function runState() {
  // 后端 /api/stimlib/playback（只读，不用登录）；读不到返回 null
  const r = await http(`${WEB}/api/stimlib/playback`, 4000)
  return r.ok && r.data ? { pb: r.data, atMs: Date.now() } : null
}
const runActive = st => !!(st && st.pb && st.pb.mode === 'sequence')
function runText(pb) {
  const run = pb.run || {}
  return `受试者 ${run.subject_id ?? ''} 会话 ${run.session_id ?? ''} phase=${pb.phase ?? ''} 试次 ${run.index ?? ''}/${run.total ?? ''}`
}
async function headset() {
  const r = await http(`${WEB}/api/stimlib/playback/headset`, 4000)
  return r.ok && r.data ? r.data : null
}
async function dnsCheck(host) {
  // 本机解析（中继用的就是它） vs 公共 DNS：服务器换了 IP、本机还缓存着旧的，看起来就像「服务器挂了」
  if (/^[\d.]+$/.test(host)) return { sys: [host], pub: [host], stale: false }
  const sys = await new Promise(r => dns.lookup(host, { all: true, family: 4 }, (e, a) => r(e ? [] : a.map(x => x.address))))
  let pub = []
  try {
    const R = new dns.promises.Resolver({ timeout: 2500, tries: 1 })
    R.setServers(['1.1.1.1', '8.8.8.8'])
    pub = await R.resolve4(host)
  } catch { pub = [] }
  const stale = sys.length > 0 && pub.length > 0 && !sys.some(a => pub.includes(a))
  return { sys, pub, stale }
}
const FLUSH_DNS = 'sudo dscacheutil -flushcache; sudo killall -HUP mDNSResponder'

// ── 状态文件（格式同 quest.ps1）───────────────────────────────────────
function writeJson(file, obj) {
  try { fs.mkdirSync(path.dirname(file), { recursive: true }); fs.writeFileSync(file, JSON.stringify(obj)); return true } catch (e) {
    msg(`写不进 ${file}：${e.message}`, 'warn'); return false
  }
}
function readJson(file) { try { return JSON.parse(fs.readFileSync(file, 'utf8')) } catch { return null } }
function proxWarnText() {
  const p = readJson(PROX_FILE)
  if (!p || p.state !== 'off') return ''
  const when = p.ts_ms ? new Date(Number(p.ts_ms)) : null
  const at = when ? `${pad(when.getMonth() + 1)}-${pad(when.getDate())} ${pad(when.getHours())}:${pad(when.getMinutes())} 由 prox off 记录，` : ''
  return `距离传感器已停用：正式采集前 prox on（${at}${p.serial ? '设备 ' + p.serial + '，' : ''}头显重启后传感器会自动恢复，这条记录可能已过时）`
}
function stopMarkMs() {
  const o = readJson(STOP_FILE)
  if (!o) return 0
  if (o.serial && serial && o.serial !== serial) return 0
  return Number(o.ts_ms) || 0
}
const clearStopMark = () => { try { fs.unlinkSync(STOP_FILE) } catch { } }
function runStartLocalMs(st) {
  // run.started_ms（服务器时钟）换算到本机时钟：中继模式下两台机器的钟可能差几分钟
  const s = Number(st?.pb?.run?.started_ms) || 0
  const srv = Number(st?.pb?.server_ms) || 0
  if (s <= 0 || srv <= 0) return 0
  return s - (srv - st.atMs)
}

// ── 令牌（中继模式：中继令牌推到头显；取不到就删掉旧令牌）─────────────
// 中继令牌由服务器签发（要登录：服务器网页没开登录时直接取，开了用 M1_USER / M1_PASSWORD 登录），有效期 24 h。
// 推到头显 m1_local_token.txt；头显调 /api/stimlib/headset/* 时放进 X-Local-Token，本机网页改成 X-Relay-Token 转给服务器。
// 从不打印令牌本身。
const relayTok = { token: '', expMs: 0, gotAt: 0, failAt: 0, why: '', pushed: '', pushFailAt: 0, cleared: '', checkedAt: 0 }
let cookie = ''
async function api(method, url, body, timeoutMs = 6000, headers = {}) {
  try {
    const h = { 'Cache-Control': 'no-cache', ...headers }
    if (cookie) h.Cookie = cookie
    if (body !== undefined) h['Content-Type'] = 'application/json'
    const res = await fetch(url, { method, headers: h, body: body !== undefined ? JSON.stringify(body) : undefined, signal: AbortSignal.timeout(timeoutMs) })
    const text = await res.text()
    let data = null
    try { data = JSON.parse(text) } catch { }
    const sc = typeof res.headers.getSetCookie === 'function' ? res.headers.getSetCookie() : []
    for (const c of sc) if (/^wfer_session=/.test(c)) cookie = c.split(';')[0]
    return { ok: res.ok, status: res.status, data }
  } catch (e) {
    return { ok: false, status: 0, data: null, err: (e && (e.cause?.code || e.name || e.message)) || String(e) }
  }
}
async function fetchRelayToken() {
  // 返回 { token, expMs } 或 { why }
  let r = await api('POST', `${WEB}/api/stimlib/headset/relay_token`, {})
  if (r.status === 401) {
    if (!process.env.M1_PASSWORD) return { why: '服务器网页开了登录：设置环境变量 M1_USER / M1_PASSWORD（服务器网页的账号）后重新 up' }
    const lg = await api('POST', `${WEB}/api/auth/login`, { username: process.env.M1_USER || 'admin', password: process.env.M1_PASSWORD })
    if (!lg.ok) return { why: lg.status === 401 ? 'M1_USER / M1_PASSWORD 登录被拒（用户名或口令错误）' : `登录失败（${lg.status ? 'HTTP ' + lg.status : lg.err || '无响应'}）` }
    r = await api('POST', `${WEB}/api/stimlib/headset/relay_token`, {})
  }
  if (r.status === 404 || r.status === 405) return { why: '服务器后端是旧版，没有中继令牌接口（服务器上拉取新代码、重启 start.bat）' }
  if (!r.ok || !r.data || !r.data.token) return { why: `取中继令牌失败（${r.status ? 'HTTP ' + r.status : r.err || '无响应'}）` }
  return { token: String(r.data.token), expMs: Number(r.data.exp_ms) || Date.now() + 12 * 3600e3 }
}
async function relayTokenUsable(tok) {
  // 端到端检查：本机网页（X-Local-Token → X-Relay-Token）→ 服务器网页 → 后端认不认这个中继令牌。
  // 返回 true / false（明确被拒）/ null（网络问题，判断不了）
  const r = await api('GET', `${WEB}/api/stimlib/headset/start_options`, undefined, 6000, { 'X-Local-Token': tok })
  if (r.ok) return true
  if (r.status === 401) return false
  return null
}
async function ensureRelayToken() {
  // 有效且离过期还有 2 小时以上就沿用；每 5 分钟做一次端到端检查（服务器改了口令 / 网页是旧版时令牌会被拒）
  const now = Date.now()
  if (relayTok.token && relayTok.expMs - now > 2 * 3600e3) {
    if (now - relayTok.checkedAt < 5 * 60e3) return relayTok.token
    relayTok.checkedAt = now
    const u = await relayTokenUsable(relayTok.token)
    if (u !== false) return relayTok.token
  }
  if (relayTok.failAt && now - relayTok.failAt < 60e3) return ''
  const r = await fetchRelayToken()
  if (!r.token) { relayTok.failAt = now; relayTok.why = r.why; relayTok.token = ''; return '' }
  const u = await relayTokenUsable(r.token)
  if (u === false) {
    relayTok.failAt = now; relayTok.token = ''
    relayTok.why = '服务器签发了中继令牌，但经中继调 headset/start_options 被拒：服务器或这台 Mac 的网页（CoreCode/frontend/vite.config.js）是旧版，更新后重启 start.bat / start_relay.sh'
    return ''
  }
  relayTok.token = r.token; relayTok.expMs = r.expMs; relayTok.gotAt = now; relayTok.checkedAt = now; relayTok.failAt = 0; relayTok.why = ''
  return relayTok.token
}
function pushDeviceToken(tok) {
  const tmp = path.join(os.tmpdir(), `m1_tok_${process.pid}_${Date.now()}.txt`)
  try {
    fs.writeFileSync(tmp, tok, { mode: 0o600 })
    return adb(['push', tmp, DEV_TOKEN], 15000).code === 0
  } catch { return false } finally { try { fs.unlinkSync(tmp) } catch { } }
}
async function syncDeviceToken(mode, pid, force = false) {
  // 返回 'pushed' / 'same' / 'cleared' / 'fail' / 'none'（不是中继模式，或 App 没在跑）
  if (mode !== 'relay' || !pid) return 'none'
  const tok = await ensureRelayToken()
  const key = `${serial}|${pid}|${tok}`
  if (!tok) {
    if (relayTok.cleared === `${serial}|${pid}`) return 'same'
    const r = shell(`rm -f '${DEV_TOKEN}'`, 8000)
    if (r.code === 0) { relayTok.cleared = `${serial}|${pid}`; relayTok.pushed = ''; return 'cleared' }
    return 'fail'
  }
  if (!force && relayTok.pushed === key) return 'same'
  if (!force && relayTok.pushFailAt && Date.now() - relayTok.pushFailAt < 30e3) return 'fail'
  if (pushDeviceToken(tok)) { relayTok.pushed = key; relayTok.cleared = ''; relayTok.pushFailAt = 0; return 'pushed' }
  relayTok.pushFailAt = Date.now()
  return 'fail'
}
function tokenMsg(res, prefix = '') {
  if (res === 'pushed') msg(`${prefix}中继令牌已推到头显：头显空闲卡片上会出现「実験を開始」（经中继开始单人模式会话）`, 'ok')
  else if (res === 'cleared') msg(`${prefix}头显内「実験を開始」不可用：${relayTok.why || '取不到中继令牌'}（已删掉头显上的旧令牌）`, 'warn')
  else if (res === 'fail') msg(`${prefix}中继令牌推送 / 清理失败（adb），30 秒后再试`, 'warn')
}

// ── 子命令 ────────────────────────────────────────────────────────────
function needAdb() {
  if (ADB) return true
  msg('找不到 adb。安装：brew install --cask android-platform-tools（或设环境变量 ADB_PATH）。', 'error')
  return false
}

async function cmdTunnel() {
  msg(`== tunnel：adb reverse tcp:${PORT} tcp:${PORT} ==`, 'title')
  if (!(await webListening())) {
    msg(`本机网页 ${PORT} 没在监听：先在另一个终端运行 bash start_relay.sh。`, 'error')
    return 1
  }
  if (reverseOk()) msg(`隧道已存在：头显 127.0.0.1:${PORT} → 本机 ${PORT}`, 'ok')
  else if (addReverse()) msg(`已建立隧道：头显 127.0.0.1:${PORT} → 本机 ${PORT}`, 'ok')
  else { msg(`adb reverse 失败：${adb(['reverse', `tcp:${PORT}`, `tcp:${PORT}`], 10000).text}`, 'error'); return 1 }
  // 经本机网页查后端：中继模式下走 本机网页 → 服务器网页 → 后端
  const h = await http(`${WEB}/health`, 8000)
  if (!h.ok) {
    const why = h.status === 502 ? `本机网页连不上服务器（${(h.data && h.data.error) || 'HTTP 502'}）` : (h.status ? `HTTP ${h.status}` : (h.err || '无响应'))
    msg(`本机 ${WEB}/health 失败：${why}。运行 doctor 查 DNS / 服务器。`, 'error')
    return 1
  }
  if (!healthOk(h)) { msg(`本机 ${WEB}/health 回了 HTTP ${h.status}，但不是 M1 后端的 {"status":"ok"}：start_relay.sh 的目标不是 M1 服务器？`, 'error'); return 1 }
  const resp = deviceHttp()
  if (/\s200\s/.test(resp)) { msg(`头显经隧道访问 http://127.0.0.1:${PORT}/health 正常。`, 'ok'); return 0 }
  msg(`头显经隧道访问 /health 失败（${resp || '无响应'}）。`, 'error')
  return 1
}

async function cmdLaunch() {
  msg('== launch：启动头显 App ==', 'title')
  if (!appInstalled()) { msg(`${PKG} 未安装：在 Windows 上用 quest.ps1 install，或 adb install -r m1collect.apk。`, 'error'); return 1 }
  if (!opt.force) {
    const st = await runState()
    const live = appPid()
    if (runActive(st) && live) {
      msg(`后端正在运行实验（${runText(st.pb)}），头显 App 还在运行（pid ${live}）：am start -S 会杀掉它、中断当前试次，已取消。确实要重启加 --force。`, 'error')
      return 1
    }
  }
  if ((await cmdTunnel()) !== 0) { msg('USB 隧道不可用，取消启动。', 'error'); return 1 }
  const info = await webInfo()
  if (info.mode === 'relay' && info.target && authority(info.target) !== authority(SERVER)) {
    msg(`本机网页中继到 ${info.target}，不是头显内置的服务器 ${SERVER}：这次采集的数据会写到别处。`, 'warn')
  }
  wake()
  const pre = await headset()
  const prevInst = pre ? String(pre.instance_id || '') : null
  const oldPid = appPid()
  const devTs = shell("date '+%m-%d %H:%M:%S.000'", 8000).out.trim()
  const cmd = `am start -S -n ${PKG}/${ACTIVITY} --es backend_url '${APP_URL}' --es failover off`
  clearStopMark()
  msg(`adb shell ${cmd}`, 'dim')
  const r = shell(cmd, 30000)
  for (const l of r.text.split(/\r?\n/)) if (l.trim()) msg('  ' + l.trim(), 'dim')
  if (/^\s*Error/m.test(r.text) || /Exception/.test(r.text)) { msg('am start 报错，App 没有启动。', 'error'); return 1 }
  // am start 不管成败都返回 0，只认 pidof（要和启动前的 pid 不同）
  let pid = ''
  for (let t = Date.now() + 10000; Date.now() < t;) {
    pid = appPid()
    if (pid && pid !== oldPid) break
    pid = ''
    await sleep(500)
  }
  if (!pid) {
    let blk = ''
    if (/^\d\d-\d\d \d\d:\d\d:\d\d/.test(devTs)) blk = shell(`logcat -d -T '${devTs}' | grep 'Launch is blocked' | tail -1`, 15000).out.trim()
    const pw = shell('dumpsys power | grep -m1 mWakefulness=', 8000).out
    if (blk) {
      const m = blk.match(/because:\s*(.*?)\.?\s*Caching/)
      msg(`Horizon OS 拦下了这次启动：${m ? m[1] : blk}。没戴头显时常见（边界 / Guardian 提示）。系统会缓存这次启动，戴上后自己拉起。`, 'error')
    } else if (!/Awake/.test(pw)) {
      msg('10 秒内没看到 App 进程：头显仍在休眠（没戴）。戴上头显，或调试时先 prox off 再 launch。', 'error')
    } else {
      msg('10 秒内没看到 App 进程，启动失败（可能刚起就崩了）：adb logcat -d | grep -i unity 查看。', 'error')
    }
    return 1
  }
  msg(`App 已启动：pid ${pid}`, 'ok')
  tokenMsg(await syncDeviceToken(info.mode, pid, true), '中继模式：')
  // 等新实例的第一次回报：instance_id 和启动前不同才算（旧进程被杀前的最后一次回报不算）。
  // 不拿 ts_ms 和本机时间比：ts_ms 是服务器时钟，Mac 的钟可能差几分钟；online（服务器算的 age_s < 5 s）和时钟无关
  let sawOld = false
  for (let t = Date.now() + 15000; Date.now() < t;) {
    const h = await headset()
    if (h) {
      const fresh = h.online === true
      const inst = String(h.instance_id || '')
      let isNew = false
      if (inst) { isNew = prevInst != null ? inst !== prevInst : fresh; if (fresh && !isNew) sawOld = true } else isNew = fresh
      if (isNew && fresh) {
        msg(`后端已收到新实例的回报  instance_id=${inst}  app_version=${h.app_version ?? ''}  transport=${h.transport ?? ''}  backend_url=${h.backend_url ?? ''}`, 'ok')
        if (h.transport && h.transport !== 'usb') msg(`  App 回报 transport=${h.transport}，不是 usb：头显装的是旧版 APK，装新版后重新 up。`, 'warn')
        return 0
      }
    }
    await sleep(1000)
  }
  if (sawOld) msg(`进程已起，但 15 秒内后端只收到旧实例（${prevInst}）的回报：检查隧道 / 中继，用 watch 查看。`, 'warn')
  else msg('进程已起，但 15 秒内后端没收到它的回报：头显没戴（休眠）、旧版 App，或 本机网页 → 服务器 不通。用 doctor / watch 查看。', 'warn')
  return 0
}

async function cmdGrant() {
  msg('== grant：授予面部 / 眼动追踪权限 ==', 'title')
  if (!appInstalled()) { msg(`${PKG} 未安装。`, 'error'); return 1 }
  let faceOk = false
  for (const perm of [PERM_FACE, PERM_EYE]) {
    const r = shell(`pm grant ${PKG} ${perm}`, 15000)
    const st = permState(shell(`dumpsys package ${PKG}`, 15000).out, perm)
    const short = perm.slice(perm.lastIndexOf('.') + 1)
    if (st === 'true') { msg(`  ${short}：已授予`, 'ok'); if (perm === PERM_FACE) faceOk = true; continue }
    const why = r.text.split(/\r?\n/).find(l => /has not requested|SecurityException|IllegalArgumentException|Unknown permission/.test(l)) || r.text.split(/\r?\n/).pop() || '原因不明'
    msg(`  ${short}：失败（${why.trim()}）`, perm === PERM_FACE ? 'error' : 'warn')
  }
  const dump = shell(`dumpsys package ${PKG}`, 15000).out
  for (const perm of ['horizonos.permission.FACE_TRACKING', 'horizonos.permission.EYE_TRACKING']) {
    if (permState(dump, perm) === 'false') {
      shell(`pm grant ${PKG} ${perm}`, 15000)
      const ok2 = permState(shell(`dumpsys package ${PKG}`, 15000).out, perm) === 'true'
      msg(`  ${perm}：${ok2 ? '已授予' : '授予失败'}`, ok2 ? 'ok' : 'warn')
    }
  }
  if (appPid()) msg('  App 正在运行：已关闭的面部追踪不会因授权自动恢复，用 launch 重启 App。', 'warn')
  return faceOk ? 0 : 1
}

async function cmdStop() {
  msg('== stop：force-stop ==', 'title')
  const st = await runState()
  if (runActive(st)) msg(`注意：后端仍在运行实验（${runText(st.pb)}）。App 停掉后后端会以 headset_offline 自动暂停；要结束这一场请在网页上点「停止」。`, 'warn')
  shell(`am force-stop ${PKG}`, 15000)
  for (let i = 0; i < 10; i++) {
    if (!appPid()) {
      msg(`${PKG} 已停止。`, 'ok')
      if (writeJson(STOP_FILE, { serial, ts_ms: Date.now() })) msg(`已记下 ${path.relative(REPO, STOP_FILE)}：正在运行的 watch 不会自动重启它；下次 launch / up 时撤销。`, 'dim')
      return 0
    }
    await sleep(500)
  }
  msg(`force-stop 后进程仍在（pid ${appPid()}）。`, 'error')
  return 1
}

async function cmdProx() {
  const a = opt.arg
  let action = '', desc = ''
  if (a === 'off') { action = 'com.oculus.vrpowermanager.prox_close'; desc = '已停用距离传感器：摘下头显也不会休眠（直到 prox on 或重启头显）。采集前记得 prox on。' }
  else if (a === 'on') { action = 'com.oculus.vrpowermanager.automation_disable'; desc = '已恢复距离传感器的正常行为。' }
  else { msg('用法：node tools/quest_mac.mjs prox off|on', 'error'); return 2 }
  if (a === 'off' && !opt.force) {
    const st = await runState()
    if (runActive(st)) { msg(`后端正在运行实验（${runText(st.pb)}）：prox off 会让摘下头显不再自动暂停，已取消（确有需要加 --force）。`, 'error'); return 1 }
  }
  const r = shell(`am broadcast -a ${action}`, 15000)
  if (!/Broadcast completed/.test(r.text)) { msg(`广播失败：${r.text}`, 'error'); return 1 }
  msg(desc, 'ok')
  if (writeJson(PROX_FILE, { state: a, serial, ts_ms: Date.now() })) msg(`状态已记到 ${path.relative(REPO, PROX_FILE)}`, 'dim')
  else if (a === 'off') { msg('距离传感器已停用，但状态没记下来：之后 doctor / up / watch 都不会提醒。采集前务必 prox on。', 'error'); return 1 }
  return 0
}

async function cmdStatus() {
  msg('== status ==', 'title')
  const st = await runState()
  if (st) msg(`后端：mode=${st.pb.mode ?? ''} phase=${st.pb.phase ?? ''} paused=${st.pb.paused ?? ''}${runActive(st) ? '  ' + runText(st.pb) : ''}`)
  else msg(`后端：经 ${WEB} 读不到 /api/stimlib/playback（网页没开或连不上服务器）`, 'warn')
  const h = await headset()
  if (h) {
    for (const k of ['online', 'age_s', 'app_version', 'instance_id', 'transport', 'backend_url', 'user_present', 'app_focus', 'app_paused', 'ft_perm', 'ft_src', 'fea_hz', 'fea_ok', 'battery', 'battery_state', 'phase_seen', 'cached_count', 'error'])
      if (h[k] !== undefined) msg(`  ${k} = ${JSON.stringify(h[k])}`)
  }
  const px = proxWarnText()
  if (px) msg(px, 'warn')
  if (ADB && selectDevice(true)) {
    const b = battery()
    msg(`设备 ${serial}：App pid ${appPid() || '（没在运行）'}，隧道 ${reverseOk() ? '在' : '不在'}，电量 ${b.level ?? '?'}%${b.charging ? '（充电中）' : ''}`)
  }
  return 0
}

async function cmdDoctor() {
  msg('== doctor ==', 'title')
  checkErr = 0; checkWarn = 0
  // 本机网页 / 中继
  const listening = await webListening()
  let info = { mode: 'unknown', target: '', name: '' }
  if (!listening) check('error', '本机网页', `${PORT} 没在监听：另开一个终端运行 bash start_relay.sh`)
  else {
    info = await webInfo()
    if (info.mode === 'relay') {
      if (info.target && authority(info.target) !== authority(SERVER)) check('warn', '本机网页', `中继到 ${info.target}，不是头显内置的服务器 ${SERVER}（App 的连接面板会拒绝这台 Mac）`)
      else check('ok', '本机网页', `中继模式：${WEB} 的 /api 反代到 ${info.target || SERVER}`)
    } else if (info.mode === 'local') check('warn', '本机网页', `9500 不是中继模式（relay=false，target=${info.target}）：Mac 上请用 start_relay.sh，不要直接 npm run dev`)
    else check('error', '本机网页', `${WEB}/m1web.json 和 /health 都不通`)
  }
  // DNS + 直连服务器（绕过本机网页，区分「Mac 到服务器」和「中继进程」）
  const target = info.mode === 'relay' && info.target ? `http://${info.target}` : SERVER
  let host = ''
  try { host = new URL(target).hostname } catch { }
  if (host) {
    const d = await dnsCheck(host)
    if (!d.sys.length) check('error', 'DNS', `${host} 在这台 Mac 上解析不出来（公共 DNS：${d.pub.join(',') || '无应答'}）`)
    else if (d.stale) check('error', 'DNS', `${host} 在这台 Mac 上解析成 ${d.sys.join(',')}，公共 DNS 是 ${d.pub.join(',')}：服务器换了 IP，本机还缓存着旧的。运行 ${FLUSH_DNS}，然后重启 start_relay.sh`)
    else check('ok', 'DNS', `${host} → ${d.sys.join(',')}${d.pub.length ? '' : '（公共 DNS 查不到，没法核对）'}`)
  }
  const direct = await http(`${target.replace(/\/+$/, '')}/health`, 10000)
  if (healthOk(direct)) check('ok', '服务器', `直连 ${target}/health 正常`)
  else check('error', '服务器', `直连 ${target}/health 失败（${direct.status ? 'HTTP ' + direct.status : direct.err || '无响应'}）：场地网络可能挡了出站 ${new URL(target).port || 80} 端口，或服务器 / DNS 有问题`)
  if (listening) {
    const h = await http(`${WEB}/health`, 8000)
    if (healthOk(h)) check('ok', '后端', `经本机网页 ${WEB}/health 正常（本机网页 → 服务器网页 → 后端）`)
    else check('error', '后端', `经本机网页 ${WEB}/health 失败（${h.status === 502 ? (h.data && h.data.error) || 'HTTP 502：中继连不上服务器' : h.status ? 'HTTP ' + h.status : h.err || '无响应'}）`)
    if (info.mode === 'relay' && healthOk(h)) {
      const tok = await ensureRelayToken()
      if (tok) check('ok', '头显内开始', `中继令牌可用（经本机网页 → 服务器验证通过，${Math.round((relayTok.expMs - Date.now()) / 3600e3)} 小时后过期，up / watch 自动续）`)
      else check('warn', '头显内开始', `头显里不会显示「実験を開始」：${relayTok.why || '取不到中继令牌'}`)
    }
    const v = await http(`${WEB}/m1view/status`, 3000)
    if (v.ok && v.data && v.data.ok) check('ok', '头显画面', `/m1view/status relay=${v.data.relay} viewers=${v.data.viewers}`)
    else check('warn', '头显画面', `${WEB}/m1view/status 没有：本机前端代码太旧，从服务器拷最新的 CoreCode/frontend 后重启 start_relay.sh`)
  }
  // adb / 设备
  if (!ADB) { check('error', 'adb', '找不到：brew install --cask android-platform-tools（或设 ADB_PATH）') }
  else {
    const v = run(ADB, ['version'], 8000).out.split(/\r?\n/)[0] || ''
    check('ok', 'adb', `${ADB}  ${v}`)
    if (!selectDevice(true)) {
      const { list } = devices()
      const desc = list.length ? list.map(x => `${x.serial}(${x.state})`).join(', ') : '没有'
      check('error', '设备', `没有可用的设备：${desc}。插上 USB；unauthorized 时戴上头显点「允许 USB 调试」`)
    } else {
      const model = shell('getprop ro.product.model', 8000).out.trim()
      const b = battery()
      const pw = shell('dumpsys power | grep -m1 mWakefulness=', 8000).out.trim().replace(/^.*=/, '')
      check('ok', '设备', `${serial}  ${model}  电量 ${b.level ?? '?'}%${b.charging ? '（充电中）' : ''}  ${pw}`)
      if (b.level != null && b.level < 30 && !b.charging) check('warn', '电量', `${b.level}% 且没在充电`)
      if (!appInstalled()) check('error', 'App', `${PKG} 未安装（Windows 上 quest.ps1 install，或 adb install -r m1collect.apk）`)
      else {
        const dump = shell(`dumpsys package ${PKG}`, 15000).out
        const ver = (dump.match(/versionName=(\S+)/) || [])[1] || '?'
        check('ok', 'App', `已安装 ${ver}，pid ${appPid() || '（没在运行）'}`)
        const pf = permState(dump, PERM_FACE)
        check(pf === 'true' ? 'ok' : 'error', '权限', `FACE_TRACKING=${pf || '未声明'} EYE_TRACKING=${permState(dump, PERM_EYE) || '未声明'}${pf === 'true' ? '' : '（grant）'}`)
      }
      if (reverseOk()) {
        check('ok', '隧道', `adb reverse tcp:${PORT} → 本机 tcp:${PORT}`)
        const resp = deviceHttp()
        if (/\s200\s/.test(resp)) check('ok', '头显侧', `127.0.0.1:${PORT}/health 正常`)
        else check('error', '头显侧', `127.0.0.1:${PORT}/health 失败（${resp || '无响应'}）`)
      } else check('warn', '隧道', `未建立（tunnel；launch / up 会自动建）`)
    }
  }
  // 头显回报 / 运行状态 / 距离传感器
  if (listening) {
    const h = await headset()
    if (h) {
      const lvl = h.online ? 'ok' : 'warn'
      check(lvl, '头显回报', `${h.online ? '在线' : '离线'}（${Math.round(Number(h.age_s) || 0)} 秒前） app ${h.app_version ?? '?'} transport=${h.transport ?? '?'} ft_src=${h.ft_src ?? '?'} user_present=${h.user_present}`)
    }
    const st = await runState()
    if (runActive(st)) check('dim', '后端', `正在运行实验：${runText(st.pb)}`)
  }
  const px = proxWarnText()
  if (px) check('warn', '距离传感器', px)
  msg(`doctor 结束：${checkErr} 个错误，${checkWarn} 个警告`, checkErr ? 'error' : checkWarn ? 'warn' : 'ok')
  return checkErr ? 1 : 0
}

// ── watch ─────────────────────────────────────────────────────────────
function saveCrashLogcat(st, oldPid) {
  try {
    fs.mkdirSync(LOG_DIR, { recursive: true })
    const d = new Date()
    const base = `crash_${d.getFullYear()}${pad(d.getMonth() + 1)}${pad(d.getDate())}_${pad(d.getHours())}${pad(d.getMinutes())}${pad(d.getSeconds())}`
    let f = path.join(LOG_DIR, base + '.txt')
    for (let k = 2; fs.existsSync(f) && k < 100; k++) f = path.join(LOG_DIR, `${base}_${k}.txt`)
    const r = adb(['logcat', '-d', '-v', 'threadtime', '-b', 'main', '-b', 'system', '-b', 'crash'], 30000)
    const pb = st?.pb || {}
    const run = pb.run || {}
    const hdr = [`# quest_mac.mjs watch：App 进程消失时自动保存  ${stamp(d)}`, `# 设备 ${serial}  包 ${PKG}  原 pid ${oldPid}`,
      `# 后端：mode=${pb.mode} phase=${pb.phase} paused=${pb.paused} auto_pause_reason=${pb.auto_pause_reason} session=${run.session_id} subject=${run.subject_id} index=${run.index}/${run.total} stimulus=${pb.stimulus?.id}`, '']
    fs.writeFileSync(f, hdr.join('\n') + '\n' + r.out)
    return f
  } catch (e) { msg(`  存 logcat 失败：${e.message}`, 'warn'); return '' }
}

function keepAwake() {
  // caffeinate -w：本进程退出时自动撤销。-i 空闲睡眠，-s 插电时的系统睡眠；合盖仍会睡眠
  if (process.platform !== 'darwin') return false
  try {
    const c = spawn('caffeinate', ['-i', '-s', '-w', String(process.pid)], { stdio: 'ignore' })
    c.on('error', () => { })
    c.unref()
    return true
  } catch { return false }
}

async function cmdWatch() {
  msg(`== watch：每 2 秒检查设备 / 网页 / 隧道 / App / 头显回报，Ctrl+C 退出${opt.seconds > 0 ? `，${opt.seconds} 秒后自动结束` : ''} ==`, 'title')
  if (logFile) { appendLog(`${stamp()} === watch 开始  设备 ${serial || '?'} ===`); msg(`事件同时追加到 ${logFile}`, 'dim') }
  if (keepAwake()) msg('已阻止 Mac 空闲睡眠（caffeinate），watch 退出后恢复；合上盖子仍会睡眠', 'dim')
  if (opt.relaunch) msg(`自动重启已开启：实验运行中 App 进程消失时，先存 logcat 到 QuestProScene/Logs/crash_*.txt，再重启 App（${RELAUNCH_WINDOW_MIN} 分钟内最多 ${RELAUNCH_MAX} 次）`, 'dim')
  msg('中继模式：Mac 没有后端令牌，watch 事件只记在屏幕和本地日志，不写进会话 events.csv；中继令牌（头显内开始）每轮检查，需要时重推', 'dim')
  const px0 = proxWarnText()
  if (px0) event(px0)

  const t0 = Date.now()
  const watchStartMs = Date.now()
  let prevDev = null, prevWeb = null, prevPid = null, prevOnline = null, prevUp = null, prevMode = ''
  let lastPid = '', lastAliveMs = 0, missN = 0
  const flags = {}
  let feaLowN = 0, lastLine = 0, lastRunCheck = 0, lastBatAt = 0, batLow = null, proxRunWarned = ''
  const rl = { times: [], last: 0, limitWarned: false, idleNoted: false, stopNoted: false }
  const flag = (key, val, text, level = 'warn') => {
    if (flags[key] === undefined) { flags[key] = val; return }
    if (flags[key] !== val) { flags[key] = val; event(text, level) }
  }

  for (;;) {
    if (opt.seconds > 0 && Date.now() - t0 > opt.seconds * 1000) { msg('watch 到时结束。', 'dim'); return 0 }
    // 1. 设备
    let dev = serial ? deviceState() === 'device' : false
    if (!dev && !opt.serial) { const s = selectDevice(true); dev = !!s }
    if (dev !== prevDev) {
      if (dev) event(`设备已连接：${serial}`, prevDev === null ? 'ok' : 'ok')
      else event(prevDev === null ? '等待头显 USB 连接（插上并在头显里允许 USB 调试）' : '设备断开（USB 拔了 / adb 断了）：数据在头显上积压，插回后自动重建隧道', prevDev === null ? 'warn' : 'error')
      prevDev = dev
    }
    // 2. 本机网页
    const web = await webListening()
    if (web !== prevWeb) {
      if (web) { const i = await webInfo(); prevMode = i.mode; event(`本机网页 ${PORT} 在监听（${i.mode === 'relay' ? '中继到 ' + i.target : i.mode}）`, 'ok') }
      else event(`本机网页 ${PORT} 没在监听：start_relay.sh 停了？头显这期间连不上后端`, 'error')
      prevWeb = web
    }
    if (dev) {
      // 3. 隧道
      if (!reverseOk()) {
        if (addReverse()) event(prevPid === null ? '已建立隧道' : '隧道丢失，已重建', prevPid === null ? 'ok' : 'warn')
        else event('隧道丢失，重建失败（adb reverse）', 'error')
      }
      // 4. App 进程
      const pid = appPid()
      if (pid) { lastAliveMs = Date.now(); missN = 0; lastPid = pid; rl.idleNoted = false; rl.stopNoted = false } else missN++
      if (pid !== prevPid && prevPid !== null) {
        if (pid && !prevPid) event(`App 已启动：pid ${pid}`, 'ok')
        else if (pid && prevPid) event(`App 换了进程：pid ${prevPid} → ${pid}`, 'warn')
        else event(`App 进程消失（原 pid ${prevPid}）`, 'error')
      }
      prevPid = pid
      // 中继令牌：App 换了进程 / 令牌换了 / 快过期时重推；取不到时删掉头显上的旧令牌（状态变化时才提示）
      if (pid && web) {
        const tr = await syncDeviceToken(prevMode || 'relay', pid)
        if (tr === 'pushed') event('中继令牌已推到头显（头显内「実験を開始」可用）', 'ok')
        else if (tr === 'cleared') event(`头显内「実験を開始」不可用：${relayTok.why || '取不到中继令牌'}`, 'warn')
      }
      // 5. 自动重启
      if (!pid && missN >= 2 && opt.relaunch) await autoRelaunch(rl, lastPid, lastAliveMs, watchStartMs)
      // 6. 电量（每 60 秒）
      if (Date.now() - lastBatAt > 60000) {
        lastBatAt = Date.now()
        const b = battery()
        const low = b.level != null && b.level < 30 && !b.charging
        if (low !== batLow) { if (low) event(`头显电量 ${b.level}% 且没在充电`, 'warn'); batLow = low }
      }
    }
    // 拔线时 prevPid 保持原值：头显上的 App 不会因为拔 USB 而退出，插回后同一个 pid 不算「重新启动」
    // 7. 头显回报（经本机网页 → 服务器）
    if (web) {
      const h = await headset()
      if (h && prevUp === false) event('经本机网页又能读到头显回报了', 'ok')
      if (h) {
        const online = !!h.online
        if (online !== prevOnline) {
          if (prevOnline !== null || !online) event(online ? `头显回报恢复（app ${h.app_version ?? '?'}）` : `头显回报中断（${Math.round(Number(h.age_s) || 0)} 秒没有回报）`, online ? 'ok' : 'error')
          prevOnline = online
        }
        if (online) {
          flag('user_present', h.user_present, h.user_present ? '戴上头显（user_present）' : '摘下头显（user_present=false）', 'dim')
          flag('app_focus', h.app_focus, h.app_focus ? 'App 回到前台' : 'App 失焦（Meta 键 / 系统菜单）：面部追踪停了', h.app_focus ? 'ok' : 'warn')
          flag('ft_perm', h.ft_perm, h.ft_perm ? '面部追踪权限 ft_perm=true' : '面部追踪权限 ft_perm=false：grant 后重启 App', h.ft_perm ? 'ok' : 'error')
          flag('ft_src', h.ft_src, `面部追踪来源 ft_src=${h.ft_src}${h.ft_src === 'visual' ? '' : '（不是 visual：系统设置 → 动作追踪 → 面部追踪 是否打开 / 是否戴着）'}`, h.ft_src === 'visual' ? 'ok' : 'warn')
          flag('transport', h.transport, `连接方式 transport=${h.transport}${h.transport === 'usb' ? '' : '（不是 usb：旧版 APK）'}`, h.transport === 'usb' ? 'ok' : 'warn')
          const low = h.user_present && Number(h.fea_hz) < 25
          feaLowN = low ? feaLowN + 1 : 0
          if (feaLowN === 3) event(`blendshape 采样率连续约 6 秒 < 25 Hz（fea_hz=${h.fea_hz}）`, 'warn')
        }
      } else if (prevUp !== false) {
        event(`经本机网页读不到头显回报：中继连不上服务器？（doctor 查 DNS / 网络）`, 'error')
        prevUp = false
      }
      if (h) prevUp = true
      // 8. 每 10 秒读一次后端运行状态：实验运行中距离传感器还停用着（每场提醒一次）；每 30 秒一行状态
      if (Date.now() - lastRunCheck > 10000) {
        lastRunCheck = Date.now()
        const st = await runState()
        const sid = runActive(st) ? String(st.pb.run?.session_id || '') : ''
        if (sid && proxWarnText() && proxRunWarned !== sid) { proxRunWarned = sid; event(`实验在运行，但 ${proxWarnText()}`, 'error') }
        if (Date.now() - lastLine > 30000) {
          lastLine = Date.now()
          const hh = h || {}
          const line = `状态  设备=${dev ? 'ok' : '无'} 网页=ok App=${prevPid || '无'} 回报=${hh.online ? '在线' : '离线'} phase=${st?.pb?.phase ?? '?'} fea_hz=${hh.fea_hz ?? '?'} 电量=${hh.battery != null ? Math.round(hh.battery * 100) + '%' : '?'}`
          msg(`${hms()}  ${line}`, 'dim')
          appendLog(`${stamp()} ${line}`)
        }
      }
    }
    await sleep(2000)
  }
}

async function autoRelaunch(S, oldPid, lastAliveMs, watchStartMs) {
  const now = Date.now()
  if (S.last && now - S.last < RELAUNCH_GAP_S * 1000) return
  const st = await runState()
  if (!st) return
  if (!runActive(st)) {
    if (!S.idleNoted) { S.idleNoted = true; event(`App 进程不在，但后端没有正在运行的实验（mode=${st.pb.mode}），不自动重启；需要时 launch`, 'dim') }
    return
  }
  const stopMs = stopMarkMs()
  if (stopMs > 0 && stopMs >= Math.max(watchStartMs, lastAliveMs, runStartLocalMs(st))) {
    if (!S.stopNoted) { S.stopNoted = true; event(`App 是 ${hms(new Date(stopMs))} 用 stop 停的：实验仍在运行，但不自动重启；要继续就 launch，要结束就在网页上点「停止」`, 'warn') }
    return
  }
  S.times = S.times.filter(t => now - t < RELAUNCH_WINDOW_MIN * 60000)
  if (S.times.length >= RELAUNCH_MAX) {
    if (!S.limitWarned) { S.limitWarned = true; event(`${RELAUNCH_WINDOW_MIN} 分钟内已自动重启 ${S.times.length} 次，不再自动重启：查看 QuestProScene/Logs/crash_*.txt，处理后手动 launch`, 'error') }
    return
  }
  S.limitWarned = false
  S.last = now
  S.times.push(now)
  const f = saveCrashLogcat(st, oldPid)
  event(`实验运行中 App 进程消失（phase=${st.pb.phase}）${f ? '，logcat 已存 ' + path.basename(f) : '（logcat 没存下来）'}；自动重启 App（${RELAUNCH_WINDOW_MIN} 分钟内第 ${S.times.length} 次）`, 'error')
  const saved = opt.force
  opt.force = true   // 进程已经不在，不需要「实验运行中」的保护
  const r = await cmdLaunch()
  opt.force = saved
  if (r === 0) event(`自动重启成功：App pid ${appPid()}`, 'ok')
  else event(`自动重启失败（见上面 launch 的输出），${RELAUNCH_GAP_S} 秒后再试`, 'error')
}

async function cmdUp() {
  msg('== up：等头显和网页 → 授权 → 隧道 → 启动 App → watch ==', 'title')
  const px = proxWarnText()
  if (px && !opt.force) { msg(`${px}。up 拒绝执行：先 node tools/quest_mac.mjs prox on（桌面调试加 --force）。`, 'error'); return 1 }
  // 等本机网页
  let said = false
  while (!(await webListening())) {
    if (!said) { msg(`等待本机网页 ${PORT}：另开一个终端运行 bash start_relay.sh（每 3 秒查一次，Ctrl+C 退出）`, 'warn'); said = true }
    await sleep(3000)
  }
  const info = await webInfo()
  if (info.mode === 'local') msg(`本机网页 9500 不是中继模式（relay=false）：Mac 上请用 start_relay.sh。`, 'warn')
  // 等设备
  said = false
  while (!selectDevice(true)) {
    if (!said) { selectDevice(false); msg('等待头显 USB 连接（每 3 秒查一次，Ctrl+C 退出）', 'warn'); said = true }
    await sleep(3000)
  }
  msg(`设备：${serial}`, 'ok')
  if (!appInstalled()) { msg(`${PKG} 未安装：在 Windows 上 quest.ps1 install，或 adb install -r m1collect.apk。`, 'error'); return 1 }
  if (permState(shell(`dumpsys package ${PKG}`, 15000).out, PERM_FACE) !== 'true') await cmdGrant()
  // 实验在跑、App 还活着：不重启 App，只建隧道后进入 watch
  const st = await runState()
  const live = appPid()
  if (runActive(st) && live) {
    msg(`后端正在运行实验（${runText(st.pb)}），App 还活着（pid ${live}）：不重启 App，只检查隧道后进入 watch。`, 'warn')
    await cmdTunnel()
  } else {
    const r = await cmdLaunch()
    if (r !== 0) msg('launch 没成功：进入 watch 继续守护隧道；戴上头显后 App 会被系统拉起，或再运行一次 up。', 'warn')
  }
  if (!logFile) {
    const d = new Date()
    logFile = path.join(LOG_DIR, `watch_mac_${d.getFullYear()}${pad(d.getMonth() + 1)}${pad(d.getDate())}.log`)
    try { fs.mkdirSync(LOG_DIR, { recursive: true }) } catch { }
  }
  return cmdWatch()
}

function help() {
  const lines = fs.readFileSync(fileURLToPath(import.meta.url), 'utf8').split('\n')
  const end = lines.findIndex(l => l.startsWith('import '))
  console.log(lines.slice(1, end).map(l => l.replace(/^\/\/ ?/, '')).join('\n').trim())
  return 0
}

// ── 入口 ──────────────────────────────────────────────────────────────
async function main() {
  if (opt.log) { logFile = path.resolve(opt.log); try { fs.mkdirSync(path.dirname(logFile), { recursive: true }) } catch { } }
  const cmd = opt.cmd || 'help'
  if (cmd === 'help') return help()
  if (cmd === 'launch' && opt.arg && opt.arg !== '-usb') { msg('Mac 版 launch 只走 USB（127.0.0.1:9500），不接受地址参数。', 'error'); return 2 }
  const table = { doctor: cmdDoctor, status: cmdStatus, tunnel: cmdTunnel, launch: cmdLaunch, watch: cmdWatch, grant: cmdGrant, stop: cmdStop, prox: cmdProx, up: cmdUp }
  const fn = table[cmd]
  if (!fn) { msg(`未知子命令：${cmd}（node tools/quest_mac.mjs help）`, 'error'); return 2 }
  if (cmd === 'doctor' || cmd === 'status') return fn()
  if (!needAdb()) return 1
  if (cmd !== 'up' && cmd !== 'watch' && !selectDevice(false)) return 1
  if (cmd === 'watch' && !logFile) {
    const d = new Date()
    logFile = path.join(LOG_DIR, `watch_mac_${d.getFullYear()}${pad(d.getMonth() + 1)}${pad(d.getDate())}.log`)
    try { fs.mkdirSync(LOG_DIR, { recursive: true }) } catch { }
  }
  return fn()
}

process.on('SIGINT', () => { appendLog(`${stamp()} === watch 结束（Ctrl+C） ===`); console.log(''); process.exit(130) })
main().then(code => process.exit(code ?? 0), e => { msg(`出错：${e && e.stack || e}`, 'error'); process.exit(1) })
