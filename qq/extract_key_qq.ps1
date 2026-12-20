<#
.SYNOPSIS
    QQ NT 数据库加密密钥提取器
    通过调试器附加 QQ 进程，在 nt_sqlite3_key_v2 调用点捕获 16 字符 ASCII 密钥。

.DESCRIPTION
    自动检测已安装的 QQ NT，分析 wrapper.node 定位密钥函数，
    启动 QQ 并附加调试器，拦截 nt_sqlite3_key_v2 调用提取密钥。

.PARAMETER WrapperNodePath
    wrapper.node 路径（自动检测，通常无需指定）

.EXAMPLE
    powershell -ExecutionPolicy Bypass -File extract_key_qq.ps1
#>
[OutputType([string])]
param(
    [string]$WrapperNodePath
)

$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [Text.Encoding]::UTF8

# ============================================================
# C# Debug API (embedded, no external DLL needed)
# ============================================================
$DebugApiCode = @'
using System;
using System.Collections.Generic;
using System.Runtime.InteropServices;
using System.Text;

namespace QQKeyExtract
{
    [StructLayout(LayoutKind.Sequential)]
    internal struct STARTUPINFOW
    {
        public int cb;
        public IntPtr lpReserved, lpDesktop, lpTitle;
        public int dwX, dwY, dwXSize, dwYSize, dwXCountChars, dwYCountChars, dwFillAttribute, dwFlags;
        public short wShowWindow, cbReserved2;
        public IntPtr lpReserved2, hStdInput, hStdOutput, hStdError;
    }

    [StructLayout(LayoutKind.Sequential)]
    internal struct PROCESS_INFORMATION
    {
        public IntPtr hProcess, hThread;
        public int dwProcessId, dwThreadId;
    }

    [StructLayout(LayoutKind.Sequential)]
    internal struct DEBUG_EVENT
    {
        public uint dwDebugEventCode, dwProcessId, dwThreadId;
        private uint _padding;
        [MarshalAs(UnmanagedType.ByValArray, SizeConst = 160)]
        public byte[] u;
    }

    internal static class Parser
    {
        public static uint GetExceptionCode(byte[] u) => BitConverter.ToUInt32(u, 0);
        public static ulong GetExceptionAddress(byte[] u) => BitConverter.ToUInt64(u, 16);
        public static IntPtr GetFileHandle(byte[] u) => (IntPtr)BitConverter.ToInt64(u, 0);
        public static uint GetExitCode(byte[] u) => BitConverter.ToUInt32(u, 0);
    }

    [StructLayout(LayoutKind.Sequential)]
    internal struct MODULEENTRY32W
    {
        public uint dwSize, th32ModuleID, th32ProcessID, GlblcntUsage, ProccntUsage;
        public IntPtr modBaseAddr;
        public uint modBaseSize;
        public IntPtr hModule;
        [MarshalAs(UnmanagedType.ByValTStr, SizeConst = 256)]
        public string szModule;
        [MarshalAs(UnmanagedType.ByValTStr, SizeConst = 260)]
        public string szExePath;
    }

    [StructLayout(LayoutKind.Sequential, Pack = 16)]
    internal struct CONTEXT64
    {
        public ulong P1Home, P2Home, P3Home, P4Home, P5Home, P6Home;
        public uint ContextFlags, MxCsr;
        public ushort SegCs, SegDs, SegEs, SegFs, SegGs, SegSs;
        public uint EFlags;
        public ulong Dr0, Dr1, Dr2, Dr3, Dr6, Dr7;
        public ulong Rax, Rcx, Rdx, Rbx, Rsp, Rbp, Rsi, Rdi;
        public ulong R8, R9, R10, R11, R12, R13, R14, R15;
        public ulong Rip;
        [MarshalAs(UnmanagedType.ByValArray, SizeConst = 512)]
        public byte[] FltSave;
        [MarshalAs(UnmanagedType.ByValArray, SizeConst = 26)]
        public ulong[] VectorRegister;
        public ulong VectorControl, DebugControl, LastBranchToRip, LastBranchFromRip, LastExceptionToRip, LastExceptionFromRip;
    }

    internal static class Native
    {
        public const int DEBUG_ONLY_THIS_PROCESS = 0x00000002;
        public const uint EXCEPTION_DEBUG_EVENT = 1, CREATE_THREAD_DEBUG_EVENT = 2, CREATE_PROCESS_DEBUG_EVENT = 3;
        public const uint EXIT_THREAD_DEBUG_EVENT = 4, EXIT_PROCESS_DEBUG_EVENT = 5, LOAD_DLL_DEBUG_EVENT = 6;
        public const uint EXCEPTION_BREAKPOINT = 0x80000003, EXCEPTION_SINGLE_STEP = 0x80000004;
        public const uint DBG_CONTINUE = 0x00010002, DBG_EXCEPTION_NOT_HANDLED = 0x80010001;
        public const uint CONTEXT_ALL = 0x00100000 | 0x0001 | 0x0002 | 0x0008 | 0x0004 | 0x0010;
        public const uint TH32CS_SNAPMODULE = 0x00000008, TH32CS_SNAPMODULE32 = 0x00000010;
        public const uint THREAD_ALL_ACCESS = 0x1FFFFF;

        [DllImport("kernel32.dll", SetLastError = true, CharSet = CharSet.Unicode)]
        public static extern bool CreateProcessW(string app, IntPtr cmd, IntPtr pAttr, IntPtr tAttr, bool inherit,
            int flags, IntPtr env, string dir, ref STARTUPINFOW si, out PROCESS_INFORMATION pi);

        [DllImport("kernel32.dll", SetLastError = true)]
        public static extern bool WaitForDebugEvent(out DEBUG_EVENT evt, uint ms);

        [DllImport("kernel32.dll", SetLastError = true)]
        public static extern bool ContinueDebugEvent(uint pid, uint tid, uint status);

        [DllImport("kernel32.dll", SetLastError = true)]
        public static extern bool TerminateProcess(IntPtr h, int code);

        [DllImport("kernel32.dll", SetLastError = true)]
        public static extern bool CloseHandle(IntPtr h);

        [DllImport("kernel32.dll", SetLastError = true)]
        public static extern bool ReadProcessMemory(IntPtr h, IntPtr addr, byte[] buf, UIntPtr sz, out UIntPtr read);

        [DllImport("kernel32.dll", SetLastError = true)]
        public static extern bool WriteProcessMemory(IntPtr h, IntPtr addr, byte[] buf, UIntPtr sz, out UIntPtr written);

        [DllImport("kernel32.dll", SetLastError = true)]
        public static extern bool FlushInstructionCache(IntPtr h, IntPtr addr, UIntPtr sz);

        [DllImport("kernel32.dll", SetLastError = true)]
        public static extern IntPtr OpenThread(uint access, bool inherit, uint tid);

        [DllImport("kernel32.dll", SetLastError = true)]
        public static extern bool GetThreadContext(IntPtr h, ref CONTEXT64 ctx);

        [DllImport("kernel32.dll", SetLastError = true)]
        public static extern bool SetThreadContext(IntPtr h, ref CONTEXT64 ctx);

        [DllImport("kernel32.dll", SetLastError = true)]
        public static extern IntPtr CreateToolhelp32Snapshot(uint flags, uint pid);

        [DllImport("kernel32.dll", SetLastError = true, CharSet = CharSet.Unicode)]
        public static extern bool Module32FirstW(IntPtr snap, ref MODULEENTRY32W me);

        [DllImport("kernel32.dll", SetLastError = true, CharSet = CharSet.Unicode)]
        public static extern bool Module32NextW(IntPtr snap, ref MODULEENTRY32W me);
    }

    public sealed class Extractor
    {
        private readonly string _qqPath;
        private readonly ulong _funcRva;
        private readonly Action<string> _log;
        private IntPtr _hProcess, _hThread;
        private uint _pid;
        private ulong _wrapperBase, _bpAddr;
        private byte _origByte;
        private bool _bpActive;
        private readonly Dictionary<uint, ulong> _stepping = new Dictionary<uint, ulong>();

        public Extractor(string qqPath, ulong funcRva, Action<string> log)
        {
            _qqPath = qqPath;
            _funcRva = funcRva;
            _log = log ?? (s => { });
        }

        public string Run()
        {
            _log("Starting QQ with debugger...");
            var si = new STARTUPINFOW { cb = Marshal.SizeOf<STARTUPINFOW>() };
            if (!Native.CreateProcessW(_qqPath, IntPtr.Zero, IntPtr.Zero, IntPtr.Zero, false,
                Native.DEBUG_ONLY_THIS_PROCESS, IntPtr.Zero, null, ref si, out var pi))
                throw new Exception($"CreateProcess failed: {Marshal.GetLastWin32Error()}");
            _hProcess = pi.hProcess; _hThread = pi.hThread; _pid = (uint)pi.dwProcessId;
            _log($"QQ started. PID: {_pid}");
            _log("Waiting for wrapper.node to load... Login to QQ when window appears.");

            try { return DebugLoop(); }
            finally { Cleanup(); }
        }

        private ulong GetModuleBase(string name)
        {
            var snap = Native.CreateToolhelp32Snapshot(Native.TH32CS_SNAPMODULE | Native.TH32CS_SNAPMODULE32, _pid);
            if (snap == IntPtr.Zero || snap == (IntPtr)(-1)) return 0;
            try
            {
                var me = new MODULEENTRY32W { dwSize = (uint)Marshal.SizeOf<MODULEENTRY32W>() };
                if (Native.Module32FirstW(snap, ref me))
                    do { if (string.Equals(me.szModule, name, StringComparison.OrdinalIgnoreCase)) return (ulong)me.modBaseAddr; }
                    while (Native.Module32NextW(snap, ref me));
            }
            finally { Native.CloseHandle(snap); }
            return 0;
        }

        private void SetBP()
        {
            _bpAddr = _wrapperBase + _funcRva;
            byte[] buf = new byte[1]; UIntPtr r;
            Native.ReadProcessMemory(_hProcess, (IntPtr)_bpAddr, buf, new UIntPtr(1), out r);
            _origByte = buf[0];
            byte[] cc = { 0xCC }; UIntPtr w;
            Native.WriteProcessMemory(_hProcess, (IntPtr)_bpAddr, cc, new UIntPtr(1), out w);
            Native.FlushInstructionCache(_hProcess, (IntPtr)_bpAddr, new UIntPtr(1));
            _bpActive = true;
            _log($"Breakpoint set at: 0x{_bpAddr:X}");
        }

        private string DebugLoop()
        {
            var evt = new DEBUG_EVENT();
            string result = null;
            while (true)
            {
                if (!Native.WaitForDebugEvent(out evt, 10000))
                {
                    if (Marshal.GetLastWin32Error() == 121) continue; // timeout
                    break;
                }
                uint cs = Native.DBG_CONTINUE;

                switch (evt.dwDebugEventCode)
                {
                    case Native.CREATE_PROCESS_DEBUG_EVENT:
                        var hf = Parser.GetFileHandle(evt.u);
                        if (hf != IntPtr.Zero && hf != (IntPtr)(-1)) Native.CloseHandle(hf);
                        break;
                    case Native.LOAD_DLL_DEBUG_EVENT:
                        var dh = Parser.GetFileHandle(evt.u);
                        if (dh != IntPtr.Zero && dh != (IntPtr)(-1)) Native.CloseHandle(dh);
                        if (_wrapperBase == 0)
                        {
                            _wrapperBase = GetModuleBase("wrapper.node");
                            if (_wrapperBase != 0) { _log($"wrapper.node @ 0x{_wrapperBase:X}"); SetBP(); }
                        }
                        break;
                    case Native.EXCEPTION_DEBUG_EVENT:
                        uint ec = Parser.GetExceptionCode(evt.u);
                        ulong ea = Parser.GetExceptionAddress(evt.u);
                        if (ec == Native.EXCEPTION_BREAKPOINT && _bpActive && ea == _bpAddr)
                        {
                            RestoreOrig();
                            string key = HandleBP(evt.dwThreadId);
                            if (key != null)
                            {
                                result = key;
                                Native.TerminateProcess(_hProcess, 0);
                            }
                        }
                        else if (ec == Native.EXCEPTION_SINGLE_STEP && _stepping.ContainsKey(evt.dwThreadId))
                        {
                            ClearTF(evt.dwThreadId);
                            ReinstallBP();
                            _stepping.Remove(evt.dwThreadId);
                        }
                        else cs = Native.DBG_EXCEPTION_NOT_HANDLED;
                        break;
                    case Native.EXIT_PROCESS_DEBUG_EVENT:
                        return result;
                }
                Native.ContinueDebugEvent(evt.dwProcessId, evt.dwThreadId, cs);
            }
            return result;
        }

        private void RestoreOrig() { var b = new byte[] { _origByte }; UIntPtr w; Native.WriteProcessMemory(_hProcess, (IntPtr)_bpAddr, b, new UIntPtr(1), out w); Native.FlushInstructionCache(_hProcess, (IntPtr)_bpAddr, new UIntPtr(1)); }
        private void ReinstallBP() { var b = new byte[] { 0xCC }; UIntPtr w; Native.WriteProcessMemory(_hProcess, (IntPtr)_bpAddr, b, new UIntPtr(1), out w); Native.FlushInstructionCache(_hProcess, (IntPtr)_bpAddr, new UIntPtr(1)); _bpActive = true; }

        private string HandleBP(uint tid)
        {
            var h = Native.OpenThread(Native.THREAD_ALL_ACCESS, false, tid);
            if (h == IntPtr.Zero) return null;
            try
            {
                var ctx = new CONTEXT64 { ContextFlags = Native.CONTEXT_ALL, FltSave = new byte[512], VectorRegister = new ulong[26] };
                if (!Native.GetThreadContext(h, ref ctx)) return null;
                ctx.Rip--;
                byte[] buf = new byte[256]; UIntPtr r;
                if (!Native.ReadProcessMemory(_hProcess, (IntPtr)ctx.R8, buf, new UIntPtr(256), out r)) { SetSingleStep(h, ref ctx, tid); return null; }
                int nl = Array.IndexOf(buf, (byte)0);
                if (nl < 0) nl = (int)(ulong)r;
                string ks = Encoding.ASCII.GetString(buf, 0, nl);
                if (ks.Length == 16 && ks.All(c => c >= 32 && c <= 126))
                {
                    _log(""); _log("========================================"); _log($"KEY: {ks}"); _log("========================================");
                    return ks;
                }
                SetSingleStep(h, ref ctx, tid);
                return null;
            }
            finally { Native.CloseHandle(h); }
        }

        private void SetSingleStep(IntPtr h, ref CONTEXT64 ctx, uint tid) { ctx.EFlags |= 0x100; Native.SetThreadContext(h, ref ctx); _stepping[tid] = _bpAddr; _bpActive = false; }
        private void ClearTF(uint tid) { var h = Native.OpenThread(Native.THREAD_ALL_ACCESS, false, tid); if (h == IntPtr.Zero) return; try { var ctx = new CONTEXT64 { ContextFlags = Native.CONTEXT_ALL, FltSave = new byte[512], VectorRegister = new ulong[26] }; if (Native.GetThreadContext(h, ref ctx)) { ctx.EFlags &= ~0x100u; Native.SetThreadContext(h, ref ctx); } } finally { Native.CloseHandle(h); } }
        private void Cleanup() { if (_hProcess != IntPtr.Zero) { Native.CloseHandle(_hProcess); _hProcess = IntPtr.Zero; } if (_hThread != IntPtr.Zero) { Native.CloseHandle(_hThread); _hThread = IntPtr.Zero; } }
    }
}
'@

# ============================================================
# Helper Functions
# ============================================================
function Read-UInt16 { param([byte[]]$B, [int]$O); [BitConverter]::ToUInt16($B, $O) }
function Read-UInt32 { param([byte[]]$B, [int]$O); [BitConverter]::ToUInt32($B, $O) }
function Read-UInt64 { param([byte[]]$B, [int]$O); [BitConverter]::ToUInt64($B, $O) }
function Read-Int32  { param([byte[]]$B, [int]$O); [BitConverter]::ToInt32($B, $O) }

function Find-Bytes {
    param([byte[]]$Data, [byte[]]$Pat, [int]$Start, [int]$End)
    if ($End -lt 0) { $End = $Data.Length }
    for ($i = $Start; $i -le ($End - $Pat.Length); $i++) {
        $f = $true
        for ($j = 0; $j -lt $Pat.Length; $j++) { if ($Data[$i + $j] -ne $Pat[$j]) { $f = $false; break } }
        if ($f) { return $i }
    }
    return -1
}

function Get-QQInfo {
    Write-Host "Detecting installed QQ..." -ForegroundColor Yellow
    $reg = $null
    foreach ($key in @("HKLM:\SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall\QQ",
                       "HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\NTQQ")) {
        if (Test-Path $key) { $reg = Get-ItemProperty -Path $key -ErrorAction SilentlyContinue; if ($reg -and $reg.UninstallString) { break } }
    }
    if (-not $reg -or -not $reg.UninstallString) { throw "QQ not found in registry" }
    $us = $reg.UninstallString
    $installPath = if ($us.StartsWith('"')) { $us.Substring(1, $us.IndexOf('"', 1) - 1) } else { $us.Split(' ')[0] }
    $installDir = Split-Path -Parent $installPath
    if (-not (Test-Path $installDir)) { throw "QQ install dir not found: $installDir" }

    $version = $null
    $versionsDir = Join-Path $installDir "versions"
    $configJson = Join-Path $installDir "config.json"
    if (Test-Path $configJson) {
        $m = [regex]::Match((Get-Content $configJson -Raw), '"curVersion"\s*:\s*"([^"]+)"')
        if ($m.Success) { $version = $m.Groups[1].Value }
    }
    $versionDir = if ($version) { Join-Path $versionsDir $version } else { @(Get-ChildItem $versionsDir -Directory)[0].FullName }
    if (-not (Test-Path $versionDir)) { throw "Version dir not found" }

    $wrapper = Join-Path $versionDir "resources\app\wrapper.node"
    $qqExe = Join-Path $installDir "QQ.exe"
    if (-not (Test-Path $wrapper)) { throw "wrapper.node not found: $wrapper" }
    if (-not (Test-Path $qqExe)) { throw "QQ.exe not found: $qqExe" }

    Write-Host "QQ Install: $installDir" -ForegroundColor Cyan
    Write-Host "Version:    $version" -ForegroundColor Cyan
    Write-Host "wrapper:    $wrapper" -ForegroundColor Cyan
    return @{ InstallDir = $installDir; Version = $version; QQExe = $qqExe; Wrapper = $wrapper }
}

# ============================================================
# Main
# ============================================================
Write-Host ""
Write-Host "========================================" -ForegroundColor Cyan
Write-Host "  QQ NT Key Extractor" -ForegroundColor Cyan
Write-Host "========================================" -ForegroundColor Cyan
Write-Host ""

# Detect QQ
$qq = $null
if ($WrapperNodePath) {
    $qq = @{ QQExe = ""; Wrapper = $WrapperNodePath }
    $wrapperFile = $WrapperNodePath
} else {
    $qq = Get-QQInfo
    $wrapperFile = $qq.Wrapper
}

# Parse wrapper.node -> find function RVA
Write-Host "Analyzing wrapper.node..." -ForegroundColor Yellow
$bytes = [IO.File]::ReadAllBytes($wrapperFile)
$targetPat = [Text.Encoding]::ASCII.GetBytes("nt_sqlite3_key_v2: db=%p zDb=%s")

# DOS -> PE -> sections
$e_lfanew = Read-UInt32 $bytes 0x3C
$coffOff = $e_lfanew + 4
$numSec = Read-UInt16 $bytes ($coffOff + 2)
$optHdrSize = Read-UInt16 $bytes ($coffOff + 16)
$optOff = $coffOff + 20
$sectionsOff = $optOff + $optHdrSize

$sections = @{}
for ($i = 0; $i -lt $numSec; $i++) {
    $so = $sectionsOff + $i * 40
    $name = [Text.Encoding]::ASCII.GetString($bytes[$so..($so + 7)]).TrimEnd([char]0)
    $sections[$name] = @{
        VA = Read-UInt32 $bytes ($so + 12)
        VSize = Read-UInt32 $bytes ($so + 8)
        RawPtr = Read-UInt32 $bytes ($so + 20)
        RawSize = Read-UInt32 $bytes ($so + 16)
    }
}

# Find string in .rdata
$rd = $sections[".rdata"]
$pf = Find-Bytes $bytes $targetPat $rd.RawPtr ($rd.RawPtr + $rd.RawSize)
if ($pf -lt 0) { throw "Target string not found in wrapper.node" }
$strRVA = [uint64]$rd.VA + ($pf - $rd.RawPtr)
Write-Host "String RVA: 0x$($strRVA.ToString('X'))" -ForegroundColor Cyan

# Find LEA in .text
$tx = $sections[".text"]
$leaRVA = $null
for ($i = 1; $i -lt ($tx.RawSize - 6); $i++) {
    $fo = $tx.RawPtr + $i
    if ($bytes[$fo] -ne 0x8D) { continue }
    if (($bytes[$fo - 1] -band 0xF8) -ne 0x48) { continue }
    if (($bytes[$fo + 1] -band 0xC7) -ne 0x05) { continue }
    $disp = Read-Int32 $bytes ($fo + 2)
    $instrRVA = $tx.VA + $i - 1
    if (($instrRVA + 7 + $disp) -eq $strRVA) { $leaRVA = $instrRVA; break }
}
if (-not $leaRVA) { throw "LEA instruction not found" }
Write-Host "LEA RVA: 0x$($leaRVA.ToString('X'))" -ForegroundColor Cyan

# Binary search exception dir for function
$excRVA = Read-UInt32 $bytes ($optOff + 112 + 3 * 8)
$excSize = Read-UInt32 $bytes ($optOff + 112 + 3 * 8 + 4)
$excSec = $sections.Values | Where-Object { $excRVA -ge $_.VA -and $excRVA -lt ($_.VA + $_.VSize) } | Select-Object -First 1
$excOff = $excSec.RawPtr + ($excRVA - $excSec.VA)
$nEnt = $excSize / 12

$funcRVA = $null; $left = 0; $right = $nEnt - 1; $target = [uint32]$leaRVA
while ($left -le $right) {
    $mid = [Math]::Floor(($left + $right) / 2)
    $eo = $excOff + $mid * 12
    $begin = Read-UInt32 $bytes $eo; $end = Read-UInt32 $bytes ($eo + 4)
    if ($target -lt $begin) { $right = $mid - 1 }
    elseif ($target -ge $end) { $left = $mid + 1 }
    else { $funcRVA = $begin; break }
}
if (-not $funcRVA) { throw "Function not found in exception directory" }
Write-Host "Function RVA: 0x$($funcRVA.ToString('X'))" -ForegroundColor Green

# Run debugger
Write-Host ""
Write-Host "=== Launching QQ with debugger ===" -ForegroundColor Yellow
Write-Host "Login to QQ when the window appears..." -ForegroundColor White
Write-Host ""

Add-Type -TypeDefinition $DebugApiCode -Language CSharp

$logAction = [Action[string]] { param($m) Write-Host $m -ForegroundColor Cyan }
$ext = New-Object QQKeyExtract.Extractor($qq.QQExe, [uint64]$funcRVA, $logAction)
$key = $ext.Run()

if ($key) {
    Write-Host ""
    Write-Host "========================================" -ForegroundColor Green
    Write-Host "  KEY: $key" -ForegroundColor Green
    Write-Host "========================================" -ForegroundColor Green

    # Save key
    $keyFile = Join-Path (Split-Path -Parent $MyInvocation.MyCommand.Path) "..\qq_key.txt"
    $key | Out-File -FilePath $keyFile -Encoding ASCII
    Write-Host "Saved to: $keyFile" -ForegroundColor Gray

    return $key
} else {
    Write-Host "Key extraction failed." -ForegroundColor Red
    return $null
}
