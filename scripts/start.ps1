# 小茉（xiaomo-agent）常驻程序一起启动／查看／停止。每个程序本来就只许跑一份，重复启动不会开出两个。
#   powershell -ExecutionPolicy Bypass -File scripts\start.ps1                 起通讯枢纽、文字监视、通话监视、实时语音会话
#   powershell -ExecutionPolicy Bypass -File scripts\start.ps1 -Parts hub,text 只起其中几样（hub／text／call）
#   powershell -ExecutionPolicy Bypass -File scripts\start.ps1 -Status          看哪些在跑
#   powershell -ExecutionPolicy Bypass -File scripts\start.ps1 -Stop            全停，并把声卡切回平时的
#   -DryRun 只打印要做什么，不真启动
# 日志在 <state>\logs\。派活的后台程序不用起，派活时会自己起。不装东西、不改系统设置（停止后切回声卡除外）。
param(
  [string[]]$Parts = @('hub', 'text', 'call'),
  [switch]$Status,
  [switch]$Stop,
  [switch]$DryRun,
  [string]$Python = ''
)
$ErrorActionPreference = 'Stop'
$Root = Split-Path -Parent $PSScriptRoot

$Programs = [ordered]@{
  'hub'  = @('xiaomo.hub.server')
  'text' = @('xiaomo.assistant.watcher')
  'call' = @('xiaomo.call.watcher', 'xiaomo.call.realtime')
}
$AllModules = @($Programs.Values | ForEach-Object { $_ })

function Find-Python {
  if ($Python) { return $Python }
  foreach ($v in @('.venv', 'venv')) {
    $p = Join-Path $Root "$v\Scripts\python.exe"
    if (Test-Path -LiteralPath $p) { return $p }
  }
  $c = Get-Command python -ErrorAction SilentlyContinue
  if ($c) { return $c.Source }
  throw '找不到 python：装 Python 3.11 以上，或用 -Python 指定 python.exe 的路径'
}

function Get-XiaomoProcess {
  # 按命令行认：python ... -m xiaomo.<模块>
  $pat = '-m\s+(' + (($AllModules | ForEach-Object { [regex]::Escape($_) }) -join '|') + ')(\s|$)'
  Get-CimInstance Win32_Process -Filter "Name like 'python%'" |
    Where-Object { $_.CommandLine -match $pat } |
    ForEach-Object { [pscustomobject]@{ Pid = $_.ProcessId; Parent = $_.ParentProcessId; Module = $Matches[1] } }
}

$env:PYTHONUTF8 = '1'
$env:PYTHONIOENCODING = 'utf-8'
$py = Find-Python
Push-Location $Root
try {
  $stateDir = (& $py -c "from xiaomo import config; print(config.state_dir())").Trim()
} finally { Pop-Location }
$logDir = Join-Path $stateDir 'logs'

if ($Status) {
  $running = @(Get-XiaomoProcess)
  $ids = @($running | ForEach-Object { $_.Pid })
  $running = @($running | Where-Object { $ids -notcontains $_.Parent })   # venv 的 python.exe 会再起一个子进程，只显示外层
  foreach ($m in $AllModules) {
    $p = $running | Where-Object { $_.Module -eq $m }
    if ($p) { "在跑  {0,-26} 进程 {1}" -f $m, (($p | ForEach-Object { $_.Pid }) -join ',') }
    else { "没跑  $m" }
  }
  "日志：$logDir"
  return
}

if ($Stop) {
  $running = @(Get-XiaomoProcess)
  $ids = @($running | ForEach-Object { $_.Pid })
  if (-not $running) { '没有在跑的小茉程序' }
  foreach ($p in $running) {
    $outer = $ids -notcontains $p.Parent
    if ($DryRun) { if ($outer) { "会停 $($p.Module)（进程 $($p.Pid)）" }; continue }
    try { Stop-Process -Id $p.Pid -Force -ErrorAction Stop }
    catch {
      if (Get-Process -Id $p.Pid -ErrorAction SilentlyContinue) { Write-Warning "停不了 $($p.Module)（进程 $($p.Pid)）：$($_.Exception.Message)"; continue }
    }                                              # 已经没了（外层停掉时子进程跟着退）也算停了
    if ($outer) { "已停 $($p.Module)（进程 $($p.Pid)）" }
  }
  $before = Join-Path $stateDir 'audio_before.json'
  if ((Test-Path -LiteralPath $before) -and -not $DryRun) {
    # 通话中被停时声卡可能还在 Voicemeeter 上，切回切之前记下的设备
    & powershell -NoProfile -ExecutionPolicy Bypass -File (Join-Path $PSScriptRoot 'audio_mode.ps1') -Mode normal -StateFile $before | Out-Null
    '声卡已切回平时的'
  }
  return
}

$Parts = @($Parts | ForEach-Object { $_ -split '[,\s]+' } | Where-Object { $_ })   # 用 -File 运行时 hub,text 是一整个字符串
$bad = @($Parts | Where-Object { -not $Programs.Contains($_) })
if ($bad) { throw "不认识：$($bad -join ', ')。只能是 hub、text、call" }
if (-not $DryRun) { New-Item -ItemType Directory -Force -Path $logDir | Out-Null }
$running = @(Get-XiaomoProcess)
foreach ($part in $Parts) {
  foreach ($m in $Programs[$part]) {
    if ($running | Where-Object { $_.Module -eq $m }) { "已在跑 $m"; continue }
    $short = $m -replace '^xiaomo\.', ''
    $out = Join-Path $logDir "$short.log"
    $err = Join-Path $logDir "$short.err.log"
    if ($DryRun) { "会启动 $py -m $m （日志 $out）"; continue }
    # 经 cmd 重定向日志：Start-Process 自己重定向时，后台程序会继承本脚本的输出管道，调用方被一直卡住
    $line = '/d /s /c ""{0}" -m {1} >> "{2}" 2>> "{3}""' -f $py, $m, $out, $err
    Start-Process -FilePath $env:ComSpec -ArgumentList $line -WorkingDirectory $Root -WindowStyle Hidden
    "已启动 $m（日志 $out）"
  }
}
