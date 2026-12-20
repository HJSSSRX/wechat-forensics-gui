#requires -Version 5.1
<#
.SYNOPSIS
    用 Windows 自带的 .NET Framework 4.x csc.exe 编译「微信取证分析系统」WinExe 启动器。

.DESCRIPTION
    依赖：Windows 自带的 C:\Windows\Microsoft.NET\Framework64\v4.0.30319\csc.exe
          （或 32 位 Framework 目录下的 csc.exe；不需要安装 Visual Studio / .NET SDK）。
    输入：同目录 Launcher.cs、launcher.manifest、AssemblyInfo.cs.template，
          packaging\assets\app.ico
    输出：<OutDir>\微信取证分析系统.exe 与 launcher-build.json

.EXAMPLE
    powershell -NoProfile -ExecutionPolicy Bypass -File .\build_launcher.ps1 -Version 2.2.2
#>
[CmdletBinding()]
param(
    [string]$SourceDir = '',
    [string]$AssetsDir = '',
    [string]$OutDir = '',
    [string]$Version = '2.2.2',
    [string]$Csc = ''
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

function Write-Utf8NoBom {
    param([string]$Path, [string]$Text)
    $enc = New-Object System.Text.UTF8Encoding($false)
    [System.IO.File]::WriteAllText($Path, $Text, $enc)
}

function Get-NumericVersion {
    param([string]$Value)
    $m = [regex]::Match($Value, '^(\d+)(?:\.(\d+))?(?:\.(\d+))?(?:\.(\d+))?')
    if (-not $m.Success) {
        throw "版本号格式无法解析：'$Value'（需要形如 2.2.2）"
    }
    $parts = @()
    for ($i = 1; $i -le 4; $i++) {
        if ($m.Groups[$i].Success) { $parts += [int]$m.Groups[$i].Value } else { $parts += 0 }
    }
    return ($parts -join '.')
}

function Get-PeSubsystem {
    param([string]$Path)
    $bytes = [System.IO.File]::ReadAllBytes($Path)
    if ($bytes.Length -lt 0x100) { throw "文件过小，不是有效 PE：$Path" }
    if ($bytes[0] -ne 0x4D -or $bytes[1] -ne 0x5A) { throw "缺少 MZ 头：$Path" }
    $peOffset = [BitConverter]::ToInt32($bytes, 0x3C)
    if ($bytes[$peOffset] -ne 0x50 -or $bytes[$peOffset + 1] -ne 0x45) { throw "缺少 PE 签名：$Path" }
    $optOffset = $peOffset + 24
    return [BitConverter]::ToUInt16($bytes, $optOffset + 68)
}

function Invoke-Csc {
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

$scriptDir = $PSScriptRoot
$packagingRoot = Split-Path -Parent $scriptDir
if (-not $SourceDir) { $SourceDir = $scriptDir }
if (-not $AssetsDir) { $AssetsDir = Join-Path $packagingRoot 'assets' }
if (-not $OutDir) { $OutDir = Join-Path $packagingRoot 'out\launcher' }

$sourceFile = Join-Path $SourceDir 'Launcher.cs'
$manifest = Join-Path $SourceDir 'launcher.manifest'
$template = Join-Path $SourceDir 'AssemblyInfo.cs.template'
$icon = Join-Path $AssetsDir 'app.ico'

foreach ($p in @($sourceFile, $manifest, $template, $icon)) {
    if (-not (Test-Path -LiteralPath $p -PathType Leaf)) {
        throw "缺少启动器构建输入：$p"
    }
}

$cscPath = $Csc
if (-not $cscPath) {
    $candidates = @(
        (Join-Path $env:WINDIR 'Microsoft.NET\Framework64\v4.0.30319\csc.exe'),
        (Join-Path $env:WINDIR 'Microsoft.NET\Framework\v4.0.30319\csc.exe')
    )
    $cscPath = $candidates | Where-Object { Test-Path -LiteralPath $_ -PathType Leaf } | Select-Object -First 1
}
if (-not $cscPath -or -not (Test-Path -LiteralPath $cscPath -PathType Leaf)) {
    throw '未找到 .NET Framework 4.x 的 csc.exe（Windows 自带）。请确认系统已启用 .NET Framework 4.x，或用 -Csc 指定 csc.exe 路径。'
}

$numericVersion = Get-NumericVersion -Value $Version
New-Item -ItemType Directory -Force -Path $OutDir | Out-Null
$genDir = Join-Path $OutDir '_gen'
New-Item -ItemType Directory -Force -Path $genDir | Out-Null
$genFile = Join-Path $genDir 'AssemblyInfo.g.cs'
$templateText = [System.IO.File]::ReadAllText($template, (New-Object System.Text.UTF8Encoding($false)))
$genText = $templateText.Replace('@VERSION4@', $numericVersion)
Write-Utf8NoBom -Path $genFile -Text $genText

$outFile = Join-Path $OutDir '微信取证分析系统.exe'
if (Test-Path -LiteralPath $outFile) { Remove-Item -LiteralPath $outFile -Force }

$cscArgs = @(
    '/nologo',
    '/target:winexe',
    '/platform:anycpu',
    '/optimize+',
    '/debug-',
    '/warn:4',
    '/codepage:65001',
    "/out:$outFile",
    "/win32icon:$icon",
    "/win32manifest:$manifest",
    '/reference:System.dll',
    '/reference:System.Windows.Forms.dll',
    $genFile,
    $sourceFile
)

Write-Host "[launcher] csc: $cscPath"
Write-Host "[launcher] version: $Version (assembly $numericVersion)"
$result = Invoke-Csc -Exe $cscPath -Arguments $cscArgs
if ($result.Lines.Count -gt 0) { $result.Lines | ForEach-Object { Write-Host "  $_" } }
if ($result.ExitCode -ne 0) {
    throw "csc 编译失败（退出码 $($result.ExitCode)）"
}
if (-not (Test-Path -LiteralPath $outFile -PathType Leaf)) {
    throw "csc 返回成功，但未生成输出文件：$outFile"
}

$subsystem = Get-PeSubsystem -Path $outFile
if ($subsystem -ne 2) {
    throw "启动器不是 Windows GUI 子系统（PE Subsystem=$subsystem，期望 2/WinExe）"
}
$vi = (Get-Item -LiteralPath $outFile).VersionInfo
if ($vi.FileVersion -ne $numericVersion) {
    throw "启动器版本信息不正确：FileVersion='$($vi.FileVersion)'，期望 '$numericVersion'"
}
$hash = (Get-FileHash -LiteralPath $outFile -Algorithm SHA256).Hash
$item = Get-Item -LiteralPath $outFile
$sourceHash = (Get-FileHash -LiteralPath $sourceFile -Algorithm SHA256).Hash

$info = [ordered]@{
    launcher          = $outFile
    product_name      = '微信取证分析系统'
    version           = $Version
    assembly_version  = $numericVersion
    sha256            = $hash
    bytes             = $item.Length
    pe_subsystem      = $subsystem
    pe_subsystem_name = 'Windows GUI (WinExe)'
    file_version      = $vi.FileVersion
    product_name_ver  = $vi.ProductName
    csc               = $cscPath
    source_sha256     = $sourceHash
    built_at          = (Get-Date).ToString('yyyy-MM-ddTHH:mm:sszzz')
}
$infoPath = Join-Path $OutDir 'launcher-build.json'
Write-Utf8NoBom -Path $infoPath -Text (($info | ConvertTo-Json -Depth 5) + "`n")

Write-Host "[launcher] OK: $outFile"
Write-Host "[launcher] size: $($item.Length) bytes, subsystem: $subsystem (WinExe), FileVersion: $($vi.FileVersion)"
Write-Host "[launcher] sha256: $hash"
Write-Host "[launcher] info: $infoPath"
exit 0
