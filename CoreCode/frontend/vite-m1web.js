// 笔记本中继模式 + 局域网信标（采集流程完善 v3 规格 P1）。由 vite.config.js 引入，只在 dev server（npm run dev）里生效。
//
// 中继模式：笔记本只跑本前端，/api、/health 反代到服务器网页（VITE_API_PROXY_TARGET=http://nas.makurochan.com:9500，
// start_relay.bat 设置），链路 = 头显 / 浏览器 → 本机 Vite 9500 → 服务器 Vite 9500 → 后端 9501。
//
// 本插件提供：
//   * GET /m1web.json：{"m1web":1,"name":<主机名>,"url":"http://<请求的 Host>","relay":<bool>,"target":<反代目标 host>}，
//     头显 / quest.ps1 用它确认地址和本机是不是中继模式（总是开着，与信标开关无关）
//   * 局域网信标（VITE_LAN_BEACON=1）：每 2 s 向每个 IPv4 网卡的子网广播地址和 255.255.255.255 的 UDP 9599
//     各发一个数据报，内容是同样的 JSON（url 用该网卡的 IP），头显的连接设置面板据此自动发现本机
import os from 'node:os'
import dgram from 'node:dgram'

export const BEACON_PORT = 9599
const BEACON_INTERVAL_MS = 2000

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

/** 反代目标是不是本机（localhost / 127.x / ::1）：本机 = 普通模式；其他 = 中继模式（changeOrigin、信标里 relay=true）。 */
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

/** 反代目标的 host（含非默认端口），写进信标 / m1web.json 的 target 字段。 */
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

function ipv4ToInt(ip) {
  return ip.split('.').reduce((acc, b) => ((acc << 8) | (Number(b) & 255)) >>> 0, 0)
}

function intToIpv4(n) {
  return [24, 16, 8, 0].map((s) => (n >>> s) & 255).join('.')
}

/** 可用的 IPv4 网卡：[{ name, address, broadcast }]，跳过回环和链路本地（169.254/16）。 */
export function listLanNics() {
  const out = []
  for (const [name, addrs] of Object.entries(os.networkInterfaces())) {
    for (const a of addrs || []) {
      if (a.family !== 'IPv4' && a.family !== 4) continue // Node 18.0–18.3 的 family 是数字
      if (a.internal || a.address.startsWith('127.') || a.address.startsWith('169.254.')) continue
      let broadcast = ''
      if (a.netmask) {
        const bc = intToIpv4((ipv4ToInt(a.address) | (~ipv4ToInt(a.netmask) >>> 0)) >>> 0)
        if (bc !== a.address) broadcast = bc // /32（VPN 等）没有子网广播，只发 255.255.255.255
      }
      out.push({ name, address: a.address, broadcast })
    }
  }
  return out
}

function beaconPayload(url, relay, host) {
  return { m1web: 1, name: os.hostname(), url, relay, target: host }
}

/**
 * 启动信标。每个网卡一个绑定到该网卡 IP 的 UDP socket：Windows 上 255.255.255.255 只从绑定的那块网卡发出，
 * 信标里的 url 也就和收到它的网段对得上。每次发送前重新枚举网卡（开着中继再连会场 Wi-Fi 也能发现）。
 * 出错只在第一次警告（每个网卡 / 目的地址各一次），之后静默。返回停止函数。
 */
function startBeacon({ getPort, relay, host, logger }) {
  const socks = new Map() // 网卡 IP → { sock, ready }
  const warned = new Set()
  const warnOnce = (key, msg) => {
    if (warned.has(key)) return
    warned.add(key)
    logger.warn(`[m1web] ${msg} (further errors of this kind are not shown)`, { timestamp: true })
  }
  const drop = (addr) => {
    const s = socks.get(addr)
    if (!s) return
    socks.delete(addr)
    try {
      s.sock.close()
    } catch {
      /* 已关闭 */
    }
  }
  const send = (s, nic) => {
    const msg = Buffer.from(JSON.stringify(beaconPayload(`http://${nic.address}:${getPort()}`, relay, host)))
    const dests = nic.broadcast ? [nic.broadcast, '255.255.255.255'] : ['255.255.255.255']
    for (const d of dests) {
      try {
        s.sock.send(msg, BEACON_PORT, d, (err) => {
          if (err) warnOnce(`send:${nic.address}>${d}`, `beacon send failed ${nic.address} -> ${d}:${BEACON_PORT}: ${err.message}`)
        })
      } catch (err) {
        warnOnce(`send:${nic.address}>${d}`, `beacon send failed ${nic.address} -> ${d}:${BEACON_PORT}: ${err.message}`)
      }
    }
  }
  const ensure = (nic) => {
    let s = socks.get(nic.address)
    if (s) return s
    const sock = dgram.createSocket({ type: 'udp4', reuseAddr: true })
    s = { sock, ready: false }
    socks.set(nic.address, s)
    sock.on('error', (err) => {
      warnOnce(`sock:${nic.address}`, `beacon socket ${nic.address} (${nic.name}) error: ${err.message}`)
      drop(nic.address)
    })
    try {
      sock.bind(0, nic.address, () => {
        try {
          sock.setBroadcast(true)
          s.ready = true
          send(s, nic) // 绑定好立即发一次，不等下一轮
        } catch (err) {
          warnOnce(`sock:${nic.address}`, `beacon socket ${nic.address} cannot broadcast: ${err.message}`)
          drop(nic.address)
        }
      })
    } catch (err) {
      warnOnce(`sock:${nic.address}`, `beacon socket ${nic.address} bind failed: ${err.message}`)
      drop(nic.address)
    }
    return s
  }
  const tick = () => {
    const nics = listLanNics()
    const live = new Set(nics.map((n) => n.address))
    for (const addr of [...socks.keys()]) if (!live.has(addr)) drop(addr)
    for (const nic of nics) {
      const s = ensure(nic)
      if (s.ready && socks.get(nic.address) === s) send(s, nic)
    }
  }
  const timer = setInterval(tick, BEACON_INTERVAL_MS)
  if (timer.unref) timer.unref()
  tick()
  const nics = listLanNics()
  logger.info(
    `[m1web] LAN beacon: UDP ${BEACON_PORT} broadcast every ${BEACON_INTERVAL_MS / 1000} s (NICs: ${
      nics.map((n) => `${n.name} ${n.address}`).join(', ') || 'none yet - starts when a network comes up'
    })`,
    { timestamp: true },
  )
  return () => {
    clearInterval(timer)
    for (const addr of [...socks.keys()]) drop(addr)
  }
}

/** Host 请求头只允许主机名 / IP / [IPv6] / 端口字符，否则退回 127.0.0.1:<端口>。 */
function safeHost(h, port) {
  const v = String(h || '').trim()
  if (v && v.length <= 255 && /^[A-Za-z0-9.\-:[\]]+$/.test(v)) return v
  return `127.0.0.1:${port}`
}

/**
 * Vite 插件。target：/api、/health 的反代目标；beacon：是否开局域网信标（VITE_LAN_BEACON=1）。
 */
export function m1webPlugin({ target, beacon }) {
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
        const body = JSON.stringify(beaconPayload(`http://${safeHost(req.headers.host, getPort())}`, relay, host))
        res.statusCode = 200
        res.setHeader('Content-Type', 'application/json; charset=utf-8')
        res.setHeader('Cache-Control', 'no-store')
        res.setHeader('Access-Control-Allow-Origin', '*')
        res.end(req.method === 'HEAD' ? undefined : body)
      })

      if (relay) {
        logger.info(`[m1web] RELAY mode: /api and /health are proxied to ${target} (no local backend needed)`, { timestamp: true })
      }
      const http = server.httpServer
      if (!beacon || !http) return
      let stop = null
      http.once('listening', () => {
        stop = startBeacon({ getPort, relay, host, logger })
      })
      http.once('close', () => {
        if (stop) stop()
        stop = null
      })
    },
  }
}
