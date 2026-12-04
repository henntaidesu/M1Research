import os from 'node:os'
import { defineConfig, loadEnv } from 'vite'
import vue from '@vitejs/plugin-vue'
import { m1webPlugin, apiProxyOptions, normalizeTarget, isLocalTarget } from './vite-m1web.js'
import { m1viewPlugin } from './vite-m1view.js'

const WEB_PORT = 9500

/**
 * 审查 2026-11-26：反代目标是不是本 Vite 自己（本机回环 / 本机网卡 IP / 本机主机名 + 9500）。
 * 是的话 /api 会反代回自己、无限循环直到连接耗尽（头显和网页只看到超时），启动时就拒绝。
 */
function isSelfTarget(target) {
  let u
  try {
    u = new URL(target)
  } catch {
    return false
  }
  const port = Number(u.port || (u.protocol === 'https:' ? 443 : 80))
  if (port !== WEB_PORT) return false
  if (isLocalTarget(target)) return true
  const host = u.hostname.toLowerCase().replace(/^\[|\]$/g, '')
  if (host === os.hostname().toLowerCase()) return true
  for (const addrs of Object.values(os.networkInterfaces())) {
    for (const a of addrs || []) if (String(a.address).toLowerCase() === host) return true
  }
  return false
}

/**
 * 审查 2026-11-26：后端把带正确 X-Local-Token 的请求视同已登录（auth.py request_authed），而且不管请求从哪来。
 * 令牌只给本机脚本直连 9501 用（quest.ps1 从不经 9500 发它），所以经网页反代的请求一律去掉这个头：
 * 令牌万一泄露，也不能从公网 9500（或会场里笔记本的 9500）拿它登录。
 *
 * 例外（头显内开始，2026-12-03，约定 §2.17）：头显经 USB（adb reverse，连接从本机回环进来）调
 * /api/stimlib/headset/* 时带 quest.ps1 推给它的本机令牌，这一种保留。条件全部满足才保留：反代目标是本机后端
 * （不是中继：中继到服务器时令牌不出这台电脑）、路径在 /api/stimlib/headset/ 下、连接来自本机回环、
 * 没有 X-Forwarded-For / Forwarded（本机上的反代 / 隧道转来的公网请求会带它们）。
 */
const HEADSET_TOKEN_PREFIX = '/api/stimlib/headset/'
const LOOPBACK_ADDRS = new Set(['127.0.0.1', '::1', '::ffff:127.0.0.1'])

function keepHeadsetToken(req) {
  const url = String((req && (req.originalUrl || req.url)) || '')
  if (!url.startsWith(HEADSET_TOKEN_PREFIX)) return false
  const addr = String((req.socket && req.socket.remoteAddress) || '')
  if (!LOOPBACK_ADDRS.has(addr)) return false
  const h = req.headers || {}
  return !h['x-forwarded-for'] && !h['forwarded'] && !h['x-real-ip']
}

/**
 * 中继令牌（头显内开始走中继，2026-12-04，约定 §2.17；后端 auth.py「中继令牌」）。
 * - 中继网页（反代目标不是本机）：头显照旧把 m1_local_token.txt 的内容放进 X-Local-Token（这里是 quest_mac.mjs 推的中继令牌）。
 *   满足 keepHeadsetToken 的条件（/api/stimlib/headset/ 下、本机回环、没有转发头）时改放进 X-Relay-Token 转给服务器网页；
 *   X-Local-Token 一律去掉。
 * - 服务器网页（反代目标是本机后端）：X-Relay-Token 只在 /api/stimlib/headset/ 下转发（来源不限：中继网页从公网来），
 *   别的路径去掉。后端只在 headset/start_options、headset/start 上认它。
 */
function withoutLocalToken(opts, { allowHeadset = false, relay = false } = {}) {
  const prev = opts.configure
  return {
    ...opts,
    configure: (proxy, options) => {
      if (prev) prev(proxy, options)
      proxy.on('proxyReq', (proxyReq, req) => {
        const url = String((req && (req.originalUrl || req.url)) || '')
        if (relay) {
          const tok = keepHeadsetToken(req) ? String((req.headers || {})['x-local-token'] || '').trim() : ''
          proxyReq.removeHeader('x-local-token')
          if (tok) proxyReq.setHeader('x-relay-token', tok)
          else proxyReq.removeHeader('x-relay-token')
          return
        }
        if (!url.startsWith(HEADSET_TOKEN_PREFIX)) proxyReq.removeHeader('x-relay-token')
        if (allowHeadset && keepHeadsetToken(req)) return
        proxyReq.removeHeader('x-local-token')
      })
    },
  }
}

export default defineConfig(({ mode }) => {
  const env = loadEnv(mode, process.cwd(), '')
  const comfyTarget = env.VITE_COMFYUI_PROXY_TARGET || 'http://127.0.0.1:8188'

  // /api、/health 的反代目标（规格 v3 P1）。缺省本机后端；笔记本中继模式（start_relay.bat）设为服务器网页
  // http://nas.makurochan.com:9500：头显 / 浏览器 → 本机 Vite → 服务器 Vite → 后端，本机不跑后端。
  // 目标不是本机时 changeOrigin 等见 vite-m1web.js apiProxyOptions。
  const apiTarget = normalizeTarget(env.VITE_API_PROXY_TARGET) || 'http://localhost:9501'
  if (isSelfTarget(apiTarget)) {
    throw new Error(`VITE_API_PROXY_TARGET=${apiTarget} 指向本网页自己（端口 ${WEB_PORT}）：/api 会反代回自己无限循环。中继目标应是服务器网页，例如 http://nas.makurochan.com:9500`)
  }
  // 审查 2026-11-26：start_relay.bat 设 M1_RELAY=1。中继模式的目标是本机（localhost / 127.x）时，
  // 数据会写进这台笔记本上的后端（或者根本没有后端），/m1web.json 还会告诉头显「relay=false」——不是中继，拒绝启动
  const relayScript = ['1', 'true', 'yes', 'on'].includes(String(env.M1_RELAY || '').trim().toLowerCase())
  if (relayScript && isLocalTarget(apiTarget)) {
    throw new Error(`start_relay.bat 的目标 ${apiTarget} 是本机：中继模式必须指向服务器网页（例如 http://nas.makurochan.com:9500）。本机后端请用 start.bat`)
  }

  // 公网访问（路由器端口映射到公网 IP/DDNS 时 Host 不固定）：默认放行任意 Host。
  // 如需收紧，设环境变量 VITE_ALLOWED_HOSTS（逗号分隔的域名/IP），例：
  //   VITE_ALLOWED_HOSTS=nas.makurochan.com,1.2.3.4
  const allowedHosts = env.VITE_ALLOWED_HOSTS
    ? env.VITE_ALLOWED_HOSTS.split(',').map((s) => s.trim()).filter(Boolean)
    : true

  return {
    plugins: [
      vue(),
      m1webPlugin({ target: apiTarget }),
      // 头显视角（经 USB）：头显 → 本机网页 /m1view/frame → 本机浏览器 /m1view/stream；中继模式下限速转发到服务器网页
      m1viewPlugin({ target: apiTarget, relay: !isLocalTarget(apiTarget), env }),
    ],
    server: {
      host: '0.0.0.0',
      port: WEB_PORT,
      strictPort: true,
      allowedHosts,
      proxy: {
        '/health': withoutLocalToken(apiProxyOptions(apiTarget)),
        '/api': withoutLocalToken(apiProxyOptions(apiTarget), { allowHeadset: isLocalTarget(apiTarget), relay: !isLocalTarget(apiTarget) }),
        '/comfyui': {
          target: comfyTarget,
          changeOrigin: true,
          rewrite: (path) => path.replace(/^\/comfyui/, ''),
          ws: true,
          // ComfyUI 的 origin_only_middleware 会拒绝 Host≠Origin 的写请求（POST /prompt 返回 403）。
          // changeOrigin 只改了 Host，这里把 Origin 也改成目标地址，两者一致即可通过校验。
          configure: (proxy) => {
            const setOrigin = (proxyReq) => proxyReq.setHeader('origin', comfyTarget)
            proxy.on('proxyReq', setOrigin)
            proxy.on('proxyReqWs', setOrigin)
          },
        },
      },
    },
    preview: {
      host: '0.0.0.0',
      port: 9500,
      strictPort: true,
      allowedHosts,
    },
  }
})
