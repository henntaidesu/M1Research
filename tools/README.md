# tools/

## quest.ps1：Quest Pro 设备脚本

实现《采集链路真机化_接口约定_2026-11-22》第 5 节与采集流程完善 v3 规格 N、P3 节。兼容 Windows PowerShell 5.1，在仓库根目录运行：

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File tools\quest.ps1 <子命令> [参数]
```

| 子命令 | 作用 |
|---|---|
| `doctor` | 全面检查：电脑电源（睡眠 / 休眠 / 合盖 / Windows 待重启，见下）、adb（含多版本冲突）、设备授权、型号 / 系统 / 电量 / 温度、App 版本（和本地 APK 比）、权限、Wi-Fi（只作信息：2026-11-26 起不是数据通路）、隧道、网页模式（本机后端 / 中继，见下「连接方式」）、**经本机网页 `http://127.0.0.1:9500/health` 的后端健康**（要是后端的 `{"status":"ok"}`，HTTP 200 的别的页面不算；本机没有 9501 不算错误）、后端归属（本机网页背后是不是服务器 `BackendConfig.ServerUrl` 上的后端：中继目标不同 → 警告；本机跑着后端、主机名又和服务器网页 `/m1web.json` 报的不同 → 错误 `notserver`）、本机令牌（只在本机有后端时）、头显画面中继（`GET http://127.0.0.1:9500/m1view/status`；404 / 不是 JSON → 警告：网页早于 USB 画面中继，拉取新代码后重启 start.bat / start_relay.bat），并从头显侧实测 USB 路径 `127.0.0.1:9500/health`（必须通：不通或隧道还没建都是错误 `reach`，`up` 会自己建隧道再验证）。局域网 / 公网路径不再测（2026-11-26） |
| `build` | Unity batchmode 执行 `M1Build.BuildAndroid`，产物 `QuestProScene\Builds\m1collect.apk`，日志 `build.log`。Unity 已打开本工程时拒绝执行。成功后存档一份（见下「APK 存档」）。打包前检查 APK 里的后端地址：`BackendConfig.DefaultBaseUrl` 必须是 `http://127.0.0.1:9500`（USB；也可以写成引用 `UsbUrl` 常量），`BackendConfig.ServerUrl` 必须与后端 `config.PUBLIC_BASE_URL`（及本机环境变量 `PUBLIC_BASE_URL`）一致、且不是本机 / 局域网地址，否则拒绝；场景里填了后端地址字段时提示（新 App 在真机上忽略它们）；后端正在运行实验、且本机 adb 连着设备时拒绝（打包会重启 adb 服务、断掉本机的 USB 隧道）；本机 adb 服务没在跑或没连设备时只提示（那场的头显不经本机 USB，审查 2026-11-26），判断不了时按拒绝处理，提示里写明是哪一场（受试者 / 会话）。确有需要加 `-Force` |
| `install [-Apk path] [-Reinstall]` | `adb install -r`（不加 `-g`），装完自动 `grant`。签名冲突时才需要 `-Reinstall`，它会先卸载，App 数据（刺激缓存、保存的后端地址）和权限都会丢失。后端正在运行实验时拒绝（安装会杀掉 App），`-Force` 强制 |
| `grant` | `pm grant` FACE_TRACKING、EYE_TRACKING。旧版 APK 没声明 EYE_TRACKING，这一项会失败，属正常 |
| `tunnel` | `adb reverse tcp:9500 tcp:9500`，再从头显侧请求 `/health` 验证 |
| `launch [-Usb \| -Url <u>] [-NoFailover]` | `am start -S … --es backend_url … --es failover off`，以 `pidof`（新 pid）判断是否启动成功，再等后端收到**新实例**的回报（`instance_id` 与启动前不同）；App 回报的 transport / conn_mode 不是 `usb` 时警告（新版 App 恒为 `usb`，不是就是旧版 APK）。`-Usb` 会先建隧道（正常用法）；`-Url` 只接受本机回环地址（`http://127.x` / `localhost` / `[::1]`）或 `default`（清除覆盖），其他地址拒绝（新版 App 在真机上忽略它们）；`-Wifi` 已删除（2026-11-26），给出说明后拒绝执行（退出码 2）。新版 App 从不 failover；launch 一律传 `--es failover off`（只有旧版 APK 认它），`-NoFailover` 只为兼容保留、加不加都一样。`-Usb` 时本机网页背后**不是**服务器（`BackendConfig.ServerUrl`）上的后端（中继目标是别的地址，或本机自己跑着后端、而本机不是服务器）则警告。后端正在运行实验、App 又还活着时拒绝（`am start -S` 会中断当前试次），`-Force` 强制 |
| `watch [-Seconds n] [-LogFile f] [-AutoRelaunch]` | 每 2 秒检查设备、隧道、App 进程和头显回报，隧道丢了立即重建。带时间戳的事件：设备 / 隧道 / App 进程 / 后端请求失败 / 头显回报中断、摘下戴上（user_present）、App 失焦 / 回到前台（app_focus / app_paused，按最后已知值判断）、ft_perm、ft_src≠visual、fea_ok=false、blendshape 连续约 6 秒 < 25 Hz、连接方式变化（transport / conn_mode 不是 `usb` 时记警告，第一次看到就不是也记：旧版 APK，或 intent / backend_url.txt 覆盖了地址）、电量 < 30% 且没在充电。状态行带 `App前台` / `App失焦` / `App挂起`（旧 APK 不显示）。头显回报经本机网页 9500 读取（中继模式下就是 本机网页 → 服务器网页 → 后端 整条链）。重要事件同时写进正在运行的会话（见下「watch 事件写进会话」，中继模式下不写）；运行期间阻止电脑睡眠（见下）；`-AutoRelaunch` 见下「自动重启」 |
| `logs [-Seconds n]` | logcat（先回放最近 2000 行），只显示 Unity 标签、本包进程（含已退出的实例）、系统里本包的启动 / 退出 / 崩溃行，以及 AndroidRuntime / CRASH 的 E/F 行和原生崩溃，断线后自动重连 |
| `prox off\|on` | 停用 / 恢复距离传感器（`prox_close` / `automation_disable`）。不要用 `prox_open`，它模拟摘下头显，头显会休眠。广播成功后把状态写进**运行它的那台电脑**的 `QuestProScene\Logs\prox_state.json`（见下）。后端正在运行实验时拒绝 `prox off`（`-Force` 强制）；`prox off` 的状态写不进文件时退出码 1 |
| `status [-Subject id]` | 打印网页模式、`/api/stimlib/playback/headset`（经 9500）、`/api/stimlib/preflight`（本机有后端时直连 9501 带本机令牌；中继模式经 9500，未登录时后端去掉受试者数据，设 `M1_USER` / `M1_PASSWORD` 可登录；含时长区间 `est_expected_minutes` / `est_upper_minutes`）和设备电量 |
| `stop` | force-stop。进程确认退出后写 `QuestProScene\Logs\app_stop.json`：正在运行的 `watch -AutoRelaunch` 不会把操作员停掉的 App 再拉起来（下次 `launch` / `up` 撤销；审查 2026-11-26 起，早于 watch 开始或本场实验开始的标记不再算数，重开 watch 即恢复自动重启）。实验还在运行时提醒到网页上点「停止」 |
| `backup [目标目录] [-Seconds n]` | **只在服务器（本机有后端）上运行**；中继模式下跳过并提示（退出码 1），改在服务器上运行或用网页 ⑥ 的备份按钮。让后端备份采集数据：`POST /api/stimlib/backup`（带本机令牌），再每 2 秒轮询 `/api/stimlib/backup/status` 打印进度，结束时打印结果（有错误或校验没过时退出码 1）。目标是 `conf.ini [backup] targets`；给了目标目录时只备份其中这一个（后端只接受已配置的目标，否则 400）。实验运行中后端拒绝（409）；已有备份在跑时接着显示它的进度。`-Seconds n` 最多等 n 秒（备份在后端继续）；Ctrl+C 也只停止显示 |
| `up [-Seconds n] [-LogFile f] [-Force] [-NoAutoRelaunch] [-NoFailover]` | 依次执行 doctor、grant（缺权限时）、tunnel、launch -Usb、**watch -AutoRelaunch**（`-NoAutoRelaunch` 关掉自动重启；`-NoFailover` 只为兼容保留，launch 和自动重启一律传 `failover off`）。watch 日志默认写到 `QuestProScene\Logs\watch_yyyyMMdd.log`（已被 .gitignore 忽略），事后用来解释数据空档。审查 2026-11-26 起：距离传感器记录为停用（prox off）时拒绝（桌面调试加 `-Force`）；doctor 判出本机后端不是服务器（`后端归属` 错误）时拒绝；后端正在运行实验且 App 还活着时**不重启 App**，只检查隧道后直接进入 watch（-Force 也不重启，真要重启用 `launch -Usb -Force`） |

参数 `-Serial` 可以省略，只连一台设备时会自动选中。可选的环境变量：`ADB_PATH`、`UNITY_EXE`；后端开启登录、又读不到本机令牌（旧后端 / 中继模式）时，status / watch / backup 用 `M1_USER`、`M1_PASSWORD`。

## 典型流程

1. 首次使用或改了 Unity 代码时，先关掉 Unity 编辑器，再运行 `build`，然后 `install`。
2. 运行 `start.bat`（本机有后端，见下），或在外网场地的笔记本上运行 `start_relay.bat`（中继，见下「连接方式」）。受试者到之前：运行一次 `doctor`，看电脑睡眠 / 合盖 / 待重启有没有警告；如果调试时执行过 `prox off`，先运行 `prox on`。
3. usb 方式：服务器本机上 `start.bat` 会自动打开「M1 HEADSET」窗口运行 `up`（2026-12-03，见下「start.bat 与守护窗口」），头显插上 USB、开机就行，不用再手动运行。中继笔记本（`start_relay.bat`）和手动方式：开工时（头显醒着：有人戴着或挡住距离传感器）运行 `up`，进入 watch 后窗口一直开到收工（多名受试者之间不用重跑）。**usb 方式的正式采集一律用 `up`**：watch 会守护隧道、阻止电脑睡眠，App 崩溃时自动存日志并重启，事件同时记进当天的 watch 日志和会话 events.csv（中继模式下只记 watch 日志），事后用来解释数据空档。实验运行中这个窗口被误关时不要重跑 `up`（它会 `am start -S` 杀掉正在跑的 App），改运行 `watch -AutoRelaunch -LogFile QuestProScene\Logs\watch_<yyyyMMdd>.log`。2026-11-26 起只有 USB 方式（Wi-Fi 的 server / lan 方式已删除），见下「连接方式」。`launch -Usb` 没有守护循环，只用于调试。完整步骤见 `Docs/数据采集SOP_2026-11-25.md` §3.2。
4. 结束后运行 `stop`，再在服务器上运行 `backup`（或网页 ⑥ 的备份按钮）。

## 连接方式（规格 v3 P；2026-11-26 起只有 USB）

后端和数据**永远在家里服务器**（`nas.makurochan.com`，只开放网页端口 9500，服务器上的 Vite 把 `/api`、`/health` 反代到 9501）。头显**只经 USB** 连插着它的那台电脑上的网页（Vite 9500），绝不直连 9501，也不再经 Wi-Fi：

```
头显 →（USB，adb reverse tcp:9500 tcp:9500）→ 127.0.0.1:9500 = 电脑上的网页 → 后端
```

| 电脑 | 运行 | 链路 |
|---|---|---|
| 服务器本机 | `start.bat`（自动打开 M1 HEADSET 窗口运行 `quest.ps1 up`，整场开着） | 头显 → USB → 服务器网页 → 本机后端 9501 |
| 外出场地的笔记本（中继） | `start_relay.bat`，然后 `quest.ps1 up`（整场开着） | 头显 → USB → 笔记本网页（中继）→ 外网 → 服务器网页 → 后端 |
| Mac（中继，2026-12-04） | `bash start_relay.sh`，另一个终端 `node tools/quest_mac.mjs up`（整场开着），见下「Mac 中继」 | 同上 |

两种都用 `quest.ps1 up` 进入（doctor → grant → tunnel → launch -Usb → watch -AutoRelaunch，见上「典型流程」）。中继方式下数据经互联网、以明文 http 送到服务器，笔记本只是中继，并不因此不经外网（见 SOP §1.2）。两种都不需要为 node.exe 放行入站端口：头显经 adb 隧道连本机网页。

- **App 的地址**（`BackendConfig.cs`）：`DefaultBaseUrl` = `http://127.0.0.1:9500`（USB）。`ServerUrl` = `http://nas.makurochan.com:9500` 头显不连它，只用来核对电脑上的网页中继到的是不是这台服务器；它必须等于后端 `PUBLIC_BASE_URL`（`build` 检查这两个常量）。App 不再 failover 到服务器公网地址：隧道断了就等 watch 重建，数据在头显上积压，不会改走 Wi-Fi。真机上 intent / `backend_url.txt` / PlayerPrefs 里的非回环地址一律忽略（`--es backend_url default` 清除覆盖）。App 回报的 `transport` / `conn_mode` 恒为 `usb`；不是 `usb`（旧版 APK）时 `launch` 和 `watch` 警告。
- **头显画面**（取代原来的 WebRTC）：App 把 JPEG 帧 POST 到电脑网页的 `/m1view/frame`（同样经 USB），在这台电脑上直接显示（`/m1view/stream`），中继模式下再由笔记本网页转发到服务器网页的 `/m1view/frame`。整条路不需要 Wi-Fi。`GET /m1view/status` 由 Vite 自己回答（不反代），`doctor` 用它判断本机网页是不是新版：没有时警告，拉取新代码后重启 `start.bat` / `start_relay.bat`。
- **后端归属**：头显的连接面板只剩「USB（PC 経由）」一项，切换前测 `127.0.0.1:9500/health`（要是后端的 `{"status":"ok"}`）并读 `/m1web.json`，核对这台电脑的网页中继到 `ServerUrl`（`relay=true` 且 `target` = `nas.makurochan.com:9500`），或者它自己就是服务器。`quest.ps1 doctor` 做同样的检查（中继目标不同 → 警告；本机跑着后端又不是服务器 → 错误 `notserver`，`up` 拒绝）。所以 `start_relay.bat` 的目标要写服务器地址。`/m1web.json` 没有签名：这些检查挡的是选错电脑，挡不住刻意伪造的机器（见 SOP §1.2 的外网风险）。
- **已删除（2026-11-26）**：`server`（Wi-Fi 直连服务器公网地址）和 `lan`（同一 Wi-Fi 连笔记本，UDP 9599 信标自动发现）两种方式，以及 USB 不通时自动切到服务器的 failover。`quest.ps1 launch -Wifi` 拒绝执行；`-Url` 只接受回环地址或 `default`；`-NoFailover` 只为兼容保留。`start_relay.bat` 不再开局域网信标，也不再提示防火墙放行 / AP 隔离。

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
3. 打印提醒：头显只经 USB 连接（插上后在另一个窗口运行 `quest.ps1 up`，整场开着），不需要防火墙放行入站端口；头显画面在 `http://localhost:9500/m1view/stream`，同时转发到服务器网页；**外网场地必须在服务器上设登录密码**。
4. 目标不是服务器地址 `http://nas.makurochan.com:9500`（= `BackendConfig.ServerUrl`）时打印警告（这场的数据会写到别的后端；头显面板会拒绝这台电脑，`quest.ps1 doctor` 报「后端归属」警告）。
5. 设 `VITE_API_PROXY_TARGET=<target>`、`M1_RELAY=1`（并清掉 `VITE_LAN_BEACON`：局域网信标 2026-11-26 起不再用），在本窗口运行 `npm run dev`（Ctrl+C 停止）。`M1_RELAY=1` 时 `vite.config.js` 拒绝本机目标（localhost / 127.x：那是本机后端，不是中继）；任何模式下目标指向本网页自己（本机回环 / 本机网卡 IP / 本机主机名 + 9500，会无限反代）都拒绝启动。

操作员在笔记本浏览器打开 `http://localhost:9500` 登录、操作，和在服务器上一样（登录 Cookie 没有 Domain，经两层反代后绑定在 localhost 上）。

前端（`CoreCode\frontend\vite.config.js` + `vite-m1web.js`）在中继模式下：

- `/api`、`/health` 反代到 `VITE_API_PROXY_TARGET`（缺省 `http://localhost:9501`）；目标不是本机时 `changeOrigin`，去掉 Set-Cookie 的 Domain，服务器连不上时回 `502 {"ok":false,"error":"relay: upstream … unreachable (…)"}`。`/api` 不用 WebSocket / SSE（头显画面走 `/m1view`，也是普通 HTTP），所以不转发 ws。经网页反代的请求一律去掉 `X-Local-Token` 头（服务器和中继都是；审查 2026-11-26）：本机令牌只能直连 9501 使用，万一泄露也不能从 9500 拿它登录。唯一的例外是头显内开始（2026-12-03，约定 §2.17）：反代目标是本机后端（不是中继）、路径在 `/api/stimlib/headset/` 下、连接来自本机回环（adb reverse）、且没有 `X-Forwarded-For` / `Forwarded` / `X-Real-IP` 时保留这个头（`vite.config.js` `keepHeadsetToken`）。`/comfyui` 仍按 `VITE_COMFYUI_PROXY_TARGET`（缺省本机 8188），中继模式下旧的 ComfyUI 页面不可用（刺激生成由服务器后端调用 ComfyUI，不受影响）。
- `GET /m1web.json` 返回 `{"m1web":1,"name":"<主机名>","url":"http://<请求的 Host>","relay":true|false,"target":"<反代目标 host>"}`，头显用它确认地址，quest.ps1 用它判断本机是不是中继模式。
- 头显画面（2026-11-26，取代 WebRTC）：`POST /m1view/frame` 收 App 经 USB 发来的 JPEG 帧，本机 `/m1view/stream` 显示，中继模式下再转发到服务器网页的 `/m1view/frame`。`GET /m1view/status` 返回 `{"ok":true,"has_frame":…,"age_ms":…,"viewers":n,"want":…,"relay":…}`，由 Vite 自己回答、不反代。
- 局域网信标（`VITE_LAN_BEACON`，UDP 9599）：2026-11-26 起不用，`start_relay.bat` 不再开启。

quest.ps1 在中继模式下：后端检查和只读请求都经 `http://127.0.0.1:9500`（证明 本机网页 → 服务器网页 → 后端 整条链），本机没有 9501 不算错误；本机没有后端令牌（令牌只在服务器上，也绝不经网页发出去），所以 watch 事件只记在屏幕和本地 watch 日志、不写进会话 events.csv，`backup` 跳过。

已知限制：刺激视频经中继时要走笔记本到服务器的外网链路，场次开始前让头显预取好缓存。

### Mac 中继（start_relay.sh + quest_mac.mjs，2026-12-04）

`quest.ps1` / `start_relay.bat` 只能在 Windows 上跑。Mac 做中继笔记本时用这两个脚本，链路和 Windows 中继完全一样（头显 → USB → Mac 网页 9500 → 外网 → 服务器网页 → 后端）。

准备（一次）：Node.js 18+（`brew install node`）、adb（`brew install --cask android-platform-tools`）；把仓库**最新的工作副本**放到 Mac 上（至少 `start_relay.sh`、`tools/`、`CoreCode/frontend/`、`QuestProScene/webFaceEmotionRec2/Assets/Scripts/BackendConfig.cs`；未提交的改动不在 git 里，要直接拷）。不用管 `node_modules`：从 Windows 拷来的只有 win32 版 esbuild，`start_relay.sh` 会发现并用 `npm ci` 重装。

```bash
bash start_relay.sh                      # 终端 1：网页中继（目标同 start_relay.bat：参数 > conf.ini [relay] target > BackendConfig.ServerUrl）
node tools/quest_mac.mjs up              # 终端 2：整场开着（等网页和头显 → grant → 隧道 → 启动 App → watch 自动重启）
node tools/quest_mac.mjs doctor          # 连不上时先跑这个
```

- `start_relay.sh`：同 `start_relay.bat`（只用 ASCII、LF 换行，`.gitattributes` 保证 Windows 检出时也是 LF），另外检查 **DNS**：Mac 解析出的服务器 IP 和公共 DNS（1.1.1.1 / 8.8.8.8）不一致时警告。服务器换了公网 IP、Mac 或场地路由器还缓存着旧的，就会像「服务器挂了」（2026-12-04 实际发生过）。修复：`sudo dscacheutil -flushcache; sudo killall -HUP mDNSResponder` 后重启 `start_relay.sh`。用 `caffeinate` 阻止空闲睡眠；**合盖照样睡眠**。
- `tools/quest_mac.mjs`（Node，不依赖 PowerShell / python）：`up` `doctor` `status` `tunnel` `launch` `watch` `grant` `stop` `prox off|on`，选项 `--serial` `--force` `--no-relaunch` `--seconds n` `--log f`，环境变量 `ADB_PATH`。行为同 quest.ps1：只走 USB（`--es backend_url http://127.0.0.1:9500 --es failover off`）；实验运行中、App 还活着时 launch 拒绝（`--force`）；watch 自动重启规则相同（只在 `mode=sequence` 时，10 分钟最多 3 次、间隔 ≥ 30 秒，先存 `QuestProScene/Logs/crash_*.txt`，尊重 `stop` 留下的 `app_stop.json`）；中继令牌推到头显（见下）；`prox` 写 `prox_state.json`；日志 `QuestProScene/Logs/watch_mac_yyyyMMdd.log`。`doctor` 比 Windows 版多三项：DNS 新旧对比、**绕过本机网页直连服务器** `/health`（区分「Mac 到服务器不通」和「中继进程有问题」）、头显内开始（中继令牌能否取到并经中继验证通过）。
- **头显内「実験を開始」经中继也能用**（2026-12-04，约定 §2.17「中继令牌」）：`up` / `watch` 向服务器取中继令牌（`POST /api/stimlib/headset/relay_token`，24 h，自动续）推到头显 `m1_local_token.txt`；头显的请求经本机网页改成 `X-Relay-Token` 转给服务器，后端只在 `headset/start_options` / `headset/start` 上认它。服务器网页开了登录时先设 `export M1_USER=… M1_PASSWORD=…` 再 `up`（用户名缺省 admin）。要求服务器和 Mac 两边都是新代码（后端 `auth.py` / `app.py`、`CoreCode/frontend/vite.config.js`）：服务器旧版时 `doctor` 的「头显内开始」项警告，并删掉头显上的旧令牌。Windows 的 `quest.ps1` 中继模式还没有这个功能。
- 和 Windows 版的差别：没有 `build` / `install` / `logs` / `backup`（在 Windows 上做；装 APK 也可以 `adb install -r m1collect.apk`）；Mac 上连没人监听的本机端口会立刻被拒，所以网页停了也保留隧道（Windows 版要撤掉，否则 adb 服务被堵住）；watch 事件不写进会话（中继模式本来就不写）。

## 自动重启（watch -AutoRelaunch，up 默认开启）

条件全部成立才重启：设备在线、App 进程连续 2 轮（约 2–4 秒）不在、`pidof` 带退出码再确认一次（adb 出错时不算）、后端可达且 3 秒内没收到头显回报、`GET /api/stimlib/playback` 显示 `mode=sequence`（实验在跑）。

1. 先把设备 logcat（main / system / crash 缓冲）整段存到 `QuestProScene\Logs\crash_<yyyyMMdd_HHmmss>.txt`，文件头几行 `#` 注释记下当时的后端状态（phase、会话、试次序号、刺激）。
2. 再以 `launch -Usb` 的方式重启 App。
3. 10 分钟内最多 3 次，两次之间至少隔 30 秒；到上限后只报一次「不再自动重启」，需要人工处理。

没有实验在跑时（`mode` 不是 `sequence`），App 退出只记一条事件，不重启。App 是操作员用 `quest.ps1 stop` 停的（`Logs\app_stop.json` 比本次 watch 开始、watch 最后一次看到 App 活着、本场实验开始（`run.started_ms` 按 `server_ms` 换算到本机时钟）都新）时也不重启，只记一条事件：要继续就手动 `launch -Usb`，要结束就在网页上点「停止」。

实验运行中误关了 watch 窗口、重跑 `up` 时，App 还活着就不会被 `am start -S` 杀掉：`up` 只检查隧道，直接进入 watch。单独的 `launch` / `install` 在这种情况下拒绝执行（`-Force` 强制）。

## watch 事件写进会话

后端启动时生成本机令牌 `CoreCode\backend\runtime\local_token.txt`（规格 v3 B3）。脚本发往本机后端 `http://127.0.0.1:9501` 的所有请求都带请求头 `X-Local-Token`，后端视同已登录；经网页 9500 的请求一律不带。令牌每次后端重启都会换，脚本每次请求都重读。中继模式下本机没有后端，watch 事件不写进会话（watch 开始时提示一次）。

**推到头显（头显内开始，2026-12-03）**：`launch` 在 App 启动后、`watch`（含 `up`）每轮把本机令牌推到 App 数据目录 `/sdcard/Android/data/com.DefaultCompany.webFaceEmotionRec2/files/m1_local_token.txt`：令牌变了（后端重启）或 App 换了进程（重装会清掉数据目录）才推，推送失败 30 秒后再试，推成功时打印「本机令牌已推到头显」。头显有这个文件、又连着空闲的后端时，空闲卡片上出现「実験を開始」，在头显里选被试就能开始一场单人模式的会话（约定 §2.17、SOP §4.6）。中继模式（本机没有令牌）时 watch 删掉头显上的旧令牌。脚本从不打印令牌本身。

watch 的重要事件（隧道丢失 / 重建、设备断开 / 恢复、App 退出 / 启动 / 重启、头显回报中断 / 恢复、连接方式变化、低电量、自动重启）会 `POST /api/stimlib/watch/note {text, level}`。实验运行中后端把它写进 events.csv（`event=op_note`，`detail=kind=watch <text>`，`src=watch`），屏幕和日志里这行末尾标 `[已记入会话]`；没在运行时后端不记。后端是旧版（没有该接口）时只提示一次，之后只记本地日志。

## 电脑睡眠与重启

- watch / up 运行期间调用 `SetThreadExecutionState(ES_CONTINUOUS | ES_SYSTEM_REQUIRED)`，电脑不会因空闲睡眠（屏幕照常可以关）；watch 退出时撤销。**合上笔记本盖子它拦不住。**
- `doctor` 读当前电源方案（`powercfg /q`）：接电源时会自动睡眠 → 警告（只开着 start.bat、没开 up 时没有保护）；有电池的电脑另查用电池时的睡眠、休眠和合盖动作（合盖不是「不采取任何操作」→ 警告）；Windows 有待重启的更新（CBS RebootPending / WindowsUpdate RebootRequired）→ 警告，采集前先手动重启一次。

## APK 存档

`build` 成功后把 APK 复制到 `QuestProScene\Builds\archive\m1collect_<versionName>.apk`，旁边写 `m1collect_<versionName>.sha256`（`sha256sum` 格式：`<hex>  <文件名>`，可用 `sha256sum -c` 校验）。versionName 是 `0.2.<yyyyMMddHHmm>`，与会话 meta.json 里的 `app_version` 对应，事后能找回当时装在头显上的包。同一 versionName 但内容不同（一分钟内打了两次）时新文件加 `_<HHmmss>` 后缀，不覆盖旧存档；找不到 aapt 时用 `build<APK 修改时间>` 代替 versionName。

## start.bat 与守护窗口

`start.bat`（仓库根）一次启动本机需要的全部程序：后端、前端、ComfyUI、头显守护（2026-12-03 起后两个也由它启动）。准备好 conda 环境和前端依赖后：

1. 检查上次的后端守护窗口是否还在（`tools\backend_loop.ps1 -Find`，按进程命令行认）。在的话问是否结束它（15 秒无操作视为 N，N 则退出）：只结束 9501 上的 python 没用，守护循环 5 秒后又会把它拉起来。
2. 照旧检查 9501 / 9500 端口，被占用时问是否结束占用的进程。
3. 在单独窗口里启动后端：`tools\backend_loop.ps1`，窗口标题「M1 BACKEND – 実験中は閉じない / 实验中不要关闭」。python main.py 退出后 5 秒自动重启；连续 3 次启动后不到 30 秒就退出（端口被占、CUDA 不可用、配置错误）时改为 30 秒重试；9501 被别的进程监听时先不启动。启停记录追加到 `CoreCode\backend\logs\backend_loop.log`。**Ctrl+C = 停止后端且不再重启；关掉窗口 = 后端立刻被杀。**
4. 在另一个窗口「M1 FRONTEND - Vite 9500」里启动前端（`npm run dev`，退出后窗口保留，能看到报错）。
5. 在窗口「M1 COMFYUI」里启动 ComfyUI（`comfyui\start.bat`，与双击 `start_comfyUI.bat` 相同，端口 8188，刺激生成用）。8188 已经在监听就跳过；没有 `comfyui\start.bat` 时只提示。
6. 本窗口等后端 `/health` 和网页端口就绪（约 2 分钟内）。
7. 都就绪后打开窗口「M1 HEADSET – 実験中は閉じない / 实验中不要关闭」，运行 `tools\headset_loop.ps1`：循环运行 `quest.ps1 up -WaitDevice`。头显没插时只打印一行「等待头显 USB 连接」并每 3 秒安静地查一次；插上后照常 doctor → 授权 → 隧道 → 启动 App → watch -AutoRelaunch。`up` 因 doctor 错误（后端没起来、距离传感器停用等）退出时 30 秒后重试，按 Enter 立即重试。启停记录追加到 `QuestProScene\Logs\headset_loop.log`。**Ctrl+C = 停止守护；关掉窗口 = 守护立刻停止（实验中不要关）。** 开之前先用 `headset_loop.ps1 -Find` 找已有的头显守护（这个窗口，或手动运行的 `quest.ps1 up` / `watch`，按进程命令行认）：有的话问是否结束后重开（15 秒无操作视为 N = 保留原来的，不再开新窗口），避免两个 watch 同时重建隧道、重启 App。后端或网页没就绪时不开这个窗口，只打印手动命令。
8. 打印网页地址后本窗口可以关闭。

后端自身的日志（`CoreCode\backend\logs\backend.log`，RotatingFileHandler 5 MB × 5）由后端代码写，守护循环不重复记录。`start_relay.bat`（中继笔记本）不开 ComfyUI 和头显守护窗口，仍要手动运行 `quest.ps1 up`。

## prox 状态文件

`prox off|on` 广播成功后写 `QuestProScene\Logs\prox_state.json`（目录已被 .gitignore 忽略），UTF-8 无 BOM：

```json
{"state":"off","serial":"<设备序列号>","ts_ms":1795369107015}
```

- 记录为 off 时，这台电脑上的 `doctor`、`status`、`watch`、`up` 都会打印警告「距离传感器已停用：正式采集前 prox on」。后端开始前检查的 `prox` 项读的是**服务器上**的这个文件：记录为 off 时正式会话报错误、pilot / norming 警告（接口约定 2.3、第 5 节，规格 v3 D）。中继模式下笔记本上的 prox off 只写在笔记本上，后端看不到（显示「未记录」也算通过），确认方法见 SOP §3.4。
- 只有通过本脚本执行的 prox 才会被记录。头显重启后距离传感器会自动恢复，这时文件可能已过时；运行一次 `prox on` 就会更新。
- 审查 2026-11-26：记录为 off 时 `up` 拒绝执行（桌面调试加 `-Force`）；watch 每 10 秒查一次，发现后端在跑实验就记一条错误事件（本机后端模式下同时写进会话）——中继模式下这是唯一的提醒。后端正在运行实验时 `prox off` 拒绝执行（`-Force` 强制）。
- `am broadcast` 只要发出去就报 `Broadcast completed`，不代表系统真的切换了传感器状态；脚本没有办法读回，存疑时看头显摘下后是否休眠。

## 注意

- 头显没戴时，Horizon OS 会显示 Guardian 提示并拦下启动。`launch` 会报出系统给的原因。系统会缓存这次启动，提示消失后自动拉起 App。调试时可以先运行 `prox off`。
- adb 服务被重启后（例如 Unity 编辑器或 batchmode 退出、其他版本的 adb 启动），所有 `adb reverse` 都会消失。实测 2026-11-22 一下午出现过多次，`watch` 会在 2 秒内重建。采集期间尽量不要在本机跑 Unity。
- **本机网页 9500 没开时不建隧道（2026-12-03）。** 网页没开、隧道却在时，头显 App 每次经隧道重连，adb 服务都要在主线程里等约 2 秒（Windows 连一个没人监听的本机端口就是这么慢）。App 不停重连，adb 服务就一直被占着：`adb devices`、`install` 全部超时，看起来像设备断开。（`%TEMP%\adb.log` 里会满是 `failed to connect to socket 'tcp:9500'`。）所以：
  - `tunnel`、`launch -Usb` 和 `up` 在 9500 没在监听时直接报错，并撤掉已有的隧道；
  - `watch` 在网页停了时撤掉隧道，网页开了再建；
  - `watch` 发现 adb 服务已经被堵住时（`get-state` 超时、网页又没开），会结束 adb 进程，最多每 30 秒一次。
  
  判断方法是直接连一次 `127.0.0.1:9500`。不查监听表，因为这台机器上 `netstat` 有时列不出别的进程的监听。
- 只用一个版本的 adb。`doctor` 会对多版本并存发出警告。
- “充电”只认系统电池状态为充电中 / 已充满。插着电脑 USB 口但电量仍在下降时，`doctor` / `status` / `watch` 会单独提示“插着电源但没在充电”。
- `quest.ps1`、`backend_loop.ps1`、`headset_loop.ps1` 必须保存为 **UTF-8 带 BOM**。否则 PowerShell 5.1 会按 GBK 读取，中文会变成乱码。`start.bat` 是 GBK 编码（CRLF），改它时保持编码，不要写入日文等 GBK 以外的字符。`start_relay.bat` 只用 ASCII（CRLF）：它要在日文系统（CP932）的笔记本上运行。

## voicevox/：头显语音提示（2026-12-03）

头显把受试者看到的指导语和阶段提示用日语念出来。音频用 [VOICEVOX](https://voicevox.hiroshiba.jp/) 离线合成，打进 APK（不经网络）。

| 文件 | 作用 |
|---|---|
| `voicevox/voice_lines.json` | 台词清单：每条 `key` / `text`（念的句子，读音不稳处写假名）/ `where`（对应头显上哪段显示文字、什么时候念）；`instr_min_{n}`、`instr_practice_{n}` 按 `values` 展开。还有声线（`speaker`，缺省 `No.7/アナウンス`）、合成参数（`params`）和峰值归一化（`normalize_peak_db`） |
| `voicevox/gen_voice.py` | 调 VOICEVOX 引擎合成，输出 `QuestProScene/webFaceEmotionRec2/Assets/Resources/Voice/ja/<key>.wav` 与 `manifest.json`（台词、读音カナ、时长、声线、署名）。只用标准库 |

```powershell
python tools/voicevox/gen_voice.py                    # 生成 / 更新（没变的条目跳过；清单里删掉的条目连同 .meta 一起删）
python tools/voicevox/gen_voice.py --dry-run          # 合成全部但不写文件：打印每条的读音（カナ）和时长，检查读音
python tools/voicevox/gen_voice.py --list             # 引擎里的声线（名前/スタイル = id）
python tools/voicevox/gen_voice.py --audition tools/voicevox/audition    # 候选声线各念一句（目录已 gitignore）
python tools/voicevox/gen_voice.py --speaker "冥鳴ひまり/ノーマル" --force  # 换声线，全部重新生成
```

- 需要 VOICEVOX 在运行（桌面版打开即可，引擎在 `http://127.0.0.1:50021`；别的地址用 `--engine` 或环境变量 `VOICEVOX_URL`）。
- 生成后要 `quest.ps1 build` → `install` 才会到头显上。后端（`use_stimlib/voice.py`）读仓库里的 `manifest.json` 的时长，开启语音时把表情课题的说明卡 / 每段准备时间延长到念得完；两边要用同一版语音。
- 改了头显上的显示文字（`InfoCard.cs` 的 `StimInstructionText`、`StimulusPlayer.cs`）要同步改台词清单。Unity 只经 `VoiceGuide.cs` 的 `VoiceKeys` 常量引用 key；`gen_voice.py` 检查这些常量都在清单里。
- 读音：VOICEVOX 会念错的词改写法，用 `--dry-run` 的カナ核对（已知：「長押し」念成ナゲシ → 写「長く押す」；「快」单字念成ココロヨ → 写「かい」；情绪的「怒り」写「いかり」；「」引号前后会停顿）。
- 声线条款：每个声线不同。发表时写「VOICEVOX:<キャラ名>」（`manifest.json` 的 `speaker.credit`）。No.7 只许非商用（学术研究可以）。
- 什么时候念什么、打点 `evt:voice`、基线剔除，见接口约定 §2.15。
