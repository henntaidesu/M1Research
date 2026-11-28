// 笔记本中继模式（采集流程完善 v3 规格 P1）。由 vite.config.js 引入，只在 dev server（npm run dev）里生效。
//
// 中继模式：笔记本只跑本前端，/api、/health 反代到服务器网页（VITE_API_PROXY_TARGET=http://nas.makurochan.com:9500，
// start_relay.bat 设置），链路 = 头显（USB）/ 浏览器 → 本机 Vite 9500 → 服务器 Vite 9500 → 后端 9501。
//
// 本插件提供 GET /m1web.json：{"m1web":1,"name":<主机名>,"url":"http://<请求的 Host>","relay":<bool>,"target":<反代目标 host>}，
// 头显的连接设置面板 / quest.ps1 用它确认这台电脑的网页背后是哪个后端、是不是中继模式。
// 2026-11-26 起头显只经 USB 连接，局域网信标（UDP 9599，VITE_LAN_BEACON）已去掉。头显视角见 vite-m1view.js。
import os from 'node:os'

/** 规范化反代目标：去空白和末尾的 /，没写协议时补 http://；不是合法 http(s) URL 时抛错（vite 启动直接失败，比静默用错地址好）。 */
export function normalizeTarget(raw) {
  let t = String(raw || '').trim()
  if (!t) return ''
  if (!/^[a-z][a-z0-9+.-]*:\/\//i.test(t)) t = 'http://' + t
  let u
  try {
    u = new URL(t)
  } catch {
    throw new Error(`VITE_API_PROXY_TARGET 不是合法地址：${raw}`)
  }
  if (u.protocol !== 'http:' && u.protocol !== 'https:') {
    throw new Error(`VITE_API_PROXY_TARGET 只支持 http:// 或 https://：${raw}`)
  }
  return t.replace(/\/+$/, '')
}

/** 反代目标是不是本机（localhost / 127.x / ::1）：本机 = 普通模式；其他 = 中继模式（changeOrigin、m1web.json 里 relay=true）。 */
export function isLocalTarget(target) {
  let host
  try {
    host = new URL(target).hostname.toLowerCase()
  } catch {
    return true
  }
  host = host.replace(/^\[|\]$/g, '')
  return host === 'localhost' || host.endsWith('.localhost') || host === '::1' || host === '0.0.0.0' || /^127\./.test(host)
}

/** 反代目标的 host（含非默认端口），写进 m1web.json 的 target 字段。 */
export function targetHost(target) {
  try {
    return new URL(target).host
  } catch {
    return String(target || '')
  }
}

/**
 * /api、/health 的反代选项（每个 context 各要一份新对象）。
 * 中继模式（目标不是本机）：changeOrigin（服务器 Vite 看到的 Host 是它自己的域名）；
 * cookieDomainRewrite 去掉 Set-Cookie 的 Domain（后端现在不设 Domain，这里防将来加了以后浏览器拒收 localhost 上的 Cookie）；
 * 服务器网页连不上时回 502 + JSON 原因（Vite 默认回一个空的 500，quest.ps1 / 网页看不出是中继断了）。
 */
export function apiProxyOptions(target) {
  if (isLocalTarget(target)) return { target }
  const host = targetHost(target)
  return {
    target,
    changeOrigin: true,
    cookieDomainRewrite: { '*': '' },
    configure: (proxy) => {
      // 先于 Vite 自己的 error 处理器注册：这里写了响应，Vite 的处理器只记日志、不再写 500
      proxy.on('error', (err, req, res) => {
        if (!res || typeof res.writeHead !== 'function' || res.headersSent || res.writableEnded) return
        res.writeHead(502, { 'Content-Type': 'application/json; charset=utf-8', 'Cache-Control': 'no-store' })
        res.end(JSON.stringify({ ok: false, error: `relay: upstream ${host} unreachable (${err.code || err.message})` }))
      })
    },
  }
}

/** Host 请求头只允许主机名 / IP / [IPv6] / 端口字符，否则退回 127.0.0.1:<端口>。 */
function safeHost(h, port) {
  const v = String(h || '').trim()
  if (v && v.length <= 255 && /^[A-Za-z0-9.\-:[\]]+$/.test(v)) return v
  return `127.0.0.1:${port}`
}

/** Vite 插件。target：/api、/health 的反代目标。 */
export function m1webPlugin({ target }) {
  const relay = !isLocalTarget(target)
  const host = targetHost(target)
  return {
    name: 'm1web-relay',
    apply: 'serve',
    configureServer(server) {
      const logger = server.config.logger
      // 监听后 Vite 会把实际端口写回 server.config.server.port（命令行 --port 覆盖时也对）
      const getPort = () => server.config.server.port || 9500

      server.middlewares.use((req, res, next) => {
        const path = (req.url || '').split('?')[0]
        if (path !== '/m1web.json') return next()
        if (req.method !== 'GET' && req.method !== 'HEAD') {
          res.statusCode = 405
          res.setHeader('Allow', 'GET, HEAD')
          res.end()
          return
        }
        const body = JSON.stringify({
          m1web: 1,
          name: os.hostname(),
          url: `http://${safeHost(req.headers.host, getPort())}`,
          relay,
          target: host,
        })
        res.statusCode = 200
        res.setHeader('Content-Type', 'application/json; charset=utf-8')
        res.setHeader('Cache-Control', 'no-store')
        res.setHeader('Access-Control-Allow-Origin', '*')
        res.end(req.method === 'HEAD' ? undefined : body)
      })

      if (relay) {
        logger.info(`[m1web] RELAY mode: /api and /health are proxied to ${target} (no local backend needed)`, { timestamp: true })
      }
    },
  }
}
