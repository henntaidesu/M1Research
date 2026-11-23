# tools/

## quest.ps1：Quest Pro 设备脚本

实现《采集链路真机化_接口约定_2026-11-22》第 5 节。兼容 Windows PowerShell 5.1，在仓库根目录运行：

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File tools\quest.ps1 <子命令> [参数]
```

| 子命令 | 作用 |
|---|---|
| `doctor` | 全面检查：adb（含多版本冲突）、设备授权、型号 / 系统 / 电量 / 温度、App 版本（和本地 APK 比）、权限、Wi-Fi、隧道、后端健康，并从头显侧实测 usb / 局域网 / 公网三条路径 |
| `build` | Unity batchmode 执行 `M1Build.BuildAndroid`，产物 `QuestProScene\Builds\m1collect.apk`，日志 `build.log`。Unity 已打开本工程时拒绝执行 |
| `install [-Apk path] [-Reinstall]` | `adb install -r`（不加 `-g`），装完自动 `grant`。签名冲突时才需要 `-Reinstall`，它会先卸载，App 数据（刺激缓存、保存的后端地址）和权限都会丢失 |
| `grant` | `pm grant` FACE_TRACKING、EYE_TRACKING。旧版 APK 没声明 EYE_TRACKING，这一项会失败，属正常 |
| `tunnel` | `adb reverse tcp:9500 tcp:9500`，再从头显侧请求 `/health` 验证 |
| `launch [-Usb \| -Wifi \| -Url <u>]` | `am start -S … --es backend_url …`，以 `pidof`（新 pid）判断是否启动成功，再等后端收到**新实例**的回报（`instance_id` 与启动前不同）；App 回报的 transport / backend_url 和要求的不一致时警告。`-Usb` 会先建隧道；`-Wifi` 使用本机与头显同网段的 IP，找不到时传 `default`；`-Url default` 清除覆盖 |
| `watch [-Seconds n] [-LogFile f]` | 每 2 秒检查设备、隧道、App 进程和头显回报，隧道丢了立即重建。带时间戳的事件：设备 / 隧道 / App 进程 / 后端请求失败 / 头显回报中断、摘下戴上（user_present）、App 失焦 / 回到前台（app_focus / app_paused，按最后已知值判断）、ft_perm、ft_src≠visual、fea_ok=false、FEA 连续约 6 秒 < 25 Hz、连接方式变化、电量 < 30% 且没在充电。状态行带 `App前台` / `App失焦` / `App挂起`（旧 APK 不显示） |
| `logs [-Seconds n]` | logcat（先回放最近 2000 行），只显示 Unity 标签、本包进程（含已退出的实例）、系统里本包的启动 / 退出 / 崩溃行，以及 AndroidRuntime / CRASH 的 E/F 行和原生崩溃，断线后自动重连 |
| `prox off\|on` | 停用 / 恢复距离传感器（`prox_close` / `automation_disable`）。不要用 `prox_open`，它模拟摘下头显，头显会休眠。广播成功后把状态写进 `QuestProScene\Logs\prox_state.json`（见下） |
| `status [-Subject id]` | 打印 `/api/stimlib/playback/headset`、`/api/stimlib/preflight`（含时长区间 `est_expected_minutes` / `est_upper_minutes`）和设备电量 |
| `stop` | force-stop |
| `up [-Seconds n] [-LogFile f] [-Force]` | 依次执行 doctor、grant（缺权限时）、tunnel、launch -Usb、watch。watch 日志默认写到 `QuestProScene\Logs\watch_yyyyMMdd.log`（已被 .gitignore 忽略），事后用来解释数据空档 |

参数 `-Serial` 可以省略，只连一台设备时会自动选中。可选的环境变量：`ADB_PATH`、`UNITY_EXE`；后端开启登录时，status / watch 用 `M1_USER`、`M1_PASSWORD`。

## 典型流程

1. 首次使用或改了 Unity 代码时，先关掉 Unity 编辑器，再运行 `build`，然后 `install`。
2. 受试者到之前：如果调试时执行过 `prox off`，先运行 `prox on`。
3. 每场开始前运行 `up`。**正式采集一律用 `up`**，窗口整场保持打开：watch 会守护隧道，事件同时记进当天的 watch 日志（事后用来解释数据空档）。`launch -Usb` 没有守护循环，只用于调试。
4. 结束后运行 `stop`。

## prox 状态文件

`prox off|on` 广播成功后写 `QuestProScene\Logs\prox_state.json`（目录已被 .gitignore 忽略），UTF-8 无 BOM：

```json
{"state":"off","serial":"<设备序列号>","ts_ms":1795369107015}
```

- 记录为 off 时，`doctor`、`status`、`watch`、`up` 都会打印警告「距离传感器已停用：正式采集前 prox on」，后端开始前检查的 `prox` 项给警告（接口约定 2.3、第 5 节）。
- 只有通过本脚本执行的 prox 才会被记录。头显重启后距离传感器会自动恢复，这时文件可能已过时；运行一次 `prox on` 就会更新。

## 注意

- 头显没戴时，Horizon OS 会显示 Guardian 提示并拦下启动。`launch` 会报出系统给的原因。系统会缓存这次启动，提示消失后自动拉起 App。调试时可以先运行 `prox off`。
- adb 服务被重启后（例如 Unity 编辑器或 batchmode 退出、其他版本的 adb 启动），所有 `adb reverse` 都会消失。实测 2026-11-22 一下午出现过多次，`watch` 会在 2 秒内重建。采集期间尽量不要在本机跑 Unity。
- 只用一个版本的 adb。`doctor` 会对多版本并存发出警告。
- “充电”只认系统电池状态为充电中 / 已充满。插着电脑 USB 口但电量仍在下降时，`doctor` / `status` / `watch` 会单独提示“插着电源但没在充电”。
- `quest.ps1` 必须保存为 **UTF-8 带 BOM**。否则 PowerShell 5.1 会按 GBK 读取，中文会变成乱码。
