# tools/

## quest.ps1：Quest Pro 设备脚本

实现《采集链路真机化_接口约定_2026-11-22》第 5 节与采集流程完善 v3 规格 N、P3 节。兼容 Windows PowerShell 5.1，在仓库根目录运行：

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File tools\quest.ps1 <子命令> [参数]
```

| 子命令 | 作用 |
|---|---|
| `doctor` | 全面检查：电脑电源（睡眠 / 休眠 / 合盖 / Windows 待重启，见下）、adb（含多版本冲突）、设备授权、型号 / 系统 / 电量 / 温度、App 版本（和本地 APK 比）、权限、Wi-Fi、隧道、网页模式（本机后端 / 中继，见下「连接方式」）、**经本机网页 `http://127.0.0.1:9500/health` 的后端健康**（本机没有 9501 不算错误）、本机令牌（只在本机有后端时），并从头显侧实测 usb / 局域网 / 公网三条路径（局域网不通时提示防火墙 / AP 隔离） |
| `build` | Unity batchmode 执行 `M1Build.BuildAndroid`，产物 `QuestProScene\Builds\m1collect.apk`，日志 `build.log`。Unity 已打开本工程时拒绝执行。成功后存档一份（见下「APK 存档」） |
| `install [-Apk path] [-Reinstall]` | `adb install -r`（不加 `-g`），装完自动 `grant`。签名冲突时才需要 `-Reinstall`，它会先卸载，App 数据（刺激缓存、保存的后端地址）和权限都会丢失 |
| `grant` | `pm grant` FACE_TRACKING、EYE_TRACKING。旧版 APK 没声明 EYE_TRACKING，这一项会失败，属正常 |
| `tunnel` | `adb reverse tcp:9500 tcp:9500`，再从头显侧请求 `/health` 验证 |
| `launch [-Usb \| -Wifi \| -Url <u>] [-NoFailover]` | `am start -S … --es backend_url …`，以 `pidof`（新 pid）判断是否启动成功，再等后端收到**新实例**的回报（`instance_id` 与启动前不同）；App 回报的 transport / backend_url 和要求的不一致时警告。`-Usb` 会先建隧道；`-Wifi` 使用本机与头显同网段的 IP，找不到时传 `default`；`-Url default` 清除覆盖。指定地址连不上时 App 会切到服务器默认地址（failover）：USB / 局域网 / 服务器最终都到同一个后端，所以默认允许（规格 v3 P3）。`-NoFailover` 传 `--es failover off`，只用指定地址（新版 App 才认，旧版照旧会切） |
| `watch [-Seconds n] [-LogFile f] [-AutoRelaunch]` | 每 2 秒检查设备、隧道、App 进程和头显回报，隧道丢了立即重建。带时间戳的事件：设备 / 隧道 / App 进程 / 后端请求失败 / 头显回报中断、摘下戴上（user_present）、App 失焦 / 回到前台（app_focus / app_paused，按最后已知值判断）、ft_perm、ft_src≠visual、fea_ok=false、FEA 连续约 6 秒 < 25 Hz、连接方式变化、电量 < 30% 且没在充电。状态行带 `App前台` / `App失焦` / `App挂起`（旧 APK 不显示）。头显回报经本机网页 9500 读取（中继模式下就是 本机网页 → 服务器网页 → 后端 整条链）。重要事件同时写进正在运行的会话（见下「watch 事件写进会话」，中继模式下不写）；运行期间阻止电脑睡眠（见下）；`-AutoRelaunch` 见下「自动重启」 |
| `logs [-Seconds n]` | logcat（先回放最近 2000 行），只显示 Unity 标签、本包进程（含已退出的实例）、系统里本包的启动 / 退出 / 崩溃行，以及 AndroidRuntime / CRASH 的 E/F 行和原生崩溃，断线后自动重连 |
| `prox off\|on` | 停用 / 恢复距离传感器（`prox_close` / `automation_disable`）。不要用 `prox_open`，它模拟摘下头显，头显会休眠。广播成功后把状态写进**运行它的那台电脑**的 `QuestProScene\Logs\prox_state.json`（见下） |
| `status [-Subject id]` | 打印网页模式、`/api/stimlib/playback/headset`（经 9500）、`/api/stimlib/preflight`（本机有后端时直连 9501 带本机令牌；中继模式经 9500，未登录时后端去掉受试者数据，设 `M1_USER` / `M1_PASSWORD` 可登录；含时长区间 `est_expected_minutes` / `est_upper_minutes`）和设备电量 |
| `stop` | force-stop |
| `backup [目标目录] [-Seconds n]` | **只在服务器（本机有后端）上运行**；中继模式下跳过并提示（退出码 1），改在服务器上运行或用网页 ⑥ 的备份按钮。让后端备份采集数据：`POST /api/stimlib/backup`（带本机令牌），再每 2 秒轮询 `/api/stimlib/backup/status` 打印进度，结束时打印结果（有错误或校验没过时退出码 1）。目标是 `conf.ini [backup] targets`；给了目标目录时只备份其中这一个（后端只接受已配置的目标，否则 400）。实验运行中后端拒绝（409）；已有备份在跑时接着显示它的进度。`-Seconds n` 最多等 n 秒（备份在后端继续）；Ctrl+C 也只停止显示 |
| `up [-Seconds n] [-LogFile f] [-Force] [-NoAutoRelaunch] [-NoFailover]` | 依次执行 doctor、grant（缺权限时）、tunnel、launch -Usb、**watch -AutoRelaunch**（`-NoAutoRelaunch` 关掉自动重启；`-NoFailover` 传给 launch 和自动重启）。watch 日志默认写到 `QuestProScene\Logs\watch_yyyyMMdd.log`（已被 .gitignore 忽略），事后用来解释数据空档 |

参数 `-Serial` 可以省略，只连一台设备时会自动选中。可选的环境变量：`ADB_PATH`、`UNITY_EXE`；后端开启登录、又读不到本机令牌（旧后端 / 中继模式）时，status / watch / backup 用 `M1_USER`、`M1_PASSWORD`。

## 典型流程

1. 首次使用或改了 Unity 代码时，先关掉 Unity 编辑器，再运行 `build`，然后 `install`。
2. 运行 `start.bat`（本机有后端，见下），或在外网场地的笔记本上运行 `start_relay.bat`（中继，见下「连接方式」）。受试者到之前：运行一次 `doctor`，看电脑睡眠 / 合盖 / 待重启有没有警告；如果调试时执行过 `prox off`，先运行 `prox on`。
3. usb 方式：开工时（头显醒着：有人戴着或挡住距离传感器）运行 `up`，进入 watch 后窗口一直开到收工（多名受试者之间不用重跑）。**usb 方式的正式采集一律用 `up`**：watch 会守护隧道、阻止电脑睡眠，App 崩溃时自动存日志并重启，事件同时记进当天的 watch 日志和会话 events.csv（中继模式下只记 watch 日志），事后用来解释数据空档。实验运行中这个窗口被误关时不要重跑 `up`（它会 `am start -S` 杀掉正在跑的 App），改运行 `watch -AutoRelaunch -LogFile QuestProScene\Logs\watch_<yyyyMMdd>.log`。server / lan 方式不用 `up`（它会把头显切到 USB），见下「连接方式」。`launch -Usb` 没有守护循环，只用于调试。完整步骤见 `Docs/数据采集SOP_2026-11-25.md` §3.2。
4. 结束后运行 `stop`，再在服务器上运行 `backup`（或网页 ⑥ 的备份按钮）。

## 连接方式（规格 v3 P）

后端和数据**永远在家里服务器**（`nas.makurochan.com`，只开放网页端口 9500，服务器上的 Vite 把 `/api`、`/health` 反代到 9501）。头显只连某个网页 9500，绝不直连 9501。头显里可以选三种方式（空闲时的「接続設定」面板；失败时 App 会切回服务器默认地址，三条路都到同一个后端）。**三种方式的数据都经互联网、以明文 http 送到服务器**：usb / lan 里笔记本只是中继，并不因此不经外网（例外只有头显在服务器所在局域网里、或直接接在服务器本机上；见 SOP §1.2）：

| 方式 | 头显的地址 | 链路 | 笔记本上要运行 |
|---|---|---|---|
| `server`（Wi-Fi 连服务器，默认） | `http://nas.makurochan.com:9500` | 头显 → 外网 → 服务器网页 → 后端 | 不需要。操作员直接用浏览器打开服务器网页。想用 watch 盯头显时：USB 连上笔记本，运行 `start_relay.bat`（让 `127.0.0.1:9500` 能到后端），再 `quest.ps1 launch -Url default` 和 `quest.ps1 watch`（不要用 `up`，它会把头显切到 USB） |
| `usb`（USB 经本机网页） | `http://127.0.0.1:9500`（adb reverse） | 头显 → USB → 笔记本网页（中继）→ 外网 → 服务器网页 → 后端 | `start_relay.bat`，然后 `quest.ps1 up`（整场开着）。不需要放行防火墙 |
| `lan`（同一 Wi-Fi 连笔记本，自动发现） | `http://<笔记本局域网 IP>:9500` | 头显 → Wi-Fi → 笔记本网页（中继）→ 外网 → 服务器网页 → 后端 | `start_relay.bat`（自带局域网信标）。头显在面板里选「同じネットワークの PC」。要用 watch 时 USB 连上后运行 `quest.ps1 watch`；或者 `quest.ps1 launch -Wifi` 直接用笔记本的同网段 IP 启动 |

在服务器本机上照旧用 `start.bat`，这时 quest.ps1 处于「本机后端模式」，行为同以前。笔记本自己跑后端（在笔记本上运行 `start.bat`）只用于开发调试：采集时不要这样做，数据会写到笔记本上，cb_index、重复曝光检查和备份都对不上服务器上的数据（SOP §2.4、§3.1）。

### start_relay.bat（笔记本中继模式）

只启动前端（Vite 9500），不启动本机后端：

```bat
start_relay.bat                                  :: 目标 = conf.ini [relay] target，没有就是 http://nas.makurochan.com:9500
start_relay.bat http://nas.makurochan.com:9500   :: 命令行参数优先
```

conf.ini 里可选的写法（start_relay.bat 只读这一个值）：

```ini
[relay]
target = http://nas.makurochan.com:9500
```

1. 检查 Node.js 和前端依赖（缺了就 `npm install`），9500 被占用时问是否结束占用的进程。没有 Node 时脚本报错并提示「Run start.bat once」：外出采集的笔记本**不要**照做（`start.bat` 会装 Miniconda / PyTorch 并在笔记本上起本机后端），从 https://nodejs.org 装 LTS 版。
2. 启动前测 `<target>/health`（服务器网页 + 后端是否可达）和 `<target>/api/auth/status`（服务器有没有设登录密码，没设就警告），打印结果；不通也照样启动。
3. 打印提醒：Windows 防火墙要允许 node.exe 入站 TCP 9500（局域网方式需要；首次启动弹窗时「专用」「公用」网络都要勾选，会场 Wi-Fi 一般被归为公用），信标用的 UDP 9599 广播是出站，默认允许；**外网场地必须在服务器上设登录密码**。
4. 设 `VITE_API_PROXY_TARGET=<target>`、`VITE_LAN_BEACON=1`，在本窗口运行 `npm run dev`（Ctrl+C 停止）。

操作员在笔记本浏览器打开 `http://localhost:9500` 登录、操作，和在服务器上一样（登录 Cookie 没有 Domain，经两层反代后绑定在 localhost 上）。

前端（`CoreCode\frontend\vite.config.js` + `vite-m1web.js`）在中继模式下：

- `/api`、`/health` 反代到 `VITE_API_PROXY_TARGET`（缺省 `http://localhost:9501`）；目标不是本机时 `changeOrigin`，去掉 Set-Cookie 的 Domain，服务器连不上时回 `502 {"ok":false,"error":"relay: upstream … unreachable (…)"}`。`/api` 不用 WebSocket / SSE（WebRTC 信令也是普通 HTTP），所以不转发 ws。`/comfyui` 仍按 `VITE_COMFYUI_PROXY_TARGET`（缺省本机 8188），中继模式下旧的 ComfyUI 页面不可用（刺激生成由服务器后端调用 ComfyUI，不受影响）。
- `GET /m1web.json` 返回 `{"m1web":1,"name":"<主机名>","url":"http://<请求的 Host>","relay":true|false,"target":"<反代目标 host>"}`，头显用它确认地址，quest.ps1 用它判断本机是不是中继模式。
- 局域网信标（`VITE_LAN_BEACON=1`）：每 2 秒，每块 IPv4 网卡（跳过回环 / 169.254）用绑定在该网卡 IP 上的 UDP socket，向子网广播地址和 255.255.255.255 的 9599 端口各发一个数据报，内容同上，url 为该网卡的 IP。发送出错只警告一次。

quest.ps1 在中继模式下：后端检查和只读请求都经 `http://127.0.0.1:9500`（证明 本机网页 → 服务器网页 → 后端 整条链），本机没有 9501 不算错误；本机没有后端令牌（令牌只在服务器上，也绝不经网页发出去），所以 watch 事件只记在屏幕和本地 watch 日志、不写进会话 events.csv，`backup` 跳过。

已知限制：会场 Wi-Fi 常禁止终端间通信（AP / 客户端隔离），这时 `lan` 方式发现不了也连不上，改用 USB；刺激视频经中继时要走笔记本到服务器的外网链路，场次开始前让头显预取好缓存。

## 自动重启（watch -AutoRelaunch，up 默认开启）

条件全部成立才重启：设备在线、App 进程连续 2 轮（约 2–4 秒）不在、`pidof` 带退出码再确认一次（adb 出错时不算）、后端可达且 3 秒内没收到头显回报、`GET /api/stimlib/playback` 显示 `mode=sequence`（实验在跑）。

1. 先把设备 logcat（main / system / crash 缓冲）整段存到 `QuestProScene\Logs\crash_<yyyyMMdd_HHmmss>.txt`，文件头几行 `#` 注释记下当时的后端状态（phase、会话、试次序号、刺激）。
2. 再以 `launch -Usb` 的方式重启 App。
3. 10 分钟内最多 3 次，两次之间至少隔 30 秒；到上限后只报一次「不再自动重启」，需要人工处理。

没有实验在跑时（`mode` 不是 `sequence`），App 退出只记一条事件，不重启。

## watch 事件写进会话

后端启动时生成本机令牌 `CoreCode\backend\runtime\local_token.txt`（规格 v3 B3）。脚本发往本机后端 `http://127.0.0.1:9501` 的所有请求都带请求头 `X-Local-Token`，后端视同已登录；经网页 9500 的请求一律不带。令牌每次后端重启都会换，脚本每次请求都重读。中继模式下本机没有后端，watch 事件不写进会话（watch 开始时提示一次）。

watch 的重要事件（隧道丢失 / 重建、设备断开 / 恢复、App 退出 / 启动 / 重启、头显回报中断 / 恢复、连接方式变化、低电量、自动重启）会 `POST /api/stimlib/watch/note {text, level}`。实验运行中后端把它写进 events.csv（`event=op_note`，`detail=kind=watch <text>`，`src=watch`），屏幕和日志里这行末尾标 `[已记入会话]`；没在运行时后端不记。后端是旧版（没有该接口）时只提示一次，之后只记本地日志。

## 电脑睡眠与重启

- watch / up 运行期间调用 `SetThreadExecutionState(ES_CONTINUOUS | ES_SYSTEM_REQUIRED)`，电脑不会因空闲睡眠（屏幕照常可以关）；watch 退出时撤销。**合上笔记本盖子它拦不住。**
- `doctor` 读当前电源方案（`powercfg /q`）：接电源时会自动睡眠 → 警告（只开着 start.bat、没开 up 时没有保护）；有电池的电脑另查用电池时的睡眠、休眠和合盖动作（合盖不是「不采取任何操作」→ 警告）；Windows 有待重启的更新（CBS RebootPending / WindowsUpdate RebootRequired）→ 警告，采集前先手动重启一次。

## APK 存档

`build` 成功后把 APK 复制到 `QuestProScene\Builds\archive\m1collect_<versionName>.apk`，旁边写 `m1collect_<versionName>.sha256`（`sha256sum` 格式：`<hex>  <文件名>`，可用 `sha256sum -c` 校验）。versionName 是 `0.2.<yyyyMMddHHmm>`，与会话 meta.json 里的 `app_version` 对应，事后能找回当时装在头显上的包。同一 versionName 但内容不同（一分钟内打了两次）时新文件加 `_<HHmmss>` 后缀，不覆盖旧存档；找不到 aapt 时用 `build<APK 修改时间>` 代替 versionName。

## start.bat 与后端守护窗口

`start.bat`（仓库根）准备好 conda 环境和前端依赖后：

1. 检查上次的后端守护窗口是否还在（`tools\backend_loop.ps1 -Find`，按进程命令行认）。在的话问是否结束它（15 秒无操作视为 N，N 则退出）：只结束 9501 上的 python 没用，守护循环 5 秒后又会把它拉起来。
2. 照旧检查 9501 / 9500 端口，被占用时问是否结束占用的进程。
3. 在单独窗口里启动后端：`tools\backend_loop.ps1`，窗口标题「M1 BACKEND – 実験中は閉じない / 实验中不要关闭」。python main.py 退出后 5 秒自动重启；连续 3 次启动后不到 30 秒就退出（端口被占、CUDA 不可用、配置错误）时改为 30 秒重试；9501 被别的进程监听时先不启动。启停记录追加到 `CoreCode\backend\logs\backend_loop.log`。**Ctrl+C = 停止后端且不再重启；关掉窗口 = 后端立刻被杀。**
4. 在另一个窗口「M1 FRONTEND - Vite 9500」里启动前端（`npm run dev`，退出后窗口保留，能看到报错）。
5. 本窗口等后端 `/health` 和网页端口就绪（约 2 分钟内，只做提示），然后可以关闭。

后端自身的日志（`CoreCode\backend\logs\backend.log`，RotatingFileHandler 5 MB × 5）由后端代码写，守护循环不重复记录。

## prox 状态文件

`prox off|on` 广播成功后写 `QuestProScene\Logs\prox_state.json`（目录已被 .gitignore 忽略），UTF-8 无 BOM：

```json
{"state":"off","serial":"<设备序列号>","ts_ms":1795369107015}
```

- 记录为 off 时，这台电脑上的 `doctor`、`status`、`watch`、`up` 都会打印警告「距离传感器已停用：正式采集前 prox on」。后端开始前检查的 `prox` 项读的是**服务器上**的这个文件：记录为 off 时正式会话报错误、pilot / norming 警告（接口约定 2.3、第 5 节，规格 v3 D）。中继模式下笔记本上的 prox off 只写在笔记本上，后端看不到（显示「未记录」也算通过），确认方法见 SOP §3.4。
- 只有通过本脚本执行的 prox 才会被记录。头显重启后距离传感器会自动恢复，这时文件可能已过时；运行一次 `prox on` 就会更新。

## 注意

- 头显没戴时，Horizon OS 会显示 Guardian 提示并拦下启动。`launch` 会报出系统给的原因。系统会缓存这次启动，提示消失后自动拉起 App。调试时可以先运行 `prox off`。
- adb 服务被重启后（例如 Unity 编辑器或 batchmode 退出、其他版本的 adb 启动），所有 `adb reverse` 都会消失。实测 2026-11-22 一下午出现过多次，`watch` 会在 2 秒内重建。采集期间尽量不要在本机跑 Unity。
- 只用一个版本的 adb。`doctor` 会对多版本并存发出警告。
- “充电”只认系统电池状态为充电中 / 已充满。插着电脑 USB 口但电量仍在下降时，`doctor` / `status` / `watch` 会单独提示“插着电源但没在充电”。
- `quest.ps1`、`backend_loop.ps1` 必须保存为 **UTF-8 带 BOM**。否则 PowerShell 5.1 会按 GBK 读取，中文会变成乱码。`start.bat` 是 GBK 编码（CRLF），改它时保持编码，不要写入日文等 GBK 以外的字符。`start_relay.bat` 只用 ASCII（CRLF）：它要在日文系统（CP932）的笔记本上运行。
