$ErrorActionPreference = "Stop"
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8

$SourceDir = Split-Path -Parent (Split-Path -Parent $MyInvocation.MyCommand.Path)
$InstallDir = Join-Path $env:LOCALAPPDATA "OnmyojiConsole"
$AppDir = Join-Path $InstallDir "app"
$VenvDir = Join-Path $InstallDir ".venv"
$IconPath = Join-Path $AppDir "icon.ico"

Write-Host "==========================================" -ForegroundColor Cyan
Write-Host "    Onmyoji Script - Windows 一键安装程序" -ForegroundColor Cyan
Write-Host "==========================================" -ForegroundColor Cyan
Write-Host ""
Write-Host "安装目录: $InstallDir"
Write-Host ""

# 1. 复制程序文件（升级时保留 configs 与 logs）
Write-Host "[1/4] 正在复制程序文件..." -ForegroundColor Yellow
New-Item -ItemType Directory -Force -Path $InstallDir | Out-Null
New-Item -ItemType Directory -Force -Path $AppDir | Out-Null

$SrcApp = Join-Path $SourceDir "app"
$PreserveConfigs = Join-Path $AppDir "configs"
$TempConfigs = Join-Path $InstallDir "_configs_backup"
if (Test-Path $PreserveConfigs) {
    if (Test-Path $TempConfigs) { Remove-Item -Recurse -Force $TempConfigs }
    Copy-Item -Recurse -Force $PreserveConfigs $TempConfigs
}

Copy-Item -Path (Join-Path $SrcApp "*") -Destination $AppDir -Recurse -Force

if (Test-Path $TempConfigs) {
    New-Item -ItemType Directory -Force -Path $PreserveConfigs | Out-Null
    Copy-Item -Path (Join-Path $TempConfigs "*") -Destination $PreserveConfigs -Recurse -Force
    Remove-Item -Recurse -Force $TempConfigs
}

# 复制启动与卸载脚本到安装根目录
foreach ($f in @("一键启动.bat", "启动后台.vbs", "卸载.bat", "使用说明.txt")) {
    $srcFile = Join-Path $SourceDir $f
    if (Test-Path $srcFile) {
        Copy-Item -Force $srcFile (Join-Path $InstallDir $f)
    }
}

# 2. 查找或自动安装 Python 3.12+
Write-Host "[2/4] 正在检测 Python 3.12+ 环境..." -ForegroundColor Yellow

function Find-Python312 {
    $candidates = @()
    foreach ($cmd in @("py", "python", "python3")) {
        $found = Get-Command $cmd -ErrorAction SilentlyContinue
        if ($found) {
            if ($cmd -eq "py") {
                foreach ($ver in @("-3.12", "-3.13", "-3")) {
                    try {
                        $exe = & py $ver -c "import sys; print(sys.executable) if sys.version_info >= (3, 12) else sys.exit(1)" 2>$null
                        if ($LASTEXITCODE -eq 0 -and $exe) { return $exe.Trim() }
                    } catch {}
                }
            } else {
                try {
                    $exe = & $found.Source -c "import sys; print(sys.executable) if sys.version_info >= (3, 12) else sys.exit(1)" 2>$null
                    if ($LASTEXITCODE -eq 0 -and $exe) { return $exe.Trim() }
                } catch {}
            }
        }
    }
    $knownPaths = @(
        (Join-Path $env:LOCALAPPDATA "Programs\Python\Python312\python.exe"),
        (Join-Path $env:LOCALAPPDATA "Programs\Python\Python313\python.exe"),
        "C:\Python312\python.exe",
        "C:\Python313\python.exe"
    )
    foreach ($p in $knownPaths) {
        if (Test-Path $p) { return $p }
    }
    return $null
}

$PythonExe = Find-Python312
if (-not $PythonExe) {
    Write-Host "未检测到 Python 3.12+，正在尝试通过 winget 自动安装..." -ForegroundColor Yellow
    $winget = Get-Command "winget" -ErrorAction SilentlyContinue
    if ($winget) {
        & winget install -e --id Python.Python.3.12 --accept-package-agreements --accept-source-agreements
        $env:Path = [System.Environment]::GetEnvironmentVariable("Path", "Machine") + ";" + [System.Environment]::GetEnvironmentVariable("Path", "User")
        $PythonExe = Find-Python312
    }
}

if (-not $PythonExe) {
    Write-Host ""
    Write-Host "未能自动安装 Python 3.12，请先手动安装 Python 3.12（安装时请勾选 Add Python to PATH），然后重新双击「安装到电脑.bat」。" -ForegroundColor Red
    Start-Process "https://www.python.org/downloads/windows/"
    exit 1
}

Write-Host "已找到 Python: $PythonExe" -ForegroundColor Green

# 3. 创建独立虚拟环境并安装依赖
Write-Host "[3/4] 正在配置独立运行环境并安装依赖（首次约需 1~2 分钟）..." -ForegroundColor Yellow
$VenvPython = Join-Path $VenvDir "Scripts\python.exe"
$VenvPip = Join-Path $VenvDir "Scripts\pip.exe"

if (-not (Test-Path $VenvPython)) {
    & $PythonExe -m venv $VenvDir
}

& $VenvPython -m pip install --upgrade pip -i https://pypi.tuna.tsinghua.edu.cn/simple 2>$null | Out-Null
& $VenvPip install -i https://pypi.tuna.tsinghua.edu.cn/simple -e $AppDir
if ($LASTEXITCODE -ne 0) {
    Write-Host "清华镜像源安装失败，正在切换官方 PyPI 源重试..." -ForegroundColor Yellow
    & $VenvPip install -e $AppDir
    if ($LASTEXITCODE -ne 0) {
        Write-Host "依赖安装失败，请检查网络连接后重试。" -ForegroundColor Red
        exit 1
    }
}

# 4. 创建桌面与开始菜单快捷方式
Write-Host "[4/4] 正在创建桌面和开始菜单快捷方式..." -ForegroundColor Yellow
$WshShell = New-Object -ComObject WScript.Shell

$TargetVbs = Join-Path $InstallDir "启动后台.vbs"
$DesktopLnk = Join-Path ([Environment]::GetFolderPath("Desktop")) "Onmyoji Script.lnk"
$StartMenuDir = Join-Path ([Environment]::GetFolderPath("Programs")) "Onmyoji Script"
New-Item -ItemType Directory -Force -Path $StartMenuDir | Out-Null
$StartMenuLnk = Join-Path $StartMenuDir "Onmyoji Script.lnk"
$UninstallLnk = Join-Path $StartMenuDir "卸载Onmyoji Script.lnk"

foreach ($lnkPath in @($DesktopLnk, $StartMenuLnk)) {
    $sc = $WshShell.CreateShortcut($lnkPath)
    $sc.TargetPath = "wscript.exe"
    $sc.Arguments = "`"$TargetVbs`""
    $sc.WorkingDirectory = $InstallDir
    if (Test-Path $IconPath) { $sc.IconLocation = $IconPath }
    $sc.Description = "启动Onmyoji Script"
    $sc.Save()
}

$scUn = $WshShell.CreateShortcut($UninstallLnk)
$scUn.TargetPath = Join-Path $InstallDir "卸载.bat"
$scUn.WorkingDirectory = $InstallDir
$scUn.Description = "卸载Onmyoji Script"
$scUn.Save()

Write-Host ""
Write-Host "==========================================" -ForegroundColor Green
Write-Host "  安装完成！桌面已生成「Onmyoji Script」图标" -ForegroundColor Green
Write-Host "==========================================" -ForegroundColor Green
Write-Host ""
$choice = Read-Host "是否现在立即启动Onmyoji Script？(Y/n)"
if ($choice -eq "" -or $choice -match "^[Yy]") {
    Start-Process "wscript.exe" -ArgumentList "`"$TargetVbs`""
}
