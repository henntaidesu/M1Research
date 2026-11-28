/**
 * 头显视角（2026-11-26 起经 USB，不需要 Wi-Fi）。
 *
 * 头显把 JPEG 帧经 USB POST 到插着它的那台电脑上的网页（Vite 插件 vite-m1view.js 的 /m1view/frame），
 * 网页把最新帧直接推给本浏览器：<img src="/m1view/stream">（multipart/x-mixed-replace），**不经后端、不先到服务器**。
 * 中继模式下那台电脑的网页还会限速转发一份到服务器网页，所以在服务器网页上打开也能看（帧率低一些）。
 *
 * 打开 stream 本身就是「有人在看」：头显据 /m1view/want 才开始渲染编码，所以 stop() 后必须真的把 <img> 的 src 清掉。
 * 状态每秒读一次 /m1view/status：
 *   idle（没打开）| waiting（开着但 3 秒内没有新帧：头显 App 没在推 / 没插 USB）| live | auth（需要登录）|
 *   unsupported（网页太旧，没有 /m1view：重启 start.bat / start_relay.bat）| failed（网页连不上）
 */

const STALE_MS = 3000
const BLANK_GIF = 'data:image/gif;base64,R0lGODlhAQABAAAAACH5BAEKAAEALAAAAAABAAEAAAICTAEAOw=='

/**
 * 放在显示流的 <img> 上：v-stop-stream。Chromium 把正在加载 multipart 流的 <img> 从 DOM 移除时**不断开连接**
 * （实测关掉开关后网页仍算 1 个观看者，头显一直截图编码），所以移除前先把 src 换成空图，旧请求随之取消。
 */
export const vStopStream = {
  beforeUnmount(el) {
    el.src = BLANK_GIF
  },
}

function streamUrl() {
  return `/m1view/stream?t=${Date.now()}`
}

/**
 * @param {(src: string) => void} onSrc   <img> 的 src（'' = 关掉）
 * @param {(state: string) => void} onState 见文件头
 * @returns {{start: () => void, stop: () => void, reconnect: () => void}}
 */
export function createHeadsetViewLink({ onSrc, onState }) {
  let alive = false
  let timer = null
  let lastState = ''
  let retryAt = 0

  const setState = (s) => {
    lastState = s
    onState && onState(s)
  }

  async function poll() {
    if (!alive) return
    try {
      const r = await fetch('/m1view/status', { cache: 'no-store', credentials: 'same-origin' })
      const isJson = (r.headers.get('content-type') || '').includes('application/json')
      if (r.status === 401 || r.status === 403) setState('auth')
      else if (!r.ok || !isJson) setState('unsupported')
      else {
        const s = await r.json()
        const live = s.has_frame && s.age_ms != null && s.age_ms < STALE_MS
        // 网页重启过、流断了：有新帧却不是 live 状态的 <img> 不会自己重连，隔 3 秒重开一次
        if (live && lastState !== 'live' && Date.now() >= retryAt) {
          retryAt = Date.now() + 3000
          onSrc && onSrc(streamUrl())
        }
        setState(live ? 'live' : 'waiting')
      }
    } catch {
      setState('failed')
    }
    if (alive) timer = setTimeout(poll, 1000)
  }

  return {
    start() {
      if (alive) return
      alive = true
      retryAt = Date.now() + 3000
      onSrc && onSrc(streamUrl())
      setState('waiting')
      poll()
    },
    stop() {
      if (!alive) return
      alive = false
      if (timer) {
        clearTimeout(timer)
        timer = null
      }
      onSrc && onSrc('')
      setState('idle')
    },
    /** <img> 出错（网页重启 / 断开）时调用：重新打开流。 */
    reconnect() {
      if (!alive || Date.now() < retryAt) return
      retryAt = Date.now() + 3000
      onSrc && onSrc(streamUrl())
    },
  }
}
