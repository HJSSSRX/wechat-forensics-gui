#requires -Version 5.1
<#
.SYNOPSIS
    微信取证分析系统 — 一键构建 Windows 安装包（干净载荷 + WinExe 启动器 + Inno Setup + SHA256）。

.DESCRIPTION
    参数：
      -AppDir      产品源目录（含 runtime 的完整应用目录/暂存目录）。默认：仓库根目录
      -Version     安装包版本号，如 2.2.2。默认读取 <AppDir>\version.json 的 version 字段。
      -Output      安装包完整路径（也可给目录，自动补 微信取证分析系统-<Version>-安装程序.exe）。
                   默认：<仓库根>\release\微信取证分析系统-<Version>-安装程序.exe
      -Iscc        ISCC.exe 路径。默认自动查找 PATH、Program Files / LOCALAPPDATA 下的 Inno Setup 6，或 packaging\vendor\InnoSetup。
      -LauncherExe 直接使用已编译的启动器（跳过重新编译）。默认重新调用 launcher\build_launcher.ps1。
      -KeepStaging 构建后保留 work\payload（默认构建成功后删除，只留 work\payload-manifest.txt）。
      -TestRelaxed 仅用于受限环境的验证构建：跳过 Inno 的卸载注册表项与 [Icons] 快捷方式
                   （正式发布不要使用；仅当本机安全策略阻止安装器写 HKCU/桌面时用于全链路验证）。

    构建流程：
      [1/4] 编译 WinExe 启动器（.NET Framework csc.exe，无需管理员权限）
      [2/4] 复制产品到 work\payload 并清理（排除 wheels / *.bat / __pycache__ / 用户数据 / 开发垃圾），
            放入启动器，写入载荷清单与大小统计，检查必须文件/禁止残留
      [3/4] Inno Setup 编译安装程序（中文向导、按用户安装、可选桌面快捷方式、卸载、AppMutex）
      [4/4] 写入 SHA256SUMS.txt 与 out\build-info.json，清理暂存

    运行依赖（无需加入系统 PATH）：
      * Inno Setup 6：ISCC.exe，以及其 Languages\ChineseSimplified.isl（如缺失，可把 packaging\assets\ChineseSimplified.isl 复制到 ISCC 的 Languages 目录）
      * Windows 自带 C:\Windows\Microsoft.NET\Framework64\v4.0.30319\csc.exe（.NET Framework 4.x）
      * Windows 自带 robocopy.exe

.EXAMPLE
    # 试构建到 packaging\out
    pwsh -NoProfile -ExecutionPolicy Bypass -File .\packaging\build_installer.ps1 -AppDir "C:\path\to\app-with-runtime" -Output .\packaging\out\WeChat-Forensics-2.2.2-Setup.exe

    # 最终构建（默认输出到 release\）
    pwsh -NoProfile -ExecutionPolicy Bypass -File .\packaging\build_installer.ps1 -Version 2.2.2

    # 使用含 runtime 的工作副本/暂存目录构建
    pwsh -NoProfile -ExecutionPolicy Bypass -File .\packaging\build_installer.ps1 -AppDir "C:\path\to\app-with-runtime" -Output ".\release\WeChat-Forensics-2.2.2-Setup.exe"

    安装包静默安装 / 卸载参数（安装卸载验证见 verify\smoke_test_install.ps1）：
      安装： 微信取证分析系统-2.2.2-安装程序.exe /VERYSILENT /SUPPRESSMSGBOXES /NORESTART /DIR="C:\path\to\install" [/TASKS="desktopicon"]
      卸载： "<安装目录>\unins000.exe" /VERYSILENT /SUPPRESSMSGBOXES /NORESTART
#>
[CmdletBinding()]
param(
    [string]$AppDir = '',
    [string]$Version = '',
    [string]$Output = '',
    [string]$Iscc = '',
    [string]$LauncherExe = '',
    [switch]$KeepStaging,
    [switch]$TestRelaxed
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

# ---------------------------------------------------------------------------
# 基础路径与日志
# ---------------------------------------------------------------------------
$packagingRoot = $PSScriptRoot
$buildRoot = Split-Path -Parent $packagingRoot
$repoRoot = Split-Path -Parent $buildRoot
$releaseDir = Join-Path $repoRoot 'release'
$outRoot = Join-Path $packagingRoot 'out'
$workDir = Join-Path $packagingRoot 'work'
$logPath = Join-Path $outRoot 'build.log'
$script:LogLines = New-Object System.Collections.Generic.List[string]
$script:Warnings = New-Object System.Collections.Generic.List[string]

function Log {
    param([string]$Message)
    $line = ('[{0}] {1}' -f (Get-Date -Format 'HH:mm:ss'), $Message)
    $script:LogLines.Add($line)
    Write-Host $line
}

function Add-Warning {
    param([string]$Message)
    $script:Warnings.Add($Message)
    Log "WARN: $Message"
}

function Write-Utf8NoBom {
    param([string]$Path, [string]$Text)
    $enc = New-Object System.Text.UTF8Encoding($false)
    [System.IO.File]::WriteAllText($Path, $Text, $enc)
}

function Write-BuildLog {
    try {
        New-Item -ItemType Directory -Force -Path $outRoot | Out-Null
        Write-Utf8NoBom -Path $logPath -Text (($script:LogLines -join "`r`n") + "`r`n")
    }
    catch {
        Write-Host "WARN: 无法写入构建日志 $logPath : $($_.Exception.Message)"
    }
}

function Get-NumericVersion4 {
    param([string]$Value)
    $m = [regex]::Match($Value, '^(\d+)\.(\d+)\.(\d+)(?:\.(\d+))?')
    if (-not $m.Success) {
        throw "版本号格式不合法：'$Value'（应为 2.2.2 这样的三段式）"
    }
    $parts = @([int]$m.Groups[1].Value, [int]$m.Groups[2].Value, [int]$m.Groups[3].Value)
    if ($m.Groups[4].Success) { $parts += [int]$m.Groups[4].Value } else { $parts += 0 }
    return ($parts -join '.')
}

function Get-PeSubsystem {
    param([string]$Path)
    $bytes = [System.IO.File]::ReadAllBytes($Path)
    if ($bytes.Length -lt 0x100) { throw "文件过小，不是有效 PE：$Path" }
    if ($bytes[0] -ne 0x4D -or $bytes[1] -ne 0x5A) { throw "缺少 MZ 头：$Path" }
    $peOffset = [BitConverter]::ToInt32($bytes, 0x3C)
    if ($bytes[$peOffset] -ne 0x50 -or $bytes[$peOffset + 1] -ne 0x45) { throw "缺少 PE 签名：$Path" }
    return [BitConverter]::ToUInt16($bytes, ($peOffset + 24 + 68))
}

function Invoke-NativeCapture {
    param([string]$Exe, [string[]]$Arguments)
    $old = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    try {
        $lines = & $Exe @Arguments 2>&1 | ForEach-Object { $_.ToString() }
        $code = $LASTEXITCODE
    }
    finally {
        $ErrorActionPreference = $old
    }
    return [pscustomobject]@{ ExitCode = $code; Lines = @($lines) }
}

function Remove-TreeSafely {
    param([string]$Path)
    if (-not (Test-Path -LiteralPath $Path)) { return }
    $full = [System.IO.Path]::GetFullPath($Path)
    $rootFull = [System.IO.Path]::GetFullPath($packagingRoot)
    if (-not $full.StartsWith($rootFull, [System.StringComparison]::OrdinalIgnoreCase)) {
        throw "拒绝删除 packaging 目录之外的路径：$full"
    }
    Remove-Item -LiteralPath $full -Recurse -Force
}

$stopwatch = [System.Diagnostics.Stopwatch]::StartNew()
$builtAt = Get-Date
$buildInfoPath = Join-Path $outRoot 'build-info.json'
$payloadManifestPath = Join-Path $workDir 'payload-manifest.txt'

try {
    New-Item -ItemType Directory -Force -Path $outRoot, $workDir | Out-Null
    Log '============================================================'
    Log "微信取证分析系统 安装包构建  $($builtAt.ToString('yyyy-MM-dd HH:mm:ss'))"
    Log "packaging: $packagingRoot"

    # -----------------------------------------------------------------------
    # 0) 解析参数与依赖
    # -----------------------------------------------------------------------
    if (-not $AppDir) { $AppDir = $repoRoot }
    $AppDir = [System.IO.Path]::GetFullPath($ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($AppDir))
    if (-not (Test-Path -LiteralPath $AppDir -PathType Container)) {
        throw "找不到产品目录 -AppDir：$AppDir。公共仓库不含 runtime/，请用 -AppDir 指向含 runtime 的完整应用目录（例如本机工作副本或安装目录副本）。"
    }
    Log "AppDir:    $AppDir"

    $productVersion = ''
    $versionJson = Join-Path $AppDir 'version.json'
    if (Test-Path -LiteralPath $versionJson -PathType Leaf) {
        try {
            $productVersion = [string]((Get-Content -LiteralPath $versionJson -Raw -Encoding UTF8 | ConvertFrom-Json).version)
        }
        catch {
            Add-Warning "无法解析 $versionJson：$($_.Exception.Message)"
        }
    }

    if (-not $Version) {
        if (-not $productVersion) { throw '未指定 -Version，且无法从 version.json 读取版本号。' }
        $Version = $productVersion
    }
    if ($Version -notmatch '^\d+\.\d+\.\d+(?:[-+][0-9A-Za-z.\-]+)?$') {
        throw "版本号格式不合法：'$Version'（示例：2.2.2）"
    }
    $numericVersion = Get-NumericVersion4 -Value $Version
    if ($productVersion -and $productVersion -ne $Version) {
        Add-Warning "产品 version.json=$productVersion 与本次构建 -Version=$Version 不一致（版本信息以 -Version 为准）。"
    }
    Log "Version:   $Version (VersionInfoVersion=$numericVersion)"

    if (-not $Iscc) {
        $isccCandidates = @(
            (Join-Path $packagingRoot 'vendor\InnoSetup\ISCC.exe'),
            (Join-Path ${env:ProgramFiles(x86)} 'Inno Setup 6\ISCC.exe'),
            (Join-Path $env:ProgramFiles 'Inno Setup 6\ISCC.exe'),
            (Join-Path $env:LOCALAPPDATA 'Programs\Inno Setup 6\ISCC.exe')
        )
        $Iscc = $isccCandidates | Where-Object { Test-Path -LiteralPath $_ -PathType Leaf } | Select-Object -First 1
        if (-not $Iscc) {
            $cmd = Get-Command 'ISCC.exe' -ErrorAction SilentlyContinue
            if ($cmd) { $Iscc = $cmd.Source }
        }
    }
    if (-not $Iscc -or -not (Test-Path -LiteralPath $Iscc -PathType Leaf)) {
        throw '未找到 ISCC.exe。请安装 Inno Setup 6，或用 -Iscc 指定 ISCC.exe 路径。'
    }
    $Iscc = [System.IO.Path]::GetFullPath($Iscc)
    $isccDir = Split-Path -Parent $Iscc
    $langFile = Join-Path $isccDir 'Languages\ChineseSimplified.isl'
    if (-not (Test-Path -LiteralPath $langFile -PathType Leaf)) {
        throw "缺少简体中文语言文件：$langFile"
    }
    $isccVi = (Get-Item -LiteralPath $Iscc).VersionInfo
    Log "ISCC:      $Iscc (FileVersion=$($isccVi.FileVersion), ProductVersion=$($isccVi.ProductVersion))"

    # 输出路径
    $defaultOutName = "微信取证分析系统-$Version-安装程序.exe"
    if (-not $Output) {
        $Output = Join-Path $releaseDir $defaultOutName
    }
    else {
        $asDirectory = $Output.EndsWith('\') -or $Output.EndsWith('/')
        $unresolved = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($Output)
        if ($asDirectory -or (Test-Path -LiteralPath $unresolved -PathType Container)) {
            $unresolved = Join-Path $unresolved $defaultOutName
        }
        if (-not [System.IO.Path]::GetExtension($unresolved)) { $unresolved = $unresolved + '.exe' }
        $Output = [System.IO.Path]::GetFullPath($unresolved)
    }
    $outDir = Split-Path -Parent $Output
    $outBaseName = [System.IO.Path]::GetFileNameWithoutExtension($Output)
    $outFileName = [System.IO.Path]::GetFileName($Output)
    if (-not (Test-Path -LiteralPath $outDir -PathType Container)) {
        New-Item -ItemType Directory -Force -Path $outDir | Out-Null
    }
    Log "Output:    $Output"

    # 载荷排除清单（与公开 payload 白名单一致）
    $excludeTopDirs = @('wheels', 'audit', 'decrypted', 'reports', 'evidence', 'cases', '测试数据', 'workbench', '.git', '.github', 'docs', 'packaging', 'release')
    $excludeRelDirs = @('wechat\keys')
    $excludeDirNames = @('__pycache__', '.pytest_cache', '.git', '.idea', '.vscode')
    $excludeFiles = @(
        '_mockup_pyqt6.html', 'wheels.sha256.txt', 'gui.py', 'entities_view.py',
        'create_shortcuts.ps1', 'README-使用说明.md', '使用说明.txt',
        'requirements.txt', 'debug.log'
    )
    $excludePatterns = @('*.bat', '*.pyc', '*.pyo', '*.log', '*.tmp', '*.bak', '*.zip', 'Thumbs.db', '.DS_Store')

    # -----------------------------------------------------------------------
    # 1) 编译 WinExe 启动器
    # -----------------------------------------------------------------------
    Log '[1/4] 编译 WinExe 启动器...'
    if ($LauncherExe) {
        $launcher = [System.IO.Path]::GetFullPath($ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($LauncherExe))
        if (-not (Test-Path -LiteralPath $launcher -PathType Leaf)) { throw "指定的 -LauncherExe 不存在：$launcher" }
        Log "  使用外部启动器：$launcher"
    }
    else {
        $launcherScript = Join-Path $packagingRoot 'launcher\build_launcher.ps1'
        if (-not (Test-Path -LiteralPath $launcherScript -PathType Leaf)) { throw "缺少启动器编译脚本：$launcherScript" }
        & $launcherScript -Version $Version
        $launcherExit = $LASTEXITCODE
        if ($launcherExit -ne 0) { throw "启动器编译失败（build_launcher.ps1 退出码 $launcherExit）" }
        $launcher = Join-Path $packagingRoot 'out\launcher\微信取证分析系统.exe'
    }
    if (-not (Test-Path -LiteralPath $launcher -PathType Leaf)) { throw "启动器不存在：$launcher" }
    $launcherHash = (Get-FileHash -LiteralPath $launcher -Algorithm SHA256).Hash
    $launcherBytes = (Get-Item -LiteralPath $launcher).Length
    $launcherSubsystem = Get-PeSubsystem -Path $launcher
    if ($launcherSubsystem -ne 2) { throw "启动器不是 WinExe（PE Subsystem=$launcherSubsystem）" }
    Log "  启动器：$launcher ($launcherBytes bytes, WinExe, sha256=$launcherHash)"

    # -----------------------------------------------------------------------
    # 2) 干净载荷
    # -----------------------------------------------------------------------
    Log '[2/4] 准备干净载荷（复制 + 清理 + 校验）...'
    $payload = Join-Path $workDir 'payload'
    Remove-TreeSafely -Path $payload
    New-Item -ItemType Directory -Force -Path $payload | Out-Null

    $robocopyExe = Join-Path $env:WINDIR 'System32\robocopy.exe'
    if (-not (Test-Path -LiteralPath $robocopyExe -PathType Leaf)) { throw "找不到 robocopy.exe：$robocopyExe" }
    $rcArgs = New-Object System.Collections.Generic.List[string]
    foreach ($a in @($AppDir, $payload, '/E', '/COPY:DAT', '/DCOPY:DAT', '/R:1', '/W:1', '/MT:8', '/NFL', '/NDL', '/NP')) { $rcArgs.Add($a) }
    $xd = New-Object System.Collections.Generic.List[string]
    foreach ($d in $excludeTopDirs) {
        $dp = Join-Path $AppDir $d
        if (Test-Path -LiteralPath $dp -PathType Container) { $xd.Add($dp) }
    }
    foreach ($d in $excludeRelDirs) {
        $dp = Join-Path $AppDir $d
        if (Test-Path -LiteralPath $dp -PathType Container) { $xd.Add($dp) }
    }
    foreach ($d in $excludeDirNames) { $xd.Add($d) }
    $rcArgs.Add('/XD')
    foreach ($d in $xd) { $rcArgs.Add($d) }
    $rcArgs.Add('/XF')
    foreach ($f in ($excludeFiles + $excludePatterns)) { $rcArgs.Add($f) }

    $rc = Invoke-NativeCapture -Exe $robocopyExe -Arguments $rcArgs.ToArray()
    if ($rc.ExitCode -ge 8) {
        $rc.Lines | Select-Object -Last 15 | ForEach-Object { Log "  $_" }
        throw "robocopy 复制载荷失败（退出码 $($rc.ExitCode)）"
    }
    Log "  robocopy 完成（退出码 $($rc.ExitCode)，0-7 均为成功）"
    $rc.Lines | Where-Object { $_ -match 'Files|Bytes|Dirs|文件|字节|目录|Total|Copied' } | Select-Object -Last 6 | ForEach-Object { Log "  $_" }

    # 兜底清理（防止 robocopy 排除规则未命中）
    foreach ($f in $excludeFiles) {
        $p = Join-Path $payload $f
        if (Test-Path -LiteralPath $p -PathType Leaf) { Remove-Item -LiteralPath $p -Force }
    }
    foreach ($d in ($excludeTopDirs + $excludeRelDirs)) {
        $p = Join-Path $payload $d
        if (Test-Path -LiteralPath $p) { Remove-Item -LiteralPath $p -Recurse -Force }
    }
    $leftoverDirs = @(Get-ChildItem -LiteralPath $payload -Recurse -Force -Directory -ErrorAction SilentlyContinue |
        Where-Object { $_.Name -in $excludeDirNames })
    foreach ($d in ($leftoverDirs | Sort-Object { $_.FullName.Length } -Descending)) {
        if (Test-Path -LiteralPath $d.FullName) { Remove-Item -LiteralPath $d.FullName -Recurse -Force }
    }
    $badExt = @('.bat', '.pyc', '.pyo', '.log', '.zip')
    $leftoverFiles = @(Get-ChildItem -LiteralPath $payload -Recurse -Force -File -ErrorAction SilentlyContinue |
        Where-Object { $_.Extension -in $badExt })
    foreach ($f in $leftoverFiles) { Remove-Item -LiteralPath $f.FullName -Force }

    # 公共仓库把用户手册放在 docs/USER_GUIDE.md；安装目录内需要 使用说明.md
    if (-not (Test-Path -LiteralPath (Join-Path $payload '使用说明.md') -PathType Leaf)) {
        $manualSrc = Join-Path $AppDir 'docs\USER_GUIDE.md'
        if (Test-Path -LiteralPath $manualSrc -PathType Leaf) { Copy-Item -LiteralPath $manualSrc -Destination (Join-Path $payload '使用说明.md') -Force }
    }

    # 放入启动器（覆盖产品目录里可能已有的旧启动器）
    Copy-Item -LiteralPath $launcher -Destination (Join-Path $payload '微信取证分析系统.exe') -Force

    # ---- 必须文件 ----
    $requiredDirs = @('app', 'analyze', 'wechat', 'qq', 'web', 'tools', 'runtime')
    $requiredFiles = @(
        'forensics_app.py', 'version.json', 'app.ico', '使用说明.md', '微信取证分析系统.exe',
        'app\main_window.py', 'runtime\pythonw.exe', 'runtime\python.exe', 'wechat\wx_key.dll',
        'workbench_app.py', 'app\workbench\window.py', 'app\workbench\restore_build.py',
        'app\workbench\moments_media.py', 'app\workbench\restore_template\index.html'
    )
    $missing = New-Object System.Collections.Generic.List[string]
    foreach ($d in $requiredDirs) {
        if (-not (Test-Path -LiteralPath (Join-Path $payload $d) -PathType Container)) { $missing.Add("目录 $d") }
    }
    foreach ($f in $requiredFiles) {
        if (-not (Test-Path -LiteralPath (Join-Path $payload $f) -PathType Leaf)) { $missing.Add("文件 $f") }
    }
    if ($missing.Count -gt 0) {
        throw "干净载荷缺少必要内容：$($missing -join '，')"
    }

    # ---- 期望保留但缺失时仅告警 ----
    $expectedFiles = @(
        'oneclick.py', 'accounts.py', 'audit.py', 'evidence.py',
        'export_fav_biz.py', 'export_moments.py', 'search_messages.py',
        'app_icon.png', 'update.py', 'update_config.json', 'update_pubkey.pem',
        'README.md', 'CHANGELOG.md'
    )
    foreach ($f in $expectedFiles) {
        if (-not (Test-Path -LiteralPath (Join-Path $payload $f) -PathType Leaf)) {
            Add-Warning "最终清单中期望保留的文件未在载荷中找到：$f"
        }
    }

    # ---- 禁止残留 ----
    $forbidden = New-Object System.Collections.Generic.List[string]
    foreach ($f in $excludeFiles) {
        if (Test-Path -LiteralPath (Join-Path $payload $f)) { $forbidden.Add("残留文件 $f") }
    }
    foreach ($d in ($excludeTopDirs + $excludeRelDirs)) {
        if (Test-Path -LiteralPath (Join-Path $payload $d)) { $forbidden.Add("残留目录 $d") }
    }
    $allPayloadFiles = @(Get-ChildItem -LiteralPath $payload -Recurse -Force -File | Sort-Object FullName)
    $allPayloadDirs = @(Get-ChildItem -LiteralPath $payload -Recurse -Force -Directory)
    $badDirs = @($allPayloadDirs | Where-Object { $_.Name -in $excludeDirNames })
    foreach ($d in $badDirs) { $forbidden.Add("残留目录 $($d.FullName.Substring($payload.Length + 1))") }
    $badFiles = @($allPayloadFiles | Where-Object { $_.Extension -in $badExt })
    foreach ($f in $badFiles) { $forbidden.Add("残留文件 $($f.FullName.Substring($payload.Length + 1))") }
    if ($forbidden.Count -gt 0) {
        throw "干净载荷校验失败：$($forbidden -join '；')"
    }

    $payloadBytes = [long](($allPayloadFiles | Measure-Object -Property Length -Sum).Sum)
    $payloadFileCount = $allPayloadFiles.Count
    Log "  载荷：$payloadFileCount 个文件，$([math]::Round($payloadBytes / 1MB, 2)) MB（$payloadBytes bytes）"
    Log '  干净校验通过：无 wheels / *.bat / __pycache__ / *.pyc / 用户数据 / 开发垃圾残留'
    if ($payloadBytes -lt 100MB) {
        Add-Warning "载荷仅 $([math]::Round($payloadBytes / 1MB, 1)) MB，明显小于预期（runtime 约 287 MB），请确认 -AppDir 是否完整。"
    }

    # 载荷清单（路径 + 大小）
    $manifestLines = New-Object System.Collections.Generic.List[string]
    $manifestLines.Add("# 微信取证分析系统 $Version payload manifest")
    $manifestLines.Add("# generated: $($builtAt.ToString('yyyy-MM-dd HH:mm:ss zzz'))")
    $manifestLines.Add("# files: $payloadFileCount, bytes: $payloadBytes")
    $manifestLines.Add("# size<TAB>relative_path")
    foreach ($f in $allPayloadFiles) {
        $rel = $f.FullName.Substring($payload.Length + 1)
        $manifestLines.Add(("{0}`t{1}" -f $f.Length, $rel))
    }
    Write-Utf8NoBom -Path $payloadManifestPath -Text (($manifestLines -join "`r`n") + "`r`n")
    Log "  载荷清单：$payloadManifestPath"

    # -----------------------------------------------------------------------
    # 3) Inno Setup 编译
    # -----------------------------------------------------------------------
    Log '[3/4] Inno Setup 编译安装程序（lzma2/max，约需 1-5 分钟）...'
    $issPath = Join-Path $packagingRoot 'installer\wechat_forensics.iss'
    if (-not (Test-Path -LiteralPath $issPath -PathType Leaf)) { throw "缺少 Inno 脚本：$issPath" }
    if (Test-Path -LiteralPath $Output -PathType Leaf) { Remove-Item -LiteralPath $Output -Force }
    $compileStart = Get-Date
    $isccArgs = @(
        "/DVersion=$Version",
        "/DVersionNumeric=$numericVersion",
        "/O$outDir",
        "/F$outBaseName",
        $issPath
    )
    if ($TestRelaxed) {
        $isccArgs = @($isccArgs[0], $isccArgs[1], $isccArgs[2], $isccArgs[3], '/DTestSkipIcons=1', '/DTestSkipUninstallRegKey=1', $issPath)
        Add-Warning '这是 -TestRelaxed 验证构建：已跳过卸载注册表项写入与 [Icons] 快捷方式（不可作为发布包）。'
    }
    $comp = Invoke-NativeCapture -Exe $Iscc -Arguments $isccArgs
    $compileSeconds = [math]::Round(((Get-Date) - $compileStart).TotalSeconds, 1)
    $isccEngineVersion = ''
    foreach ($ln in $comp.Lines) {
        if ($ln -match 'Compiler engine version:\s*(.+?)\s*$') { $isccEngineVersion = $Matches[1] }
    }
    # 逐文件 “Compressing:” 进度行不写入构建日志，避免日志过大；其余 ISCC 输出保留。
    $comp.Lines | Where-Object { $_ -notmatch '^\s+Compressing:' } | ForEach-Object { Log "  $_" }
    if ($comp.ExitCode -ne 0) {
        throw "ISCC 编译失败（退出码 $($comp.ExitCode)，耗时 ${compileSeconds}s）"
    }
    if (-not (Test-Path -LiteralPath $Output -PathType Leaf)) {
        throw "ISCC 返回成功，但未找到输出安装包：$Output"
    }
    Log "  ISCC 编译成功（$compileSeconds 秒）"

    # -----------------------------------------------------------------------
    # 4) 校验产物 / SHA256 / 构建信息
    # -----------------------------------------------------------------------
    Log '[4/4] 生成 SHA256 与构建信息...'
    $outItem = Get-Item -LiteralPath $Output
    $hash = (Get-FileHash -LiteralPath $Output -Algorithm SHA256).Hash
    $outSubsystem = Get-PeSubsystem -Path $Output
    if ($outSubsystem -ne 2) { Add-Warning "安装程序 PE Subsystem=$outSubsystem（通常应为 2/GUI）" }
    $outVi = $outItem.VersionInfo
    $outFileVersion = ([string]$outVi.FileVersion).Trim()
    $outProductVersion = ([string]$outVi.ProductVersion).Trim()
    if ($outProductVersion -ne $Version) {
        Add-Warning "安装程序 ProductVersion='$outProductVersion'，期望 '$Version'"
    }
    if ($outFileVersion -ne $Version -and $outFileVersion -ne $numericVersion) {
        Add-Warning "安装程序 FileVersion='$outFileVersion'，期望 '$Version'（或 '$numericVersion'）"
    }
    Log "  安装包：$Output"
    Log "  大小：$($outItem.Length) bytes（$([math]::Round($outItem.Length / 1MB, 2)) MB）"
    Log "  SHA256：$hash"

    $hashFile = Join-Path $outDir 'SHA256SUMS.txt'
    $hashText = @(
        "# 微信取证分析系统 $Version — 安装包 SHA-256",
        "# 生成时间：$($builtAt.ToString('yyyy-MM-dd HH:mm:ss zzz'))",
        "$hash *$outFileName"
    ) -join "`r`n"
    Write-Utf8NoBom -Path $hashFile -Text ($hashText + "`r`n")
    Log "  校验文件：$hashFile"

    $buildInfo = [ordered]@{
        product            = '微信取证分析系统'
        version            = $Version
        test_relaxed       = [bool]$TestRelaxed
        numeric_version    = $numericVersion
        product_version    = $productVersion
        built_at           = $builtAt.ToString('yyyy-MM-ddTHH:mm:sszzz')
        build_seconds      = [math]::Round($stopwatch.Elapsed.TotalSeconds, 1)
        compile_seconds    = $compileSeconds
        app_dir            = $AppDir
        output             = $Output
        output_bytes       = $outItem.Length
        output_sha256      = $hash
        sha256_file        = $hashFile
        installer_file_version    = $outFileVersion
        installer_product_version = $outProductVersion
        launcher           = [ordered]@{
            path      = $launcher
            bytes     = $launcherBytes
            sha256    = $launcherHash
            subsystem = $launcherSubsystem
        }
        payload            = [ordered]@{
            files    = $payloadFileCount
            bytes    = $payloadBytes
            manifest = $payloadManifestPath
        }
        iscc               = [ordered]@{
            path            = $Iscc
            engine_version  = $isccEngineVersion
            file_version    = [string]$isccVi.FileVersion
            product_version = [string]$isccVi.ProductVersion
            language_file   = $langFile
            compression     = 'lzma2/max'
        }
        installer          = [ordered]@{
            app_id               = '{7C4B9F2A-3E6D-4A8B-9C1F-5D2E8A6B4C70}'
            default_dir          = '%LOCALAPPDATA%\Programs\微信取证分析系统'
            privileges           = 'lowest (per-user, no admin)'
            min_windows          = '10.0.17763 (Windows 10 1809 / 11 x64)'
            desktop_icon_default = 'unchecked (optional)'
            start_menu_icons     = @('微信取证分析系统', '使用说明', '卸载 微信取证分析系统')
            app_mutex            = 'WeChatForensicsAnalysisSystem_AppMutex'
        }
        exclusions         = [ordered]@{
            directories = @($excludeTopDirs + $excludeRelDirs + $excludeDirNames)
            files       = $excludeFiles
            patterns    = $excludePatterns
        }
        warnings           = @($script:Warnings)
    }
    Write-Utf8NoBom -Path $buildInfoPath -Text (($buildInfo | ConvertTo-Json -Depth 8) + "`r`n")
    Log "  构建信息：$buildInfoPath"

    if (-not $KeepStaging) {
        Remove-TreeSafely -Path $payload
        Log '  已清理暂存载荷 work\payload（保留 work\payload-manifest.txt）'
    }
    else {
        Log "  已保留暂存载荷：$payload"
    }

    Log '============================================================'
    Log "构建成功：$Output"
    Log "SHA256：$hash"
    Log "耗时：$([math]::Round($stopwatch.Elapsed.TotalSeconds, 1)) 秒；告警：$($script:Warnings.Count) 条"
    Write-BuildLog
    exit 0
}
catch {
    Log ''
    Log "构建失败：$($_.Exception.Message)"
    if ($_.ScriptStackTrace) { Log "位置：$($_.ScriptStackTrace)" }
    Write-BuildLog
    Write-Host ''
    Write-Host "构建失败：$($_.Exception.Message)" -ForegroundColor Red
    exit 1
}
