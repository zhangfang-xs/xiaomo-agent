# 小茉（xiaomo-agent）一键安装：建虚拟环境、装依赖、准备配置文件、在桌面放一个「小茉」图标，然后打开设置页。
#   powershell -ExecutionPolicy Bypass -File scripts\install.ps1
#   -NoShortcut     不放桌面图标
#   -NoLaunch       装完不打开设置页
#   -ShortcutDir    图标放到别的文件夹（默认桌面）
# 重复运行没关系：已有的 .venv、config.toml、.env 不会被覆盖。不改系统设置、不装别的软件。
param(
  [switch]$NoShortcut,
  [switch]$NoLaunch,
  [string]$ShortcutDir = ''
)
$ErrorActionPreference = 'Stop'
$Root = Split-Path -Parent $PSScriptRoot
Set-Location $Root

function Find-BasePython {
  # 先用 py 启动器，再用 python；要 3.11 以上
  $cands = @()
  if (Get-Command py -ErrorAction SilentlyContinue) { $cands += ,@('py', '-3') }
  if (Get-Command python -ErrorAction SilentlyContinue) { $cands += ,@('python') }
  foreach ($c in $cands) {
    $exe = $c[0]; $pre = @($c | Select-Object -Skip 1)
    try {
      $v = & $exe @pre -c "import sys; print('%d.%d' % sys.version_info[:2])" 2>$null
      if ($LASTEXITCODE -eq 0 -and $v) {
        $parts = "$v".Trim().Split('.')
        if ([int]$parts[0] -gt 3 -or ([int]$parts[0] -eq 3 -and [int]$parts[1] -ge 11)) { return ,$c }
        Write-Host "找到 Python $v，太旧了（要 3.11 以上）"
      }
    } catch { }
  }
  throw '没找到 Python 3.11 以上。到 https://www.python.org/downloads/ 下载安装（安装时勾上 Add python.exe to PATH），再运行一次这个脚本。'
}

Write-Host '== 1/4 Python 环境'
$venvPy = Join-Path $Root '.venv\Scripts\python.exe'
if (-not (Test-Path $venvPy)) {
  $base = Find-BasePython
  $exe = $base[0]; $pre = @($base | Select-Object -Skip 1)
  & $exe @pre -m venv .venv
  if ($LASTEXITCODE -ne 0) { throw '建虚拟环境失败' }
  Write-Host '已建 .venv'
} else { Write-Host '.venv 已有，跳过' }

Write-Host '== 2/4 安装依赖（第一次要几分钟）'
& $venvPy -m pip install --disable-pip-version-check -q -r requirements.txt
if ($LASTEXITCODE -ne 0) { throw '装依赖失败：看上面的报错；网络不好可以换个时间再运行一次' }
Write-Host '依赖已装好'

Write-Host '== 3/4 配置文件'
if (-not (Test-Path 'config.toml')) { Copy-Item 'config.example.toml' 'config.toml'; Write-Host '已建 config.toml（在设置页里改）' } else { Write-Host 'config.toml 已有，不动' }
if (-not (Test-Path '.env')) { Copy-Item '.env.example' '.env'; Write-Host '已建 .env（百炼 API Key 在设置页里填）' } else { Write-Host '.env 已有，不动' }

$pyw = Join-Path $Root '.venv\Scripts\pythonw.exe'
if (-not $NoShortcut) {
  Write-Host '== 4/4 桌面图标'
  $stateDir = Join-Path $Root 'state'
  New-Item -ItemType Directory -Force -Path $stateDir | Out-Null
  $ico = Join-Path $stateDir 'xiaomo.ico'
  try {
    Add-Type -AssemblyName System.Drawing
    $bmp = New-Object System.Drawing.Bitmap 128, 128
    $g = [System.Drawing.Graphics]::FromImage($bmp)
    $g.SmoothingMode = 'AntiAlias'; $g.TextRenderingHint = 'AntiAliasGridFit'
    $g.Clear([System.Drawing.Color]::Transparent)
    $path = New-Object System.Drawing.Drawing2D.GraphicsPath
    $r = 28; $w = 127
    $path.AddArc(0, 0, $r, $r, 180, 90); $path.AddArc($w - $r, 0, $r, $r, 270, 90)
    $path.AddArc($w - $r, $w - $r, $r, $r, 0, 90); $path.AddArc(0, $w - $r, $r, $r, 90, 90); $path.CloseFigure()
    $g.FillPath((New-Object System.Drawing.SolidBrush ([System.Drawing.Color]::FromArgb(47, 125, 91))), $path)
    $font = New-Object System.Drawing.Font('Microsoft YaHei UI', 64, [System.Drawing.FontStyle]::Bold, [System.Drawing.GraphicsUnit]::Pixel)
    $fmt = New-Object System.Drawing.StringFormat
    $fmt.Alignment = 'Center'; $fmt.LineAlignment = 'Center'
    $g.DrawString([string][char]0x8309, $font, [System.Drawing.Brushes]::White, (New-Object System.Drawing.RectangleF 0, 4, 128, 128), $fmt)
    $g.Dispose()
    $icon = [System.Drawing.Icon]::FromHandle($bmp.GetHicon())
    $fs = [System.IO.File]::Create($ico); $icon.Save($fs); $fs.Close()
  } catch { Write-Host "图标没画出来（$($_.Exception.Message)），用默认图标"; $ico = '' }
  if (-not $ShortcutDir) { $ShortcutDir = [Environment]::GetFolderPath('Desktop') }
  $lnkPath = Join-Path $ShortcutDir ('{0}.lnk' -f ([string][char]0x5C0F + [char]0x8309))
  $sh = New-Object -ComObject WScript.Shell
  $lnk = $sh.CreateShortcut($lnkPath)
  $lnk.TargetPath = $pyw
  $lnk.Arguments = '-m xiaomo.app'
  $lnk.WorkingDirectory = $Root
  $lnk.Description = '启动小茉并打开设置页'
  if ($ico) { $lnk.IconLocation = $ico }
  $lnk.Save()
  Write-Host "已放图标：$lnkPath"
} else { Write-Host '== 4/4 不放桌面图标（-NoShortcut）' }

Write-Host ''
Write-Host '装好了。双击桌面上的「小茉」：打开设置页，填好称呼、备注名和百炼 API Key，再点「启动小茉」。'
if (-not $NoLaunch) { Start-Process -FilePath $pyw -ArgumentList '-m', 'xiaomo.app', '--settings-only' -WorkingDirectory $Root }
