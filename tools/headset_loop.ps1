<#
.SYNOPSIS
  头显守护窗口（2026-12-03）：start.bat 在单独的「M1 HEADSET」窗口里运行它。循环运行 quest.ps1 up -WaitDevice：
  头显没插就安静地等；插上后 doctor → 授权 → USB 隧道 → 启动 App → watch -AutoRelaunch；up 出错退出时 30 秒后重试。

.DESCRIPTION
  用法（start.bat 会这样调，一般不用手动跑）：
    powershell -NoProfile -ExecutionPolicy Bypass -NoExit -File tools\headset_loop.ps1 [-RetrySec 30]
    powershell -NoProfile -ExecutionPolicy Bypass -File tools\headset_loop.ps1 -Find
        只打印正在运行的头显守护的 PID（每行一个，没有就不输出）：本脚本，以及任何正在运行 quest.ps1 up / watch 的
        PowerShell（手动开的也算）。start.bat 用它避免两个 watch 同时守护同一台头显（两边都会重建隧道、自动重启 App）

  * Ctrl+C：停止守护并退出循环。直接关窗口 = 守护立刻停止：实验进行中不要关（App 崩了不会再自动重启，电脑可能睡眠）。
  * up 因为 doctor 错误（后端没起来、距离传感器停用等）退出时，RetrySec 秒后重试；按 Enter 立即重试。
  * 启停记到 QuestProScene\Logs\headset_loop.log；watch 自己的事件日志仍是 QuestProScene\Logs\watch_yyyyMMdd.log。

  注意：本文件必须保存为 UTF-8 带 BOM（Windows PowerShell 5.1 否则按 GBK 读）；不用 &&、||、三元、??。
#>
[CmdletBinding()]
param(
    [int]$RetrySec = 30,
    [switch]$Find
)

# ── -Find：列出正在运行的头显守护（不含自己）──────────────────────────
if ($Find) {
    try {
        foreach ($p in @(Get-CimInstance Win32_Process -Filter "Name='powershell.exe' OR Name='pwsh.exe'" -ErrorAction Stop)) {
            if ($p.ProcessId -eq $PID) { continue }
            $cl = [string]$p.CommandLine
            if ($cl -match '\s-Find\b') { continue }
            if ($cl -match 'headset_loop\.ps1' -or $cl -match 'quest\.ps1["'']?\s+(up|watch)\b') { Write-Output $p.ProcessId }
        }
    } catch { }
    exit 0
}

$RepoRoot = Split-Path -Parent $PSScriptRoot
$QuestPs1 = Join-Path $PSScriptRoot 'quest.ps1'
$LogDir = [IO.Path]::Combine($RepoRoot, 'QuestProScene', 'Logs')
$LoopLog = Join-Path $LogDir 'headset_loop.log'
$Title = 'M1 HEADSET – 実験中は閉じない / 实验中不要关闭'
$PsExe = Join-Path $PSHOME 'powershell.exe'
if (-not (Test-Path -LiteralPath $PsExe)) { $PsExe = 'powershell.exe' }

function Write-LoopLog {
    # 屏幕 + headset_loop.log（UTF-8 无 BOM，追加）
    param([string]$Text, [string]$Color = 'Cyan')
    $line = '[{0}] {1}' -f (Get-Date).ToString('yyyy-MM-dd HH:mm:ss'), $Text
    Write-Host $line -ForegroundColor $Color
    try {
        if (-not (Test-Path -LiteralPath $LogDir)) { [void](New-Item -ItemType Directory -Force -Path $LogDir) }
        [IO.File]::AppendAllText($LoopLog, ($line + "`r`n"), (New-Object Text.UTF8Encoding $false))
    } catch { }
}

function Wait-Retry {
    # 等 $RetrySec 秒；按 Enter 提前结束。控制台不可用（输入被重定向）时只是睡
    param([int]$Sec)
    $until = (Get-Date).AddSeconds($Sec)
    while ((Get-Date) -lt $until) {
        try {
            if ([Console]::KeyAvailable) {
                $k = [Console]::ReadKey($true)
                if ($k.Key -eq 'Enter') { return }
            }
        } catch { }
        Start-Sleep -Milliseconds 200
    }
}

try { $Host.UI.RawUI.WindowTitle = $Title } catch { }
if (-not (Test-Path -LiteralPath $QuestPs1)) {
    Write-LoopLog ('找不到 {0}，头显守护不启动。' -f $QuestPs1) 'Red'
    exit 1
}
Set-Location -LiteralPath $RepoRoot
Write-Host ''
Write-Host '  ================================================================' -ForegroundColor Yellow
Write-Host '   M1 头显窗口：实验进行中不要关闭（実験中は閉じないでください）' -ForegroundColor Yellow
Write-Host '   头显插上 USB 就自动建隧道、启动 App 并守护；Ctrl+C = 停止守护' -ForegroundColor Yellow
Write-Host ('   启停记录：{0}' -f $LoopLog) -ForegroundColor Yellow
Write-Host '  ================================================================' -ForegroundColor Yellow
Write-Host ''

$n = 0
try {
    while ($true) {
        $n++
        Write-LoopLog ('启动头显守护（第 {0} 次）：quest.ps1 up -WaitDevice' -f $n) 'Green'
        $code = $null
        try {
            & $PsExe -NoProfile -ExecutionPolicy Bypass -File $QuestPs1 up -WaitDevice
            $code = $LASTEXITCODE
        } catch {
            Write-LoopLog ('启动失败：{0}' -f $_.Exception.Message) 'Red'
            $code = -1
        }
        Write-LoopLog ('quest.ps1 up 退出：exit code {0}。看上面的 [错误] 行（后端没起来 / 距离传感器停用 / 头显拔掉了…）；{1} 秒后重试，按 Enter 立即重试，Ctrl+C 退出' -f $code, $RetrySec) 'Yellow'
        Wait-Retry $RetrySec
    }
} finally {
    Write-LoopLog '头显守护结束（Ctrl+C）：隧道不再自动重建，App 崩了也不会自动重启。重新运行 start.bat 或 quest.ps1 up。' 'Yellow'
    try { $Host.UI.RawUI.WindowTitle = 'M1 HEADSET（已停止）' } catch { }
}
