#requires -Version 5.1
<#
.SYNOPSIS
    用产品图标 app_icon.png 生成 Inno Setup 6 现代向导所需的品牌图。

.DESCRIPTION
    输出（均为 24 位 BMP，供 [Setup] WizardImageFile / WizardSmallImageFile 使用）：
      wizard-banner.bmp  164 x 314  欢迎/完成页左侧大图
      wizard-small.bmp    55 x  55  内页右上角小图
    同时输出同名 PNG 预览（wizard-banner.png / wizard-small.png），便于审阅。

    只依赖 Windows 自带的 System.Drawing（无需第三方库）。
    在 PowerShell 7 或 Windows PowerShell 5.1 下均可运行：
      powershell -NoProfile -ExecutionPolicy Bypass -File .\make_branding.ps1 -Version 2.2.2
#>
[CmdletBinding()]
param(
    [string]$AssetsDir = $PSScriptRoot,
    [string]$Version = '2.2.2'
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Drawing

$iconPath = Join-Path $AssetsDir 'app_icon.png'
if (-not (Test-Path -LiteralPath $iconPath -PathType Leaf)) {
    throw "缺少品牌图标：$iconPath"
}

function New-RoundedPath {
    param([single]$X, [single]$Y, [single]$W, [single]$H, [single]$Radius)
    $path = New-Object System.Drawing.Drawing2D.GraphicsPath
    $d = $Radius * 2
    $path.AddArc($X, $Y, $d, $d, 180, 90)
    $path.AddArc($X + $W - $d, $Y, $d, $d, 270, 90)
    $path.AddArc($X + $W - $d, $Y + $H - $d, $d, $d, 0, 90)
    $path.AddArc($X, $Y + $H - $d, $d, $d, 90, 90)
    $path.CloseFigure()
    return $path
}

function Get-FontFamily {
    param([string[]]$Names)
    $installed = (New-Object System.Drawing.Text.InstalledFontCollection).Families | ForEach-Object { $_.Name }
    foreach ($n in $Names) {
        if ($installed -contains $n) { return $n }
    }
    return 'Arial'
}

function Draw-CenteredText {
    param(
        [System.Drawing.Graphics]$Graphics,
        [string]$Text,
        [System.Drawing.Font]$Font,
        [System.Drawing.Brush]$Brush,
        [single]$Y,
        [single]$Height,
        [single]$Width
    )
    $fmt = New-Object System.Drawing.StringFormat
    $fmt.Alignment = [System.Drawing.StringAlignment]::Center
    $fmt.LineAlignment = [System.Drawing.StringAlignment]::Center
    $fmt.FormatFlags = [System.Drawing.StringFormatFlags]::NoWrap
    $rect = New-Object System.Drawing.RectangleF(0, $Y, $Width, $Height)
    $Graphics.DrawString($Text, $Font, $Brush, $rect, $fmt)
    $fmt.Dispose()
}

function Save-Outputs {
    param([System.Drawing.Bitmap]$Bitmap, [string]$BaseName)
    $bmpPath = Join-Path $AssetsDir "$BaseName.bmp"
    $pngPath = Join-Path $AssetsDir "$BaseName.png"
    $Bitmap.Save($bmpPath, [System.Drawing.Imaging.ImageFormat]::Bmp)
    $Bitmap.Save($pngPath, [System.Drawing.Imaging.ImageFormat]::Png)
    Write-Host "[branding] $bmpPath ($($Bitmap.Width)x$($Bitmap.Height))"
    Write-Host "[branding] $pngPath"
}

$familyName = Get-FontFamily -Names @('Microsoft YaHei UI', 'Microsoft YaHei', '微软雅黑', 'SimHei', 'Segoe UI')
Write-Host "[branding] font family: $familyName"

# ---------------------------------------------------------------------------
# 1) 大图 164 x 314：深蓝品牌渐变 + 图标 + 产品名 + 标语
# ---------------------------------------------------------------------------
$bw = 164
$bh = 314
$banner = New-Object System.Drawing.Bitmap($bw, $bh, [System.Drawing.Imaging.PixelFormat]::Format24bppRgb)
$g = [System.Drawing.Graphics]::FromImage($banner)
$g.SmoothingMode = [System.Drawing.Drawing2D.SmoothingMode]::AntiAlias
$g.InterpolationMode = [System.Drawing.Drawing2D.InterpolationMode]::HighQualityBicubic
$g.PixelOffsetMode = [System.Drawing.Drawing2D.PixelOffsetMode]::HighQuality
$g.TextRenderingHint = [System.Drawing.Text.TextRenderingHint]::AntiAliasGridFit

$bgRect = New-Object System.Drawing.Rectangle(0, 0, $bw, $bh)
$bgBrush = New-Object System.Drawing.Drawing2D.LinearGradientBrush(
    $bgRect,
    [System.Drawing.Color]::FromArgb(255, 10, 23, 47),
    [System.Drawing.Color]::FromArgb(255, 29, 78, 216),
    [single]70
)
$g.FillRectangle($bgBrush, $bgRect)
$bgBrush.Dispose()

# 装饰性半透明圆
$deco1 = New-Object System.Drawing.SolidBrush([System.Drawing.Color]::FromArgb(22, 255, 255, 255))
$g.FillEllipse($deco1, 78, -62, 160, 160)
$g.FillEllipse($deco1, -82, 206, 176, 176)
$deco1.Dispose()
$deco2 = New-Object System.Drawing.SolidBrush([System.Drawing.Color]::FromArgb(16, 125, 211, 252))
$g.FillEllipse($deco2, 104, 138, 120, 120)
$deco2.Dispose()

# 细进度/高光条（右侧）
$accent = New-Object System.Drawing.SolidBrush([System.Drawing.Color]::FromArgb(110, 96, 165, 250))
$g.FillRectangle($accent, 20, 22, 34, 3)
$accent.Dispose()

# 图标（带柔和白色光晕）
$glow = New-Object System.Drawing.SolidBrush([System.Drawing.Color]::FromArgb(20, 255, 255, 255))
$g.FillEllipse($glow, 22, 30, 120, 120)
$glow.Dispose()
$icon = [System.Drawing.Image]::FromFile($iconPath)
$g.DrawImage($icon, 34, 38, 96, 96)

# 产品名
$white = New-Object System.Drawing.SolidBrush([System.Drawing.Color]::FromArgb(255, 255, 255, 255))
$soft = New-Object System.Drawing.SolidBrush([System.Drawing.Color]::FromArgb(235, 232, 241, 255))
$tagBrush = New-Object System.Drawing.SolidBrush([System.Drawing.Color]::FromArgb(230, 184, 206, 255))
$dimBrush = New-Object System.Drawing.SolidBrush([System.Drawing.Color]::FromArgb(190, 144, 171, 221))

$titleFont = New-Object System.Drawing.Font($familyName, [single]22, [System.Drawing.FontStyle]::Bold, [System.Drawing.GraphicsUnit]::Point)
$tagFont = New-Object System.Drawing.Font($familyName, [single]8.5, [System.Drawing.FontStyle]::Regular, [System.Drawing.GraphicsUnit]::Point)
$smallFont = New-Object System.Drawing.Font($familyName, [single]7.2, [System.Drawing.FontStyle]::Regular, [System.Drawing.GraphicsUnit]::Point)

Draw-CenteredText -Graphics $g -Text '微信取证' -Font $titleFont -Brush $white -Y 150 -Height 36 -Width 164
Draw-CenteredText -Graphics $g -Text '分析系统' -Font $titleFont -Brush $soft -Y 187 -Height 36 -Width 164
Draw-CenteredText -Graphics $g -Text '本地 · 离线 · 可审计' -Font $tagFont -Brush $tagBrush -Y 239 -Height 20 -Width 164

# 分隔线
$linePen = New-Object System.Drawing.Pen([System.Drawing.Color]::FromArgb(70, 255, 255, 255), [single]1)
$g.DrawLine($linePen, 42, 270, 122, 270)
$linePen.Dispose()

Draw-CenteredText -Graphics $g -Text "v$Version  ·  Windows 安装版" -Font $smallFont -Brush $dimBrush -Y 278 -Height 18 -Width 164

Save-Outputs -Bitmap $banner -BaseName 'wizard-banner'
$g.Dispose()
$banner.Dispose()
$icon.Dispose()
$white.Dispose(); $soft.Dispose(); $tagBrush.Dispose(); $dimBrush.Dispose()
$titleFont.Dispose(); $tagFont.Dispose(); $smallFont.Dispose()

# ---------------------------------------------------------------------------
# 2) 小图 55 x 55：白底 + 产品图标
# ---------------------------------------------------------------------------
$sw = 55
$sh = 55
$small = New-Object System.Drawing.Bitmap($sw, $sh, [System.Drawing.Imaging.PixelFormat]::Format24bppRgb)
$sg = [System.Drawing.Graphics]::FromImage($small)
$sg.Clear([System.Drawing.Color]::White)
$sg.SmoothingMode = [System.Drawing.Drawing2D.SmoothingMode]::AntiAlias
$sg.InterpolationMode = [System.Drawing.Drawing2D.InterpolationMode]::HighQualityBicubic
$sg.PixelOffsetMode = [System.Drawing.Drawing2D.PixelOffsetMode]::HighQuality
$icon2 = [System.Drawing.Image]::FromFile($iconPath)
$sg.DrawImage($icon2, 5, 5, 45, 45)

Save-Outputs -Bitmap $small -BaseName 'wizard-small'
$sg.Dispose()
$small.Dispose()
$icon2.Dispose()

Write-Host '[branding] done.'
exit 0
