import { defineConfig, loadEnv } from 'vite'
import vue from '@vitejs/plugin-vue'
import { m1webPlugin, apiProxyOptions, normalizeTarget } from './vite-m1web.js'

export default defineConfig(({ mode }) => {
  const env = loadEnv(mode, process.cwd(), '')
  const comfyTarget = env.VITE_COMFYUI_PROXY_TARGET || 'http://127.0.0.1:8188'

  // /api、/health 的反代目标（规格 v3 P1）。缺省本机后端；笔记本中继模式（start_relay.bat）设为服务器网页
  // http://nas.makurochan.com:9500：头显 / 浏览器 → 本机 Vite → 服务器 Vite → 后端，本机不跑后端。
  // 目标不是本机时 changeOrigin 等见 vite-m1web.js apiProxyOptions。
  const apiTarget = normalizeTarget(env.VITE_API_PROXY_TARGET) || 'http://localhost:9501'
  // 局域网信标（UDP 9599，头显自动发现本机）：VITE_LAN_BEACON=1 开启，start_relay.bat 默认开
  const lanBeacon = ['1', 'true', 'yes', 'on'].includes(String(env.VITE_LAN_BEACON || '').trim().toLowerCase())

  // 公网访问（路由器端口映射到公网 IP/DDNS 时 Host 不固定）：默认放行任意 Host。
  // 如需收紧，设环境变量 VITE_ALLOWED_HOSTS（逗号分隔的域名/IP），例：
  //   VITE_ALLOWED_HOSTS=nas.makurochan.com,1.2.3.4
  const allowedHosts = env.VITE_ALLOWED_HOSTS
    ? env.VITE_ALLOWED_HOSTS.split(',').map((s) => s.trim()).filter(Boolean)
    : true

  return {
    plugins: [vue(), m1webPlugin({ target: apiTarget, beacon: lanBeacon })],
    server: {
      host: '0.0.0.0',
      port: 9500,
      strictPort: true,
      allowedHosts,
      proxy: {
        '/health': apiProxyOptions(apiTarget),
        '/api': apiProxyOptions(apiTarget),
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
