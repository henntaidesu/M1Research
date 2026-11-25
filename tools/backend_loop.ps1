<#
.SYNOPSIS
  后端守护循环（规格 v3 N）：start.bat 在单独的「M1 BACKEND」窗口里运行它。python main.py 退出后 5 秒自动重启，
  每次启动 / 退出记到 CoreCode\backend\logs\backend_loop.log。

.DESCRIPTION
  用法（start.bat 会这样调，一般不用手动跑）：
    powershell -NoProfile -ExecutionPolicy Bypass -NoExit -File tools\backend_loop.ps1 [-Python <python.exe>] [-BackendDir <dir>] [-DelaySec 5]
    powershell -NoProfile -ExecutionPolicy Bypass -File tools\backend_loop.ps1 -Find
        只打印正在运行的守护循环的 PID（每行一个，没有就不输出），start.bat 用它在重新启动前结束旧的守护窗口

  * Ctrl+C：停止后端并退出循环（不再重启）。直接关窗口 = 后端立刻被杀：实验进行中不要关。
  * 后端退出（崩溃、被 taskkill、Python 异常退出）后 DelaySec 秒重启；连续 3 次启动后不到 30 秒就退出
    （端口被占、CUDA 不可用、配置错误这类每次都会失败的问题）时改为 30 秒重试一次，并提示看上面的报错。
  * 9501 已被别的进程监听时不启动 python（启动了也只会立刻失败），等它释放。
  * 后端自身的日志（RotatingFileHandler，CoreCode\backend\logs\backend.log）由后端代码负责；这里只记守护循环的启停。

  注意：本文件必须保存为 UTF-8 带 BOM（Windows PowerShell 5.1 否则按 GBK 读）；不用 &&、||、三元、??。
#>
[CmdletBinding()]
param(
    [string]$Python = '',
    [string]$BackendDir = '',
    [int]$DelaySec = 5,
    [int]$Port = 9501,
    [switch]$Find
)

# ── -Find：列出正在运行的守护循环（不含自己）──────────────────────────
if ($Find) {
    try {
        foreach ($p in @(Get-CimInstance Win32_Process -Filter "Name='powershell.exe' OR Name='pwsh.exe'" -ErrorAction Stop)) {
            if ($p.ProcessId -eq $PID) { continue }
            $cl = [string]$p.CommandLine
            if ($cl -match 'backend_loop\.ps1' -and $cl -notmatch '\s-Find\b') { Write-Output $p.ProcessId }
        }
    } catch { }
    exit 0
}

$RepoRoot = Split-Path -Parent $PSScriptRoot
if (-not $BackendDir) { $BackendDir = [IO.Path]::Combine($RepoRoot, 'CoreCode', 'backend') }
if (-not $Python) { $Python = 'python' }      # start.bat 已激活 conda 环境，PATH 里就是环境的 python
$LogDir = Join-Path $BackendDir 'logs'
$LoopLog = Join-Path $LogDir 'backend_loop.log'
$Title = 'M1 BACKEND – 実験中は閉じない / 实验中不要关闭'
$FastExitSec = 30        # 启动后不到这么多秒就退出，算「启动即失败」
$SlowDelaySec = 30       # 连续 3 次启动即失败后改用的重试间隔

function Write-LoopLog {
    # 屏幕 + backend_loop.log（UTF-8 无 BOM，追加）
    param([string]$Text, [string]$Color = 'Cyan')
    $line = '[{0}] {1}' -f (Get-Date).ToString('yyyy-MM-dd HH:mm:ss'), $Text
    Write-Host $line -ForegroundColor $Color
    try {
        if (-not (Test-Path -LiteralPath $LogDir)) { [void](New-Item -ItemType Directory -Force -Path $LogDir) }
        [IO.File]::AppendAllText($LoopLog, ($line + "`r`n"), (New-Object Text.UTF8Encoding $false))
    } catch { }
}

function Get-PortOwner {
    # 正在监听 $Port 的进程（pid + 名字）；没有返回空串
    try {
        $c = @(Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction Stop | Select-Object -First 1)
        if ($c.Count -eq 0) { return '' }
        $op = [int]$c[0].OwningProcess
        $pn = ''
        try { $pn = (Get-Process -Id $op -ErrorAction Stop).ProcessName } catch { }
        return ('PID {0} {1}' -f $op, $pn).Trim()
    } catch { return '' }
}

try { $Host.UI.RawUI.WindowTitle = $Title } catch { }
if (-not (Test-Path -LiteralPath (Join-Path $BackendDir 'main.py'))) {
    Write-LoopLog ('找不到 {0}\main.py，守护循环不启动。' -f $BackendDir) 'Red'
    exit 1
}
Set-Location -LiteralPath $BackendDir
Write-Host ''
Write-Host '  ================================================================' -ForegroundColor Yellow
Write-Host '   M1 后端窗口：实验进行中不要关闭（実験中は閉じないでください）' -ForegroundColor Yellow
Write-Host '   后端退出后会自动重启；Ctrl+C = 停止后端且不再重启' -ForegroundColor Yellow
Write-Host ('   守护日志：{0}' -f $LoopLog) -ForegroundColor Yellow
Write-Host '  ================================================================' -ForegroundColor Yellow
Write-Host ''

$n = 0
$fastN = 0
try {
    while ($true) {
        $owner = Get-PortOwner
        if ($owner) {
            Write-LoopLog ('端口 {0} 已被占用（{1}）：先不启动后端，{2} 秒后再看。是旧后端没退干净就结束它，或重新运行 start.bat' -f $Port, $owner, $SlowDelaySec) 'Yellow'
            Start-Sleep -Seconds $SlowDelaySec
            continue
        }
        $n++
        $t0 = Get-Date
        Write-LoopLog ('启动后端（第 {0} 次）：{1} main.py' -f $n, $Python) 'Green'
        $code = $null
        try {
            & $Python main.py
            $code = $LASTEXITCODE
        } catch {
            # 找不到 python 之类：& 直接抛异常
            Write-LoopLog ('启动失败：{0}' -f $_.Exception.Message) 'Red'
            $code = -1
        }
        $ran = [int]((Get-Date) - $t0).TotalSeconds
        if ($ran -lt $FastExitSec) { $fastN++ } else { $fastN = 0 }
        $delay = $DelaySec
        if ($fastN -ge 3) {
            $delay = $SlowDelaySec
            Write-LoopLog ('连续 {0} 次启动后不到 {1} 秒就退出：多半是端口被占、CUDA 不可用或配置错误，看上面的报错。改为 {2} 秒后重试。' -f $fastN, $FastExitSec, $delay) 'Red'
        }
        Write-LoopLog ('后端退出：exit code {0}，运行了 {1} 秒；{2} 秒后自动重启（Ctrl+C 取消）' -f $code, $ran, $delay) 'Yellow'
        Start-Sleep -Seconds $delay
    }
} finally {
    Write-LoopLog '守护循环结束（Ctrl+C）：后端不会再自动重启。重新运行 start.bat 启动。' 'Yellow'
    try { $Host.UI.RawUI.WindowTitle = 'M1 BACKEND（已停止 / 停止中）' } catch { }
}
