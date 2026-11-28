// 头显视角（2026-11-26 起经 USB）。由 vite.config.js 引入，只在 dev server（npm run dev）里生效——start.bat 与
// start_relay.bat 跑的都是 dev server。
//
// 链路：头显 HeadsetViewStreamer →（USB，adb reverse）→ 本机 Vite POST /m1view/frame（JPEG）
//       → 这台电脑上的浏览器 GET /m1view/stream（multipart/x-mixed-replace，<img> 直接显示），不经后端、不经服务器；
//       中继模式（VITE_API_PROXY_TARGET 不是本机）下再把帧限速转发到 <target>/m1view/frame，服务器网页上看的人也能看到。
// 「有人在看」= 本机有打开着的 /m1view/stream，或（中继模式）服务器网页回报有人看（每 2 秒问一次 <target>/m1view/want）。
// 头显没人看时不渲染、不编码：它每秒问一次 /m1view/want，推流时看每帧 POST 响应里的 want。
//
// 接口（都由本插件直接处理，不反代）：
//   POST /m1view/frame   body = JPEG（≤ 2 MB，必须以 FF D8 开头）；可选请求头 X-M1-Seq / X-M1-Ts / X-M1-Size，
//                        中继转发时加 X-M1-Relay: <中继主机名>。→ {"ok":true,"want":bool,"fps":n}
//   GET  /m1view/want    → {"ok":true,"want":bool,"fps":n}（头显空闲时轮询；中继也用它问服务器）
//   GET  /m1view/stream  MJPEG；连上时有新鲜帧（< 3 秒）就先发一帧。要登录（见下）
//   GET  /m1view/status  → {"ok":true,"has_frame","age_ms","seq","size","source","viewers","want","fps","relay",
//                           "upstream":{…}}。要登录
// 登录：来自本机回环地址的请求（这台电脑上的浏览器；头显经 adb reverse 也是回环）不检查；其他来源的 stream / status
//   用请求的 Cookie 问反代目标的 /api/auth/status（后端没设密码时直接放行），结果按 Cookie 缓存 30 秒。
//   POST /m1view/frame 与 GET /m1view/want 不要登录（头显和中继都不带 Cookie，与后端给头显开的白名单同理）：
//   公网上任何人都能往服务器网页的视角里塞一张 JPEG / 知道有没有人在看，但拿不到画面；只接受 JPEG、限大小、限频率。
import os from 'node:os'
import http from 'node:http'
import https from 'node:https'

const MAX_FRAME_BYTES = 2 * 1024 * 1024
const STALE_MS = 3000 // 超过这么久没新帧 = 头显没在推（新连上的浏览器不发旧帧）
const UPSTREAM_POLL_MS = 2000
const REMOTE_MIN_INTERVAL_MS = 50 // 非本机来源的帧每秒最多 20 张，多的直接丢
const AUTH_TTL_OK_MS = 30000
const AUTH_TTL_FAIL_MS = 5000
const BOUNDARY = 'm1frame'

function numEnv(v, def, lo, hi) {
  const n = Number(v)
  return Number.isFinite(n) && n >= lo && n <= hi ? n : def
}

function isLoopbackAddr(addr) {
  const a = String(addr || '').toLowerCase()
  return a === '::1' || a.startsWith('127.') || a.startsWith('::ffff:127.')
}

function sendJson(res, code, obj) {
  res.statusCode = code
  res.setHeader('Content-Type', 'application/json; charset=utf-8')
  res.setHeader('Cache-Control', 'no-store')
  res.end(JSON.stringify(obj))
}

/** 简单的 GET / POST（不跟随重定向），→ { status, body(Buffer) }；超时或出错时 reject。 */
function request(url, { method = 'GET', headers = {}, body = null, timeoutMs = 4000 } = {}) {
  return new Promise((resolve, reject) => {
    let u
    try {
      u = new URL(url)
    } catch (e) {
      reject(e)
      return
    }
    const lib = u.protocol === 'https:' ? https : http
    const req = lib.request(u, { method, headers: { ...headers, ...(body ? { 'Content-Length': body.length } : {}) } }, (r) => {
      const chunks = []
      r.on('data', (c) => chunks.push(c))
      r.on('end', () => resolve({ status: r.statusCode || 0, body: Buffer.concat(chunks) }))
      r.on('error', reject)
    })
    req.setTimeout(timeoutMs, () => req.destroy(new Error('timeout')))
    req.on('error', reject)
    if (body) req.write(body)
    req.end()
  })
}

function parseJson(buf) {
  try {
    return JSON.parse(buf.toString('utf8'))
  } catch {
    return null
  }
}

/** 读请求体，超过 limit 时 reject（带 code = 413）。 */
function readBody(req, limit) {
  return new Promise((resolve, reject) => {
    const chunks = []
    let n = 0
    let over = false
    req.on('data', (c) => {
      if (over) return
      n += c.length
      if (n > limit) {
        over = true
        const e = new Error('too large')
        e.code = 413
        reject(e)
        return
      }
      chunks.push(c)
    })
    req.on('end', () => {
      if (!over) resolve(Buffer.concat(chunks))
    })
    req.on('error', reject)
  })
}

/**
 * Vite 插件。target：/api 的反代目标（本机后端 http://localhost:9501，或中继模式下的服务器网页）。
 * 环境变量：VITE_VIEW_FPS（告诉头显的帧率上限，默认 6）、VITE_VIEW_FORWARD_FPS（中继转发到服务器的帧率上限，默认 2，0 = 不转发）。
 */
export function m1viewPlugin({ target, relay, env = {} }) {
  const fps = numEnv(env.VITE_VIEW_FPS, 6, 0.5, 30)
  const forwardFps = numEnv(env.VITE_VIEW_FORWARD_FPS, 2, 0, 30)
  const forwardEvery = forwardFps > 0 ? 1000 / forwardFps : Infinity
  const me = os.hostname()

  const st = {
    frame: null, // Buffer
    seq: 0,
    size: '',
    source: '', // 'headset' | 'relay:<host>'
    recvAt: 0,
    lastRemoteAt: 0,
    clients: new Set(), // 打开着的 /m1view/stream 响应
    up: { want: false, ok: false, error: '', checkedAt: 0, forwarded: 0, lastForwardAt: 0, inFlight: false },
  }
  const authCache = new Map() // cookie → { ok, until }

  const viewers = () => st.clients.size
  const want = () => viewers() > 0 || (relay && st.up.want)
  const wantBody = () => ({ ok: true, want: want(), fps })

  function writePart(res, buf) {
    // 每帧后面紧跟下一个 boundary：浏览器立即知道这一帧结束了，不用等下一帧才显示（少一帧延迟）
    res.write(`Content-Type: image/jpeg\r\nContent-Length: ${buf.length}\r\n\r\n`)
    res.write(buf)
    return res.write(`\r\n--${BOUNDARY}\r\n`)
  }

  function broadcast(buf) {
    for (const c of st.clients) {
      if (c.busy) continue // 这个浏览器还没收完上一帧：跳过本帧（慢客户端不拖住别人，也不堆内存）
      if (!writePart(c.res, buf)) {
        c.busy = true
        c.res.once('drain', () => {
          c.busy = false
        })
      }
    }
  }

  async function forward(buf, headers) {
    if (!relay || forwardFps <= 0 || !st.up.want || st.up.inFlight) return
    const now = Date.now()
    if (now - st.up.lastForwardAt < forwardEvery) return
    st.up.inFlight = true
    st.up.lastForwardAt = now
    try {
      const h = { 'Content-Type': 'image/jpeg', 'X-M1-Relay': me }
      for (const k of ['x-m1-seq', 'x-m1-ts', 'x-m1-size']) if (headers[k]) h[k] = String(headers[k])
      const r = await request(`${target}/m1view/frame`, { method: 'POST', headers: h, body: buf, timeoutMs: 5000 })
      const j = r.status === 200 ? parseJson(r.body) : null
      if (j && typeof j.want === 'boolean') {
        st.up.want = j.want
        st.up.ok = true
        st.up.error = ''
        st.up.forwarded++
      } else {
        st.up.ok = false
        st.up.error = `forward HTTP ${r.status}`
      }
    } catch (e) {
      st.up.ok = false
      st.up.error = `forward ${e.code || e.message}`
    } finally {
      st.up.inFlight = false
    }
  }

  async function pollUpstream() {
    try {
      const r = await request(`${target}/m1view/want`, { timeoutMs: 4000 })
      const j = r.status === 200 ? parseJson(r.body) : null
      if (j && typeof j.want === 'boolean') {
        st.up.want = j.want
        st.up.ok = true
        st.up.error = ''
      } else {
        // 服务器网页太旧（没有 /m1view）：SPA 回退给 index.html，或 404
        st.up.want = false
        st.up.ok = false
        st.up.error = `want HTTP ${r.status}${j ? '' : ' (not m1view)'}`
      }
    } catch (e) {
      st.up.want = false
      st.up.ok = false
      st.up.error = `want ${e.code || e.message}`
    }
    st.up.checkedAt = Date.now()
  }

  /** 非本机来源的 stream / status：问后端这个 Cookie 有没有登录（后端没设密码时 authenticated 恒为 true）。 */
  async function authed(req) {
    if (isLoopbackAddr(req.socket && req.socket.remoteAddress)) return true
    const cookie = String(req.headers.cookie || '')
    const hit = authCache.get(cookie)
    const now = Date.now()
    if (hit && hit.until > now) return hit.ok
    let ok = false
    try {
      const r = await request(`${target}/api/auth/status`, { headers: cookie ? { Cookie: cookie } : {}, timeoutMs: 4000 })
      const j = r.status === 200 ? parseJson(r.body) : null
      ok = !!(j && j.authenticated)
    } catch {
      ok = false
    }
    if (authCache.size > 200) authCache.clear()
    authCache.set(cookie, { ok, until: now + (ok ? AUTH_TTL_OK_MS : AUTH_TTL_FAIL_MS) })
    return ok
  }

  async function onFrame(req, res) {
    const remote = !isLoopbackAddr(req.socket && req.socket.remoteAddress)
    let buf
    try {
      buf = await readBody(req, MAX_FRAME_BYTES)
    } catch (e) {
      sendJson(res, e.code === 413 ? 413 : 400, { ok: false, error: e.code === 413 ? 'frame too large' : 'bad body' })
      return
    }
    if (buf.length < 4 || buf[0] !== 0xff || buf[1] !== 0xd8) {
      sendJson(res, 415, { ok: false, error: 'body is not a JPEG' })
      return
    }
    const now = Date.now()
    if (remote) {
      if (now - st.lastRemoteAt < REMOTE_MIN_INTERVAL_MS) {
        sendJson(res, 200, { ...wantBody(), dropped: true })
        return
      }
      st.lastRemoteAt = now
    }
    const relayHost = String(req.headers['x-m1-relay'] || '').slice(0, 64).replace(/[^A-Za-z0-9._-]/g, '')
    st.frame = buf
    st.seq = Number(req.headers['x-m1-seq']) || st.seq + 1
    st.size = String(req.headers['x-m1-size'] || '').slice(0, 16)
    st.source = relayHost ? `relay:${relayHost}` : remote ? 'remote' : 'headset'
    st.recvAt = now
    broadcast(buf)
    sendJson(res, 200, wantBody())
    // 中继：头显直接送来的帧才转发（别的中继转来的不再转）
    if (!relayHost) forward(buf, req.headers)
  }

  async function onStream(req, res) {
    if (!(await authed(req))) {
      sendJson(res, 401, { ok: false, error: 'login required' })
      return
    }
    res.writeHead(200, {
      'Content-Type': `multipart/x-mixed-replace; boundary=${BOUNDARY}`,
      'Cache-Control': 'no-store, no-cache, must-revalidate',
      Pragma: 'no-cache',
      Connection: 'keep-alive',
      'X-Accel-Buffering': 'no',
    })
    res.write(`--${BOUNDARY}\r\n`)
    const c = { res, busy: false }
    st.clients.add(c)
    if (st.frame && Date.now() - st.recvAt < STALE_MS) writePart(res, st.frame)
    const drop = () => st.clients.delete(c)
    req.on('close', drop)
    res.on('close', drop)
    res.on('error', drop)
  }

  async function onStatus(req, res) {
    if (!(await authed(req))) {
      sendJson(res, 401, { ok: false, error: 'login required' })
      return
    }
    const now = Date.now()
    sendJson(res, 200, {
      ok: true,
      m1view: 1,
      has_frame: !!st.frame,
      age_ms: st.frame ? now - st.recvAt : null,
      seq: st.seq,
      size: st.size,
      source: st.source,
      viewers: viewers(),
      want: want(),
      fps,
      relay,
      upstream: relay
        ? {
            target,
            want: st.up.want,
            ok: st.up.ok,
            error: st.up.error,
            checked_ms_ago: st.up.checkedAt ? now - st.up.checkedAt : null,
            forward_fps: forwardFps,
            forwarded: st.up.forwarded,
          }
        : null,
    })
  }

  return {
    name: 'm1-headset-view',
    apply: 'serve',
    configureServer(server) {
      const logger = server.config.logger
      server.middlewares.use((req, res, next) => {
        const path = (req.url || '').split('?')[0]
        if (!path.startsWith('/m1view/')) return next()
        const m = req.method
        const route = `${m} ${path}`
        const fail = (e) => {
          if (!res.headersSent) sendJson(res, 500, { ok: false, error: String(e && e.message) })
        }
        if (route === 'POST /m1view/frame') return void onFrame(req, res).catch(fail)
        if (route === 'GET /m1view/want') return void sendJson(res, 200, wantBody())
        if (route === 'GET /m1view/stream') return void onStream(req, res).catch(fail)
        if (route === 'GET /m1view/status') return void onStatus(req, res).catch(fail)
        const known = ['/m1view/frame', '/m1view/want', '/m1view/stream', '/m1view/status'].includes(path)
        sendJson(res, known ? 405 : 404, { ok: false, error: `${route} not supported` })
      })

      let timer = null
      if (relay && forwardFps > 0) {
        pollUpstream()
        timer = setInterval(pollUpstream, UPSTREAM_POLL_MS)
        if (timer.unref) timer.unref()
      }
      if (server.httpServer) {
        server.httpServer.once('close', () => {
          if (timer) clearInterval(timer)
          for (const c of st.clients) {
            try {
              c.res.end()
            } catch {
              /* 已关闭 */
            }
          }
          st.clients.clear()
        })
      }
      logger.info(
        `[m1view] headset view: POST /m1view/frame, browser /m1view/stream (fps ≤ ${fps})` +
          (relay ? (forwardFps > 0 ? `, forwarding to ${target} at ≤ ${forwardFps} fps when someone watches there` : ', forwarding off') : ''),
        { timestamp: true },
      )
    },
  }
}
