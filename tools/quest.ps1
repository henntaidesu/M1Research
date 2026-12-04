<#
.SYNOPSIS
  Quest Pro 头显设备脚本：构建、安装、授权、USB 隧道、启动、守护、日志（接口约定 2026-11-22 第 5 节）。

.DESCRIPTION
  用法：powershell -NoProfile -ExecutionPolicy Bypass -File tools\quest.ps1 <子命令> [参数]

  子命令：
    doctor                          检查电脑电源（睡眠 / 合盖 / 待重启）、adb、设备授权、型号/系统/电量/温度、App 版本、权限、
                                    Wi-Fi（只作信息）、隧道、网页模式（本机后端 / 中继）、经本机网页 9500 的后端健康、
                                    后端归属（本机网页是否中继到 / 就是 BackendConfig.ServerUrl）、头显经 USB 到后端、
                                    本机网页的头显画面中继（/m1view/status）
    build                           Unity batchmode 构建 APK（-executeMethod M1Build.BuildAndroid），日志 QuestProScene\Builds\build.log；
                                    成功后存档到 QuestProScene\Builds\archive\m1collect_<versionName>.apk + 同名 .sha256；
                                    打包前检查 BackendConfig：DefaultBaseUrl 必须是 http://127.0.0.1:9500（USB），
                                    ServerUrl 必须等于后端 PUBLIC_BASE_URL 且不是本机 / 局域网地址
    install [-Apk path] [-Reinstall] adb install -r；签名冲突时 -Reinstall 卸载后重装（会丢 App 数据），装完自动 grant
    grant                           pm grant FACE_TRACKING、EYE_TRACKING
    tunnel                          adb reverse tcp:9500 tcp:9500，并从头显侧验证
    launch [-Usb|-Url <u>] [-NoFailover]
                                    am start -S … --es backend_url …；-Usb 先建隧道；用 pidof 确认进程已起。
                                    2026-11-26 起 App 只走 USB（127.0.0.1:9500）：-Wifi 已删除（拒绝执行）；-Url 只接受本机回环地址
                                    （127.x / localhost / ::1）或 default（清除覆盖），新版 App 在真机上忽略其他地址。
                                    新版 App 从不 failover；一律传 --es failover off（只有旧版 APK 认它），-NoFailover 只为兼容保留。
                                    App 回报的 transport / conn_mode 不是 usb 时警告；实验运行中 App 还活着时拒绝（-Force）
    watch [-Seconds n] [-LogFile f] [-AutoRelaunch]
                                    守护循环：每 2 秒检查设备与隧道（丢了就重建），打印头显回报的关键字段；
                                    设备 / 隧道 / App 进程 / 后端 / 头显回报的变化，以及摘下、App 失焦（app_focus）、
                                    ft_perm、ft_src、fea_ok、blendshape < 25 Hz、低电量、连接方式不是 usb 都记为带时间戳的事件；
                                    重要事件在实验运行时同时写进会话 events.csv（POST /api/stimlib/watch/note；中继模式下不写）；
                                    运行期间阻止电脑睡眠（SetThreadExecutionState）；
                                    -AutoRelaunch：实验运行中 App 进程消失 → 存 logcat 到 QuestProScene\Logs\crash_*.txt，
                                    以 -Usb 方式重启 App（10 分钟内最多 3 次）
    logs [-Seconds n]               logcat 只看 Unity 和本包（含已退出实例的崩溃行）
    prox off|on                     停用 / 恢复距离传感器；成功后写 QuestProScene\Logs\prox_state.json
                                    （off 时 doctor / status / watch / up 打印警告，后端开始前检查 prox 项给警告）
    status [-Subject id]            打印 /api/stimlib/playback/headset 和 /api/stimlib/preflight
    stop                            force-stop
    backup [目标目录] [-Seconds n]   让后端备份采集数据（POST /api/stimlib/backup），轮询进度直到完成；
                                    目标为 conf.ini [backup] targets，给目录时只备份其中这一个（必须是已配置的）。
                                    只能在服务器（本机有后端）上运行：中继模式下跳过并提示
    up [-Seconds n] [-LogFile f] [-NoAutoRelaunch] [-WaitDevice] [-NoFailover]
                                    一键：doctor → (缺权限时 grant) → tunnel → launch -Usb → watch -AutoRelaunch；
                                    不给 -LogFile 时 watch 日志写到 QuestProScene\Logs\watch_yyyyMMdd.log；-NoFailover 只为兼容保留；
                                    -WaitDevice：没有可用设备时先安静等待（start.bat 经 tools\headset_loop.ps1 在 M1 HEADSET 窗口里这样调）

  通用参数：-Serial <序列号>（只连一台设备时可省略，自动选）；-Force（up 忽略 doctor 错误和 prox off / build 忽略编辑器版本不符、
  后端地址检查 / 实验运行中仍执行 launch、install、build、prox off——审查 2026-11-26 起这几个在实验运行中默认拒绝；
  build 只在本机 adb 连着设备（会断掉本机 USB 隧道）或判断不了时拒绝）。
  环境变量（可选）：ADB_PATH、UNITY_EXE 指定可执行文件；M1_USER / M1_PASSWORD 在后端开了登录、
  又读不到本机令牌 CoreCode\backend\runtime\local_token.txt（旧后端 / 中继模式）时用于 status / watch / backup。

  连接（2026-11-26 起只有 USB，Wi-Fi / 局域网方式已删除）：头显 → USB（adb reverse tcp:9500）→ 本机网页 9500 → 后端。
  头显画面也走这条路：App 把 JPEG 帧 POST 到本机网页 /m1view/frame，本机直接显示，中继模式下再转发到服务器网页。
  网页模式（规格 v3 P）：本机 9500 网页的 /m1web.json 报 relay=true（start_relay.bat）→ 中继模式：本机没有后端，
  /api 经本机网页反代到服务器网页（必须是 BackendConfig.ServerUrl）；头显、watch、status 都经 http://127.0.0.1:9500，
  watch 事件不写进会话、backup 跳过。否则本机有后端（start.bat，本机必须就是服务器）：只读请求经 9500，
  需要登录的请求直连 9501 并带本机令牌。

  注意：
    * 本文件必须保存为 UTF-8 带 BOM，否则 Windows PowerShell 5.1 会按 GBK 读，中文全部乱码。
    * 兼容 Windows PowerShell 5.1：不用 &&、||、三元、??。
    * am start 不管 App 起没起来都返回 0，所以 launch / stop 一律以 pidof 为准。
#>
[CmdletBinding()]
param(
    [Parameter(Position = 0)][string]$Command = 'help',
    [Parameter(Position = 1)][string]$Arg = '',
    [string]$Serial = '',
    [string]$Apk = '',
    [switch]$Reinstall,
    [switch]$Usb,
    [switch]$Wifi,                       # 2026-11-26 已删除：保留参数只为拒绝时给出说明
    [string]$Url = '',
    [string]$Subject = '',
    [int]$Seconds = 0,
    [string]$LogFile = '',
    [switch]$Force,
    [switch]$AutoRelaunch,
    [switch]$NoAutoRelaunch,
    [switch]$WaitDevice,                 # up：没有可用设备时安静等待（start.bat 的 M1 HEADSET 窗口经 headset_loop.ps1 用）
    [switch]$NoFailover                  # 兼容旧命令行：launch 现在一律传 failover off，加不加都一样
)

# ── 约定常量（与接口约定一致，勿改名）────────────────────────────────
$Pkg = 'com.DefaultCompany.webFaceEmotionRec2'
$Activity = 'com.unity3d.player.UnityPlayerActivity'
$PermFace = 'com.oculus.permission.FACE_TRACKING'
$PermEye = 'com.oculus.permission.EYE_TRACKING'
$PermAudio = 'android.permission.RECORD_AUDIO'
$TunnelPort = 9500                       # 头显 127.0.0.1:9500 → 本机 9500（Vite，再把 /api 反代到本机 9501 或中继到服务器网页）
$BackendLocal = 'http://127.0.0.1:9501'  # 本机直连后端：只在本机有后端（start.bat）时存在；需要登录的请求带本机令牌发到这里
$ViteLocal = 'http://127.0.0.1:9500'     # 本机网页端口（头显走隧道时实际连的就是它）：健康检查和只读请求一律经它（规格 v3 P3）
$AppUsbUrl = 'http://127.0.0.1:9500'     # 2026-11-26 起 App 只走 USB：BackendConfig.DefaultBaseUrl 必须是它（build 检查）
$WifiRemovedText = 'launch -Wifi 已删除：2026-11-26 起头显只经 USB 连接（Wi-Fi / 局域网方式已去掉）。用 USB 线连上头显后运行 quest.ps1 up（正式采集），调试时用 launch -Usb。'
$MinFeaHz = 25                           # 开始前检查 fea_hz 门槛（约定 2.3，后端 MIN_FEA_HZ）

$RepoRoot = Split-Path -Parent $PSScriptRoot
$ProjectDir = [IO.Path]::Combine($RepoRoot, 'QuestProScene', 'webFaceEmotionRec2')
$BuildDir = [IO.Path]::Combine($RepoRoot, 'QuestProScene', 'Builds')
$DefaultApk = [IO.Path]::Combine($BuildDir, 'm1collect.apk')
$DefaultLogDir = [IO.Path]::Combine($RepoRoot, 'QuestProScene', 'Logs')   # up 的 watch 日志（.gitignore 的 QuestProScene/**/Logs/ 已忽略）
# prox off|on 记下的状态（接口约定 §5）：{"state":"off"|"on","serial":…,"ts_ms":…}；后端开始前检查的 prox 项读它
$ProxStateFile = [IO.Path]::Combine($DefaultLogDir, 'prox_state.json')
# 审查 2026-11-26：quest.ps1 stop 停掉 App 后写这个标记 {"serial":…,"ts_ms":…}；watch -AutoRelaunch 看到它比本次 watch 开始、
# 最后一次看到 App 活着、本场实验开始都新，就不把操作员故意停掉的 App 重新拉起来（早于这些时刻的旧标记不算）。launch 时删除
$AppStopFile = [IO.Path]::Combine($DefaultLogDir, 'app_stop.json')
$UnityHubEditor = [IO.Path]::Combine($env:ProgramFiles, 'Unity', 'Hub', 'Editor')
$ArchiveDir = [IO.Path]::Combine($BuildDir, 'archive')                   # build 成功后的 APK 存档（.gitignore 的 QuestProScene/Builds/ 已忽略）
# 本机令牌（规格 v3 B3）：后端每次启动重新生成；请求头 X-Local-Token 与它一致视同已登录。只发给本机后端，不出本机
$LocalTokenFile = [IO.Path]::Combine($RepoRoot, 'CoreCode', 'backend', 'runtime', 'local_token.txt')
$RelaunchMax = 3                         # watch -AutoRelaunch：10 分钟内最多自动重启几次
$RelaunchWindowMin = 10
$RelaunchGapSec = 30                     # 两次自动重启之间至少隔多久（失败后不要每 2 秒重试一次）

$script:Adb = $null
$script:Serial = $Serial
$script:Model = ''
$script:Cookies = New-Object System.Net.CookieContainer
$script:LoginTried = $false
$script:CheckErr = 0
$script:CheckWarn = 0
$script:DoctorErrKeys = @()
$script:DoctorNeedGrant = $false
$script:WatchAutoRelaunch = [bool]$AutoRelaunch   # up 默认打开（-NoAutoRelaunch 关）
$script:WatchBeOk = $false                         # watch 上一轮后端是否可达：不可达时不发 watch note（免得每条事件都卡 1.5 秒）
$script:NoteState = ''                             # '' 正常；'missing' 后端没有 watch/note 接口（旧后端），本次不再发
$script:NoteAuthWarned = $false
$script:WebMode = ''                               # Resolve-WebMode：'' 未判断；'local' 本机有后端；'relay' 中继；'unknown' 判断不了
$script:WebTarget = ''                             # 本机网页 /api 的反代目标 host（/m1web.json 的 target）
$script:WebName = ''                               # 本机网页 /m1web.json 的 name（本机主机名）
$script:ServerName = $null                         # 服务器网页（BackendConfig.ServerUrl）/m1web.json 的 name；$null = 还没问过

# ── 输出 ─────────────────────────────────────────────────────────────
function Show-Msg {
    param([string]$Text, [string]$Level = 'info')
    switch ($Level) {
        'ok' { Write-Host $Text -ForegroundColor Green }
        'warn' { Write-Host $Text -ForegroundColor Yellow }
        'error' { Write-Host $Text -ForegroundColor Red }
        'title' { Write-Host $Text -ForegroundColor Cyan }
        'dim' { Write-Host $Text -ForegroundColor DarkGray }
        default { Write-Host $Text }
    }
}

function Format-Label {
    # 按显示宽度补空格（中日文算 2 格），让 doctor 的输出对齐
    param([string]$Text, [int]$Width = 10)
    $n = 0
    foreach ($c in $Text.ToCharArray()) { if ([int]$c -gt 0x2E7F) { $n += 2 } else { $n += 1 } }
    if ($n -lt $Width) { return $Text + (' ' * ($Width - $n)) }
    return $Text
}

function Add-Check {
    # doctor 的一行检查结果；error 计入错误并记下 key（up 据此决定是否继续）
    param([string]$Level, [string]$Label, [string]$Text, [string]$Key = '')
    $tag = '[信息]'
    $color = 'Gray'
    switch ($Level) {
        'ok' { $tag = '[通过]'; $color = 'Green' }
        'warn' { $tag = '[警告]'; $color = 'Yellow'; $script:CheckWarn++ }
        'error' { $tag = '[错误]'; $color = 'Red'; $script:CheckErr++; if ($Key) { $script:DoctorErrKeys += $Key } }
    }
    Write-Host ('{0} {1} {2}' -f $tag, (Format-Label $Label), $Text) -ForegroundColor $color
}

function Get-NowMs { return [DateTimeOffset]::UtcNow.ToUnixTimeMilliseconds() }

function Get-Prop {
    # 安全取字段：旧后端 / 旧 App 没有的字段返回 $null，不抛错
    param($Obj, [string]$Name)
    if ($null -eq $Obj) { return $null }
    if ($Obj -is [hashtable]) { return $Obj[$Name] }
    $p = $Obj.PSObject.Properties[$Name]
    if ($p) { return $p.Value }
    return $null
}

function Format-Val {
    param($v)
    if ($null -eq $v) { return '-' }
    if ($v -is [bool]) { if ($v) { return 'true' } else { return 'false' } }
    if ($v -is [array]) {
        if ($v.Count -gt 6) { return ('[{0} 项]' -f $v.Count) }
        return ('[' + (($v | ForEach-Object { Format-Val $_ }) -join ', ') + ']')
    }
    if ($v -is [System.Management.Automation.PSCustomObject]) {
        $kv = @()
        foreach ($p in $v.PSObject.Properties) { $kv += ('{0}={1}' -f $p.Name, (Format-Val $p.Value)) }
        return ('{' + ($kv -join ', ') + '}')
    }
    return [string]$v
}

# ── 进程调用（不用 PowerShell 原生调用：5.1 对带引号参数和 stderr 的处理都有坑）──
function ConvertTo-CmdArg {
    param([string]$A)
    if ($A -eq '') { return '""' }
    if ($A -notmatch '[\s"]') { return $A }
    $sb = New-Object System.Text.StringBuilder
    [void]$sb.Append('"')
    $bs = 0
    foreach ($ch in $A.ToCharArray()) {
        if ($ch -eq [char]'\') { $bs++; continue }
        if ($ch -eq [char]'"') {
            [void]$sb.Append('\' * ($bs * 2 + 1)); [void]$sb.Append('"'); $bs = 0; continue
        }
        if ($bs -gt 0) { [void]$sb.Append('\' * $bs); $bs = 0 }
        [void]$sb.Append($ch)
    }
    [void]$sb.Append('\' * ($bs * 2))
    [void]$sb.Append('"')
    return $sb.ToString()
}

function Join-CmdArgs {
    param([string[]]$List)
    if (-not $List) { return '' }
    return (($List | ForEach-Object { ConvertTo-CmdArg $_ }) -join ' ')
}

function Invoke-Exe {
    # 跑一个外部程序，收集 stdout/stderr（UTF-8）和退出码；超时就杀掉
    param([string]$File, [string[]]$ArgList, [int]$TimeoutMs = 20000)
    $psi = New-Object System.Diagnostics.ProcessStartInfo
    $psi.FileName = $File
    $psi.Arguments = Join-CmdArgs $ArgList
    $psi.UseShellExecute = $false
    $psi.CreateNoWindow = $true
    $psi.RedirectStandardOutput = $true
    $psi.RedirectStandardError = $true
    $psi.StandardOutputEncoding = [System.Text.Encoding]::UTF8
    $psi.StandardErrorEncoding = [System.Text.Encoding]::UTF8
    $p = New-Object System.Diagnostics.Process
    $p.StartInfo = $psi
    try {
        [void]$p.Start()
    } catch {
        $m = $_.Exception.Message
        return [pscustomobject]@{ Code = -1; Out = ''; Err = $m; Text = $m; TimedOut = $false }
    }
    $so = $p.StandardOutput.ReadToEndAsync()
    $se = $p.StandardError.ReadToEndAsync()
    $timedOut = $false
    if (-not $p.WaitForExit($TimeoutMs)) {
        $timedOut = $true
        try { $p.Kill() } catch { }
        [void]$p.WaitForExit(3000)
    }
    $out = ''
    $err = ''
    # adb 首次拉起后台服务时，服务进程可能继承输出管道导致读不到 EOF；最多再等 3 秒，宁可丢输出也不卡死
    try { if ($so.Wait(3000)) { $out = [string]$so.Result } } catch { }
    try { if ($se.Wait(3000)) { $err = [string]$se.Result } } catch { }
    $code = -1
    if (-not $timedOut) { try { $code = $p.ExitCode } catch { } }
    $p.Dispose()
    $text = ($out + "`n" + $err).Trim()
    return [pscustomobject]@{ Code = $code; Out = $out; Err = $err; Text = $text; TimedOut = $timedOut }
}

# ── adb 定位与调用 ───────────────────────────────────────────────────
function ConvertTo-VersionKey {
    # "6000.0.85f2" → 可排序的字符串
    param([string]$Name)
    $nums = [regex]::Matches($Name, '\d+') | ForEach-Object { ([int64]$_.Value).ToString('D8') }
    return ($nums -join '.')
}

function Get-ProjectUnityVersion {
    $f = [IO.Path]::Combine($ProjectDir, 'ProjectSettings', 'ProjectVersion.txt')
    if (-not (Test-Path $f)) { return '' }
    $t = [IO.File]::ReadAllText($f)
    $m = [regex]::Match($t, 'm_EditorVersion:\s*(\S+)')
    if ($m.Success) { return $m.Groups[1].Value }
    return ''
}

function Get-UnityEditorDirs {
    # Unity Hub 装的编辑器：工程版本优先，其余按版本号从新到旧
    if (-not (Test-Path $UnityHubEditor)) { return @() }
    $dirs = @(Get-ChildItem -Path $UnityHubEditor -Directory -ErrorAction SilentlyContinue |
            Sort-Object -Property @{ Expression = { ConvertTo-VersionKey $_.Name } } -Descending)
    $pv = Get-ProjectUnityVersion
    $first = @($dirs | Where-Object { $_.Name -eq $pv })
    $rest = @($dirs | Where-Object { $_.Name -ne $pv })
    return @($first + $rest)
}

function Get-AdbCandidates {
    # 约定顺序：PATH → Unity Hub 编辑器自带 → %LOCALAPPDATA%\Android\Sdk；另加 MQDH 常见位置（只用于 doctor 查多版本）
    $list = New-Object System.Collections.ArrayList
    foreach ($c in @(Get-Command adb.exe -All -ErrorAction SilentlyContinue)) { [void]$list.Add($c.Path) }
    foreach ($d in (Get-UnityEditorDirs)) {
        $p = [IO.Path]::Combine($d.FullName, 'Editor', 'Data', 'PlaybackEngines', 'AndroidPlayer', 'SDK', 'platform-tools', 'adb.exe')
        if (Test-Path $p) { [void]$list.Add($p) }
    }
    if ($env:LOCALAPPDATA) {
        $p = [IO.Path]::Combine($env:LOCALAPPDATA, 'Android', 'Sdk', 'platform-tools', 'adb.exe')
        if (Test-Path $p) { [void]$list.Add($p) }
    }
    return @($list)
}

function Find-Adb {
    if ($env:ADB_PATH -and (Test-Path $env:ADB_PATH)) { return $env:ADB_PATH }
    $c = @(Get-AdbCandidates)
    if ($c.Count -gt 0) { return $c[0] }
    return $null
}

function Get-AdbVersion {
    param([string]$Path)
    $r = Invoke-Exe -File $Path -ArgList @('version') -TimeoutMs 8000
    $m = [regex]::Match($r.Out, 'Version\s+(\S+)')
    if ($m.Success) { return $m.Groups[1].Value }
    $m = [regex]::Match($r.Out, 'version\s+(\S+)')
    if ($m.Success) { return $m.Groups[1].Value }
    return '?'
}

function Start-AdbServer {
    # 先用隐藏窗口单独拉起 adb 服务，避免服务进程继承我们重定向的管道
    if (Get-Process -Name adb -ErrorAction SilentlyContinue) { return }
    try {
        $p = Start-Process -FilePath $script:Adb -ArgumentList 'start-server' -WindowStyle Hidden -PassThru
        [void]$p.WaitForExit(15000)
    } catch { }
}

function Invoke-Adb {
    param([string[]]$AdbArgs, [int]$TimeoutMs = 20000, [switch]$NoSerial)
    $all = @()
    if ((-not $NoSerial) -and $script:Serial) { $all += @('-s', $script:Serial) }
    $all += $AdbArgs
    return (Invoke-Exe -File $script:Adb -ArgList $all -TimeoutMs $TimeoutMs)
}

function Invoke-Shell {
    param([string]$Cmd, [int]$TimeoutMs = 15000)
    return (Invoke-Adb -AdbArgs @('shell', $Cmd) -TimeoutMs $TimeoutMs)
}

function Invoke-ShellSections {
    # 一次 adb shell 跑多条命令，用 @@@名字 分段，省掉多次往返
    param([System.Collections.Specialized.OrderedDictionary]$Cmds, [int]$TimeoutMs = 20000)
    $parts = @()
    foreach ($k in $Cmds.Keys) { $parts += ('echo @@@{0}; {1}' -f $k, $Cmds[$k]) }
    $r = Invoke-Shell -Cmd ($parts -join '; ') -TimeoutMs $TimeoutMs
    $res = @{}
    $cur = $null
    $buf = New-Object System.Collections.ArrayList
    foreach ($line in ($r.Out -split "`r?`n")) {
        if ($line -match '^@@@(\w+)\s*$') {
            if ($cur) { $res[$cur] = ($buf -join "`n") }
            $cur = $Matches[1]
            $buf = New-Object System.Collections.ArrayList
            continue
        }
        if ($cur) { [void]$buf.Add($line) }
    }
    if ($cur) { $res[$cur] = ($buf -join "`n") }
    return $res
}

function Get-AdbDevices {
    $r = Invoke-Adb -AdbArgs @('devices', '-l') -NoSerial -TimeoutMs 15000
    $list = @()
    foreach ($line in ($r.Out -split "`r?`n")) {
        $m = [regex]::Match($line, '^(\S+)\s+(device|unauthorized|offline|authorizing|connecting|recovery|sideload|bootloader|no permissions)\b(.*)$')
        if (-not $m.Success) { continue }
        $model = ''
        $mm = [regex]::Match($m.Groups[3].Value, 'model:(\S+)')
        if ($mm.Success) { $model = $mm.Groups[1].Value }
        $list += [pscustomobject]@{ Serial = $m.Groups[1].Value; State = $m.Groups[2].Value; Model = $model }
    }
    return $list
}

function Select-Device {
    # 选设备：-Serial 指定的那台，或唯一一台已授权的；未授权时等最多 WaitAuthSec 秒
    param([int]$WaitAuthSec = 60, [switch]$Quiet)
    $deadline = (Get-Date).AddSeconds($WaitAuthSec)
    $warned = $false
    while ($true) {
        $devs = @(Get-AdbDevices)
        $cand = $devs
        if ($script:Serial) { $cand = @($devs | Where-Object { $_.Serial -eq $script:Serial }) }
        if ($cand.Count -eq 0) {
            if (-not $Quiet) {
                if ($script:Serial) {
                    Show-Msg ('找不到设备 {0}。当前设备：{1}' -f $script:Serial, (($devs | ForEach-Object { $_.Serial + '(' + $_.State + ')' }) -join ', ')) 'error'
                } else {
                    Show-Msg '没有检测到设备：检查数据线（要能传数据的线）、头显是否开机、是否已开启开发者模式。' 'error'
                }
            }
            return $false
        }
        $ready = @($cand | Where-Object { $_.State -eq 'device' })
        if ($ready.Count -eq 1) {
            $script:Serial = $ready[0].Serial
            $script:Model = $ready[0].Model
            return $true
        }
        if ($ready.Count -gt 1) {
            if (-not $Quiet) {
                Show-Msg ('连着多台设备，请用 -Serial 指定：{0}' -f (($ready | ForEach-Object { $_.Serial + ' ' + $_.Model }) -join '；')) 'error'
            }
            return $false
        }
        $st = $cand[0].State
        if (($st -eq 'unauthorized' -or $st -eq 'authorizing') -and (-not $Quiet)) {
            if (-not $warned) {
                Show-Msg ('设备 {0} 未授权 USB 调试：戴上头显，在弹窗里勾选「始终允许这台电脑」再点「允许」。最多等 {1} 秒…' -f $cand[0].Serial, $WaitAuthSec) 'warn'
                $warned = $true
            }
            if ((Get-Date) -gt $deadline) {
                Show-Msg '等待授权超时。' 'error'
                return $false
            }
            Start-Sleep -Seconds 2
            continue
        }
        if (-not $Quiet) {
            Show-Msg ('设备 {0} 状态为 {1}：拔插数据线后重试。' -f $cand[0].Serial, $st) 'error'
        }
        return $false
    }
}

function Wait-Device {
    # up -WaitDevice（2026-12-03，start.bat 的 M1 HEADSET 窗口）：没有可用设备时安静等待，每 3 秒查一次，
    # 状态变了才打印一行（没插 / 未授权 / 多台 / 其他状态），不像 doctor 那样每轮刷一整屏。Ctrl+C 退出
    $said = ''
    while ($true) {
        if (Select-Device -Quiet) {
            if ($said) { Show-Msg ('检测到设备 {0}，继续。' -f $script:Serial) 'ok' }
            return $true
        }
        $devs = @(Get-AdbDevices)
        $cand = $devs
        if ($script:Serial) { $cand = @($devs | Where-Object { $_.Serial -eq $script:Serial }) }
        $ready = @($cand | Where-Object { $_.State -eq 'device' })
        $now = 'none'
        $msg = '等待头显 USB 连接：插上能传数据的线、头显开机（每 3 秒检查一次，Ctrl+C 退出）…'
        if ($ready.Count -gt 1) {
            $now = 'multi'
            $msg = ('连着多台设备（{0}）：只留头显一台，或用 -Serial 指定。' -f (($ready | ForEach-Object { $_.Serial }) -join '、'))
        } elseif ($cand.Count -gt 0) {
            $st = $cand[0].State
            $now = $st
            if ($st -eq 'unauthorized' -or $st -eq 'authorizing') {
                $msg = ('头显 {0} 未授权 USB 调试：戴上头显，在弹窗里勾选「始终允许这台电脑」再点「允许」…' -f $cand[0].Serial)
            } else {
                $msg = ('头显 {0} 状态为 {1}：拔插数据线试试…' -f $cand[0].Serial, $st)
            }
        }
        if ($now -ne $said) {
            Show-Msg ('[{0}] {1}' -f (Get-Date).ToString('HH:mm:ss'), $msg) 'warn'
            $said = $now
        }
        Start-Sleep -Seconds 3
    }
}

function Get-AppPid {
    $r = Invoke-Shell -Cmd "pidof $Pkg" -TimeoutMs 8000
    $t = $r.Out.Trim()
    if ($t -match '^(\d+)') { return $Matches[1] }
    return ''
}

function Test-AppInstalled {
    $r = Invoke-Shell -Cmd "pm path $Pkg" -TimeoutMs 10000
    return ($r.Out -match 'package:')
}

function Test-Reverse {
    $r = Invoke-Adb -AdbArgs @('reverse', '--list') -TimeoutMs 8000
    return ($r.Out -match "tcp:$TunnelPort\s+tcp:$TunnelPort")
}

function Add-Reverse {
    [void](Invoke-Adb -AdbArgs @('reverse', "tcp:$TunnelPort", "tcp:$TunnelPort") -TimeoutMs 8000)
    return (Test-Reverse)
}

function Remove-Reverse {
    [void](Invoke-Adb -AdbArgs @('reverse', '--remove', "tcp:$TunnelPort") -TimeoutMs 8000)
}

function Test-WebListening {
    # 2026-12-03：本机网页（Vite）有没有在 $TunnelPort 监听。只查监听表、不去连。
    # 原因：Windows 上连一个没人监听的本机端口要等约 2 秒才失败，而 adb 服务在主线程里同步做隧道这一头的连接。
    # 网页没开、隧道却在时，头显 App 每次重连都占住 adb 服务约 2 秒，App 一直重连，adb 服务就一直被占着：
    # adb devices / get-state / install 全部超时（看起来像「设备断开」）。所以网页没开时不留隧道。
    # 判断方法：直接连一次 127.0.0.1:$TunnelPort，和隧道这一头的 adb 做的一样。不查监听表：
    # 这台机器上 GetActiveTcpListeners / netstat 有时列不出别的进程的监听（实测 2026-12-03，9500 能访问却不在表里）。
    # 网页没开时 Windows 约 2 秒才报连接失败，所以最多等 2.5 秒；只拖慢本脚本这一轮，不碍 adb
    $c = New-Object System.Net.Sockets.TcpClient
    try {
        $t = $c.ConnectAsync('127.0.0.1', $TunnelPort)
        if (-not $t.Wait(2500)) { return $false }
        return [bool]$c.Connected
    } catch {
        return $false
    } finally {
        try { $c.Close() } catch { }
    }
}

$WebDownTunnelText = "本机网页 $TunnelPort 没在监听：先运行 start.bat（本机后端）或 start_relay.bat（中继到服务器）。网页没开时不建隧道（头显 App 经隧道连不上时会把 adb 服务堵死）"

function Invoke-Wake {
    # 头显没戴时会休眠，休眠时 am start 可能静默失败；先叫醒
    $r = Invoke-Shell -Cmd 'dumpsys power | grep -m1 mWakefulness=' -TimeoutMs 8000
    if ($r.Out -notmatch 'Awake') {
        [void](Invoke-Shell -Cmd 'input keyevent KEYCODE_WAKEUP' -TimeoutMs 8000)
        Show-Msg '头显处于休眠，已发送唤醒键。' 'dim'
    }
}

function Test-DeviceHttp {
    # 从头显侧（adb shell 里的 toybox nc）并行请求各地址的 /health，返回 @{label = 首行响应}
    param([object[]]$Targets, [int]$WaitSec = 2)
    $tpl = '(r=$( (printf ''GET /health HTTP/1.0\r\nHost: {1}:{2}\r\nConnection: close\r\n\r\n''; sleep {3}) | nc -w 3 {1} {2} 2>&1 | head -1); echo @@{0}=$r) &'
    $parts = @()
    foreach ($t in $Targets) { $parts += [string]::Format($tpl, $t.Label, $t.Addr, $t.Port, $WaitSec) }
    $res = @{}
    if ($parts.Count -eq 0) { return $res }
    $r = Invoke-Shell -Cmd (($parts -join ' ') + ' wait') -TimeoutMs (($WaitSec + 10) * 1000)
    foreach ($line in ($r.Out -split "`r?`n")) {
        $m = [regex]::Match($line, '^@@([^=]+)=(.*)$')
        if ($m.Success) { $res[$m.Groups[1].Value] = $m.Groups[2].Value.Trim() }
    }
    return $res
}

function Get-BackendConfigConst {
    # 从 Unity BackendConfig.cs 源码读一个字符串常量（DefaultBaseUrl / ServerUrl），与 App 保持一致；读不到返回空串。
    # 值可以是字面量，也可以引用另一个常量（如 DefaultBaseUrl = UsbUrl;），最多跟 3 层
    param([string]$Name, [int]$Depth = 0)
    if ($Depth -gt 3) { return '' }
    $f = [IO.Path]::Combine($ProjectDir, 'Assets', 'Scripts', 'BackendConfig.cs')
    try {
        $m = [regex]::Match([IO.File]::ReadAllText($f), ('\b' + [regex]::Escape($Name) + '\s*=\s*(?:"([^"]+)"|(?:\w+\.)?([A-Za-z_]\w*)\s*;)'))
        if ($m.Success) {
            if ($m.Groups[1].Success) { return $m.Groups[1].Value }
            return (Get-BackendConfigConst -Name $m.Groups[2].Value -Depth ($Depth + 1))
        }
    } catch { }
    return ''
}

function Get-ServerUrl {
    # 2026-11-26 起 App 只走 USB（DefaultBaseUrl = http://127.0.0.1:9500，从不 failover），「服务器」是 BackendConfig.ServerUrl：
    # 本机网页必须中继到它（start_relay.bat），或者本机就是它（start.bat）。
    # 旧版 BackendConfig 没有 ServerUrl 时退回 DefaultBaseUrl（那时它就是服务器地址；是回环地址就不算）
    $s = Get-BackendConfigConst 'ServerUrl'
    if ($s) { return $s }
    $d = Get-BackendConfigConst 'DefaultBaseUrl'
    if ($d) {
        try { if (-not ([Uri]$d).IsLoopback) { return $d } } catch { }
    }
    return 'http://nas.makurochan.com:9500'
}

function Test-LoopbackUrl {
    # http(s)://127.x / localhost / [::1] 开头的地址（launch -Url 只接受这些：新版 App 在真机上拒绝其他覆盖地址）
    param([string]$U)
    if ($U -notmatch '^https?://[^\s'']+$') { return $false }
    try { return ([Uri]$U).IsLoopback } catch { return $false }
}

# ── 后端 HTTP（PS 5.1 的 Invoke-RestMethod 不带 charset 时会把中文按 ISO-8859-1 解码，这里自己读 UTF-8）──
function Connect-Backend {
    # 后端开了登录（conf.ini [auth] password）时，用 M1_USER / M1_PASSWORD 登录一次，Cookie 留在本进程
    if ($script:LoginTried) { return $false }
    $script:LoginTried = $true
    if (-not $env:M1_PASSWORD) { return $false }
    $user = 'admin'
    if ($env:M1_USER) { $user = $env:M1_USER }
    try {
        $body = [System.Text.Encoding]::UTF8.GetBytes((@{ username = $user; password = $env:M1_PASSWORD } | ConvertTo-Json -Compress))
        # 中继模式下经本机网页登录到服务器后端（Cookie 记在 127.0.0.1 上，之后经 9500 的请求都带）
        $req = [System.Net.HttpWebRequest]::Create((Get-ApiBase) + '/api/auth/login')
        $req.Method = 'POST'
        $req.ContentType = 'application/json'
        $req.Timeout = 5000
        $req.Proxy = $null
        $req.CookieContainer = $script:Cookies
        $s = $req.GetRequestStream()
        $s.Write($body, 0, $body.Length)
        $s.Close()
        $resp = $req.GetResponse()
        $ok = ([int]$resp.StatusCode -eq 200)
        $resp.Close()
        return $ok
    } catch { return $false }
}

function Get-LocalToken {
    # 读本机令牌（规格 v3 B3）。每次都重读：后端重启会换令牌；没有文件（旧后端 / 后端没起）返回空串
    try {
        if (-not (Test-Path -LiteralPath $LocalTokenFile)) { return '' }
        return ([IO.File]::ReadAllText($LocalTokenFile)).Trim()
    } catch { return '' }
}

# 头显内开始（2026-12-03）：App 调需要登录的 /api/stimlib/headset/* 时带这个文件里的本机令牌（X-Local-Token）
$DevTokenPath = "/sdcard/Android/data/$Pkg/files/m1_local_token.txt"
$script:TokenSync = @{ serial = ''; token = $null; cleared = $false; failAt = [datetime]::MinValue }

function Sync-LocalToken {
    # 把本机令牌推到 App 的数据目录（Application.persistentDataPath）。后端每次重启都换令牌，watch 每轮比一次，变了才推；
    # -Force 不管上次推过没有（App 换了进程：重装会清掉数据目录）。不打印令牌本身。
    # 返回 'pushed' / 'same' / 'none'（本机没有令牌）/ 'cleared'（中继模式，删掉了头显上的旧令牌）/ 'fail'
    param([switch]$Force)
    $ts = $script:TokenSync
    if ($ts.serial -ne $script:Serial) { $ts.serial = $script:Serial; $ts.token = $null; $ts.cleared = $false; $ts.failAt = [datetime]::MinValue }
    $tok = Get-LocalToken
    if (-not $tok) {
        # 中继模式（start_relay.bat）本机没有后端、没有令牌：删掉头显上可能留着的旧令牌，头显就不显示「実験を開始」
        if ($script:WebMode -eq 'relay' -and -not $ts.cleared) {
            $r = Invoke-Shell -Cmd ("rm -f '{0}'" -f $DevTokenPath) -TimeoutMs 8000
            if ($r.Code -eq 0) { $ts.cleared = $true; $ts.token = $null; return 'cleared' }
            return 'fail'
        }
        return 'none'
    }
    if ((-not $Force) -and $ts.token -eq $tok) { return 'same' }
    # 推送失败后 30 秒内不再试，免得每轮都跑 adb push
    if ((-not $Force) -and ((Get-Date) - $ts.failAt).TotalSeconds -lt 30) { return 'fail' }
    $tmp = [IO.Path]::Combine([IO.Path]::GetTempPath(), ('m1_tok_{0}.txt' -f [guid]::NewGuid().ToString('N')))
    try {
        [IO.File]::WriteAllText($tmp, $tok, (New-Object System.Text.UTF8Encoding($false)))
        $r = Invoke-Adb -AdbArgs @('push', $tmp, $DevTokenPath) -TimeoutMs 15000
        if ($r.Code -eq 0) { $ts.token = $tok; $ts.cleared = $false; $ts.failAt = [datetime]::MinValue; return 'pushed' }
        $ts.failAt = Get-Date
        return 'fail'
    } catch {
        $ts.failAt = Get-Date
        return 'fail'
    } finally {
        try { Remove-Item -LiteralPath $tmp -Force -ErrorAction SilentlyContinue } catch { }
    }
}

function Resolve-WebMode {
    # 本机网页模式（规格 v3 P）：
    #   'relay'   本机网页 9500 的 /m1web.json 报 relay=true（start_relay.bat）：本机没有后端，/api 反代到服务器网页；
    #             或者没有 /m1web.json（旧前端）、本机 9501 不通，9500/health 却通（网页反代到了别处）
    #   'local'   /m1web.json 报 relay=false，或本机 9501 有后端（start.bat；服务器本机就是这种）
    #   'unknown' 网页和后端都不通
    # 结果缓存；-Force 重新判断（watch 在 unknown 时网页恢复后会重判）
    param([switch]$Force)
    if ($script:WebMode -and $script:WebMode -ne 'unknown' -and -not $Force) { return $script:WebMode }
    $mode = 'unknown'
    $target = ''
    $name = ''
    $w = Get-Http "$ViteLocal/m1web.json" 2000
    if ($w.ok -and $null -ne $w.data -and $null -ne (Get-Prop $w.data 'm1web')) {
        $target = [string](Get-Prop $w.data 'target')
        $name = [string](Get-Prop $w.data 'name')
        if ((Get-Prop $w.data 'relay') -eq $true) { $mode = 'relay' } else { $mode = 'local' }
    } elseif ((Get-Http "$BackendLocal/health" 1500).ok) {
        $mode = 'local'
    } elseif ((Get-Http "$ViteLocal/health" 5000).ok) {
        $mode = 'relay'
    }
    $script:WebMode = $mode
    $script:WebTarget = $target
    $script:WebName = $name
    return $mode
}

function Test-HealthOk {
    # 审查 2026-11-26：/health 真是 M1 后端回的（{"status":"ok",…}）才算通。中继目标写错指到别的网站、
    # 会场 Wi-Fi 的登录页（captive portal）都可能回 HTTP 200，只看状态码会把不通当成通
    param($H)
    return ([bool]$H.ok -and $null -ne $H.data -and [string](Get-Prop $H.data 'status') -eq 'ok')
}

function Get-ServerAuthority {
    # 服务器地址（BackendConfig.ServerUrl）的 host[:port]，小写；与 vite-m1web.js 的 target（URL.host）同格式
    try { return ([Uri](Get-ServerUrl)).Authority.ToLower() } catch { return '' }
}

function Get-ServerWebName {
    # 服务器网页（BackendConfig.ServerUrl）/m1web.json 的 name（服务器主机名）；读不到（没外网、家里路由器不支持 NAT 回环）返回空串。
    # 每个进程只问一次
    if ($null -ne $script:ServerName) { return $script:ServerName }
    $script:ServerName = ''
    $w = Get-Http ((Get-ServerUrl).TrimEnd('/') + '/m1web.json') 4000
    if ($w.ok -and $null -ne $w.data -and $null -ne (Get-Prop $w.data 'm1web')) { $script:ServerName = [string](Get-Prop $w.data 'name') }
    return $script:ServerName
}

function Get-UpstreamMismatch {
    # 审查 2026-11-26：本机网页 9500 背后的后端，是不是服务器（BackendConfig.ServerUrl）上的那个后端。
    # 头显只经 USB 连本机网页，本机网页必须中继到服务器，或者本机就是服务器；否则采集数据写到别的后端。
    # 返回 '' = 同一个或判断不了；否则返回原因
    $mode = Resolve-WebMode
    $def = Get-ServerAuthority
    if ($mode -eq 'relay') {
        if ($script:WebTarget -and $def -and ($script:WebTarget.ToLower() -ne $def)) {
            return ('本机网页中继到 {0}，而服务器地址（BackendConfig.ServerUrl）是 {1}' -f $script:WebTarget, $def)
        }
        return ''
    }
    if ($mode -eq 'local' -and $script:WebName) {
        $sn = Get-ServerWebName
        if ($sn -and ($sn -ne $script:WebName)) {
            return ('本机后端在 {0} 上，而服务器地址（BackendConfig.ServerUrl）{1} 是 {2}' -f $script:WebName, $def, $sn)
        }
    }
    return ''
}

function Get-RunState {
    # 后端 /api/stimlib/playback（经本机网页，只读接口不需要登录）；读不到返回 $null
    $pb = Get-Http "$ViteLocal/api/stimlib/playback" 3000
    if ($pb.ok -and $null -ne $pb.data) { return $pb.data }
    return $null
}

function Test-RunActive {
    # 后端正在跑实验（mode=sequence）。读不到后端时返回 $false（判断不了，不拦）
    param($Pb)
    return ($null -ne $Pb -and [string](Get-Prop $Pb 'mode') -eq 'sequence')
}

function Format-RunText {
    # 审查 2026-11-26：带上受试者，提示里说清是哪一场挡着（中继模式下可能是别的电脑上在跑的那场）
    param($Pb)
    $run = Get-Prop $Pb 'run'
    return ('受试者 {0} 会话 {1} phase={2} 试次 {3}/{4}' -f (Get-Prop $run 'subject_id'), (Get-Prop $run 'session_id'), (Get-Prop $Pb 'phase'), (Get-Prop $run 'index'), (Get-Prop $run 'total'))
}

function Test-AdbServerRunning {
    # 本机 adb 服务进程在不在（不拉起它；单独成函数便于测试替换）
    return [bool](Get-Process -Name adb -ErrorAction SilentlyContinue)
}

function Get-BuildRunBlock {
    # 审查 2026-11-26：build 的「实验运行中」检查。打包结束时 Unity 会重启 adb 服务，断掉的只是本机 adb 上的 USB 隧道；
    # 后端（中继模式下是服务器）在跑的那场如果用的是别的电脑 / 别的连接方式的头显，打包不影响它，不必拦。
    # 所以只在本机 adb 连着设备时拒绝（这场的头显就是本机连着的那台时必然如此；连着的是别的设备也拒绝，宁可多拦）。
    # 判断不了（adb 服务在跑但找不到 adb.exe / adb devices 失败）时按「会影响」处理。
    # 返回 @{ block = 是否拒绝; msg = 说明（不拒绝但实验在跑时也有一句提示；没在跑实验时为空）}
    param($Pb)
    if (-not (Test-RunActive $Pb)) { return @{ block = $false; msg = '' } }
    $run = '后端正在运行实验（' + (Format-RunText $Pb) + '）'
    if (-not (Test-AdbServerRunning)) {
        return @{ block = $false; msg = ($run + '，但本机 adb 服务没在运行（本机没有 USB 隧道），打包不影响这场实验：继续') }
    }
    if (-not $script:Adb) {
        return @{ block = $true; msg = ($run + '，本机 adb 服务在运行但找不到 adb.exe，判断不了它是否连着这场实验的头显') }
    }
    $r = Invoke-Adb -AdbArgs @('devices') -NoSerial -TimeoutMs 15000
    if ($r.TimedOut -or [int]$r.Code -ne 0) {
        return @{ block = $true; msg = ($run + '，本机 adb devices 失败（' + [string]$r.Text + '），判断不了它是否连着这场实验的头显') }
    }
    $devs = @()
    foreach ($line in ([string]$r.Out -split "`r?`n")) {
        $m = [regex]::Match($line, '^(\S+)\s+(device|unauthorized|offline|authorizing|connecting|recovery|sideload|bootloader|no permissions)\b')
        if ($m.Success) { $devs += ('{0}({1})' -f $m.Groups[1].Value, $m.Groups[2].Value) }
    }
    if ($devs.Count -gt 0) {
        return @{ block = $true; msg = ($run + '，本机 adb 连着设备 ' + ($devs -join ', ') + '：打包结束时 Unity 会重启 adb 服务，USB 隧道中断') }
    }
    return @{ block = $false; msg = ($run + '，但本机 adb 没连任何设备（这场的头显不经本机 USB），打包不影响它：继续') }
}

function Get-ApiBase {
    # 需要登录的请求（preflight 的完整结果、登录本身）发到哪：中继模式经本机网页 9500（没有本机令牌，靠 M1_USER / M1_PASSWORD）；
    # 否则直连本机后端 9501（带本机令牌，令牌不出本机）
    if ((Resolve-WebMode) -eq 'relay') { return $ViteLocal }
    return $BackendLocal
}

function Get-WebModeText {
    # doctor / watch / status 打印的一行网页模式说明
    switch ($script:WebMode) {
        'relay' {
            $t = $script:WebTarget
            if (-not $t) { $t = '（目标未知：旧前端没有 /m1web.json）' }
            return ('中继模式：本机只跑网页，{0} 的 /api 反代到 {1}（start_relay.bat），本机没有后端' -f $ViteLocal, $t)
        }
        'local' { return ('本机后端模式：网页 {0} 反代到本机后端 {1}（start.bat）' -f $ViteLocal, $BackendLocal) }
        default { return ('判断不了：本机网页 {0} 和后端 {1} 都不通（先运行 start.bat 或 start_relay.bat）' -f $ViteLocal, $BackendLocal) }
    }
}

function Get-Http {
    param([string]$Url, [int]$TimeoutMs = 3000)
    return (Invoke-Http -Url $Url -Method 'GET' -TimeoutMs $TimeoutMs)
}

function Invoke-Http {
    # GET / POST（JSON body）。发往本机后端（$BackendLocal）的请求带 X-Local-Token；
    # 读不到令牌又遇到 401 时，退回 M1_USER / M1_PASSWORD 登录一次再试
    param([string]$Url, [string]$Method = 'GET', $Body = $null, [int]$TimeoutMs = 3000)
    $res = [ordered]@{ ok = $false; status = 0; data = $null; error = ''; body = '' }
    $bytes = $null
    if ($null -ne $Body) { $bytes = [System.Text.Encoding]::UTF8.GetBytes((ConvertTo-Json -InputObject $Body -Compress -Depth 6)) }
    for ($attempt = 0; $attempt -lt 2; $attempt++) {
        try {
            $req = [System.Net.HttpWebRequest]::Create($Url)
            $req.Method = $Method
            $req.Timeout = $TimeoutMs
            $req.ReadWriteTimeout = $TimeoutMs
            $req.Proxy = $null
            $req.CookieContainer = $script:Cookies
            if ($Url.StartsWith($BackendLocal + '/')) {
                $tok = Get-LocalToken
                if ($tok) {
                    $req.Headers.Add('X-Local-Token', $tok)
                    # 审查 2026-11-26：HttpWebRequest 跟随重定向时会把自定义请求头一起带过去；令牌只发给本机后端，不跟重定向
                    $req.AllowAutoRedirect = $false
                }
            }
            if ($null -ne $bytes) {
                $req.ContentType = 'application/json'
                $req.ContentLength = $bytes.Length
                $rs = $req.GetRequestStream()
                $rs.Write($bytes, 0, $bytes.Length)
                $rs.Close()
            }
            $resp = $req.GetResponse()
            $res.status = [int]$resp.StatusCode
            $sr = New-Object System.IO.StreamReader($resp.GetResponseStream(), [System.Text.Encoding]::UTF8)
            $res.body = $sr.ReadToEnd()
            $sr.Close()
            $resp.Close()
            $res.ok = $true
            $res.error = ''
            try { $res.data = $res.body | ConvertFrom-Json } catch { $res.data = $null; $res.error = 'JSON 解析失败' }
            break
        } catch {
            # .NET 方法抛的异常在 PowerShell 里包了一层 MethodInvocationException，拆到 WebException
            $ex = $_.Exception
            while ($ex -and -not ($ex -is [System.Net.WebException]) -and $ex.InnerException) { $ex = $ex.InnerException }
            $res.error = $ex.Message
            if (-not ($ex -is [System.Net.WebException])) { break }
            if ($ex.Response) {
                $res.status = [int]$ex.Response.StatusCode
                try {
                    $sr = New-Object System.IO.StreamReader($ex.Response.GetResponseStream(), [System.Text.Encoding]::UTF8)
                    $res.body = $sr.ReadToEnd()
                    $sr.Close()
                } catch { }
                $ex.Response.Close()
                # 错误响应也解析一下 JSON（{ok:false, error:"…"} / {detail:"…"}），调用方好打印原因
                if ($res.body) { try { $res.data = $res.body | ConvertFrom-Json } catch { $res.data = $null } }
            }
            if ($res.status -eq 401 -and $attempt -eq 0 -and (Connect-Backend)) { continue }
            break
        }
    }
    return [pscustomobject]$res
}

function Get-HttpErrDetail {
    # 后端错误响应里的原因：_stimlib_call 的 {error} 或 FastAPI 的 {detail}
    param($H)
    if ($null -eq $H -or $null -eq $H.data) { return '' }
    $e = Get-Prop $H.data 'error'
    if (-not $e) { $e = Get-Prop $H.data 'detail' }
    if ($null -eq $e) { return '' }
    if ($e -is [string]) { return $e }
    return (Format-Val $e)
}

function Get-HttpFailText {
    param($H, [string]$What)
    if ($H.status -eq 401) {
        if ($script:WebMode -eq 'relay') { return ('{0} 需要登录：中继模式下本机没有后端令牌（令牌只在服务器上），请设置环境变量 M1_USER / M1_PASSWORD（服务器网页的登录账号）' -f $What) }
        if (Get-LocalToken) { return ('{0} 需要登录：带了本机令牌仍被拒（后端是旧版、不认 X-Local-Token？），请设置环境变量 M1_USER / M1_PASSWORD' -f $What) }
        return ('{0} 需要登录：后端开启了 conf.ini [auth]，又读不到本机令牌 {1}（旧后端或后端没起），请设置环境变量 M1_USER / M1_PASSWORD' -f $What, $LocalTokenFile)
    }
    if ($H.ok -and $H.error) { return ('{0} 返回的内容解析失败：{1}' -f $What, $H.error) }
    if ($H.status -gt 0) {
        $d = Get-HttpErrDetail $H
        if ($d) { return ('{0} 返回 HTTP {1}：{2}' -f $What, $H.status, $d) }
        return ('{0} 返回 HTTP {1}' -f $What, $H.status)
    }
    return ('{0} 不通：{1}' -f $What, $H.error)
}

# ── 解析 dumpsys ──────────────────────────────────────────────────────
function ConvertFrom-Battery {
    param([string]$T)
    $o = [ordered]@{ level = $null; ac = $false; usb = $false; status = 0; temp = $null }
    $m = [regex]::Match($T, '(?m)^\s*level:\s*(\d+)'); if ($m.Success) { $o.level = [int]$m.Groups[1].Value }
    if ($T -match '(?m)^\s*AC powered:\s*true') { $o.ac = $true }
    if ($T -match '(?m)^\s*USB powered:\s*true') { $o.usb = $true }
    $m = [regex]::Match($T, '(?m)^\s*status:\s*(\d+)'); if ($m.Success) { $o.status = [int]$m.Groups[1].Value }
    $m = [regex]::Match($T, '(?m)^\s*temperature:\s*(\d+)'); if ($m.Success) { $o.temp = [int]$m.Groups[1].Value / 10.0 }
    return [pscustomobject]$o
}

function Format-Battery {
    param($B)
    if ($null -eq $B -or $null -eq $B.level) { return '未知' }
    $st = switch ($B.status) { 2 { '充电中' } 3 { '放电' } 4 { '未充电' } 5 { '已充满' } default { '状态未知' } }
    $src = @()
    if ($B.ac) { $src += 'AC' }
    if ($B.usb) { $src += 'USB' }
    $s = '{0}%  {1}' -f $B.level, $st
    if ($src.Count -gt 0) { $s += ('（{0} 供电）' -f ($src -join '+')) }
    if ($null -ne $B.temp) { $s += ('  电池 {0:N1}°C' -f $B.temp) }
    return $s
}

function Test-BatteryCharging {
    # 只认 dumpsys 的 status 2（充电中）/ 5（已充满）：插着线但 status 3/4 时，电量仍在往下掉（约定 2.3「正在充电」）
    param($B)
    return ($B.status -eq 2 -or $B.status -eq 5)
}

function Test-BatteryPluggedNotCharging {
    # 插着电源却没在充：status 3（放电）一律算；status 4（未充电）在 ≥95% 时多半是满电保护，不算。
    # 典型情况是电脑 USB-C 口供电不够，头显负载下照样耗电
    param($B)
    if (-not ($B.ac -or $B.usb)) { return $false }
    if ($B.status -eq 3) { return $true }
    return ($B.status -eq 4 -and $null -ne $B.level -and $B.level -lt 95)
}

function Get-PermState {
    # dumpsys package 里某权限的状态：'true' / 'false' / ''（App 没声明）
    param([string]$Dump, [string]$Perm)
    $m = [regex]::Match($Dump, [regex]::Escape($Perm) + ':\s*granted=(true|false)')
    if ($m.Success) { return $m.Groups[1].Value }
    return ''
}

function Get-InstalledVersion {
    param([string]$Dump)
    $o = [ordered]@{ name = ''; code = 0; updated = '' }
    $m = [regex]::Match($Dump, 'versionName=(\S+)'); if ($m.Success) { $o.name = $m.Groups[1].Value }
    $m = [regex]::Match($Dump, 'versionCode=(\d+)'); if ($m.Success) { $o.code = [int64]$m.Groups[1].Value }
    $m = [regex]::Match($Dump, 'lastUpdateTime=([^\r\n]+)'); if ($m.Success) { $o.updated = $m.Groups[1].Value.Trim() }
    return [pscustomobject]$o
}

function Find-Aapt {
    $cands = @()
    if ($script:Adb) {
        $sdk = Split-Path -Parent (Split-Path -Parent $script:Adb)
        $bt = Join-Path $sdk 'build-tools'
        if (Test-Path $bt) {
            foreach ($d in @(Get-ChildItem $bt -Directory | Sort-Object -Property @{ Expression = { ConvertTo-VersionKey $_.Name } } -Descending)) {
                $cands += (Join-Path $d.FullName 'aapt.exe')
            }
        }
    }
    foreach ($d in (Get-UnityEditorDirs)) {
        $bt = [IO.Path]::Combine($d.FullName, 'Editor', 'Data', 'PlaybackEngines', 'AndroidPlayer', 'SDK', 'build-tools')
        if (Test-Path $bt) {
            foreach ($b in @(Get-ChildItem $bt -Directory)) { $cands += (Join-Path $b.FullName 'aapt.exe') }
        }
    }
    foreach ($c in $cands) { if (Test-Path $c) { return $c } }
    return $null
}

function Get-ApkInfo {
    param([string]$Path)
    $a = Find-Aapt
    if (-not $a) { return $null }
    $r = Invoke-Exe -File $a -ArgList @('dump', 'badging', $Path) -TimeoutMs 30000
    $n = [regex]::Match($r.Out, "package: name='([^']+)'")
    if (-not $n.Success) { return $null }
    $c = [regex]::Match($r.Out, "versionCode='(\d+)'")
    $v = [regex]::Match($r.Out, "versionName='([^']*)'")
    $code = 0
    if ($c.Success) { $code = [int64]$c.Groups[1].Value }
    $name = ''
    if ($v.Success) { $name = $v.Groups[1].Value }
    return [pscustomobject]@{ Package = $n.Groups[1].Value; VersionCode = $code; VersionName = $name }
}

# ── 电脑（本机）电源与重启 ───────────────────────────────────────────
function Get-PowerIndex {
    # powercfg /q 当前电源方案的一项设置 → {ac, dc}（数值）；设置被隐藏 / 不存在（台式机没有合盖）时返回 $null。
    # 输出的文字随系统语言变化，只认行尾的 0x 值：最后两个依次是「交流（接电源）」「直流（电池）」
    param([string]$Sub, [string]$Setting)
    $r = Invoke-Exe -File 'powercfg.exe' -ArgList @('/q', 'SCHEME_CURRENT', $Sub, $Setting) -TimeoutMs 8000
    $ms = [regex]::Matches($r.Out, '(?m):\s*0x([0-9a-fA-F]{8})\s*$')
    if ($ms.Count -lt 2) { return $null }
    $ac = [Convert]::ToInt64($ms[$ms.Count - 2].Groups[1].Value, 16)
    $dc = [Convert]::ToInt64($ms[$ms.Count - 1].Groups[1].Value, 16)
    return [pscustomobject]@{ ac = $ac; dc = $dc }
}

function Format-IdleSec {
    param([int64]$Sec)
    if ($Sec -le 0) { return '从不' }
    if ($Sec % 60 -eq 0) { return ('{0} 分钟' -f ($Sec / 60)) }
    return ('{0} 秒' -f $Sec)
}

function Test-HasBattery {
    try { return (@(Get-CimInstance Win32_Battery -ErrorAction Stop).Count -gt 0) } catch { return $false }
}

function Get-PendingRebootReasons {
    # Windows 待重启：组件更新（CBS）/ Windows 更新要求重启。只看这两项：PendingFileRenameOperations 装软件后常年挂着，误报太多
    $why = @()
    if (Test-Path 'HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\Component Based Servicing\RebootPending') { $why += '组件更新（CBS RebootPending）' }
    if (Test-Path 'HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\WindowsUpdate\Auto Update\RebootRequired') { $why += 'Windows 更新（RebootRequired）' }
    return $why
}

function Invoke-PcChecks {
    # 电脑睡眠 / 休眠 / 合盖 / 待重启（规格 v3 N）：只给警告。watch / up 运行时会用 SetThreadExecutionState 阻止空闲睡眠，
    # 但只开着 start.bat（后端 / 网页）时没有保护；合上笔记本盖子、Windows 更新自动重启这两种它都拦不住
    $bat = Test-HasBattery
    $sl = Get-PowerIndex 'SUB_SLEEP' 'STANDBYIDLE'
    if ($null -eq $sl) {
        Add-Check 'info' '电脑睡眠' 'powercfg 读不到当前电源方案的「在此时间后睡眠」'
    } else {
        $t = '接电源时 {0}' -f (Format-IdleSec $sl.ac)
        if ($bat) { $t += ('，用电池时 {0}' -f (Format-IdleSec $sl.dc)) }
        if ($sl.ac -gt 0) {
            Add-Check 'warn' '电脑睡眠' ($t + '无操作后睡眠：watch / up 运行时会阻止，但只开着后端时电脑一睡，后端、隧道全断 → 设置 → 系统 → 电源 → 接通电源时睡眠：从不')
        } elseif ($bat -and $sl.dc -gt 0) {
            Add-Check 'warn' '电脑睡眠' ($t + '：采集时请接电源（用电池时会按上面的时间睡眠）')
        } else {
            Add-Check 'ok' '电脑睡眠' ($t + '（不会自动睡眠）')
        }
    }
    $hi = Get-PowerIndex 'SUB_SLEEP' 'HIBERNATEIDLE'
    if ($null -ne $hi -and ($hi.ac -gt 0 -or ($bat -and $hi.dc -gt 0))) {
        $t = '接电源时 {0}' -f (Format-IdleSec $hi.ac)
        if ($bat) { $t += ('，用电池时 {0}' -f (Format-IdleSec $hi.dc)) }
        $lv = 'info'
        if ($hi.ac -gt 0) { $lv = 'warn' }
        Add-Check $lv '电脑休眠' ($t + '后休眠（Hibernate）')
    }
    if ($bat) {
        $lid = Get-PowerIndex 'SUB_BUTTONS' 'LIDACTION'
        if ($null -ne $lid) {
            $names = @('不采取任何操作', '睡眠', '休眠', '关机')
            $an = '未知'; $dn = '未知'
            if ($lid.ac -ge 0 -and $lid.ac -lt $names.Count) { $an = $names[[int]$lid.ac] }
            if ($lid.dc -ge 0 -and $lid.dc -lt $names.Count) { $dn = $names[[int]$lid.dc] }
            $t = '合上盖子：接电源时{0}，用电池时{1}' -f $an, $dn
            if ($lid.ac -ne 0) { Add-Check 'warn' '电脑合盖' ($t + '。SetThreadExecutionState 拦不住合盖 → 控制面板 → 电源选项 → 选择关闭盖子的功能：接通电源时「不采取任何操作」') }
            else { Add-Check 'ok' '电脑合盖' $t }
        }
    }
    $rb = @(Get-PendingRebootReasons)
    if ($rb.Count -gt 0) {
        Add-Check 'warn' '电脑重启' ('Windows 有待重启的更新（{0}）：可能在采集中途被自动重启 → 采集前先手动重启一次，或在 Windows 更新里暂停更新' -f ($rb -join '、'))
    } else {
        Add-Check 'ok' '电脑重启' '没有待重启的 Windows 更新'
    }
}

# ── 子命令：doctor ───────────────────────────────────────────────────
function Invoke-Doctor {
    $script:CheckErr = 0
    $script:CheckWarn = 0
    $script:DoctorErrKeys = @()
    $script:DoctorNeedGrant = $false
    Show-Msg '== doctor：头显与采集链路检查 ==' 'title'

    # 电脑（不依赖设备，放最前：没连头显时也能看到）
    Invoke-PcChecks

    # adb
    if (-not $script:Adb) {
        Add-Check 'error' 'adb' '找不到 adb.exe（PATH / Unity Hub 编辑器 / %LOCALAPPDATA%\Android\Sdk 都没有）。可设环境变量 ADB_PATH。' 'adb'
        return 1
    }
    Add-Check 'ok' 'adb' ('{0}  (版本 {1})' -f $script:Adb, (Get-AdbVersion $script:Adb))
    $vers = @{}
    foreach ($c in (Get-AdbCandidates)) {
        $key = $c.ToLower()
        if (-not $vers.ContainsKey($key)) { $vers[$key] = Get-AdbVersion $c }
    }
    $distinct = @($vers.Values | Sort-Object -Unique)
    if ($distinct.Count -gt 1) {
        $desc = ($vers.Keys | ForEach-Object { '{0}={1}' -f $_, $vers[$_] }) -join '；'
        Add-Check 'warn' 'adb' ('本机有多个不同版本的 adb，交替使用会互相杀掉 adb 服务，reverse 隧道随之消失。只用一个：{0}' -f $desc)
    }
    Start-AdbServer
    $srv = Get-Process -Name adb -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($srv -and $srv.Path -and ($srv.Path.ToLower() -ne $script:Adb.ToLower())) {
        Add-Check 'warn' 'adb 服务' ('正在运行的 adb 服务来自 {0}，与本脚本用的不同；版本不一致时会被重启，隧道会丢。' -f $srv.Path)
    }

    # 设备
    if (-not (Select-Device)) {
        Add-Check 'error' '设备' '没有可用设备（见上）。' 'device'
        return 1
    }
    $sec = Invoke-ShellSections ([ordered]@{
            props   = 'getprop ro.product.model; getprop ro.build.version.release; getprop ro.build.version.sdk; getprop ro.build.display.id'
            battery = 'dumpsys battery'
            thermal = 'dumpsys thermalservice | grep -m1 Thermal.Status'
            power   = 'dumpsys power | grep -m1 mWakefulness='
            path    = "pm path $Pkg"
            pkg     = "dumpsys package $Pkg"
            wifi    = 'cmd wifi status 2>&1 | head -6'
            ip      = 'ip -4 addr show wlan0'
            pid     = "pidof $Pkg"
            df      = 'df -h /sdcard | tail -1'
        })
    $props = @(([string]$sec['props']) -split "`n" | ForEach-Object { $_.Trim() })
    while ($props.Count -lt 4) { $props += '' }
    Add-Check 'ok' '设备' ('{0}  {1}  Android {2} (SDK {3})  {4}' -f $script:Serial, $props[0], $props[1], $props[2], $props[3])

    # 电量与温度
    $bat = ConvertFrom-Battery ([string]$sec['battery'])
    $lvl = 'ok'
    $note = ''
    if ($null -ne $bat.level -and $bat.level -lt 30 -and -not (Test-BatteryCharging $bat)) { $lvl = 'warn'; $note = '  电量低于 30% 且没在充电，一场 20–30 分钟可能撑不住' }
    if (Test-BatteryPluggedNotCharging $bat) { $lvl = 'warn'; $note += '  插着电源但没在充电（电脑 USB 口供电不够？换原装充电器或满电再开始）' }
    if ($null -ne $bat.temp -and $bat.temp -ge 40) { $lvl = 'warn'; $note += '  电池温度偏高' }
    Add-Check $lvl '电量' ((Format-Battery $bat) + $note)
    $tm = [regex]::Match([string]$sec['thermal'], 'Thermal Status:\s*(\d+)')
    if ($tm.Success) {
        $ts = [int]$tm.Groups[1].Value
        $names = @('正常', '轻微', '中等', '严重', '危急', '紧急', '即将关机')
        $tn = '未知'
        if ($ts -ge 0 -and $ts -lt $names.Count) { $tn = $names[$ts] }
        if ($ts -ge 2) { Add-Check 'warn' '温度' ('系统热状态 {0}（{1}），可能降频掉帧' -f $ts, $tn) } else { Add-Check 'ok' '温度' ('系统热状态 {0}（{1}）' -f $ts, $tn) }
    }
    $pw = [string]$sec['power']
    if ($pw -match 'Awake') { Add-Check 'ok' '电源' '屏幕唤醒（Awake）' }
    else { Add-Check 'info' '电源' ('{0}：没戴时会休眠，且 Horizon OS 会拦下 App 启动（Guardian 提示）。戴上头显，或调试时先 prox off' -f $pw.Trim()) }
    $pxw = Get-ProxWarnText
    if ($pxw) { Add-Check 'warn' '距离传感器' $pxw }
    $df = ([string]$sec['df']).Trim()
    if ($df) { Add-Check 'info' '存储' $df }

    # App 与权限
    $dump = [string]$sec['pkg']
    if (([string]$sec['path']) -notmatch 'package:') {
        Add-Check 'error' 'App' ('未安装 {0} → 先 build 再 install' -f $Pkg) 'app'
    } else {
        $iv = Get-InstalledVersion $dump
        Add-Check 'ok' 'App' ('{0}  versionName={1}  versionCode={2}  更新于 {3}' -f $Pkg, $iv.name, $iv.code, $iv.updated)
        if (Test-Path $DefaultApk) {
            $ai = Get-ApkInfo $DefaultApk
            $mt = (Get-Item $DefaultApk).LastWriteTime.ToString('yyyy-MM-dd HH:mm')
            if ($ai) {
                if ($ai.VersionCode -gt $iv.code) { Add-Check 'warn' 'App' ('本地 APK 更新（{0}，versionCode {1}，{2}）→ 运行 install' -f $ai.VersionName, $ai.VersionCode, $mt) }
                else { Add-Check 'info' 'App' ('本地 APK {0}（versionCode {1}，{2}）与头显上的相同或更旧' -f $ai.VersionName, $ai.VersionCode, $mt) }
            } else {
                Add-Check 'info' 'App' ('本地 APK：{0}（{1}）' -f $DefaultApk, $mt)
            }
        }
        $pf = Get-PermState $dump $PermFace
        if ($pf -eq 'true') { Add-Check 'ok' '权限' 'FACE_TRACKING 已授予' }
        elseif ($pf -eq 'false') { Add-Check 'error' '权限' 'FACE_TRACKING 未授予 → quest.ps1 grant' 'ft_perm'; $script:DoctorNeedGrant = $true }
        else { Add-Check 'error' '权限' 'App 没有声明 FACE_TRACKING（Manifest 有问题）' 'ft_perm' }
        $pe = Get-PermState $dump $PermEye
        if ($pe -eq 'true') { Add-Check 'ok' '权限' 'EYE_TRACKING 已授予' }
        elseif ($pe -eq 'false') { Add-Check 'warn' '权限' 'EYE_TRACKING 未授予 → quest.ps1 grant（没有它就没有注视数据）'; $script:DoctorNeedGrant = $true }
        else { Add-Check 'warn' '权限' 'App 没有声明 EYE_TRACKING：这是旧版 APK，装上新版后才有（约定 1.3）' }
        if ((Get-PermState $dump $PermAudio) -eq 'true') {
            Add-Check 'info' '权限' ('RECORD_AUDIO 已授予。新版 App 只请求视觉面部追踪，音频来源的帧会被标成 ft_src=2 不计覆盖率；想彻底排除可 adb shell pm revoke {0} {1}' -f $Pkg, $PermAudio)
        }
        $ap = ([string]$sec['pid']).Trim()
        if ($ap) { Add-Check 'info' 'App 进程' ('运行中 pid {0}' -f $ap) } else { Add-Check 'info' 'App 进程' '未运行' }
    }

    # Wi-Fi：2026-11-26 起不再是数据通路（App 只走 USB），只作信息
    $wifi = [string]$sec['wifi']
    $headsetIp = ''
    $ipm = [regex]::Match([string]$sec['ip'], 'inet\s+(\d+\.\d+\.\d+\.\d+)')
    if ($ipm.Success) { $headsetIp = $ipm.Groups[1].Value }
    $ssid = [regex]::Match($wifi, 'SSID: "([^"]*)"')
    if ($ssid.Success) {
        $rssi = [regex]::Match($wifi, 'RSSI: (-?\d+)')
        $freq = [regex]::Match($wifi, 'Frequency: (\d+)MHz')
        $t = '已连接 {0}  IP {1}' -f $ssid.Groups[1].Value, $headsetIp
        if ($rssi.Success) { $t += ('  信号 {0} dBm' -f $rssi.Groups[1].Value) }
        if ($freq.Success) { $t += ('  {0} MHz' -f $freq.Groups[1].Value) }
        Add-Check 'info' 'Wi-Fi' ($t + '（只作参考：数据只走 USB）')
    } else {
        Add-Check 'info' 'Wi-Fi' '未连接（不影响：数据只走 USB）'
    }

    # 隧道
    $rev = Test-Reverse
    if ($rev) { Add-Check 'ok' '隧道' ('adb reverse tcp:{0} → 本机 tcp:{0}' -f $TunnelPort) }
    else { Add-Check 'warn' '隧道' ('未建立 adb reverse tcp:{0} → quest.ps1 tunnel（launch -Usb / up 会自动建）' -f $TunnelPort) }

    # 后端健康（规格 v3 P3）：一律经本机网页 9500 检查——头显所有路径都经 9500；中继模式下这一项就证明了
    # 本机网页 → 服务器网页 → 后端 整条链。本机没有 9501 不算错误
    $mode = Resolve-WebMode -Force
    if ($mode -eq 'unknown') { Add-Check 'info' '网页模式' (Get-WebModeText) } else { Add-Check 'ok' '网页模式' (Get-WebModeText) }
    $h2 = Get-Http "$ViteLocal/health" 5000
    if (Test-HealthOk $h2) {
        $via = '本机网页 → 本机后端'
        if ($mode -eq 'relay') { $via = '本机网页 → 服务器网页 {0} → 后端' -f $script:WebTarget }
        Add-Check 'ok' '后端' ('{0}/health 正常（{1}，{2}）' -f $ViteLocal, $via, (Get-Prop $h2.data 'device'))
    } elseif ($h2.ok) {
        # 审查 2026-11-26：HTTP 200 但不是后端的 {"status":"ok"}：反代目标不是 M1 服务器（写错地址 / 会场登录页）
        $b = $h2.body
        if ($b.Length -gt 80) { $b = $b.Substring(0, 80) + '…' }
        Add-Check 'error' '后端' ('{0}/health 回了 HTTP {1}，但不是 M1 后端的 {{"status":"ok"}}（{2}）：反代 / 中继目标不是 M1 服务器？' -f $ViteLocal, $h2.status, $b) 'backend'
    } else {
        $hint = '：头显所有路径都经 9500，先运行 start.bat（本机后端）或 start_relay.bat（中继到服务器）'
        if ($mode -eq 'relay') { $hint = '：中继模式下检查本机到服务器网页 {0} 的网络（start_relay.bat 启动时会先测一次）、服务器上的后端' -f $script:WebTarget }
        Add-Check 'error' '后端' ((Get-HttpFailText $h2 "$ViteLocal/health") + $hint) 'backend'
    }
    # 审查 2026-11-26：本机网页背后的后端是不是服务器（BackendConfig.ServerUrl）上的那个后端
    if ($mode -ne 'unknown') {
        $mm = Get-UpstreamMismatch
        if ($mm -and $mode -eq 'local') {
            Add-Check 'error' '后端归属' ($mm + '：这台电脑不是服务器，采集数据会写到本机（SOP §2.4 不允许）。外出采集用 start_relay.bat；确实是开发调试时 up 加 -Force') 'notserver'
        } elseif ($mm) {
            Add-Check 'warn' '后端归属' ($mm + '：可能不是服务器上的后端，采集数据会写到别处（中继到服务器的另一个地址时也会这样报）。正式采集请把 start_relay.bat 的目标设为服务器地址')
        } elseif ($mode -eq 'relay' -and $script:WebTarget) {
            Add-Check 'ok' '后端归属' ('中继目标 {0} = 服务器地址（BackendConfig.ServerUrl）' -f $script:WebTarget)
        }
    }
    if ($mode -eq 'relay') {
        Add-Check 'info' '本机后端' ('中继模式，本机没有 9501 后端和本机令牌（正常）：watch 事件只记本地日志，不写进会话；backup 只能在服务器上运行')
    } else {
        $h1 = Get-Http "$BackendLocal/health" 3000
        if ($h1.ok) {
            Add-Check 'ok' '本机后端' ('{0}/health 正常' -f $BackendLocal)
            # 本机令牌：watch 把事件写进会话、backup 子命令（开了登录时）都靠它
            if (Get-LocalToken) { Add-Check 'ok' '本机令牌' ('{0} 存在（watch 事件可写进会话 events.csv）' -f $LocalTokenFile) }
            else { Add-Check 'info' '本机令牌' ('没有 {0}：后端是旧版。watch 事件只记在本地日志；开了登录时 backup / status 要设 M1_USER / M1_PASSWORD' -f $LocalTokenFile) }
        } else {
            Add-Check 'info' '本机后端' ('{0} 不通（不算错误：头显和本脚本的检查都经 9500）。{1}' -f $BackendLocal, (Get-HttpFailText $h1 "$BackendLocal/health"))
        }
    }

    # USB 头显画面（2026-11-26）：App 把 JPEG 帧 POST 到本机网页 /m1view/frame，Vite 插件在本机 /m1view/stream 显示，
    # 中继模式下再转发到服务器网页。/m1view/status 由 Vite 自己回答（不反代）；没有它（404 / 不是 JSON）= 网页是旧版
    $mv = Get-Http "$ViteLocal/m1view/status" 3000
    if ($mv.ok -and $null -ne (Get-Prop $mv.data 'has_frame')) {
        $t = '{0}/m1view/status 正常' -f $ViteLocal
        foreach ($k in @('has_frame', 'age_ms', 'viewers', 'want', 'relay')) {
            $v = Get-Prop $mv.data $k
            if ($null -ne $v -and "$v" -ne '') { $t += ('  {0}={1}' -f $k, (Format-Val $v)) }
        }
        Add-Check 'ok' '头显画面' $t
    } elseif ($mv.status -eq 0) {
        Add-Check 'info' '头显画面' ('{0}/m1view/status 未测：本机网页不通（见上）' -f $ViteLocal)
    } else {
        $why = 'HTTP {0}' -f $mv.status
        if ($mv.ok) { $why += '，不是 m1view 的 JSON' }
        Add-Check 'warn' '头显画面' ('{0}/m1view/status 没有（{1}）：本机网页早于 USB 头显画面中继，看不到头显画面。拉取新代码后重启 start.bat / start_relay.bat' -f $ViteLocal, $why)
    }

    # 头显侧到后端：2026-11-26 起只有 USB 一条路（Wi-Fi / 局域网 / 公网直连已删除），必须通
    if ($rev) {
        $probe = Test-DeviceHttp -Targets @(@{ Label = 'usb'; Addr = '127.0.0.1'; Port = $TunnelPort }) -WaitSec 2
        $resp = [string]$probe['usb']
        $name = 'usb http://127.0.0.1:{0}' -f $TunnelPort
        if ($resp -match '\s200\s') { Add-Check 'ok' '头显→后端' ('{0} 通' -f $name) }
        else {
            $why = $resp
            if (-not $why) { $why = '无响应' }
            Add-Check 'error' '头显→后端' ('{0} 不通（{1}）：头显没有别的路到后端，先修好本机网页 / 隧道' -f $name, $why) 'reach'
        }
    } else {
        Add-Check 'error' '头显→后端' 'USB 隧道还没建，头显没有路到后端（Wi-Fi 已不是数据通路）→ quest.ps1 tunnel，或直接 up（它会自动建）' 'reach'
    }

    # 头显 App 的回报（经本机网页 → 后端；只读接口不需要登录）
    $hs = Get-Http "$ViteLocal/api/stimlib/playback/headset" 5000
    if ($hs.ok) {
        $age = Get-Prop $hs.data 'age_s'
        if ($null -eq $age) { Add-Check 'info' '头显回报' '后端还没收到过 App 的状态回报' }
        else {
            $t = '{0} 秒前' -f $age
            foreach ($k in @('app_version', 'instance_id', 'transport', 'conn_mode', 'backend_url', 'ft_src', 'fea_hz', 'battery', 'user_present')) {
                $v = Get-Prop $hs.data $k
                if ($null -ne $v -and "$v" -ne '') { $t += ('  {0}={1}' -f $k, (Format-Val $v)) }
            }
            if ([double]$age -lt 3) { Add-Check 'ok' '头显回报' $t } else { Add-Check 'info' '头显回报' $t }
        }
    } elseif ($h2.ok) {
        Add-Check 'warn' '头显回报' (Get-HttpFailText $hs '/api/stimlib/playback/headset')
    }

    Write-Host ''
    if ($script:CheckErr -gt 0) {
        Show-Msg ('结论：{0} 个错误，{1} 个警告。' -f $script:CheckErr, $script:CheckWarn) 'error'
        return 1
    }
    Show-Msg ('结论：没有错误，{0} 个警告。' -f $script:CheckWarn) 'ok'
    return 0
}

# ── 子命令：build ────────────────────────────────────────────────────
function Find-Unity {
    if ($env:UNITY_EXE -and (Test-Path $env:UNITY_EXE)) { return $env:UNITY_EXE }
    foreach ($d in (Get-UnityEditorDirs)) {
        $p = [IO.Path]::Combine($d.FullName, 'Editor', 'Unity.exe')
        if (Test-Path $p) { return $p }
    }
    return $null
}

function Get-UnityHoldingProject {
    # Unity 是否已打开本工程：进程命令行含 -projectPath，或 Temp\UnityLockfile 被占用
    $norm = $ProjectDir.TrimEnd('\').Replace('/', '\').ToLower()
    $pat = [regex]::Escape($norm) + '\\?("|\s|$)'
    foreach ($p in @(Get-CimInstance Win32_Process -Filter "Name='Unity.exe'" -ErrorAction SilentlyContinue)) {
        $cl = ([string]$p.CommandLine).Replace('/', '\').ToLower()
        if ($cl -match $pat) { return ('Unity.exe pid {0}' -f $p.ProcessId) }
    }
    $lock = [IO.Path]::Combine($ProjectDir, 'Temp', 'UnityLockfile')
    if (Test-Path $lock) {
        try {
            $fs = [IO.File]::Open($lock, 'Open', 'ReadWrite', 'None')
            $fs.Close()
        } catch {
            return ('Temp\UnityLockfile 被占用')
        }
    }
    return ''
}

function Get-FileTail {
    # 读正在被写的日志的最后几行（共享读，不和 Unity 抢锁）
    param([string]$Path, [int]$Lines = 1)
    if (-not (Test-Path $Path)) { return @() }
    try {
        $fs = New-Object System.IO.FileStream($Path, 'Open', 'Read', 'ReadWrite')
        $len = $fs.Length
        $take = [math]::Min($len, 65536)
        [void]$fs.Seek($len - $take, 'Begin')
        $buf = New-Object byte[] $take
        $n = $fs.Read($buf, 0, $take)
        $fs.Close()
        $text = [System.Text.Encoding]::UTF8.GetString($buf, 0, $n)
        $all = @($text -split "`r?`n" | Where-Object { $_.Trim() -ne '' })
        if ($all.Count -le $Lines) { return $all }
        return $all[($all.Count - $Lines)..($all.Count - 1)]
    } catch { return @() }
}

function Save-ApkArchive {
    # 构建成功后存一份 APK：Builds\archive\m1collect_<versionName>.apk，旁边写 m1collect_<versionName>.sha256
    # （sha256sum 格式「<hex>  <文件名>」）。事后按会话 meta.json 的 app_version 找回当时装在头显上的那个 APK。
    # 拿不到 versionName（找不到 aapt）时用 APK 的修改时间 build<yyyyMMddHHmm> 代替。返回存档路径，失败返回空串
    param([string]$Path, $Info)
    try {
        $ver = ''
        if ($null -ne $Info -and $Info.VersionName) { $ver = [string]$Info.VersionName }
        if (-not $ver) { $ver = 'build' + (Get-Item -LiteralPath $Path).LastWriteTime.ToString('yyyyMMddHHmm') }
        $ver = $ver -replace '[^\w\.\-]', '_'
        if (-not (Test-Path $ArchiveDir)) { [void](New-Item -ItemType Directory -Force -Path $ArchiveDir) }
        $hash = (Get-FileHash -Algorithm SHA256 -LiteralPath $Path).Hash.ToLower()
        $base = 'm1collect_{0}' -f $ver
        $dst = Join-Path $ArchiveDir ($base + '.apk')
        if (Test-Path -LiteralPath $dst) {
            $old = (Get-FileHash -Algorithm SHA256 -LiteralPath $dst).Hash.ToLower()
            if ($old -ne $hash) {
                # 同一 versionName 却是不同的包（versionName 精确到分钟，一分钟内打了两次）：不覆盖旧存档
                $base = 'm1collect_{0}_{1}' -f $ver, (Get-Date).ToString('HHmmss')
                $dst = Join-Path $ArchiveDir ($base + '.apk')
            }
        }
        Copy-Item -LiteralPath $Path -Destination $dst -Force
        $line = '{0}  {1}' -f $hash, ($base + '.apk')
        [IO.File]::WriteAllText((Join-Path $ArchiveDir ($base + '.sha256')), ($line + "`n"), (New-Object Text.UTF8Encoding $false))
        Show-Msg ('  已存档：{0}  sha256 {1}' -f $dst, $hash) 'dim'
        return $dst
    } catch {
        Show-Msg ('  APK 存档失败（不影响本次构建）：{0}' -f $_.Exception.Message) 'warn'
        return ''
    }
}

function Invoke-Build {
    Show-Msg '== build：Unity batchmode 构建 APK ==' 'title'
    $m1 = [IO.Path]::Combine($ProjectDir, 'Assets', 'Editor', 'M1Build.cs')
    if (-not (Test-Path $m1)) {
        Show-Msg ('找不到 {0}：Unity 侧的 M1Build.BuildAndroid（约定 1.1）还没加。' -f $m1) 'error'
        return 1
    }
    $unity = Find-Unity
    if (-not $unity) {
        Show-Msg ('找不到 Unity.exe（{0}\<版本>\Editor\Unity.exe），可设环境变量 UNITY_EXE。' -f $UnityHubEditor) 'error'
        return 1
    }
    $pv = Get-ProjectUnityVersion
    if ($pv -and ($unity -notmatch [regex]::Escape("\$pv\"))) {
        if (-not $Force) {
            Show-Msg ('工程版本是 {0}，但找到的编辑器是 {1}；用别的版本打开会升级工程。装对应版本，或加 -Force。' -f $pv, $unity) 'error'
            return 1
        }
        Show-Msg ('警告：编辑器版本与工程（{0}）不一致，-Force 继续。' -f $pv) 'warn'
    }
    $holder = Get-UnityHoldingProject
    if ($holder) {
        Show-Msg ('Unity 已经打开了本工程（{0}），batchmode 无法再打开同一工程。先关掉编辑器，或在编辑器里用菜单 M1/Build Android APK。' -f $holder) 'error'
        return 1
    }
    # 审查 2026-11-26：打包前确认 APK 里的后端地址。2026-11-26 起 App 只走 USB、从不 failover：
    #   BackendConfig.DefaultBaseUrl 必须是 http://127.0.0.1:9500（adb reverse 到本机网页）；
    #   BackendConfig.ServerUrl 是本机网页必须中继到的服务器，必须和后端 config.PUBLIC_BASE_URL（及本机环境变量 PUBLIC_BASE_URL）一致，
    #   且不能是本机 / 局域网地址
    $badAddr = @()
    $defUrl = Get-BackendConfigConst 'DefaultBaseUrl'
    if (-not $defUrl) { $badAddr += 'BackendConfig.cs 里读不到 DefaultBaseUrl' }
    elseif ($defUrl.TrimEnd('/') -ne $AppUsbUrl) {
        $badAddr += ('BackendConfig.DefaultBaseUrl={0}，必须是 {1}（2026-11-26 起 App 只经 USB 隧道连本机网页）' -f $defUrl, $AppUsbUrl)
    }
    $srvUrl = Get-BackendConfigConst 'ServerUrl'
    if (-not $srvUrl) {
        $badAddr += 'BackendConfig.cs 里读不到 ServerUrl（旧版 BackendConfig？应有 public const string ServerUrl = "http://nas.makurochan.com:9500";）'
    } else {
        $su = $null
        try { $su = [Uri]$srvUrl } catch { $su = $null }
        if ($null -eq $su) { $badAddr += ('BackendConfig.ServerUrl 不是合法地址：{0}' -f $srvUrl) }
        elseif ($su.IsLoopback -or $su.Host -match '^(10\.|192\.168\.|172\.(1[6-9]|2\d|3[01])\.|169\.254\.|localhost$)') {
            $badAddr += ('BackendConfig.ServerUrl 是本机 / 局域网地址 {0}：外出采集时笔记本的中继到不了它' -f $srvUrl)
        }
        $pubs = @()
        try {
            $cm = [regex]::Match([IO.File]::ReadAllText([IO.Path]::Combine($RepoRoot, 'CoreCode', 'backend', 'src', 'config.py')), 'PUBLIC_BASE_URL\s*=\s*os\.getenv\(\s*"PUBLIC_BASE_URL"\s*,\s*"([^"]+)"')
            if ($cm.Success) { $pubs += $cm.Groups[1].Value }
        } catch { }
        if ($env:PUBLIC_BASE_URL) { $pubs += $env:PUBLIC_BASE_URL }
        foreach ($pu in $pubs) {
            if ($pu.TrimEnd('/') -ne $srvUrl.TrimEnd('/')) { $badAddr += ('BackendConfig.ServerUrl={0} 与后端 PUBLIC_BASE_URL={1} 不一致' -f $srvUrl, $pu) }
        }
    }
    # 场景 / 预制体里序列化的后端地址字段：新 App 在真机上一律忽略（BackendConfig.Resolve），旧代码会直接用它，这里提示一下
    $sceneUrls = @()
    try {
        $assets = [IO.Path]::Combine($ProjectDir, 'Assets')
        foreach ($f in @(Get-ChildItem -Path $assets -Recurse -File -Include '*.unity', '*.prefab' -ErrorAction SilentlyContinue)) {
            foreach ($mt in @(Select-String -LiteralPath $f.FullName -Pattern '^\s*(backendUrl|backendBaseUrl|backendBase)\s*:\s*(\S+)' -ErrorAction SilentlyContinue)) {
                $sceneUrls += ('{0}:{1} {2}' -f $f.Name, $mt.LineNumber, $mt.Line.Trim())
            }
        }
    } catch { }
    foreach ($s in $sceneUrls) { Show-Msg ('  注意：场景里填了后端地址（真机上会被忽略，改用 BackendConfig）：{0}' -f $s) 'warn' }
    if ($badAddr.Count -gt 0) {
        foreach ($b in $badAddr) { Show-Msg ('  ' + $b) 'error' }
        if (-not $Force) {
            Show-Msg '后端地址不对，拒绝打包（打出来的 APK 不走 USB，或认错服务器、数据送到别处）。改 Assets\Scripts\BackendConfig.cs 或 config.py，确有需要加 -Force。' 'error'
            return 1
        }
        Show-Msg '-Force：照样打包。' 'warn'
    }
    # 审查 2026-11-26：Unity batchmode 结束时会重启 adb 服务，所有 adb reverse 消失（README「注意」）。
    # 实验运行中只在本机 adb 连着设备（会断掉本机的 USB 隧道）时拒绝，见 Get-BuildRunBlock
    $pbB = Get-RunState
    $bb = Get-BuildRunBlock $pbB
    if ($bb.block) {
        if (-not $Force) {
            Show-Msg ($bb.msg + '。实验结束后再 build；确有需要加 -Force（USB 隧道会中断，watch 会重建）。') 'error'
            return 1
        }
        Show-Msg ($bb.msg + '。-Force：照样打包（USB 隧道会中断，watch 会重建）。') 'warn'
    } elseif ($bb.msg) {
        Show-Msg $bb.msg 'warn'
    }
    if (-not (Test-Path $BuildDir)) { [void](New-Item -ItemType Directory -Force -Path $BuildDir) }
    $log = Join-Path $BuildDir 'build.log'
    $t0 = Get-Date
    Show-Msg ('Unity：{0}' -f $unity) 'dim'
    Show-Msg ('工程：{0}' -f $ProjectDir) 'dim'
    Show-Msg ('日志：{0}（首次打开要重建 Library，可能很久）' -f $log) 'dim'
    $psi = New-Object System.Diagnostics.ProcessStartInfo
    $psi.FileName = $unity
    $psi.Arguments = Join-CmdArgs @('-batchmode', '-quit', '-projectPath', $ProjectDir, '-buildTarget', 'Android',
        '-executeMethod', 'M1Build.BuildAndroid', '-logFile', $log)
    $psi.UseShellExecute = $false
    $psi.CreateNoWindow = $true
    $p = New-Object System.Diagnostics.Process
    $p.StartInfo = $psi
    try { [void]$p.Start() } catch {
        Show-Msg ('启动 Unity 失败：{0}' -f $_.Exception.Message) 'error'
        return 1
    }
    Show-Msg ('构建中（Unity pid {0}）…' -f $p.Id)
    while (-not $p.WaitForExit(15000)) {
        $el = [int]((Get-Date) - $t0).TotalSeconds
        $last = @(Get-FileTail $log 1)
        $tail = ''
        if ($last.Count -gt 0) { $tail = [string]$last[0]; if ($tail.Length -gt 110) { $tail = $tail.Substring(0, 110) + '…' } }
        Show-Msg ('  已用 {0} 秒  {1}' -f $el, $tail) 'dim'
    }
    $p.WaitForExit()
    $code = $p.ExitCode
    $el = [int]((Get-Date) - $t0).TotalSeconds
    $apkNew = $false
    if (Test-Path $DefaultApk) { $apkNew = ((Get-Item $DefaultApk).LastWriteTime -ge $t0.AddSeconds(-2)) }
    if ($code -eq 0 -and $apkNew) {
        $sz = (Get-Item $DefaultApk).Length / 1MB
        Show-Msg ('构建成功（{0} 秒）：{1}  {2:N1} MB' -f $el, $DefaultApk, $sz) 'ok'
        $ai = Get-ApkInfo $DefaultApk
        if ($ai) {
            Show-Msg ('  包名 {0}  versionName {1}  versionCode {2}' -f $ai.Package, $ai.VersionName, $ai.VersionCode)
            if ($ai.Package -ne $Pkg) { Show-Msg ('  警告：包名不是约定的 {0}' -f $Pkg) 'warn' }
        }
        [void](Save-ApkArchive -Path $DefaultApk -Info $ai)
        Show-Msg '下一步：quest.ps1 install' 'dim'
        return 0
    }
    if ($code -ne 0) { Show-Msg ('构建失败：Unity 退出码 {0}（{1} 秒）。' -f $code, $el) 'error' }
    else { Show-Msg ('Unity 正常退出，但没有生成新的 {0}。' -f $DefaultApk) 'error' }
    $errLines = @(Get-FileTail $log 400 | Where-Object { $_ -match 'error|Exception|BuildFailed|Build Finished|Aborting|failed' } | Select-Object -Last 25)
    if ($errLines.Count -gt 0) {
        Show-Msg '日志里的相关行：' 'warn'
        foreach ($l in $errLines) { Show-Msg ('  ' + $l) 'dim' }
    }
    Show-Msg ('完整日志：{0}' -f $log)
    return 1
}

# ── 子命令：grant / install ──────────────────────────────────────────
function Invoke-Grant {
    Show-Msg '== grant：授予面部 / 眼动追踪权限 ==' 'title'
    if (-not (Test-AppInstalled)) {
        Show-Msg ('{0} 未安装，先 install。' -f $Pkg) 'error'
        return 1
    }
    $dump = (Invoke-Shell -Cmd "dumpsys package $Pkg" -TimeoutMs 15000).Out
    $faceOk = $false
    foreach ($perm in @($PermFace, $PermEye)) {
        $r = Invoke-Shell -Cmd "pm grant $Pkg $perm" -TimeoutMs 15000
        $dump = (Invoke-Shell -Cmd "dumpsys package $Pkg" -TimeoutMs 15000).Out
        $st = Get-PermState $dump $perm
        $short = $perm.Substring($perm.LastIndexOf('.') + 1)
        if ($st -eq 'true') {
            Show-Msg ('  {0}：已授予' -f $short) 'ok'
            if ($perm -eq $PermFace) { $faceOk = $true }
            continue
        }
        $lines = @($r.Text -split "`r?`n" | Where-Object { $_.Trim() -ne '' })
        $why = $lines | Where-Object { $_ -match 'has not requested|SecurityException|IllegalArgumentException|Unknown permission' } | Select-Object -First 1
        if (-not $why) { $why = $lines | Select-Object -Last 1 }
        if (-not $why) { $why = '原因不明' }
        $why = ([string]$why).Trim()
        if ($perm -eq $PermEye) {
            if ($st -eq '') {
                Show-Msg ('  {0}：失败（App 的 Manifest 没声明这个权限——旧版 APK 是这样，装上新 APK 后再 grant）' -f $short) 'warn'
            } else {
                Show-Msg ('  {0}：失败（{1}）' -f $short, $why) 'warn'
            }
        } else {
            Show-Msg ('  {0}：失败（{1}）' -f $short, $why) 'error'
        }
    }
    # 新版 Meta SDK 还会声明 horizonos.permission.*，声明了就一起授予（没声明不报）
    foreach ($perm in @('horizonos.permission.FACE_TRACKING', 'horizonos.permission.EYE_TRACKING')) {
        $st = Get-PermState $dump $perm
        if ($st -eq 'false') {
            [void](Invoke-Shell -Cmd "pm grant $Pkg $perm" -TimeoutMs 15000)
            $st2 = Get-PermState ((Invoke-Shell -Cmd "dumpsys package $Pkg" -TimeoutMs 15000).Out) $perm
            if ($st2 -eq 'true') { Show-Msg ('  {0}：已授予' -f $perm) 'ok' } else { Show-Msg ('  {0}：授予失败' -f $perm) 'warn' }
        }
    }
    if ((Get-PermState $dump $PermAudio) -eq 'true') {
        Show-Msg ('  RECORD_AUDIO 也是已授予状态（不影响：新版只用视觉面部追踪）。') 'dim'
    }
    if (Get-AppPid) {
        Show-Msg '  App 正在运行：已关闭的面部追踪不会因授权自动恢复，用 launch（am start -S）重启 App。' 'warn'
    }
    if (-not $faceOk) { return 1 }
    return 0
}

function Invoke-Install {
    Show-Msg '== install：安装 APK ==' 'title'
    $path = $Apk
    if (-not $path) { $path = $DefaultApk }
    if (-not (Test-Path $path)) {
        Show-Msg ('找不到 APK：{0}（先运行 build，或用 -Apk 指定）' -f $path) 'error'
        return 1
    }
    $path = (Resolve-Path $path).Path
    # 审查 2026-11-26：adb install -r（以及 -Reinstall 的卸载）会杀掉正在跑的 App：实验运行中不装
    $pbI = Get-RunState
    if ((Test-RunActive $pbI) -and -not $Force) {
        Show-Msg ('后端正在运行实验（{0}）：安装会杀掉头显上的 App、中断当前试次。实验结束后再装，确有需要加 -Force。' -f (Format-RunText $pbI)) 'error'
        return 1
    }
    $info = Get-ApkInfo $path
    if ($info) {
        Show-Msg ('APK：{0}  包名 {1}  versionName {2}  versionCode {3}' -f $path, $info.Package, $info.VersionName, $info.VersionCode)
        if ($info.Package -ne $Pkg) {
            Show-Msg ('APK 包名不是约定的 {0}，拒绝安装（装上去脚本也管不到它）。' -f $Pkg) 'error'
            return 1
        }
    } else {
        Show-Msg ('APK：{0}' -f $path)
    }
    Show-Msg ('安装到 {0}（adb install -r，保留数据与已授予权限）…' -f $script:Serial)
    $r = Invoke-Adb -AdbArgs @('install', '-r', $path) -TimeoutMs 600000
    $ok = ($r.Text -match '(?m)^\s*Success\s*$')
    if (-not $ok) {
        $fm = [regex]::Match($r.Text, '(INSTALL_[A-Z_]+)')
        $fcode = ''
        if ($fm.Success) { $fcode = $fm.Groups[1].Value }
        if ($fcode -eq 'INSTALL_FAILED_UPDATE_INCOMPATIBLE' -or $r.Text -match 'signatures do not match') {
            if (-not $Reinstall) {
                Show-Msg '安装失败：INSTALL_FAILED_UPDATE_INCOMPATIBLE——APK 的签名和头显上已装的不同（换了电脑或 keystore 打包）。' 'error'
                Show-Msg '只能卸载后重装：quest.ps1 install -Reinstall' 'warn'
                Show-Msg '  代价：App 数据全部清空（stimcache 刺激缓存、PlayerPrefs 里保存的后端地址）和已授予的权限；脚本装完会自动 grant。' 'warn'
                return 1
            }
            Show-Msg '签名冲突，按 -Reinstall 卸载旧版（App 数据与权限会丢失）…' 'warn'
            $u = Invoke-Adb -AdbArgs @('uninstall', $Pkg) -TimeoutMs 120000
            if ($u.Text -notmatch 'Success') {
                Show-Msg ('卸载失败：{0}' -f $u.Text) 'error'
                return 1
            }
            $r = Invoke-Adb -AdbArgs @('install', $path) -TimeoutMs 600000
            $ok = ($r.Text -match '(?m)^\s*Success\s*$')
            if (-not $ok) {
                Show-Msg ('重装失败：{0}' -f $r.Text) 'error'
                return 1
            }
        } else {
            $hint = ''
            switch ($fcode) {
                'INSTALL_FAILED_VERSION_DOWNGRADE' { $hint = 'APK 的 versionCode 比已装的低；重新 build 一次（versionCode 按当前时间生成）。' }
                'INSTALL_FAILED_INSUFFICIENT_STORAGE' { $hint = '头显存储空间不足。' }
                'INSTALL_FAILED_NO_MATCHING_ABIS' { $hint = 'APK 的 CPU 架构不对（应为 ARM64）。' }
                'INSTALL_FAILED_OLDER_SDK' { $hint = 'APK 的 minSdk 高于头显系统。' }
                'INSTALL_PARSE_FAILED_NO_CERTIFICATES' { $hint = 'APK 没签名或已损坏，重新 build。' }
            }
            Show-Msg ('安装失败：{0}' -f $r.Text) 'error'
            if ($hint) { Show-Msg $hint 'warn' }
            return 1
        }
    }
    $iv = Get-InstalledVersion ((Invoke-Shell -Cmd "dumpsys package $Pkg" -TimeoutMs 15000).Out)
    Show-Msg ('安装成功：versionName {0}  versionCode {1}' -f $iv.name, $iv.code) 'ok'
    return (Invoke-Grant)
}

# ── 子命令：tunnel / launch / stop / prox ─────────────────────────────
function Invoke-Tunnel {
    Show-Msg ('== tunnel：adb reverse tcp:{0} tcp:{0} ==' -f $TunnelPort) 'title'
    if (-not (Test-WebListening)) {
        if (Test-Reverse) { Remove-Reverse }
        Show-Msg ($WebDownTunnelText + '。') 'error'
        return 1
    }
    if (Test-Reverse) {
        Show-Msg ('隧道已存在：头显 127.0.0.1:{0} → 本机 {0}' -f $TunnelPort) 'ok'
    } else {
        $r = Invoke-Adb -AdbArgs @('reverse', "tcp:$TunnelPort", "tcp:$TunnelPort") -TimeoutMs 10000
        if (-not (Test-Reverse)) {
            Show-Msg ('adb reverse 失败：{0}' -f $r.Text) 'error'
            return 1
        }
        Show-Msg ('已建立隧道：头显 127.0.0.1:{0} → 本机 {0}' -f $TunnelPort) 'ok'
    }
    # 经本机网页查后端（中继模式下这一步走 本机网页 → 服务器网页 → 后端，可能慢一些）
    $v = Get-Http "$ViteLocal/health" 5000
    if (-not $v.ok) {
        Show-Msg ((Get-HttpFailText $v "本机 $ViteLocal/health") + '：隧道另一头的网页 / 后端不通，先运行 start.bat（本机后端）或 start_relay.bat（中继到服务器）。') 'error'
        return 1
    }
    if (-not (Test-HealthOk $v)) {
        # 审查 2026-11-26：HTTP 200 却不是后端的 {"status":"ok"}：中继目标指到了别的网站
        Show-Msg ('本机 {0}/health 回了 HTTP {1}，但不是 M1 后端的 {{"status":"ok"}}：start_relay.bat 的目标不是 M1 服务器？' -f $ViteLocal, $v.status) 'error'
        return 1
    }
    $res = Test-DeviceHttp -Targets @(@{ Label = 'usb'; Addr = '127.0.0.1'; Port = $TunnelPort }) -WaitSec 2
    $resp = [string]$res['usb']
    if ($resp -match '\s200\s') {
        Show-Msg ('头显经隧道访问 http://127.0.0.1:{0}/health 正常。' -f $TunnelPort) 'ok'
        return 0
    }
    if (-not $resp) { $resp = '无响应' }
    Show-Msg ('头显经隧道访问 /health 失败（{0}）。' -f $resp) 'error'
    return 1
}

function Invoke-Launch {
    param([string]$Mode = '', [string]$TargetUrl = '')
    Show-Msg '== launch：启动头显 App ==' 'title'
    if (-not (Test-AppInstalled)) {
        Show-Msg ('{0} 未安装，先 install。' -f $Pkg) 'error'
        return 1
    }
    # 审查 2026-11-26：实验运行中 App 还活着时，am start -S 会把它杀掉、中断当前试次（README 只是叮嘱「不要重跑 up」）。
    # watch -AutoRelaunch 只在 App 已经不在时才调这里，不受影响；确实要重启加 -Force
    if (-not $Force) {
        $pbL = Get-RunState
        if (Test-RunActive $pbL) {
            $livePid = Get-AppPid
            if ($livePid) {
                Show-Msg ('后端正在运行实验（{0}），头显 App 还在运行（pid {1}）：am start -S 会杀掉它、中断当前试次，已取消。' -f (Format-RunText $pbL), $livePid) 'error'
                Show-Msg '  watch 窗口被关掉时改运行 watch -AutoRelaunch（或直接 up，它会跳过重启）；确实要重启 App 加 -Force。' 'warn'
                return 1
            }
        }
    }
    $backend = ''
    switch ($Mode) {
        'usb' {
            if ((Invoke-Tunnel) -ne 0) {
                Show-Msg 'USB 隧道不可用，取消启动。' 'error'
                return 1
            }
            $backend = "http://127.0.0.1:$TunnelPort"
        }
        'wifi' {
            # 入口已拦下 -Wifi；这里只防直接调用
            Show-Msg $WifiRemovedText 'error'
            return 2
        }
        'url' {
            # 2026-11-26 起新版 App 在真机上拒绝非回环的覆盖地址（照旧用 127.0.0.1:9500），传了也没用
            if ($TargetUrl -ne 'default' -and -not (Test-LoopbackUrl $TargetUrl)) {
                Show-Msg ('-Url 只接受本机回环地址（http://127.x / localhost / [::1]）或 default（清除覆盖）：{0}。2026-11-26 起 App 只走 USB，在真机上忽略其他地址；正常用 -Usb 或 up。' -f $TargetUrl) 'error'
                return 1
            }
            $backend = $TargetUrl
        }
        default {
            Show-Msg '未指定 -Usb / -Url：沿用头显上次保存的后端地址（新版 App 在真机上只认 127.0.0.1:9500）。' 'dim'
        }
    }
    Invoke-Wake
    # 启动前记下旧实例：旧进程在 am start -S 杀掉它之前还会每秒回报，不能拿它的回报当成新实例的确认。
    # $prevInst：$null = 后端读不到（不知道）；'' = 还没有带 instance_id 的回报（旧版 App 或从没回报过）
    $prevInst = $null
    $pre = Get-Http "$ViteLocal/api/stimlib/playback/headset" 3000
    if ($pre.ok -and $pre.data) { $prevInst = [string](Get-Prop $pre.data 'instance_id') }
    $oldPid = Get-AppPid
    # 头显时钟的启动时刻：失败时只在这之后的 logcat 里找原因（系统日志刷得很快，按行数回看不够）
    $devTs = (Invoke-Shell -Cmd "date '+%m-%d %H:%M:%S.000'" -TimeoutMs 8000).Out.Trim()
    $cmd = "am start -S -n $Pkg/$Activity"
    if ($backend) { $cmd += " --es backend_url '$backend'" }
    # 2026-11-26 起只走 USB：新版 App 从不 failover（忽略 failover extra）；旧版 APK 连不上时会切到 Wi-Fi 上的服务器地址，
    # 那条路已经不用了，所以一律传 failover off（-NoFailover 只为兼容保留，加不加都一样）
    # 审查 2026-11-26：本机网页背后不是服务器（BackendConfig.ServerUrl）上的后端时提醒：数据会写到别处
    if ($Mode -eq 'usb') {
        $mm = Get-UpstreamMismatch
        if ($mm) { Show-Msg ('{0}：这次采集的数据会写到本机网页背后的那个后端，可能不是服务器（见 doctor 的「后端归属」）。' -f $mm) 'warn' }
    }
    $cmd += ' --es failover off'
    # 显式 launch = 要 App 运行：撤销 stop 留下的「不要自动重启」标记
    Clear-AppStopMark
    Show-Msg ('adb shell {0}' -f $cmd) 'dim'
    $r = Invoke-Shell -Cmd $cmd -TimeoutMs 30000
    foreach ($l in ($r.Text -split "`r?`n")) { if ($l.Trim()) { Show-Msg ('  ' + $l.Trim()) 'dim' } }
    if ($r.Text -match '(?m)^\s*Error' -or $r.Text -match 'Exception') {
        Show-Msg 'am start 报错，App 没有启动。' 'error'
        return 1
    }
    # am start 不管成败都返回 0，只认 pidof；旧进程被杀后可能还要一瞬间才消失，所以要和启动前的 pid 不同
    $appPid = ''
    $deadline = (Get-Date).AddSeconds(10)
    while ((Get-Date) -lt $deadline) {
        $appPid = Get-AppPid
        if ($appPid -and $appPid -ne $oldPid) { break }
        $appPid = ''
        Start-Sleep -Milliseconds 500
    }
    if (-not $appPid) {
        $blk = ''
        if ($devTs -match '^\d\d-\d\d \d\d:\d\d:\d\d') {
            $blk = (Invoke-Shell -Cmd ("logcat -d -T '{0}' | grep 'Launch is blocked' | tail -1" -f $devTs) -TimeoutMs 15000).Out.Trim()
        }
        $pw = (Invoke-Shell -Cmd 'dumpsys power | grep -m1 mWakefulness=' -TimeoutMs 8000).Out
        if ($blk) {
            $why = $blk
            $bm = [regex]::Match($blk, 'because:\s*(.*?)\.?\s*Caching')
            if ($bm.Success) { $why = $bm.Groups[1].Value }
            Show-Msg ('Horizon OS 拦下了这次启动：{0}。没戴头显时常见（边界 / Guardian 提示）。' -f $why) 'error'
            Show-Msg '系统会缓存这次启动，提示消失后（例如戴上头显）会自己把 App 拉起来；不想要时之后再 stop 一次。' 'warn'
        } elseif ($pw -notmatch 'Awake') {
            Show-Msg '10 秒内没看到 App 进程：头显仍在休眠（没戴），Horizon OS 把启动推迟到戴上为止，唤醒键也叫不醒。戴上头显，或调试时先 prox off 再 launch。' 'error'
        } else {
            Show-Msg '10 秒内没看到 App 进程，启动失败（可能刚起就崩了），用 logs 查看。' 'error'
        }
        return 1
    }
    Show-Msg ('App 已启动：pid {0}' -f $appPid) 'ok'
    switch (Sync-LocalToken -Force) {
        'pushed' { Show-Msg '本机令牌已推到头显：待机画面可以直接「実験を開始」' 'dim' }
        'fail' { Show-Msg '本机令牌推到头显失败：头显内开始暂时不可用（watch 会再试）' 'warn' }
        default { }
    }
    # 等新实例的第一次状态回报。新 pid 出现时旧进程已被杀，此后的回报（ts_ms 是后端收到的本机时间）才可能来自新实例；
    # 回报带 instance_id 时再加一道：必须和启动前记下的不同，才算新实例（防旧实例在途的最后一次回报）
    $t0ms = Get-NowMs
    $sawOld = $false
    $deadline = (Get-Date).AddSeconds(12)
    while ((Get-Date) -lt $deadline) {
        $h = Get-Http "$ViteLocal/api/stimlib/playback/headset" 3000
        if ($h.ok -and $h.data) {
            $ts = Get-Prop $h.data 'ts_ms'
            $fresh = ($null -ne $ts -and [int64]$ts -gt $t0ms)
            $inst = [string](Get-Prop $h.data 'instance_id')
            $isNew = $false
            if ($inst) {
                if ($null -ne $prevInst) { $isNew = ($inst -ne $prevInst) } else { $isNew = $fresh }
                if ($fresh -and -not $isNew) { $sawOld = $true }
            } else {
                $isNew = $fresh
            }
            if ($isNew) {
                $t = '后端已收到新实例的回报'
                foreach ($k in @('instance_id', 'app_version', 'transport', 'conn_mode', 'backend_url')) {
                    $v = Get-Prop $h.data $k
                    if ($null -ne $v -and "$v" -ne '') { $t += ('  {0}={1}' -f $k, $v) }
                }
                Show-Msg $t 'ok'
                if (-not $inst) { Show-Msg '  回报里没有 instance_id：头显装的是旧版 App（约定 1.5），只能按回报时间判断。' 'warn' }
                # 2026-11-26 起新版 App 的 transport / conn_mode 恒为 usb（不管怎么启动）；不是 usb = 旧版 APK（还会走 Wi-Fi），
                # 或旧版 App 被 intent / backend_url.txt 覆盖了地址
                $tr = [string](Get-Prop $h.data 'transport')
                $cmo = [string](Get-Prop $h.data 'conn_mode')
                $bu = [string](Get-Prop $h.data 'backend_url')
                if (($tr -and $tr -ne 'usb') -or ($cmo -and $cmo -ne 'usb')) {
                    Show-Msg ('  App 回报 transport={0}、conn_mode={1}、backend_url={2}，不是 usb：2026-11-26 起只允许 USB。头显装的多半是旧版 APK（还会走 Wi-Fi / 切到服务器地址），install 新版后重新 up。' -f $tr, $cmo, $bu) 'warn'
                } elseif ($backend -and $backend -ne 'default' -and $bu -and ($bu.TrimEnd('/') -ne $backend.TrimEnd('/'))) {
                    Show-Msg ('  传入的 backend_url={0}，但 App 当前用的是 {1}（新版 App 在真机上只用 {2}）。' -f $backend, $bu, $AppUsbUrl) 'warn'
                }
                return 0
            }
        }
        Start-Sleep -Milliseconds 1000
    }
    if ($sawOld) {
        Show-Msg ('进程已起，但 12 秒内后端只收到旧实例（instance_id={0}）的回报，新实例没连上后端：检查 backend_url / 隧道，用 watch / logs 查看。' -f $prevInst) 'warn'
    } else {
        Show-Msg '进程已起，但 12 秒内后端没收到它的回报：头显没戴（休眠）、装的是不回报状态的旧版 App，或后端地址不通。用 watch / logs 查看。' 'warn'
    }
    return 0
}

function Save-AppStopMark {
    # 审查 2026-11-26：记下「App 是操作员用 stop 停的」，watch -AutoRelaunch 据此不重启（UTF-8 无 BOM）
    try {
        if (-not (Test-Path $DefaultLogDir)) { [void](New-Item -ItemType Directory -Force -Path $DefaultLogDir) }
        $json = ([ordered]@{ serial = [string]$script:Serial; ts_ms = (Get-NowMs) }) | ConvertTo-Json -Compress
        [IO.File]::WriteAllText($AppStopFile, $json, (New-Object Text.UTF8Encoding $false))
        return $true
    } catch {
        Show-Msg ('写不进 {0}：{1}（正在运行的 watch -AutoRelaunch 可能会把 App 重新拉起来）' -f $AppStopFile, $_.Exception.Message) 'warn'
        return $false
    }
}

function Get-AppStopMarkMs {
    # stop 标记的时刻（本机毫秒）；没有 / 读不出 / 是别的设备的返回 0
    try {
        if (-not (Test-Path -LiteralPath $AppStopFile)) { return [int64]0 }
        $o = [IO.File]::ReadAllText($AppStopFile) | ConvertFrom-Json
        $sn = [string](Get-Prop $o 'serial')
        if ($sn -and $script:Serial -and $sn -ne $script:Serial) { return [int64]0 }
        return [int64](Get-Prop $o 'ts_ms')
    } catch { return [int64]0 }
}

function Clear-AppStopMark {
    try { if (Test-Path -LiteralPath $AppStopFile) { Remove-Item -LiteralPath $AppStopFile -Force -ErrorAction Stop } } catch { }
}

function Get-RunStartLocalMs {
    # 审查 2026-11-26：本场 run.started_ms（后端时钟）换算到本机时钟 = started_ms − (server_ms − 本机收到回复的时刻)。
    # 中继模式下后端在服务器上，两台机器的钟可能差几分钟，不换算直接比会误判；没有 server_ms（旧后端）或没在跑时返回 0（不参与）
    param($Pb, [int64]$LocalNowMs)
    $run = Get-Prop $Pb 'run'
    $st = [int64]0
    $srv = [int64]0
    try { $st = [int64](Get-Prop $run 'started_ms') } catch { $st = [int64]0 }
    try { $srv = [int64](Get-Prop $Pb 'server_ms') } catch { $srv = [int64]0 }
    if ($st -le 0 -or $srv -le 0 -or $LocalNowMs -le 0) { return [int64]0 }
    return [int64]($st - ($srv - $LocalNowMs))
}

function Test-AppStopMarkActive {
    # 审查 2026-11-26：stop 标记还挡不挡自动重启。只有比下面三个时刻都新（>=）的标记才算数：
    #   本次 watch 开始的时刻（重新开 watch -AutoRelaunch = 操作员又要自动重启了；以前旧标记一直挡着，重开 watch 也不重启）、
    #   最后一次看到 App 活着的时刻（之后被重新拉起过 = 标记已过时）、
    #   本场实验开始的时刻（run.started_ms 换算到本机时钟，见 Get-RunStartLocalMs；标记是上一场留下的就不算）
    param([int64]$StopMs, [int64]$WatchStartMs, [int64]$LastAliveMs, [int64]$RunStartMs)
    if ($StopMs -le 0) { return $false }
    $floor = [Math]::Max([Math]::Max([int64]$WatchStartMs, [int64]$LastAliveMs), [int64]$RunStartMs)
    return ($StopMs -ge $floor)
}

function Invoke-Stop {
    Show-Msg '== stop：force-stop ==' 'title'
    $pbS = Get-RunState
    if (Test-RunActive $pbS) {
        Show-Msg ('注意：后端仍在运行实验（{0}）。App 停掉后后端会以 headset_offline 自动暂停；要结束这一场请在网页上点「停止」。' -f (Format-RunText $pbS)) 'warn'
    }
    [void](Invoke-Shell -Cmd "am force-stop $Pkg" -TimeoutMs 15000)
    for ($i = 0; $i -lt 10; $i++) {
        if (-not (Get-AppPid)) {
            Show-Msg ('{0} 已停止。' -f $Pkg) 'ok'
            # 进程确认已退出后再写标记：之后 watch 看到的「App 不在」都晚于最后一次看到它活着，-AutoRelaunch 不会把它拉起来
            if (Save-AppStopMark) { Show-Msg ('已记下 {0}：正在运行的 watch -AutoRelaunch 不会自动重启它（之后重开的 watch 不受它影响），下次 launch / up 时撤销' -f $AppStopFile) 'dim' }
            return 0
        }
        Start-Sleep -Milliseconds 500
    }
    Show-Msg ('force-stop 后进程仍在（pid {0}）。' -f (Get-AppPid)) 'error'
    return 1
}

function Save-ProxState {
    # 记下 prox off|on（接口约定 §5），UTF-8 无 BOM：后端 Python 用 json 读，BOM 会让它解析失败
    param([string]$State)
    try {
        if (-not (Test-Path $DefaultLogDir)) { [void](New-Item -ItemType Directory -Force -Path $DefaultLogDir) }
        $obj = [ordered]@{ state = $State; serial = [string]$script:Serial; ts_ms = (Get-NowMs) }
        $json = $obj | ConvertTo-Json -Compress
        [IO.File]::WriteAllText($ProxStateFile, $json, (New-Object Text.UTF8Encoding $false))
        return $true
    } catch {
        Show-Msg ('写不进 {0}：{1}' -f $ProxStateFile, $_.Exception.Message) 'warn'
        return $false
    }
}

function Get-ProxState {
    # 读 prox_state.json；没有或解析不了时返回 $null
    if (-not (Test-Path $ProxStateFile)) { return $null }
    try { return ([IO.File]::ReadAllText($ProxStateFile) | ConvertFrom-Json) } catch { return $null }
}

function Get-ProxWarnText {
    # 记录为 off 时返回一行警告（doctor / status / watch / up 打印），否则返回空串
    $p = Get-ProxState
    if ($null -eq $p -or [string](Get-Prop $p 'state') -ne 'off') { return '' }
    $extra = @()
    $ts = Get-Prop $p 'ts_ms'
    if ($null -ne $ts) {
        try { $extra += ('{0} 由 prox off 记录' -f [DateTimeOffset]::FromUnixTimeMilliseconds([int64]$ts).LocalDateTime.ToString('MM-dd HH:mm')) } catch { }
    }
    $sn = [string](Get-Prop $p 'serial')
    if ($sn) { $extra += ('设备 {0}' -f $sn) }
    $extra += '头显重启后传感器会自动恢复，这条记录可能已过时'
    return ('距离传感器已停用：正式采集前 prox on（{0}）' -f ($extra -join '，'))
}

function Invoke-Prox {
    $a = $Arg.ToLower()
    $action = ''
    $desc = ''
    if ($a -eq 'off') {
        $action = 'com.oculus.vrpowermanager.prox_close'
        $desc = '已停用距离传感器：摘下头显也不会休眠（直到 prox on 或重启头显）。采集结束记得 prox on。'
    } elseif ($a -eq 'on') {
        $action = 'com.oculus.vrpowermanager.automation_disable'
        $desc = '已恢复距离传感器的正常行为。'
    } else {
        Show-Msg '用法：quest.ps1 prox off|on' 'error'
        return 2
    }
    if ($a -eq 'off' -and -not $Force) {
        # 审查 2026-11-26：实验中途停用距离传感器 = 受试者摘下头显也不会触发 user_absent 自动暂停
        $pbP = Get-RunState
        if (Test-RunActive $pbP) {
            Show-Msg ('后端正在运行实验（{0}）：prox off 会让摘下头显不再自动暂停，已取消（确有需要加 -Force）。' -f (Format-RunText $pbP)) 'error'
            return 1
        }
    }
    $r = Invoke-Shell -Cmd "am broadcast -a $action" -TimeoutMs 15000
    if ($r.Text -match 'Broadcast completed') {
        Show-Msg $desc 'ok'
        # 只在广播成功后记状态：开始前检查的 prox 项（警告）和 doctor / status / watch 的提示读它
        if (Save-ProxState $a) { Show-Msg ('状态已记到 {0}' -f $ProxStateFile) 'dim' }
        elseif ($a -eq 'off') {
            # 审查 2026-11-26：传感器已停用却没记下来 = doctor / up / watch / 后端检查都不会再提醒，不能当成功
            Show-Msg '距离传感器已停用，但状态没记下来：之后 doctor / up / watch 都不会提醒。采集前务必 prox on。' 'error'
            return 1
        }
        return 0
    }
    Show-Msg ('广播失败：{0}' -f $r.Text) 'error'
    return 1
}

# ── 子命令：status / watch / logs ─────────────────────────────────────
function Write-ObjectLines {
    param($Obj, [string]$Indent = '  ')
    foreach ($p in $Obj.PSObject.Properties) {
        $v = $p.Value
        if (($p.Name -eq 'cached_ids' -or $p.Name -eq 'cached_keys') -and $v -is [array]) { $v = ('[{0} 个]' -f $v.Count) }
        Write-Host ('{0}{1} = {2}' -f $Indent, $p.Name, (Format-Val $v))
    }
}

function Invoke-Status {
    $code = 0
    [void](Resolve-WebMode -Force)
    Show-Msg ('网页模式：' + (Get-WebModeText)) 'dim'
    Show-Msg '== /api/stimlib/playback/headset ==' 'title'
    $h = Get-Http "$ViteLocal/api/stimlib/playback/headset" 5000
    if ($h.ok -and $h.data) {
        Write-ObjectLines $h.data
        $age = Get-Prop $h.data 'age_s'
        if ($null -ne $age -and [double]$age -lt 3) { Show-Msg ('  → 头显在线（{0} 秒前回报）' -f $age) 'ok' }
        elseif ($null -ne $age) { Show-Msg ('  → 头显离线（最后回报 {0} 秒前）' -f $age) 'warn' }
        else { Show-Msg '  → 后端还没收到过头显回报' 'warn' }
    } else {
        Show-Msg ('  ' + (Get-HttpFailText $h "$ViteLocal/api/stimlib/playback/headset")) 'error'
        $code = 1
    }

    Write-Host ''
    Show-Msg '== /api/stimlib/preflight ==' 'title'
    $q = ''
    if ($Subject) { $q = '?subject_id=' + [Uri]::EscapeDataString($Subject) }
    # 本机有后端时直连 9501 带本机令牌（完整结果）；中继模式经网页，未登录时后端会去掉受试者数据（设 M1_USER / M1_PASSWORD 可登录）
    $pf = Get-Http ((Get-ApiBase) + "/api/stimlib/preflight$q") 8000
    if ($pf.status -eq 404) {
        Show-Msg '  后端还没有 /api/stimlib/preflight（新代码要重启后端才生效）。' 'warn'
    } elseif ($pf.ok -and $pf.data) {
        $ok = Get-Prop $pf.data 'ok'
        if ($ok) { Show-Msg '  ok = true（可以开始）' 'ok' } else { Show-Msg '  ok = false（有 error 级检查未通过）' 'error' }
        foreach ($c in @(Get-Prop $pf.data 'checks')) {
            if ($null -eq $c) { continue }
            $cok = Get-Prop $c 'ok'
            $lv = [string](Get-Prop $c 'level')
            $tag = '[通过]'
            $color = 'ok'
            if (-not $cok) {
                if ($lv -eq 'error') { $tag = '[错误]'; $color = 'error' } else { $tag = '[警告]'; $color = 'warn' }
            }
            Show-Msg ('  {0} {1} {2}' -f $tag, (Format-Label ([string](Get-Prop $c 'key')) 14), (Get-Prop $c 'msg')) $color
        }
        foreach ($k in @('subject_sessions', 'planned_trials', 'min_trials', 'est_minutes', 'est_expected_minutes', 'est_upper_minutes')) {
            $v = Get-Prop $pf.data $k
            if ($null -ne $v) { Write-Host ('  {0} = {1}' -f $k, (Format-Val $v)) }
        }
    } else {
        Show-Msg ('  ' + (Get-HttpFailText $pf '/api/stimlib/preflight')) 'error'
        $code = 1
    }
    $pxw = Get-ProxWarnText
    if ($pxw) { Write-Host ''; Show-Msg $pxw 'warn' }

    # 设备侧电量（App 没回报 battery 时也能看到；没有设备就跳过）
    if ($script:Adb) {
        Start-AdbServer
        if (Select-Device -Quiet -WaitAuthSec 0) {
            Write-Host ''
            Show-Msg '== 设备（adb） ==' 'title'
            $sec = Invoke-ShellSections ([ordered]@{ battery = 'dumpsys battery'; thermal = 'dumpsys thermalservice | grep -m1 Thermal.Status'; pid = "pidof $Pkg" })
            $bb = ConvertFrom-Battery ([string]$sec['battery'])
            Write-Host ('  {0}  电量 {1}' -f $script:Serial, (Format-Battery $bb))
            if ($null -ne $bb.level -and $bb.level -lt 30 -and -not (Test-BatteryCharging $bb)) { Show-Msg '  电量低于 30% 且没在充电' 'warn' }
            if (Test-BatteryPluggedNotCharging $bb) { Show-Msg '  插着电源但没在充电（供电不够，电量仍在下降）' 'warn' }
            $tm = [regex]::Match([string]$sec['thermal'], 'Thermal Status:\s*(\d+)')
            if ($tm.Success) { Write-Host ('  系统热状态 {0}' -f $tm.Groups[1].Value) }
            $ap = ([string]$sec['pid']).Trim()
            if ($ap) { Write-Host ('  App 进程 pid {0}' -f $ap) } else { Write-Host '  App 未运行' }
            if (Test-Reverse) { Write-Host ('  隧道 tcp:{0} 已建立' -f $TunnelPort) } else { Write-Host '  隧道未建立' }
        }
    }
    return $code
}

function Format-HeadsetLine {
    # watch 的一行：只列出存在的字段，旧后端 / 旧 App 缺的字段直接省略
    param($D)
    $parts = @()
    $age = Get-Prop $D 'age_s'
    if ($null -eq $age) { $parts += '回报=无' } else { $parts += ('回报{0}s前' -f $age) }
    $st = Get-Prop $D 'state'; if ($st) { $parts += ('state=' + $st) }
    $sid = Get-Prop $D 'stimulus_id'; if ($sid) { $parts += ('stim=' + $sid) }
    $ph = Get-Prop $D 'phase_seen'; if ($ph) { $parts += ('phase=' + $ph) }
    $hz = Get-Prop $D 'fea_hz'; if ($null -ne $hz) { $parts += ('blendshape {0}Hz' -f $hz) }
    $fo = Get-Prop $D 'fea_ok'; if ($null -ne $fo) { $parts += ('fea_ok=' + (Format-Val $fo)) }
    $bl = Get-Prop $D 'backlog'; if ($null -ne $bl) { $parts += ('积压' + $bl) }
    $dr = Get-Prop $D 'dropped'; if ($null -ne $dr) { $parts += ('丢' + $dr) }
    $ft = Get-Prop $D 'ft_src'; if ($ft) { $parts += ('ft=' + $ft) }
    $fp = Get-Prop $D 'ft_perm'
    $ep = Get-Prop $D 'et_perm'
    if ($null -ne $fp -or $null -ne $ep) {
        $s = 'perm='
        if ($fp) { $s += 'F' } else { $s += 'f' }
        if ($ep) { $s += 'E' } else { $s += 'e' }
        $parts += $s
    }
    $tr = Get-Prop $D 'transport'; if ($tr) { $parts += $tr }
    $up = Get-Prop $D 'user_present'
    if ($null -ne $up) { if ($up) { $parts += '戴着' } else { $parts += '未戴' } }
    # App 焦点（约定 1.5）：app_paused 优先；旧版 App 不报这两个字段，省略
    $af = Get-Prop $D 'app_focus'
    $apz = Get-Prop $D 'app_paused'
    if ($apz -eq $true) { $parts += 'App挂起' }
    elseif ($null -ne $af) { if ($af) { $parts += 'App前台' } else { $parts += 'App失焦' } }
    $b = Get-Prop $D 'battery'
    if ($null -ne $b -and [double]$b -ge 0) {
        $bs = Get-Prop $D 'battery_state'
        $s = '电量{0}%' -f [int]([double]$b * 100)
        if ($bs) { $s += ('(' + $bs + ')') }
        $parts += $s
    }
    $ck = Get-Prop $D 'clock_offset_ms'; if ($null -ne $ck) { $parts += ('clk{0}ms' -f $ck) }
    $er = Get-Prop $D 'error'; if ($er) { $parts += ('err=' + $er) }
    return ($parts -join ' ')
}

function Send-WatchNote {
    # 规格 v3 B3：POST /api/stimlib/watch/note {text, level}（带 X-Local-Token）。实验运行中后端写 events.csv
    # （event=op_note，detail=kind=watch <text>，src=watch）；没在运行时返回 recorded:false。返回是否已记入会话。
    # 上一轮后端不可达时不发（免得每条事件卡 1.5 秒）；旧后端没有该接口（404）时本次 watch 不再发
    param([string]$Text, [string]$Level = 'warn')
    if ($script:NoteState -eq 'missing' -or -not $script:WatchBeOk) { return $false }
    # 中继模式（规格 v3 P3）：本机没有后端和本机令牌，事件只记本地（watch 开始时已提示过一次）；令牌绝不经网页发往服务器
    if ($script:WebMode -eq 'relay') { return $false }
    $t = $Text
    if ($t.Length -gt 280) { $t = $t.Substring(0, 280) + '…' }
    $r = Invoke-Http -Url "$BackendLocal/api/stimlib/watch/note" -Method 'POST' -Body ([ordered]@{ text = $t; level = $Level }) -TimeoutMs 1500
    if ($r.ok) {
        $rv = Get-Prop $r.data 'recorded'
        if ($null -eq $rv) { return $true }
        return [bool]$rv
    }
    if ($r.status -eq 404 -or $r.status -eq 405) {
        $script:NoteState = 'missing'
        Show-Msg '  （后端没有 /api/stimlib/watch/note：旧后端，watch 事件只记在本地日志）' 'dim'
    } elseif (($r.status -eq 401 -or $r.status -eq 403) -and -not $script:NoteAuthWarned) {
        $script:NoteAuthWarned = $true
        Show-Msg ('  （watch 事件写不进会话：{0}）' -f (Get-HttpFailText $r 'watch/note')) 'dim'
    }
    return $false
}

function Write-WatchEvent {
    # watch 的一条事件：屏幕 + 日志文件。-Note 的重要事件（隧道重建、App 退出 / 重启、掉线、低电量、自动重启）
    # 同时发给后端写进正在运行的会话，写进去了行尾标「[已记入会话]」
    param([string]$Text, [switch]$Note, [string]$Level = 'warn')
    $now = Get-Date
    $suffix = ''
    if ($Note) { if (Send-WatchNote $Text $Level) { $suffix = '  [已记入会话]' } }
    $line = '[{0}] ** {1}{2}' -f $now.ToString('HH:mm:ss'), $Text, $suffix
    if ($Level -eq 'error') { Show-Msg $line 'error' } else { Show-Msg $line 'warn' }
    if ($LogFile) { try { Add-Content -Path $LogFile -Value ($now.ToString('yyyy-MM-dd ') + $line) -Encoding UTF8 } catch { } }
}

function Update-WatchFlag {
    # watch 跟踪一个状态量：第一次看到就异常、或之后值发生变化时写一条事件（异常写 BadText，恢复写 GoodText）
    param([hashtable]$Prev, [string]$Key, $Value, [bool]$Bad, [string]$BadText, [string]$GoodText = '', [switch]$Note)
    $had = $Prev.ContainsKey($Key)
    $old = $Prev[$Key]
    $Prev[$Key] = $Value
    if ($had -and "$old" -eq "$Value") { return }
    if ($Bad) { Write-WatchEvent $BadText -Note:$Note }
    elseif ($had -and $GoodText) { Write-WatchEvent $GoodText -Note:$Note }
}

function Set-KeepAwake {
    # SetThreadExecutionState：On = ES_CONTINUOUS | ES_SYSTEM_REQUIRED（电脑不会因空闲睡眠；屏幕照常可以关），
    # Off = 只留 ES_CONTINUOUS（撤销）。按线程生效，脚本进程退出时系统自动撤销。合上笔记本盖子它拦不住（doctor 检查合盖设置）
    param([bool]$On)
    try {
        if (-not ('M1Tools.Power' -as [type])) {
            Add-Type -Namespace M1Tools -Name Power -MemberDefinition '[System.Runtime.InteropServices.DllImport("kernel32.dll")] public static extern uint SetThreadExecutionState(uint esFlags);' -ErrorAction Stop
        }
        # 0x80000000 在 PS 5.1 里会被解析成负的 int32，转不成 uint32，所以写十进制
        $flags = [uint32]2147483648
        if ($On) { $flags = [uint32]2147483649 }
        $prev = [M1Tools.Power]::SetThreadExecutionState($flags)
        return ($prev -ne 0)
    } catch { return $false }
}

function Test-AppGone {
    # 确认 App 进程确实不在：pidof 带退出码。adb 本身出错（拿不到 "rc="）按「不确定」处理、返回 $false，
    # 免得一次 adb 抖动就 am start -S 把正在跑的 App 杀掉重启
    $r = Invoke-Shell -Cmd ('pidof ' + $Pkg + '; echo rc=$?') -TimeoutMs 8000
    if ($r.Out -match '(?m)^\s*\d+') { return $false }
    return ($r.Out -match 'rc=1\b')
}

function Save-CrashLogcat {
    # App 进程消失时把设备的 logcat 环形缓冲（main / system / crash）整段存下来：重启后新日志很快会把崩溃行挤掉。
    # 文件 QuestProScene\Logs\crash_<yyyyMMdd_HHmmss>.txt（UTF-8 无 BOM），开头几行 # 注释记下当时的后端状态。返回路径，失败返回空串
    param($Pb, [string]$OldPid)
    try {
        if (-not (Test-Path $DefaultLogDir)) { [void](New-Item -ItemType Directory -Force -Path $DefaultLogDir) }
        $now = Get-Date
        $f = [IO.Path]::Combine($DefaultLogDir, ('crash_{0}.txt' -f $now.ToString('yyyyMMdd_HHmmss')))
        for ($k = 2; (Test-Path -LiteralPath $f) -and $k -lt 100; $k++) {
            $f = [IO.Path]::Combine($DefaultLogDir, ('crash_{0}_{1}.txt' -f $now.ToString('yyyyMMdd_HHmmss'), $k))
        }
        $r = Invoke-Adb -AdbArgs @('logcat', '-d', '-v', 'threadtime', '-b', 'main', '-b', 'system', '-b', 'crash') -TimeoutMs 30000
        $hdr = New-Object System.Collections.ArrayList
        [void]$hdr.Add(('# quest.ps1 watch -AutoRelaunch：App 进程消失时自动保存  {0}' -f $now.ToString('yyyy-MM-dd HH:mm:ss')))
        [void]$hdr.Add(('# 设备 {0}  包 {1}  原 pid {2}' -f $script:Serial, $Pkg, $OldPid))
        if ($null -ne $Pb) {
            $run = Get-Prop $Pb 'run'
            $stim = Get-Prop $Pb 'stimulus'
            $vals = @((Get-Prop $Pb 'mode'), (Get-Prop $Pb 'phase'), (Format-Val (Get-Prop $Pb 'paused')), (Get-Prop $Pb 'auto_pause_reason'),
                (Get-Prop $run 'session_id'), (Get-Prop $run 'subject_id'), (Get-Prop $run 'index'), (Get-Prop $run 'total'), (Get-Prop $stim 'id'))
            $fmt = '# 后端：mode={0} phase={1} paused={2} auto_pause_reason={3} session={4} subject={5} index={6}/{7} stimulus={8}'
            [void]$hdr.Add(($fmt -f $vals))
        }
        if ($r.Code -ne 0 -or -not $r.Out) { [void]$hdr.Add(('# logcat -d 失败或为空：{0}' -f $r.Err.Trim())) }
        [void]$hdr.Add('')
        [IO.File]::WriteAllText($f, (($hdr -join "`r`n") + "`r`n" + $r.Out), (New-Object Text.UTF8Encoding $false))
        return $f
    } catch {
        Show-Msg ('  存 logcat 失败：{0}' -f $_.Exception.Message) 'warn'
        return ''
    }
}

function Invoke-AutoRelaunch {
    # watch -AutoRelaunch（规格 v3 N）：App 进程消失、且后端 /api/stimlib/playback 显示 mode=sequence（实验在跑）时，
    # 存 logcat → 以 -Usb 方式重启 App。10 分钟内最多 $RelaunchMax 次，两次之间至少隔 $RelaunchGapSec 秒。
    # $S 是 watch 里跨轮次保留的状态：times（尝试时刻）、last、limitWarned、idleNoted
    param([hashtable]$S, [string]$OldPid)
    $now = Get-Date
    if ($null -ne $S.last -and ($now - $S.last).TotalSeconds -lt $RelaunchGapSec) { return }
    if (-not (Test-AppGone)) { return }
    $pb = Get-Http "$ViteLocal/api/stimlib/playback" 3000
    $pbAtMs = Get-NowMs
    if (-not ($pb.ok -and $pb.data)) { return }
    $mode = [string](Get-Prop $pb.data 'mode')
    if ($mode -ne 'sequence') {
        if (-not $S.idleNoted) {
            $S.idleNoted = $true
            Write-WatchEvent ('App 进程不在，但后端没有正在运行的实验（mode={0}），不自动重启；需要时手动 launch -Usb' -f $mode)
        }
        return
    }
    # 审查 2026-11-26：操作员用 quest.ps1 stop 停掉的（标记比本次 watch 开始、最后一次看到 App 活着、本场开始都新）→ 不自动重启。
    # 早于本次 watch 开始 / 本场开始的旧标记不再挡着（以前 stop 之后重开 watch -AutoRelaunch 也一直不重启）
    $stopMs = Get-AppStopMarkMs
    $runStartMs = Get-RunStartLocalMs $pb.data $pbAtMs
    if (Test-AppStopMarkActive -StopMs $stopMs -WatchStartMs ([int64]$S.watchStartMs) -LastAliveMs ([int64]$S.lastAliveMs) -RunStartMs $runStartMs) {
        if (-not $S.stopNoted) {
            $S.stopNoted = $true
            $at = ''
            try { $at = [DateTimeOffset]::FromUnixTimeMilliseconds($stopMs).LocalDateTime.ToString('HH:mm:ss') } catch { }
            Write-WatchEvent ('App 是 {0} 用 quest.ps1 stop 停的：实验仍在运行，但不自动重启；要继续就手动 launch -Usb，要结束就在网页上点「停止」' -f $at) -Note
        }
        return
    }
    $keep = New-Object System.Collections.ArrayList
    foreach ($t in $S.times) { if (($now - $t).TotalMinutes -lt $RelaunchWindowMin) { [void]$keep.Add($t) } }
    $S.times = $keep
    if ($S.times.Count -ge $RelaunchMax) {
        if (-not $S.limitWarned) {
            $S.limitWarned = $true
            Write-WatchEvent ('{0} 分钟内已自动重启 {1} 次，不再自动重启：查看 QuestProScene\Logs\crash_*.txt / logs，处理后手动 launch -Usb' -f $RelaunchWindowMin, $S.times.Count) -Note -Level 'error'
        }
        return
    }
    $S.limitWarned = $false
    $S.last = $now
    [void]$S.times.Add($now)
    $dump = Save-CrashLogcat $pb.data $OldPid
    $where = '（logcat 没存下来）'
    if ($dump) { $where = '，logcat 已存 ' + [IO.Path]::GetFileName($dump) }
    Write-WatchEvent ('实验运行中 App 进程消失（phase={0}）{1}；自动以 USB 方式重启 App（{2} 分钟内第 {3} 次）' -f (Get-Prop $pb.data 'phase'), $where, $RelaunchWindowMin, $S.times.Count) -Note -Level 'error'
    $lr = @(Invoke-Launch -Mode 'usb') | Select-Object -Last 1
    $ok = $false
    try { $ok = ([int]$lr -eq 0) } catch { $ok = $false }
    if ($ok) { Write-WatchEvent ('自动重启成功：App pid {0}' -f (Get-AppPid)) -Note }
    else { Write-WatchEvent ('自动重启失败（见上面 launch 的输出），{0} 秒后再试' -f $RelaunchGapSec) -Note -Level 'error' }
}

function Invoke-Watch {
    $lim = ''
    if ($Seconds -gt 0) { $lim = '，{0} 秒后自动结束' -f $Seconds }
    Show-Msg ('== watch：每 2 秒检查设备 / 隧道 / 头显回报，Ctrl+C 退出{0} ==' -f $lim) 'title'
    if ($LogFile) {
        # 目录不存在时 Add-Content 会失败（下面写日志都吞掉了异常），先建好；写不进就提示一次
        $ld = Split-Path -Parent $LogFile
        if ($ld -and -not (Test-Path $ld)) { try { [void](New-Item -ItemType Directory -Force -Path $ld) } catch { } }
        try {
            Add-Content -Path $LogFile -Value ('{0} === watch 开始  设备 {1} ===' -f (Get-Date).ToString('yyyy-MM-dd HH:mm:ss'), $script:Serial) -Encoding UTF8 -ErrorAction Stop
            Show-Msg ('事件与状态行同时追加到 {0}' -f $LogFile) 'dim'
        } catch {
            Show-Msg ('日志文件写不进（{0}），只在屏幕上显示。' -f $_.Exception.Message) 'warn'
        }
    }
    $pxw = Get-ProxWarnText
    if ($pxw) { Write-WatchEvent $pxw }
    if ($script:WatchAutoRelaunch) {
        Show-Msg ('自动重启已开启：实验运行中 App 进程消失时，先把 logcat 存到 {0}\crash_*.txt，再以 -Usb 方式重启 App（{1} 分钟内最多 {2} 次）' -f $DefaultLogDir, $RelaunchWindowMin, $RelaunchMax) 'dim'
    }
    # 阻止电脑睡眠（规格 v3 N）：watch 一停（Ctrl+C / 关窗口）就撤销
    if (Set-KeepAwake $true) { Show-Msg '已阻止电脑空闲睡眠（SetThreadExecutionState），watch 退出后恢复；合上笔记本盖子仍会睡眠' 'dim' }
    else { Show-Msg '阻止电脑睡眠失败（SetThreadExecutionState）：采集期间注意电脑不要睡眠' 'warn' }
    # 后端检查经本机网页（规格 v3 P3）：中继模式下就是 本机网页 → 服务器网页 → 后端 整条链；本机没有 9501 不算错误
    $mode = Resolve-WebMode -Force
    Show-Msg ('网页模式：' + (Get-WebModeText)) 'dim'
    if ($mode -eq 'relay') {
        Show-Msg ('中继模式：本机没有后端令牌 {0}（只在服务器上），watch 事件只记在屏幕和本地日志，不写进会话 events.csv' -f $LocalTokenFile) 'warn'
    }
    # 中继模式下请求要经外网到服务器，超时放宽
    $hsTimeout = 1500
    if ($mode -ne 'local') { $hsTimeout = 3000 }
    # 后端可达时，重要事件同时写进正在运行的会话（Send-WatchNote）
    $script:WatchBeOk = [bool](Get-Http "$ViteLocal/health" $hsTimeout).ok
    $script:NoteState = ''
    $modeAt = Get-Date
    $t0 = Get-Date
    $prevDev = $null
    $prevPid = $null
    $prevOnline = $null
    $prevBe = $null
    $beGraceUntil = [datetime]::MinValue
    $flags = @{}          # Update-WatchFlag 记的上一次值：ft_perm / ft_src / fea_ok / fea_hz / user_present / app_focus / transport / battery_low
    $feaLowN = 0          # fea_hz 连续低于门槛的次数
    $batText = ''
    $batLow = $null
    $batAt = [datetime]::MinValue
    $appPid = ''
    $lastPid = ''         # 最近一次看到的 App pid（存崩溃日志时写进文件头）
    $missN = 0            # App 进程连续几轮不在：至少 2 轮（约 2–4 秒）才考虑自动重启
    $tokPid = ''          # 上次推令牌时的 App pid（Sync-LocalToken）
    $prevTokR = ''        # 上次推令牌的结果：只在变化时报一次
    $prevWebUp = $null    # 上一轮本机网页 9500 是否在监听（Test-WebListening）
    $adbKillAt = [datetime]::MinValue   # 上次因 adb 服务被堵住而结束 adb 进程的时刻（至少隔 30 秒）
    # lastAliveMs：最近一次看到 App 进程的本机时刻；watchStartMs：本次 watch 开始的本机时刻（都和 stop 标记比，见 Invoke-AutoRelaunch）
    $relaunch = @{ times = (New-Object System.Collections.ArrayList); last = $null; limitWarned = $false; idleNoted = $false
        stopNoted = $false; lastAliveMs = [int64]0; watchStartMs = [int64](Get-NowMs) }
    if ($script:WatchAutoRelaunch) {
        # 审查 2026-11-26：本次 watch 之前留下的 stop 标记不再挡自动重启，开头说一声
        $oldStop = Get-AppStopMarkMs
        if ($oldStop -gt 0 -and $oldStop -lt $relaunch.watchStartMs) {
            $at = ''
            try { $at = [DateTimeOffset]::FromUnixTimeMilliseconds($oldStop).LocalDateTime.ToString('MM-dd HH:mm:ss') } catch { }
            Show-Msg ('发现 {0} 的 stop 标记（{1}），早于本次 watch：不再挡自动重启（实验运行中 App 不在时会重启它）' -f $at, $AppStopFile) 'dim'
        }
    }
    $proxAt = [datetime]::MinValue   # 审查 2026-11-26：prox 记录为 off 时每 10 秒查一次后端是否在跑实验
    $proxRunWarned = $null
    try {
        while ($true) {
            $loop = Get-Date
            if ($Seconds -gt 0 -and ($loop - $t0).TotalSeconds -ge $Seconds) { break }
            Start-AdbServer
            $seg = @()
            # 2026-12-03：本机网页没开时不留隧道（原因见 Test-WebListening）
            $webUp = Test-WebListening
            if ($null -ne $prevWebUp -and $webUp -ne $prevWebUp) {
                if ($webUp) { Write-WatchEvent ('本机网页 {0} 已开始监听，重建隧道' -f $TunnelPort) }
                else { Write-WatchEvent ('本机网页 {0} 停了：撤掉隧道，等网页重新开了再建（网页没开时留着隧道会把 adb 服务堵死）' -f $TunnelPort) }
            }
            $prevWebUp = $webUp
            $st = Invoke-Adb -AdbArgs @('get-state') -TimeoutMs 5000
            $devOk = ($st.Out.Trim() -eq 'device')
            # adb 服务已经被堵住（get-state 超时）而网页没开：结束 adb 进程，下一轮重新拉起服务（隧道随之消失，网页没开就不再建）
            if ($st.TimedOut -and -not $webUp -and ((Get-Date) - $adbKillAt).TotalSeconds -ge 30) {
                $adbKillAt = Get-Date
                Get-Process -Name adb -ErrorAction SilentlyContinue | Stop-Process -Force -ErrorAction SilentlyContinue
                Write-WatchEvent ('adb 服务没有响应（本机网页 {0} 没开，隧道里的连接占住了它）：已结束 adb 进程，下一轮重新连接' -f $TunnelPort)
            }
            if ($null -ne $prevDev -and $devOk -ne $prevDev) {
                if ($devOk) { Write-WatchEvent '设备恢复连接（adb）' -Note } else { Write-WatchEvent ('设备断开（数据线 / adb 服务）：{0}' -f $st.Text) -Note }
            }
            $prevDev = $devOk
            if ($devOk) {
                $seg += '设备ok'
                if (-not $webUp) {
                    if (Test-Reverse) { Remove-Reverse }
                    $seg += '隧道停(网页未开)'
                } elseif (Test-Reverse) {
                    $seg += '隧道ok'
                } elseif (Add-Reverse) {
                    Write-WatchEvent ('隧道 tcp:{0} 丢失，已重建' -f $TunnelPort) -Note
                    $seg += '隧道重建'
                } else {
                    Write-WatchEvent ('隧道 tcp:{0} 丢失，重建失败' -f $TunnelPort) -Note -Level 'error'
                    $seg += '隧道--'
                }
                $appPid = Get-AppPid
                if ($null -ne $prevPid -and $appPid -ne $prevPid) {
                    if (-not $appPid) { Write-WatchEvent ('App 进程退出（原 pid {0}）' -f $prevPid) -Note }
                    elseif (-not $prevPid) { Write-WatchEvent ('App 已启动 pid {0}' -f $appPid) -Note }
                    else { Write-WatchEvent ('App 重启 pid {0} → {1}' -f $prevPid, $appPid) -Note }
                }
                $prevPid = $appPid
                if ($appPid) {
                    $missN = 0
                    $lastPid = $appPid
                    $relaunch.idleNoted = $false
                    $relaunch.stopNoted = $false
                    $relaunch.lastAliveMs = Get-NowMs
                    $seg += ('App:' + $appPid)
                } else {
                    $missN++
                    $seg += 'App--'
                }
                # 头显内开始（2026-12-03）：本机令牌变了（后端重启）就重推；App 换了进程也重推（重装会清掉数据目录）
                $tokR = Sync-LocalToken -Force:([bool]($appPid -and $appPid -ne $tokPid))
                if ($appPid) { $tokPid = $appPid }
                if ($tokR -eq 'pushed' -or ($tokR -ne 'same' -and $tokR -ne $prevTokR)) {
                    switch ($tokR) {
                        'pushed' { Write-WatchEvent '本机令牌已推到头显：待机画面可以直接「実験を開始」' }
                        'fail' { Write-WatchEvent '本机令牌推到头显失败：头显内开始暂时不可用，30 秒后重试' }
                        'cleared' { Write-WatchEvent '中继模式：已删掉头显上的旧本机令牌（头显内开始只在本机有后端时可用）' }
                        default { }
                    }
                }
                if ($tokR -ne 'same') { $prevTokR = $tokR }
            } else {
                $seg += '设备--'
            }

            # 经本机网页读头显回报（与头显走同一个 9500；只读接口不需要登录）
            $h = Get-Http "$ViteLocal/api/stimlib/playback/headset" $hsTimeout
            $beOk = [bool]($h.ok -and $h.data)
            # 先 watch 后开网页时模式还判断不了：网页通了（最多每 10 秒）重判一次，决定 watch 事件能不能写进会话
            if ($beOk -and $script:WebMode -eq 'unknown' -and ((Get-Date) - $modeAt).TotalSeconds -ge 10) {
                $modeAt = Get-Date
                $mode = Resolve-WebMode -Force
                if ($mode -ne 'unknown') {
                    Write-WatchEvent ('网页模式：' + (Get-WebModeText))
                    if ($mode -eq 'local') { $hsTimeout = 1500 }
                }
            }
            # 后端自己请求失败（例如重启后端那几秒）单独报，不算成头显回报中断
            if ($null -eq $prevBe -or $beOk -ne $prevBe) {
                if (-not $beOk) {
                    $why = '：这段时间看不到头显回报，不代表头显掉线'
                    if ($script:WebMode -eq 'relay') { $why = '：中继模式下可能是本机到服务器的网络断了；这段时间看不到头显回报，不代表头显掉线' }
                    Write-WatchEvent ('后端请求失败（{0}）{1}' -f (Get-HttpFailText $h "$ViteLocal/api/stimlib/playback/headset"), $why)
                } elseif ($null -ne $prevBe) {
                    Write-WatchEvent '后端恢复可达'
                    $beGraceUntil = (Get-Date).AddSeconds(3)
                }
            }
            $prevBe = $beOk
            $script:WatchBeOk = $beOk
            $online = $false
            $hsText = ''
            $D = $null
            if ($beOk) {
                $D = $h.data
                $age = Get-Prop $D 'age_s'
                $online = ($null -ne $age -and [double]$age -lt 3)
                $hsText = Format-HeadsetLine $D
                # 后端刚恢复的几秒里 App 可能还没来得及回报（后端重启后 age_s 为空），先不判断在线变化
                if ((Get-Date) -ge $beGraceUntil) {
                    if ($null -ne $prevOnline -and $online -ne $prevOnline) {
                        if ($online) { Write-WatchEvent '头显回报恢复' -Note }
                        else { Write-WatchEvent '头显回报中断（后端正常，但 >3 秒没收到 playback/status：App 退出 / 隧道或网络断 / 头显休眠）' -Note }
                    }
                    $prevOnline = $online
                }
            } else {
                $hsText = Get-HttpFailText $h '后端'
            }

            # App 焦点（约定 1.5 app_focus / app_paused）：后端保留最后已知值，App 挂起后停报也照样判断
            # （挂起时最后一次回报带 app_paused=true）；旧版 App 没有这两个字段，跳过
            if ($beOk) {
                $af = Get-Prop $D 'app_focus'
                $apz = Get-Prop $D 'app_paused'
                if ($null -ne $af -or $null -ne $apz) {
                    $focused = ($af -ne $false) -and ($apz -ne $true)
                    Update-WatchFlag $flags 'app_focus' $focused (-not $focused) 'App 失去焦点（app_focus=false / app_paused=true）：按了 Meta 键或系统菜单 / 弹窗挡住了 App，blendshape 停止；后端会以 app_unfocused 自动暂停，让受试者再按一次 Meta 键回到 App' 'App 回到前台（app_focus=true）'
                }
            }

            # 头显回报的质量字段（约定 1.5 / 开始前检查 2.3）：只在 App 在线时判断，旧版 App 没有的字段跳过
            $appBat = $null
            if ($online) {
                $up = Get-Prop $D 'user_present'
                if ($null -ne $up) { Update-WatchFlag $flags 'user_present' ([bool]$up) (-not $up) '头显被摘下（user_present=false）' '头显已戴上（user_present=true）' }
                $fp = Get-Prop $D 'ft_perm'
                if ($null -ne $fp) { Update-WatchFlag $flags 'ft_perm' ([bool]$fp) (-not $fp) '面部追踪权限 ft_perm=false：采不到 blendshape → quest.ps1 grant 后重新 launch' '面部追踪权限已授予（ft_perm=true）' }
                $tr = [string](Get-Prop $D 'transport')
                $cmo = [string](Get-Prop $D 'conn_mode')
                if ($tr -or $cmo) {
                    # 2026-11-26 起只走 USB：新版 App 的 transport / conn_mode 恒为 usb。不是 usb（第一次看到就不是也算）记警告：
                    # 头显装的是旧版 APK（还会走 Wi-Fi / 切到服务器地址），或旧版 App 被 intent / backend_url.txt 覆盖了地址
                    $trv = $tr
                    if (-not $trv) { $trv = $cmo }
                    elseif ($cmo -and $cmo -ne $tr) { $trv = 'transport={0} conn_mode={1}' -f $tr, $cmo }
                    $notUsb = (($tr -and $tr -ne 'usb') -or ($cmo -and $cmo -ne 'usb'))
                    $oldTr = [string]$flags['transport']
                    $txt = '连接方式 {0}（backend_url={1}）' -f $trv, (Get-Prop $D 'backend_url')
                    if ($oldTr) { $txt = '连接方式 {0} → {1}（backend_url={2}）' -f $oldTr, $trv, (Get-Prop $D 'backend_url') }
                    $badTxt = $txt + '：不是 usb（2026-11-26 起只允许 USB）——头显装的是旧版 APK，或 intent / backend_url.txt 覆盖了地址；install 新版后重新 up'
                    Update-WatchFlag $flags 'transport' $trv $notUsb $badTxt $txt -Note
                }
                if ($up -eq $false) {
                    # 没戴时面部数据本来就没有：不判断 ft_src / fea_ok / fea_hz，免得一摘头显刷出一串事件
                    $feaLowN = 0
                } else {
                    $fs = [string](Get-Prop $D 'ft_src')
                    if ($fs) {
                        $why = '没有面部数据'
                        if ($fs -eq 'audio') { $why = '音频驱动的面部数据，不计覆盖率' }
                        Update-WatchFlag $flags 'ft_src' $fs ($fs -ne 'visual') ('面部数据来源 ft_src={0}（{1}；开始前检查要求 visual）' -f $fs, $why) '面部数据来源恢复为 visual'
                    }
                    $fo = Get-Prop $D 'fea_ok'
                    if ($null -ne $fo) { Update-WatchFlag $flags 'fea_ok' ([bool]$fo) (-not $fo) 'App 回报 fea_ok=false：2 秒内没有有效的面部数据' 'fea_ok 恢复为 true' }
                    # fea_hz 只认新版 App 自己报的值（有 instance_id）；旧后端会拿后端实收速率顶替（空闲时为 0），不判断
                    $hz = Get-Prop $D 'fea_hz'
                    $appHz = ([bool](Get-Prop $D 'instance_id')) -and ($null -ne $D.PSObject.Properties['fea_hz_recv'])
                    if ($appHz -and $null -ne $hz) {
                        if ([double]$hz -lt $MinFeaHz) { $feaLowN++ } else { $feaLowN = 0 }
                        # 连续 3 次（约 6 秒）低于门槛才报：App 刚启动时它的 5 秒统计窗口还没填满
                        if ($feaLowN -ge 3) { Update-WatchFlag $flags 'fea_hz' 'low' $true ('blendshape 采样率 {0} Hz，低于开始前检查门槛 {1} Hz' -f $hz, $MinFeaHz) }
                        elseif ($feaLowN -eq 0) { Update-WatchFlag $flags 'fea_hz' 'ok' $false '' ('blendshape 采样率恢复到 {0} Hz' -f $hz) }
                    }
                }
                $v = Get-Prop $D 'battery'
                if ($null -ne $v -and [double]$v -ge 0) {
                    $appBat = [double]$v
                    $bs = [string](Get-Prop $D 'battery_state')
                    $batLow = ($appBat -lt 0.3 -and $bs -ne 'Charging' -and $bs -ne 'Full')
                }
            }
            # App 没回报电量（旧版 / 离线 / 未知）时，每 30 秒用 adb 补一次
            if ($null -eq $appBat -and $devOk) {
                if (((Get-Date) - $batAt).TotalSeconds -ge 30) {
                    $bb = ConvertFrom-Battery ((Invoke-Shell -Cmd 'dumpsys battery' -TimeoutMs 8000).Out)
                    $batText = ''
                    if ($null -ne $bb.level) {
                        $batText = '电量(adb){0}%' -f $bb.level
                        $batLow = ($bb.level -lt 30 -and -not (Test-BatteryCharging $bb))
                        if (Test-BatteryCharging $bb) { $batText += '(充)' }
                        elseif (Test-BatteryPluggedNotCharging $bb) { $batText += '(插电未充)' }
                        if ($batLow) { $batText += '(低!)' }
                    }
                    $batAt = Get-Date
                }
                if ($batText) { $hsText += (' ' + $batText) }
            }
            if ($null -ne $batLow) { Update-WatchFlag $flags 'battery_low' $batLow $batLow '电量低于 30% 且没在充电' '电量已回到 30% 以上或开始充电' -Note }

            # 审查 2026-11-26：距离传感器记录为停用（prox off）时开始了实验 → 摘下头显不会触发 user_absent 自动暂停。
            # 中继模式下后端的开始前检查读的是服务器上的 prox_state.json，看不到笔记本上的 prox off，这里是唯一的提醒
            if ($beOk -and ((Get-Date) - $proxAt).TotalSeconds -ge 10) {
                $proxAt = Get-Date
                if (Get-ProxWarnText) {
                    $pbx = Get-RunState
                    if (Test-RunActive $pbx) {
                        $sidx = [string](Get-Prop (Get-Prop $pbx 'run') 'session_id')
                        if ($sidx -ne $proxRunWarned) {
                            $proxRunWarned = $sidx
                            Write-WatchEvent ('实验在运行，但距离传感器记录为停用（prox off）：摘下头显不会自动暂停。暂停实验 → quest.ps1 prox on（头显要戴着或挡住传感器，否则会休眠）→ 继续') -Note -Level 'error'
                        }
                    }
                }
            }

            $line = '{0} {1} | {2}' -f $loop.ToString('HH:mm:ss'), ($seg -join ' '), $hsText
            if ($online -and $devOk) { Show-Msg $line 'ok' } elseif ($devOk) { Show-Msg $line 'warn' } else { Show-Msg $line 'error' }
            if ($LogFile) { try { Add-Content -Path $LogFile -Value ($loop.ToString('yyyy-MM-dd ') + $line) -Encoding UTF8 } catch { } }

            # 自动重启：设备在、App 进程连续 2 轮不在、后端可达且 3 秒没收到回报（还在回报说明进程其实活着）
            if ($script:WatchAutoRelaunch -and $devOk -and (-not $appPid) -and $missN -ge 2 -and $beOk -and (-not $online)) {
                Invoke-AutoRelaunch -S $relaunch -OldPid $lastPid
            }

            $left = 2000 - [int]((Get-Date) - $loop).TotalMilliseconds
            if ($left -gt 0) { Start-Sleep -Milliseconds $left }
        }
    } finally {
        [void](Set-KeepAwake $false)
        Show-Msg 'watch 已退出（已撤销阻止睡眠）。' 'dim'
    }
    return 0
}

function Invoke-Logs {
    $lim = ''
    if ($Seconds -gt 0) { $lim = '，{0} 秒后自动结束' -f $Seconds }
    Show-Msg ('== logs：logcat（Unity 标签 + 本包进程 + 崩溃），Ctrl+C 退出{0} ==' -f $lim) 'title'
    $appPid = Get-AppPid
    if ($appPid) { Show-Msg ('App pid {0}' -f $appPid) 'dim' } else { Show-Msg 'App 当前未运行（启动后会自动跟上）' 'dim' }
    # 最近出现过的本包 pid（含已死的实例）：回放历史时 pidof 拿不到崩溃那个进程，靠系统行里的 pid 补上
    $pids = New-Object System.Collections.Generic.List[string]
    if ($appPid) { $pids.Add($appPid) }
    # 系统日志刷得很快（App 在跑时约 0.1 秒一行），launch 失败后 10 多秒再看，300 行早就翻过去了
    $p = Start-Logcat '2000'
    if ($null -eq $p) { return 1 }
    $t0 = Get-Date
    $pidAt = Get-Date
    $task = $null
    $re = New-Object System.Text.RegularExpressions.Regex('^\S+\s+\S+\s+(\d+)\s+\d+\s+([VDIWEFA])\s+(.*?)\s*:\s')
    $lifeTags = @('ActivityManager', 'ActivityTaskManager', 'AndroidRuntime', 'DEBUG', 'libc', 'CRASH', 'Zygote', 'libprocessgroup')
    # 从系统行里认出本包的 pid：「Start proc 123:pkg/u0a78」「Killing 123:pkg/…」「Process pkg (pid 123) has died」
    # 「Process: pkg, PID: 123」（Java 崩溃）「pid: 123, tid: …, name: … >>> pkg <<<」（原生崩溃 tombstone）
    $pk = [regex]::Escape($Pkg)
    $rePid = New-Object System.Text.RegularExpressions.Regex(
        ('\b(\d+):{0}(?=[/:\s]|$)|{0} \(pid (\d+)\)|Process: {0}, PID: (\d+)|pid: (\d+), tid: \d+, name: .*>>> {0}' -f $pk))
    try {
        while ($true) {
            if ($Seconds -gt 0 -and ((Get-Date) - $t0).TotalSeconds -ge $Seconds) { break }
            if ($null -eq $p) {
                # 断线后每 2 秒重连一次（adb 服务被别的程序重启、拔线都会让 logcat 退出）
                Start-Sleep -Seconds 2
                Start-AdbServer
                $p = Start-Logcat '1'
                if ($null -ne $p) { Show-Msg ('--- {0} logcat 已重连 ---' -f (Get-Date).ToString('HH:mm:ss')) 'title' }
                continue
            }
            if (((Get-Date) - $pidAt).TotalSeconds -ge 3) {
                $np = Get-AppPid
                if ($np -ne $appPid) {
                    if ($np) { Show-Msg ('--- App pid {0} ---' -f $np) 'title' } else { Show-Msg '--- App 进程已退出 ---' 'title' }
                    $appPid = $np
                    if ($np -and -not $pids.Contains($np)) {
                        $pids.Add($np)
                        while ($pids.Count -gt 8) { $pids.RemoveAt(0) }
                    }
                }
                $pidAt = Get-Date
            }
            if ($null -eq $task) { $task = $p.StandardOutput.ReadLineAsync() }
            if (-not $task.Wait(300)) { continue }
            $line = $task.Result
            $task = $null
            if ($null -eq $line) {
                Show-Msg ('--- {0} logcat 断开（拔线 / adb 服务重启），重连中… ---' -f (Get-Date).ToString('HH:mm:ss')) 'warn'
                try { $p.Dispose() } catch { }
                $p = $null
                continue
            }
            $m = $re.Match($line)
            if (-not $m.Success) { continue }
            $lpid = $m.Groups[1].Value
            $lvl = $m.Groups[2].Value
            $tag = $m.Groups[3].Value
            $sysPkg = ($line.Contains($Pkg) -and $lifeTags -contains $tag)
            if ($sysPkg) {
                # 一看到 Start proc 等行就记下新 pid，不等 3 秒一次的 pidof；只留最近 8 个
                $pm = $rePid.Match($line)
                if ($pm.Success) {
                    for ($gi = 1; $gi -le 4; $gi++) {
                        $g = $pm.Groups[$gi]
                        if ($g.Success -and -not $pids.Contains($g.Value)) {
                            $pids.Add($g.Value)
                            while ($pids.Count -gt 8) { $pids.RemoveAt(0) }
                        }
                    }
                }
            }
            # 保留：Unity 标签、本包（含已死实例）进程的所有行、系统里关于本包的启动/退出/崩溃行、
            # 任何进程的 Java / Unity 崩溃（AndroidRuntime、CRASH 的 E/F 行：FATAL EXCEPTION 在「Process: pkg」之前，
            # 回放历史时那会儿还不知道 pid）、原生崩溃（DEBUG / libc 的 F 行）。
            # 其他提到包名的系统行（VrGuardianService / AppManagerInternal 等每 0.1 秒刷一次）一律不要
            $keep = ($tag -eq 'Unity') -or $pids.Contains($lpid) -or $sysPkg -or
                (($lvl -eq 'E' -or $lvl -eq 'F') -and ($tag -eq 'AndroidRuntime' -or $tag -eq 'CRASH')) -or
                ($lvl -eq 'F' -and ($tag -eq 'DEBUG' -or $tag -eq 'libc'))
            if (-not $keep) { continue }
            if ($lvl -eq 'E' -or $lvl -eq 'F') { Show-Msg $line 'error' }
            elseif ($lvl -eq 'W') { Show-Msg $line 'warn' }
            else { Write-Host $line }
        }
    } finally {
        if ($null -ne $p) {
            try { if (-not $p.HasExited) { $p.Kill() } } catch { }
            try { $p.Dispose() } catch { }
        }
    }
    return 0
}

function Start-Logcat {
    # 起一个 adb logcat 子进程（stdout 重定向、UTF-8）；-T 是先回放的历史行数
    param([string]$Tail = '300')
    $psi = New-Object System.Diagnostics.ProcessStartInfo
    $psi.FileName = $script:Adb
    $psi.Arguments = Join-CmdArgs @('-s', $script:Serial, 'logcat', '-v', 'threadtime', '-T', $Tail)
    $psi.UseShellExecute = $false
    $psi.CreateNoWindow = $true
    $psi.RedirectStandardOutput = $true
    $psi.RedirectStandardError = $true
    $psi.StandardOutputEncoding = [System.Text.Encoding]::UTF8
    $p = New-Object System.Diagnostics.Process
    $p.StartInfo = $psi
    try { [void]$p.Start() } catch {
        Show-Msg ('启动 logcat 失败：{0}' -f $_.Exception.Message) 'error'
        return $null
    }
    return $p
}

# ── 子命令：up ───────────────────────────────────────────────────────
function Invoke-Up {
    $rc = Invoke-Doctor
    # 权限缺失由下面的 grant 修；头显→后端不通由 tunnel 那步再验证
    $blocking = @($script:DoctorErrKeys | Where-Object { $_ -ne 'ft_perm' -and $_ -ne 'reach' })
    if (@($script:DoctorErrKeys | Where-Object { $_ -eq 'device' -or $_ -eq 'adb' }).Count -gt 0) { return 1 }
    if ($blocking.Count -gt 0) {
        if (-not $Force) {
            Show-Msg ('doctor 有错误（{0}），已停止。修好后重试，或加 -Force 跳过。' -f ($blocking -join ', ')) 'error'
            return 1
        }
        Show-Msg ('doctor 有错误（{0}），-Force 继续。' -f ($blocking -join ', ')) 'warn'
    }
    # 审查 2026-11-26：up 是每场采集的入口。距离传感器记录为停用时，摘下头显不会触发 user_absent 自动暂停；
    # 中继模式下后端的开始前检查看不到笔记本上的 prox 状态，所以这里拦下（桌面调试确实要停用时加 -Force）
    $pxw = Get-ProxWarnText
    if ($pxw) {
        if (-not $Force) {
            Show-Msg ($pxw + '。已停止：先运行 quest.ps1 prox on（头显要戴着或挡住传感器）；桌面调试确实要停用时加 -Force。') 'error'
            return 1
        }
        Show-Msg '距离传感器记录为停用，-Force 继续（只用于桌面调试）。' 'warn'
    }
    Write-Host ''
    if ($script:DoctorNeedGrant) {
        $g = Invoke-Grant
        if ($g -ne 0 -and -not $Force) {
            Show-Msg 'FACE_TRACKING 授权失败，采不到 blendshape，已停止（-Force 可跳过）。' 'error'
            return 1
        }
        Write-Host ''
    }
    # 审查 2026-11-26：实验运行中重跑 up（watch 窗口被误关）时，App 还活着就不要 am start -S 把它杀掉：
    # 只确认隧道，直接进入 watch -AutoRelaunch
    $pbU = Get-RunState
    $livePid = ''
    if (Test-RunActive $pbU) { $livePid = Get-AppPid }
    if ($livePid) {
        # -Force 也不重启（up 的 -Force 只用来跳过 doctor / prox 检查）；确实要重启用 launch -Usb -Force
        Show-Msg ('后端正在运行实验（{0}），App 在运行（pid {1}）：不重启 App（am start -S 会中断当前试次），只检查隧道后进入 watch。' -f (Format-RunText $pbU), $livePid) 'warn'
        if ((Invoke-Tunnel) -ne 0) { Show-Msg '隧道检查没通过：watch 每 2 秒会重建隧道，同时看头显回报。' 'warn' }
    } else {
        $l = Invoke-Launch -Mode 'usb'
        if ($l -ne 0) { return 1 }
    }
    Write-Host ''
    # up 是每场采集的入口：没给 -LogFile 时默认按天写到 QuestProScene\Logs（已被 .gitignore 忽略），
    # 事后对照 events.csv 解释掉线 / 隧道重建 / blendshape 异常的空档
    if (-not $LogFile) { $script:LogFile = [IO.Path]::Combine($DefaultLogDir, ('watch_{0}.log' -f (Get-Date).ToString('yyyyMMdd'))) }
    # up 默认 watch -AutoRelaunch（规格 v3 N）：实验运行中 App 崩了自动存 logcat 并重启；-NoAutoRelaunch 关掉
    $script:WatchAutoRelaunch = -not $NoAutoRelaunch
    return (Invoke-Watch)
}

# ── 子命令：backup ───────────────────────────────────────────────────
function Format-Bytes {
    param($N)
    try { $n = [double]$N } catch { return [string]$N }
    if ($n -ge 1GB) { return ('{0:N2} GB' -f ($n / 1GB)) }
    if ($n -ge 1MB) { return ('{0:N1} MB' -f ($n / 1MB)) }
    if ($n -ge 1KB) { return ('{0:N0} KB' -f ($n / 1KB)) }
    return ('{0} B' -f $n)
}

function Format-BackupLine {
    # 进度行（use_stimlib/backup.py status()：state / phase / current_target / files_* / bytes_* / sessions_* / n_errors …）。
    # 只列存在的字段，后端改了字段名也不会报错
    param($D)
    $parts = @()
    foreach ($k in @('state', 'phase', 'current_target')) {
        $v = Get-Prop $D $k
        if ($null -ne $v -and "$v" -ne '' -and -not ($v -is [System.Management.Automation.PSCustomObject]) -and -not ($v -is [array])) { $parts += ('{0}={1}' -f $k, $v) }
    }
    $fd = Get-Prop $D 'files_done'
    $ft = Get-Prop $D 'files_total'
    if ($null -ne $fd -and $null -ne $ft) { $parts += ('文件 {0}/{1}' -f $fd, $ft) }
    elseif ($null -ne $ft) { $parts += ('文件共 {0}' -f $ft) }
    $bd = Get-Prop $D 'bytes_done'
    $bt = Get-Prop $D 'bytes_total'
    if ($null -ne $bd -and $null -ne $bt) { $parts += ('{0} / {1}' -f (Format-Bytes $bd), (Format-Bytes $bt)) }
    elseif ($null -ne $bd) { $parts += (Format-Bytes $bd) }
    $fc = Get-Prop $D 'files_copied'; if ($null -ne $fc) { $parts += ('新复制 {0}' -f $fc) }
    $fs = Get-Prop $D 'files_skipped'; if ($null -ne $fs) { $parts += ('未变跳过 {0}' -f $fs) }
    $sv = Get-Prop $D 'sessions_verified'
    $st = Get-Prop $D 'sessions_total'
    if ($null -ne $sv -and $null -ne $st) { $parts += ('会话校验 {0}/{1}' -f $sv, $st) }
    $ne = Get-Prop $D 'n_errors'; if ($null -ne $ne -and [int]$ne -gt 0) { $parts += ('错误 {0}' -f $ne) }
    $nf = Get-Prop $D 'n_sessions_failed'; if ($null -ne $nf -and [int]$nf -gt 0) { $parts += ('会话校验失败 {0}' -f $nf) }
    if ($parts.Count -eq 0) { return (Format-Val $D) }
    return ($parts -join '  ')
}

function Test-BackupRunning {
    param($D)
    if ($null -eq $D) { return $false }
    if ((Get-Prop $D 'running') -eq $true) { return $true }
    $s = [string](Get-Prop $D 'state')
    if (-not $s) { $s = [string](Get-Prop $D 'status') }
    return (@('running', 'copying', 'verifying', 'starting', 'queued') -contains $s.ToLower())
}

function Invoke-Backup {
    # 规格 v3 G / N：让后端备份采集数据（POST /api/stimlib/backup，带 X-Local-Token），再轮询 /api/stimlib/backup/status。
    # 备份在后端线程里跑：Ctrl+C 只停止本脚本的进度显示，备份照常继续（网页 ⑥ 也能看状态）
    Show-Msg '== backup：备份采集数据（后端 /api/stimlib/backup） ==' 'title'
    # 中继模式（规格 v3 P3）：数据和本机令牌都只在服务器上，笔记本上不能备份；本机令牌也绝不经网页发往服务器
    if ((Resolve-WebMode -Force) -eq 'relay') {
        Show-Msg ('跳过：{0}。' -f (Get-WebModeText)) 'warn'
        Show-Msg ('backup 只能在服务器上运行（采集数据和本机令牌 {0} 都在服务器上）：到服务器上运行 quest.ps1 backup，或在网页 ⑥ 点「备份」（经本机网页登录后照样能用）。' -f $LocalTokenFile) 'warn'
        return 1
    }
    $stUrl = "$BackendLocal/api/stimlib/backup/status"
    $st = Get-Http $stUrl 5000
    if ($st.status -eq 404) {
        Show-Msg '后端没有 /api/stimlib/backup：旧后端（新代码要重启后端才生效）。' 'error'
        return 1
    }
    if ($st.ok -and (Test-BackupRunning $st.data)) {
        Show-Msg '已有一次备份在进行，接着显示它的进度。' 'warn'
    } else {
        if (-not $st.ok -and $st.status -eq 0) {
            Show-Msg ((Get-HttpFailText $st $stUrl) + '：先运行 start.bat。') 'error'
            return 1
        }
        $body = @{}
        $conf = @()
        if ($st.ok -and $st.data) { $conf = @(Get-Prop $st.data 'configured_targets' | Where-Object { $_ }) }
        if ($Arg) {
            # 后端只接受 conf.ini [backup] targets 里已配置的目标（只备份这一个）
            $body = @{ targets = @($Arg) }
            Show-Msg ('目标：{0}（必须是 conf.ini [backup] targets 里配置的一个）' -f $Arg)
        } elseif ($conf.Count -gt 0) {
            Show-Msg ('目标：{0}（conf.ini [backup] targets）' -f ($conf -join '；'))
        } else {
            Show-Msg '目标：conf.ini [backup] targets'
        }
        $r = Invoke-Http -Url "$BackendLocal/api/stimlib/backup" -Method 'POST' -Body $body -TimeoutMs 15000
        if (-not $r.ok) {
            Show-Msg ('备份没有开始：' + (Get-HttpFailText $r 'POST /api/stimlib/backup')) 'error'
            if ($r.status -eq 409) { Show-Msg '（实验运行中不能备份；或已有备份在跑）' 'dim' }
            return 1
        }
        Show-Msg '后端已开始备份。' 'ok'
        if ($r.data) { Show-Msg ('  ' + (Format-BackupLine $r.data)) 'dim' }
    }
    $awake = Set-KeepAwake $true
    $t0 = Get-Date
    $lastLine = ''
    $final = $null
    $failN = 0
    try {
        while ($true) {
            Start-Sleep -Seconds 2
            $s = Get-Http $stUrl 5000
            if (-not ($s.ok -and $s.data)) {
                $failN++
                if ($failN -ge 5) {
                    Show-Msg ('读不到备份状态：' + (Get-HttpFailText $s $stUrl)) 'error'
                    return 1
                }
                continue
            }
            $failN = 0
            $line = Format-BackupLine $s.data
            if ($line -ne $lastLine) {
                Show-Msg ('{0} {1}' -f (Get-Date).ToString('HH:mm:ss'), $line)
                $lastLine = $line
            }
            if (-not (Test-BackupRunning $s.data)) { $final = $s.data; break }
            if ($Seconds -gt 0 -and ((Get-Date) - $t0).TotalSeconds -ge $Seconds) {
                Show-Msg ('{0} 秒到了，停止等待；备份仍在后端继续，之后再运行 backup 或在网页 ⑥ 查看。' -f $Seconds) 'warn'
                return 0
            }
        }
    } finally {
        if ($awake) { [void](Set-KeepAwake $false) }
    }
    Write-Host ''
    Show-Msg '== 备份结果（/api/stimlib/backup/status） ==' 'title'
    # 只打印结论相关的字段；last（上一次）/ configured_targets 之类不打印
    $shown = 0
    foreach ($k in @('state', 'ok', 'message', 'targets', 'started_ms', 'finished_ms', 'files_total', 'files_copied', 'files_skipped',
            'bytes_copied', 'sessions_total', 'sessions_verified', 'n_sessions_failed', 'n_errors', 'error', 'verified')) {
        $v = Get-Prop $final $k
        if ($null -eq $v) { continue }
        if ($k -like '*_ms' -and $v) { try { $v = [DateTimeOffset]::FromUnixTimeMilliseconds([int64]$v).LocalDateTime.ToString('yyyy-MM-dd HH:mm:ss') } catch { } }
        if ($k -like 'bytes_*') { $v = Format-Bytes $v }
        Write-Host ('  {0} = {1}' -f $k, (Format-Val $v))
        $shown++
    }
    $res = Get-Prop $final 'results'
    if ($res -is [System.Management.Automation.PSCustomObject]) {
        foreach ($p in $res.PSObject.Properties) { Write-Host ('  results[{0}] = {1}' -f $p.Name, (Format-Val $p.Value)) }
    }
    foreach ($k in @('sessions_failed', 'errors')) {
        $list = @(Get-Prop $final $k | Where-Object { $null -ne $_ })
        if ($list.Count -eq 0) { continue }
        Show-Msg ('  {0}（前 {1} 条）：' -f $k, [math]::Min(10, $list.Count)) 'warn'
        foreach ($e in ($list | Select-Object -First 10)) { Show-Msg ('    ' + (Format-Val $e)) 'warn' }
    }
    if ($shown -eq 0) { Write-ObjectLines $final }
    $bad = $false
    if ((Get-Prop $final 'ok') -eq $false) { $bad = $true }
    $stf = [string](Get-Prop $final 'state')
    if ($stf -eq 'failed' -or $stf -eq 'aborted') { $bad = $true }
    if (Get-Prop $final 'error') { $bad = $true }
    $ne = Get-Prop $final 'n_errors'
    if ($null -ne $ne -and [int]$ne -gt 0) { $bad = $true }
    $nf = Get-Prop $final 'n_sessions_failed'
    if ($null -ne $nf -and [int]$nf -gt 0) { $bad = $true }
    $errs = Get-Prop $final 'errors'
    if ($errs -is [array] -and $errs.Count -gt 0) { $bad = $true }
    if ((Get-Prop $final 'verified') -eq $false) { $bad = $true }
    if ($bad) {
        Show-Msg '备份有错误或校验没通过（见上）。' 'error'
        return 1
    }
    Show-Msg '备份完成。' 'ok'
    return 0
}

function Show-Help {
    Write-Host @"
Quest Pro 设备脚本（接口约定 2026-11-22 第 5 节）

用法：powershell -NoProfile -ExecutionPolicy Bypass -File tools\quest.ps1 <子命令> [参数]

  doctor                           全面检查：电脑睡眠 / 合盖 / 待重启 / adb / 授权 / 型号系统 / 电量温度 / App 版本 / 权限 / Wi-Fi（只作信息）/
                                   隧道 / 后端 / 后端归属 / 头显经 USB 到后端（必须通）/ 本机网页的头显画面中继（/m1view/status）
  build                            Unity batchmode 构建 → QuestProScene\Builds\m1collect.apk（日志 build.log），
                                   并存档 Builds\archive\m1collect_<versionName>.apk + .sha256；
                                   BackendConfig.DefaultBaseUrl 不是 http://127.0.0.1:$TunnelPort、ServerUrl 与 PUBLIC_BASE_URL 不一致 /
                                   是局域网地址、或实验运行中时拒绝（-Force）
  install [-Apk path] [-Reinstall] adb install -r，装完自动 grant；签名冲突时用 -Reinstall（会清空 App 数据）；实验运行中拒绝（-Force）
  grant                            pm grant FACE_TRACKING、EYE_TRACKING
  tunnel                           adb reverse tcp:$TunnelPort tcp:$TunnelPort，并从头显侧验证
  launch [-Usb|-Url <u>] [-NoFailover]
                                   am start -S 启动 App 并传 backend_url；-Usb 先建隧道（正常用法）。-Url 只接受本机回环地址或 default；
                                   -Wifi 已删除（2026-11-26 起只走 USB）。新版 App 从不 failover，一律传 failover off（给旧版 APK），
                                   -NoFailover 只为兼容保留；App 回报的连接方式不是 usb 时警告；实验运行中 App 还活着时拒绝（-Force 强制）
  watch [-Seconds n] [-LogFile f] [-AutoRelaunch]
                                   守护：隧道丢了就重建，每 2 秒打印头显状态；掉线 / 摘下 / App 失焦 / blendshape 异常 / 低电量 /
                                   连接方式不是 usb 记为带时间戳的事件，
                                   重要事件在实验运行时写进会话 events.csv；运行期间阻止电脑睡眠；
                                   -AutoRelaunch：实验运行中 App 进程消失 → 存 logcat（Logs\crash_*.txt）→ 以 -Usb 重启（10 分钟内最多 3 次）
  logs [-Seconds n]                logcat，只看 Unity 与本包（含崩溃；先回放最近 2000 行）
  prox off|on                      停用 / 恢复距离传感器，状态记到 QuestProScene\Logs\prox_state.json（正式采集前要 prox on；
                                   实验运行中拒绝 prox off，-Force 强制）
  status [-Subject id]             打印头显状态和开始前检查（preflight）
  stop                             停止 App，并记下 Logs\app_stop.json：正在运行的 watch -AutoRelaunch 不再把它拉起来
                                   （之后重开的 watch、新开始的一场不受它影响；launch / up 撤销）
  backup [目标目录] [-Seconds n]    让后端备份采集数据并显示进度（目标为 conf.ini [backup] targets；给目录时只备份其中这一个；实验运行中不能备份）；
                                   只在服务器（本机有后端）上运行，中继模式下跳过
  up [-Seconds n] [-LogFile f] [-Force] [-NoAutoRelaunch] [-WaitDevice] [-NoFailover]
                                   doctor → grant（需要时）→ tunnel → launch -Usb → watch -AutoRelaunch；
                                   -WaitDevice：没有可用设备时先安静等待（start.bat 的 M1 HEADSET 窗口用）；
                                   watch 日志默认 QuestProScene\Logs\watch_yyyyMMdd.log。prox off 时拒绝（-Force）；
                                   实验运行中 App 还活着时不重启 App，直接进 watch；-NoFailover 只为兼容保留

通用：-Serial <序列号>（只连一台设备时可省略）
连接：2026-11-26 起只有 USB（Wi-Fi / 局域网已删除）：头显 → USB → 本机网页 http://127.0.0.1:$TunnelPort → 后端，头显画面同路。
网页：后端检查一律经本机网页。本机就是服务器（start.bat）或只跑中继网页（start_relay.bat，/api 反代到 BackendConfig.ServerUrl
      的服务器网页）；中继模式下 watch 事件不写进会话、backup 跳过（见 tools\README.md「连接方式」）
"@
}

# ── 入口 ─────────────────────────────────────────────────────────────
$oldEnc = $null
try {
    # 输出被重定向（管道 / 文件 / 其他程序采集）时用 UTF-8；在控制台里不动，避免改到用户窗口的代码页
    if ([Console]::IsOutputRedirected) {
        $oldEnc = [Console]::OutputEncoding
        [Console]::OutputEncoding = New-Object System.Text.UTF8Encoding($false)
    }
} catch { $oldEnc = $null }

$exitCode = 0
try {
    $cmd = $Command.ToLower()
    $known = @('doctor', 'build', 'install', 'grant', 'tunnel', 'launch', 'watch', 'logs', 'prox', 'status', 'stop', 'backup', 'up', 'help')
    if ($known -notcontains $cmd) {
        Show-Msg ('未知子命令：{0}' -f $Command) 'error'
        Show-Help
        $exitCode = 2
    } elseif ($cmd -eq 'help') {
        Show-Help
    } elseif ($cmd -eq 'launch' -and $Wifi) {
        # 2026-11-26：Wi-Fi 连接已删除。-Wifi 参数保留只为给出这条说明（不选设备、不动头显）
        Show-Msg $WifiRemovedText 'error'
        $exitCode = 2
    } else {
        $script:Adb = Find-Adb
        $needDevice = @('install', 'grant', 'tunnel', 'launch', 'watch', 'logs', 'prox', 'stop')
        $ready = $true
        if ($needDevice -contains $cmd) {
            if (-not $script:Adb) {
                Show-Msg '找不到 adb.exe（PATH / Unity Hub 编辑器 / %LOCALAPPDATA%\Android\Sdk 都没有），可设环境变量 ADB_PATH。' 'error'
                $ready = $false
            } else {
                Start-AdbServer
                $ready = Select-Device
            }
        }
        if (-not $ready) {
            $exitCode = 1
        } else {
            $mode = ''
            $n = 0
            if ($Usb) { $mode = 'usb'; $n++ }
            if ($Wifi) { $mode = 'wifi'; $n++ }
            if ($Url) { $mode = 'url'; $n++ }
            if ($cmd -eq 'launch' -and $n -gt 1) {
                Show-Msg '-Usb / -Url 只能选一个。' 'error'
                $r = 2
            } else {
                switch ($cmd) {
                    'doctor' { if (-not $script:Adb) { $r = Invoke-Doctor } else { Start-AdbServer; $r = Invoke-Doctor } }
                    'build' { $r = Invoke-Build }
                    'install' { $r = Invoke-Install }
                    'grant' { $r = Invoke-Grant }
                    'tunnel' { $r = Invoke-Tunnel }
                    'launch' { $r = Invoke-Launch -Mode $mode -TargetUrl $Url }
                    'watch' { $r = Invoke-Watch }
                    'logs' { $r = Invoke-Logs }
                    'prox' { $r = Invoke-Prox }
                    'status' { $r = Invoke-Status }
                    'stop' { $r = Invoke-Stop }
                    'backup' { $r = Invoke-Backup }
                    'up' {
                        if (-not $script:Adb) { $r = Invoke-Doctor } else {
                            Start-AdbServer
                            # -WaitDevice：先安静地等到有一台可用设备，再走 doctor → … → watch
                            if ($WaitDevice) { [void](Wait-Device) }
                            $r = Invoke-Up
                        }
                    }
                }
            }
            # 函数里漏到输出流的东西都不算返回值，只取最后一个
            $last = @($r) | Select-Object -Last 1
            try { $exitCode = [int]$last } catch { $exitCode = 1 }
        }
    }
} finally {
    if ($null -ne $oldEnc) { try { [Console]::OutputEncoding = $oldEnc } catch { } }
}
exit $exitCode
