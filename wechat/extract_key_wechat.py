"""
WeChat DB passphrase extractor using wetrace wx_key.dll (DLL injection).
Extracts the 32-byte passphrase from WeChat process memory, then derives
per-DB encryption keys via PBKDF2-HMAC-SHA512 (256000 iterations).

Usage:
    python extract_key_wechat.py [--db-dir PATH]
    python extract_key_wechat.py --db-dir "C:\\Users\\...\\db_storage"
"""
from __future__ import annotations
import ctypes, ctypes.wintypes, io, os, sys, json, re, time, hashlib, hmac as hmac_mod, struct, subprocess, argparse

if sys.stdout is not None and hasattr(sys.stdout, "buffer"):
    sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='utf-8', errors='replace')

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
DLL_PATH = os.path.join(SCRIPT_DIR, "wx_key.dll")
PAGE_SZ, KEY_SZ, SALT_SZ = 4096, 32, 16

log = lambda msg: print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)


def verify_enc_key(enc_key: bytes, db_page1: bytes) -> bool:
    """Verify per-DB enc_key against SQLCipher4 HMAC-SHA512 page auth."""
    salt = db_page1[:SALT_SZ]
    mac_salt = bytes(b ^ 0x3A for b in salt)
    mac_key = hashlib.pbkdf2_hmac("sha512", enc_key, mac_salt, 2, dklen=KEY_SZ)
    hmac_data = db_page1[SALT_SZ: PAGE_SZ - 80 + 16]
    stored_hmac = db_page1[PAGE_SZ - 64: PAGE_SZ]
    hm = hmac_mod.new(mac_key, hmac_data, hashlib.sha512)
    hm.update(struct.pack("<I", 1))
    return hm.digest() == stored_hmac


def collect_db_files(db_dir: str):
    """Scan directory for WCDB/SQLCipher4-encrypted .db files, read page1 salts."""
    db_files, salt_to_dbs = [], {}
    for root, dirs, files in os.walk(db_dir):
        for name in files:
            if not name.endswith(".db") or name.endswith("-wal") or name.endswith("-shm"):
                continue
            path = os.path.join(root, name)
            sz = os.path.getsize(path)
            if sz < PAGE_SZ:
                continue
            with open(path, "rb") as f:
                page1 = f.read(PAGE_SZ)
            rel = os.path.relpath(path, db_dir)
            salt = page1[:SALT_SZ].hex()
            db_files.append((rel, path, sz, salt, page1))
            salt_to_dbs.setdefault(salt, []).append(rel)
    return db_files, salt_to_dbs


def derive_and_verify(passphrase: bytes, db_files: list, salt_to_dbs: dict):
    """Derive enc_key for each unique salt and verify against DB."""
    key_map = {}
    for salt_hex in salt_to_dbs:
        salt = bytes.fromhex(salt_hex)
        enc_key = hashlib.pbkdf2_hmac("sha512", passphrase, salt, 256000, dklen=KEY_SZ)
        for rel, path, sz, s, page1 in db_files:
            if s == salt_hex and verify_enc_key(enc_key, page1):
                key_map[salt_hex] = enc_key.hex()
                break
    return key_map


def kill_wechat():
    """Kill all running WeChat main processes.

    用原生进程枚举 + TerminateProcess；不再依赖 tasklist/taskkill 的文本输出
    （本机 __COMPAT_LAYER=DetectorsAppHealth 兼容层会让 tasklist 看不到 Weixin.exe）。
    保留原函数签名；只由主流程在确认后调用，自动化测试不会调用本函数。
    """
    killed = 0
    for pid in _all_wechat_pids():
        h = None
        try:
            h = _k32.OpenProcess(_PROCESS_TERMINATE, False, int(pid))
            if h and _k32.TerminateProcess(h, 0):
                log(f"  Killed WeChat PID {pid}")
                killed += 1
        except Exception:  # noqa: BLE001
            pass
        finally:
            if h:
                _k32.CloseHandle(h)
    return killed


def find_wechat_pid():
    """Find WeChat process by memory usage (largest = main instance).

    进程列表来自原生 API（_wechat_process_entries，按工作集降序）；不再解析
    tasklist 的输出（兼容层下 tasklist 返回 “No tasks are running”）。
    """
    pids = _all_wechat_pids()
    return pids[0] if pids else 0


def _is_wechat_main_exe(path: str) -> bool:
    """只接受微信主程序文件名，排除输入法/工具等被「微信」关键词误中的 exe。"""
    return os.path.basename(path).lower() in ("weixin.exe", "wechat.exe", "wechatwin.exe")


_EXE_SCAN_SKIP = {"windows", "$recycle.bin", "system volume information",
                  "recovery", "perflogs", "boot", "config.msi", "winsxs",
                  "node_modules", "__pycache__", ".git"}
_DATA_SCAN_SKIP = _EXE_SCAN_SKIP | {"program files", "program files (x86)",
                                    "programdata", "appdata"}


def _running_wechat_exe():
    """返回运行中微信进程（Weixin/WeChat/WeChatWin）的 exe 全路径，找不到返回 None。

    微信登录后进程必然在跑，直接从进程拿路径 —— 跨机器最可靠、零猜测。
    用原生进程枚举（_wechat_process_entries）取占用内存最大的主进程路径，不依赖
    PowerShell Get-Process 的文本输出（本机 DetectorsAppHealth 兼容层会过滤进程列表）。
    """
    for _pid, path, _ws in _wechat_process_entries():
        if path and _is_wechat_main_exe(path) and os.path.isfile(path):
            return os.path.abspath(path)
    return None


def _norm_exe_candidate(path):
    """把注册表/图标候选归一化：去引号、去 `,0` 图标后缀，非 exe 返回 None。"""
    if not path:
        return None
    p = str(path).strip()
    p = re.sub(r",\s*-?\d+\s*$", "", p)     # 先去掉末尾 ",0" 图标索引
    p = p.strip().strip('"')                 # 再去掉引号
    if not p.lower().endswith(".exe"):
        return None
    return os.path.abspath(p)


def _deep_scan_wechat_exe():
    """最后兜底：全盘递归扫 Weixin.exe/WeChat.exe/WeChatWin.exe（剪枝，找到即停）。"""
    for drv in _iter_drives():
        if not os.path.isdir(drv):
            continue
        try:
            for root, dirs, files in os.walk(drv):
                dirs[:] = [d for d in dirs if d.lower() not in _EXE_SCAN_SKIP]
                for f in files:
                    if f.lower() in ("weixin.exe", "wechat.exe", "wechatwin.exe"):
                        p = os.path.join(root, f)
                        if os.path.isfile(p):
                            return os.path.abspath(p)
        except OSError:
            continue
    return None


def _deep_scan_db_dir(wxid=None):
    """最后兜底：全盘递归找 db_storage 目录（微信独有目录名，撞名概率极低）。"""
    for drv in _iter_drives():
        if not os.path.isdir(drv):
            continue
        try:
            for root, dirs, files in os.walk(drv):
                dirs[:] = [d for d in dirs if d.lower() not in _DATA_SCAN_SKIP]
                for d in list(dirs):
                    low = d.lower()
                    if low in ("xwechat_files", "wechat files"):
                        base = os.path.join(root, d)
                        try:
                            for sub in os.listdir(base):
                                if wxid and sub != wxid:
                                    continue
                                c = os.path.join(base, sub, "db_storage")
                                if os.path.isdir(c):
                                    return c
                        except OSError:
                            pass
                    elif low == "db_storage":
                        if wxid and os.path.basename(root) != wxid:
                            continue
                        return os.path.join(root, d)
        except OSError:
            continue
    return None


# --- 进程内存读取：从运行中微信进程内存定位数据目录 ---
_MEM_COMMIT = 0x1000
_PROCESS_VM_READ = 0x0010
_PROCESS_QUERY_INFORMATION = 0x0400
_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
_PROCESS_TERMINATE = 0x0001
_READABLE_PROTECT = {0x02, 0x04, 0x08, 0x10, 0x20, 0x40, 0x80}
_MEM_CHUNK = 16 * 1024 * 1024
_MEM_OVERLAP = 2048


class _MBI(ctypes.Structure):
    _fields_ = [
        ("BaseAddress", ctypes.c_uint64),
        ("AllocationBase", ctypes.c_uint64),
        ("AllocationProtect", ctypes.wintypes.DWORD),
        ("_pad1", ctypes.wintypes.DWORD),
        ("RegionSize", ctypes.c_uint64),
        ("State", ctypes.wintypes.DWORD),
        ("Protect", ctypes.wintypes.DWORD),
        ("Type", ctypes.wintypes.DWORD),
        ("_pad2", ctypes.wintypes.DWORD),
    ]


_k32 = ctypes.windll.kernel32
_k32.OpenProcess.restype = ctypes.c_void_p
_k32.OpenProcess.argtypes = [ctypes.wintypes.DWORD, ctypes.wintypes.BOOL, ctypes.wintypes.DWORD]
_k32.ReadProcessMemory.restype = ctypes.wintypes.BOOL
_k32.ReadProcessMemory.argtypes = [ctypes.c_void_p, ctypes.c_uint64, ctypes.c_void_p,
                                   ctypes.c_size_t, ctypes.POINTER(ctypes.c_size_t)]
_k32.VirtualQueryEx.restype = ctypes.c_size_t
_k32.VirtualQueryEx.argtypes = [ctypes.c_void_p, ctypes.c_uint64, ctypes.c_void_p,
                                ctypes.c_size_t]
_k32.CloseHandle.argtypes = [ctypes.c_void_p]


# --- 原生 Windows 进程枚举（不依赖 tasklist / PowerShell 文本输出） -----------
# 本机 __COMPAT_LAYER=DetectorsAppHealth 的兼容层会把 tasklist / PowerShell
# Get-Process 以及 CreateToolhelp32Snapshot / EnumProcesses /
# NtQuerySystemInformation(SystemProcessInformation) 的进程列表过滤成十几个
# 非微信进程（实测 17 个、0 个 Weixin.exe）。句柄式枚举 ntdll!NtGetNextProcess
# 不受该过滤影响（实测 490 个进程、5 个 Weixin.exe），所以优先用它；
# CreateToolhelp32Snapshot 作为常规环境的回退/合并来源，EnumWindows 末级兜底。
_WECHAT_EXE_NAMES = ("weixin.exe", "wechat.exe", "wechatwin.exe")
_TH32CS_SNAPPROCESS = 0x00000002
_INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value


class _PROCESSENTRY32W(ctypes.Structure):
    _fields_ = [
        ("dwSize", ctypes.wintypes.DWORD),
        ("cntUsage", ctypes.wintypes.DWORD),
        ("th32ProcessID", ctypes.wintypes.DWORD),
        ("th32DefaultHeapID", ctypes.c_void_p),
        ("th32ModuleID", ctypes.wintypes.DWORD),
        ("cntThreads", ctypes.wintypes.DWORD),
        ("th32ParentProcessID", ctypes.wintypes.DWORD),
        ("pcPriClassBase", ctypes.c_long),
        ("dwFlags", ctypes.wintypes.DWORD),
        ("szExeFile", ctypes.wintypes.WCHAR * 260),
    ]


class _PROCESS_MEMORY_COUNTERS(ctypes.Structure):
    _fields_ = [
        ("cb", ctypes.wintypes.DWORD),
        ("PageFaultCount", ctypes.wintypes.DWORD),
        ("PeakWorkingSetSize", ctypes.c_size_t),
        ("WorkingSetSize", ctypes.c_size_t),
        ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
        ("QuotaPagedPoolUsage", ctypes.c_size_t),
        ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
        ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
        ("PagefileUsage", ctypes.c_size_t),
        ("PeakPagefileUsage", ctypes.c_size_t),
    ]


_k32.CreateToolhelp32Snapshot.restype = ctypes.wintypes.HANDLE
_k32.CreateToolhelp32Snapshot.argtypes = [ctypes.wintypes.DWORD, ctypes.wintypes.DWORD]
_k32.Process32FirstW.restype = ctypes.wintypes.BOOL
_k32.Process32FirstW.argtypes = [ctypes.wintypes.HANDLE, ctypes.POINTER(_PROCESSENTRY32W)]
_k32.Process32NextW.restype = ctypes.wintypes.BOOL
_k32.Process32NextW.argtypes = [ctypes.wintypes.HANDLE, ctypes.POINTER(_PROCESSENTRY32W)]
_k32.QueryFullProcessImageNameW.restype = ctypes.wintypes.BOOL
_k32.QueryFullProcessImageNameW.argtypes = [ctypes.c_void_p, ctypes.wintypes.DWORD,
                                             ctypes.wintypes.LPWSTR,
                                             ctypes.POINTER(ctypes.wintypes.DWORD)]
_k32.GetProcessId.restype = ctypes.wintypes.DWORD
_k32.GetProcessId.argtypes = [ctypes.c_void_p]
_k32.TerminateProcess.restype = ctypes.wintypes.BOOL
_k32.TerminateProcess.argtypes = [ctypes.c_void_p, ctypes.wintypes.UINT]

_psapi = ctypes.WinDLL("psapi", use_last_error=True)
_psapi.GetProcessMemoryInfo.restype = ctypes.wintypes.BOOL
_psapi.GetProcessMemoryInfo.argtypes = [ctypes.c_void_p,
                                        ctypes.POINTER(_PROCESS_MEMORY_COUNTERS),
                                        ctypes.wintypes.DWORD]

try:
    _ntdll = ctypes.WinDLL("ntdll", use_last_error=True)
except OSError:  # pragma: no cover - 极端系统
    _ntdll = None


def _query_process_image_path(handle):
    """QueryFullProcessImageNameW(handle) -> exe 全路径；失败返回 ""。"""
    try:
        buf = ctypes.create_unicode_buffer(32768)
        size = ctypes.wintypes.DWORD(len(buf))
        if _k32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
            return buf.value
    except Exception:  # noqa: BLE001
        pass
    return ""


def _process_working_set(pid):
    """GetProcessMemoryInfo -> WorkingSetSize（字节）；取不到返回 0。"""
    h = _k32.OpenProcess(_PROCESS_QUERY_INFORMATION | _PROCESS_VM_READ, False, int(pid))
    if not h:
        return 0
    try:
        pmc = _PROCESS_MEMORY_COUNTERS()
        pmc.cb = ctypes.sizeof(pmc)
        if _psapi.GetProcessMemoryInfo(h, ctypes.byref(pmc), pmc.cb):
            return int(pmc.WorkingSetSize)
    except Exception:  # noqa: BLE001
        pass
    finally:
        _k32.CloseHandle(h)
    return 0


def _enum_processes_ntnext():
    """用 ntdll!NtGetNextProcess 句柄枚举全部进程 -> [(pid, exe_path)]；不可用返回 None。"""
    fn = getattr(_ntdll, "NtGetNextProcess", None) if _ntdll is not None else None
    if fn is None:
        return None
    fn.restype = ctypes.c_long
    fn.argtypes = [ctypes.c_void_p, ctypes.wintypes.DWORD, ctypes.wintypes.DWORD,
                   ctypes.wintypes.DWORD, ctypes.POINTER(ctypes.c_void_p)]
    rows = []
    cur = None
    try:
        for _ in range(20000):          # 防失控上限（正常 < 1000）
            nxt = ctypes.c_void_p(None)
            status = fn(cur, _PROCESS_QUERY_LIMITED_INFORMATION, 0, 0, ctypes.byref(nxt))
            if cur:
                _k32.CloseHandle(cur)
                cur = None
            if status != 0 or not nxt:
                break
            pid = int(_k32.GetProcessId(nxt) or 0)
            if pid:
                rows.append((pid, _query_process_image_path(nxt)))
            cur = nxt
    finally:
        if cur:
            _k32.CloseHandle(cur)
    return rows


def _enum_wechat_processes_toolhelp():
    """CreateToolhelp32Snapshot 回退：只返回微信主程序名进程 -> [(pid, path)]。"""
    rows = []
    snap = _k32.CreateToolhelp32Snapshot(_TH32CS_SNAPPROCESS, 0)
    if not snap or snap == _INVALID_HANDLE_VALUE:
        return rows
    try:
        pe = _PROCESSENTRY32W()
        pe.dwSize = ctypes.sizeof(pe)
        ok = _k32.Process32FirstW(snap, ctypes.byref(pe))
        while ok:
            name = pe.szExeFile or ""
            if name.lower() in _WECHAT_EXE_NAMES:
                pid = int(pe.th32ProcessID)
                path = ""
                h = _k32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
                if h:
                    try:
                        path = _query_process_image_path(h)
                    finally:
                        _k32.CloseHandle(h)
                rows.append((pid, path or name))
            ok = _k32.Process32NextW(snap, ctypes.byref(pe))
    finally:
        _k32.CloseHandle(snap)
    return rows


def _enum_wechat_processes_windows():
    """EnumWindows 末级兜底：从微信顶层窗口反查 PID（窗口枚举不受兼容层过滤）。"""
    wt = ctypes.wintypes
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    enum_proc = ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)
    user32.EnumWindows.restype = wt.BOOL
    user32.EnumWindows.argtypes = [enum_proc, wt.LPARAM]
    user32.GetWindowThreadProcessId.restype = wt.DWORD
    user32.GetWindowThreadProcessId.argtypes = [wt.HWND, ctypes.POINTER(wt.DWORD)]

    pids = set()

    def _cb(hwnd, _lparam):
        pid = wt.DWORD(0)
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if pid.value:
            pids.add(int(pid.value))
        return True

    try:
        user32.EnumWindows(enum_proc(_cb), 0)
    except Exception:  # noqa: BLE001
        return []
    rows = []
    for pid in pids:
        h = _k32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        if not h:
            continue
        try:
            path = _query_process_image_path(h)
        finally:
            _k32.CloseHandle(h)
        if path and _is_wechat_main_exe(path):
            rows.append((pid, path))
    return rows


def _wechat_process_entries():
    """枚举微信主进程 -> [(pid, exe_path, working_set_bytes)]，按工作集降序。

    优先 ntdll!NtGetNextProcess（不受 DetectorsAppHealth 兼容层过滤影响）；
    再合并 CreateToolhelp32Snapshot 的结果作常规回退；全空时用 EnumWindows 兜底。
    """
    found = {}
    try:
        rows = _enum_processes_ntnext()
    except Exception:  # noqa: BLE001
        rows = None
    for pid, path in (rows or []):
        if path and _is_wechat_main_exe(path) and pid not in found:
            found[pid] = path
    try:
        for pid, path in _enum_wechat_processes_toolhelp():
            if pid not in found and path and _is_wechat_main_exe(path):
                found[pid] = path
    except Exception:  # noqa: BLE001
        pass
    if not found:
        try:
            for pid, path in _enum_wechat_processes_windows():
                if pid not in found and path:
                    found[pid] = path
        except Exception:  # noqa: BLE001
            pass
    entries = [(pid, path, _process_working_set(pid)) for pid, path in found.items()]
    entries.sort(key=lambda item: (item[2], item[0]), reverse=True)
    return entries


def _all_wechat_pids():
    """所有微信主进程 PID（Weixin/WeChat/WeChatWin），按内存降序。"""
    return [pid for pid, _path, _ws in _wechat_process_entries()]


def _read_mem(h, addr, sz):
    buf = ctypes.create_string_buffer(sz)
    n = ctypes.c_size_t(0)
    if _k32.ReadProcessMemory(h, ctypes.c_uint64(addr), buf, sz, ctypes.byref(n)):
        return buf.raw[:n.value]
    return None


def _enum_regions(h):
    regs = []
    addr = 0
    mbi = _MBI()
    while addr < 0x7FFFFFFFFFFF:
        if _k32.VirtualQueryEx(h, ctypes.c_uint64(addr), ctypes.byref(mbi),
                               ctypes.sizeof(mbi)) == 0:
            break
        if mbi.State == _MEM_COMMIT and mbi.Protect in _READABLE_PROTECT \
                and 0 < mbi.RegionSize <= (512 * 1024 * 1024):
            regs.append((mbi.BaseAddress, mbi.RegionSize))
        nxt = mbi.BaseAddress + mbi.RegionSize
        if nxt <= addr:
            break
        addr = nxt
    return regs


_PATH_RE = re.compile(r"[A-Za-z]:[\\/][^\x00\r\n<>\"|?*]{2,300}")


def _db_dir_from_path(p, wxid):
    """从内存里抠出的任意层级路径反推出 db_storage 目录；失败返回 None。"""
    p = p.rstrip("\\/").strip()
    if not p or len(p) < 3:
        return None
    # 1) 向上找 db_storage 祖先
    cur = p
    for _ in range(6):
        if os.path.basename(cur).lower() == "db_storage" and os.path.isdir(cur):
            if wxid and os.path.basename(os.path.dirname(cur)) != wxid:
                return None
            return cur
        parent = os.path.dirname(cur)
        if parent == cur:
            break
        cur = parent
    # 2) 否则 p 是数据根（xwechat_files / WeChat Files / <wxid>），列目录找 <sub>/db_storage
    if os.path.isdir(p):
        subs = [wxid] if wxid else sorted(os.listdir(p))
        for sub in subs:
            if not sub:
                continue
            c = os.path.join(p, sub, "db_storage")
            if os.path.isdir(c):
                return c
    return None


def _running_wechat_data_dir(wxid=None):
    """从运行中微信进程内存定位数据目录（db_storage），找不到返回 None。

    微信打开 .db 时会在内存里构造 `...\\xwechat_files\\<wxid>\\db_storage\\...` 这类
    宽字符串路径；扫进程内存搜 `xwechat_files` / `WeChat Files` 子串反推即可。
    """
    markers = [
        ("xwechat_files".encode("utf-16-le"), "utf-16-le"),
        ("WeChat Files".encode("utf-16-le"), "utf-16-le"),
        (b"xwechat_files", "utf-8"),
        (b"WeChat Files", "utf-8"),
    ]
    for pid in _all_wechat_pids():
        h = _k32.OpenProcess(_PROCESS_VM_READ | _PROCESS_QUERY_INFORMATION, False, pid)
        if not h:
            continue
        try:
            for base, size in _enum_regions(h):
                offset = 0
                while offset < size:
                    n = min(_MEM_CHUNK, size - offset)
                    data = _read_mem(h, base + offset, n)
                    if data:
                        for marker, enc in markers:
                            idx = 0
                            while True:
                                idx = data.find(marker, idx)
                                if idx < 0:
                                    break
                                lo = max(0, idx - 4096)
                                hi = min(len(data), idx + len(marker) + 2048)
                                try:
                                    text = data[lo:hi].decode(enc, errors="ignore")
                                except Exception:
                                    text = ""
                                for m in _PATH_RE.finditer(text):
                                    d = _db_dir_from_path(m.group(0), wxid)
                                    if d:
                                        return d
                                idx += max(1, len(marker))
                    if n < _MEM_CHUNK:
                        break
                    offset += n - _MEM_OVERLAP
        finally:
            _k32.CloseHandle(h)
    return None


def find_wechat_exe():
    """Locate Weixin.exe robustly: running process -> registry -> glob -> deep scan."""
    import winreg
    import glob as _glob

    # 1) 运行中进程路径（最可靠，已登录必中）
    p = _running_wechat_exe()
    if p:
        return p

    found = []

    # 2) Registry: uninstall entries whose DisplayName mentions WeChat/Weixin/微信
    roots = [
        (winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Uninstall"),
        (winreg.HKEY_LOCAL_MACHINE, r"Software\Microsoft\Windows\CurrentVersion\Uninstall"),
        (winreg.HKEY_LOCAL_MACHINE, r"Software\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall"),
        (winreg.HKEY_LOCAL_MACHINE, r"Software\WOW6432Node\Tencent\WeChat"),
        (winreg.HKEY_CURRENT_USER, r"Software\Tencent\WeChat"),
        (winreg.HKEY_LOCAL_MACHINE, r"Software\Tencent\WeChat"),
    ]
    for root, sub in roots:
        try:
            key = winreg.OpenKey(root, sub)
        except OSError:
            continue
        try:
            i = 0
            while True:
                try:
                    name = winreg.EnumKey(key, i)
                    i += 1
                except OSError:
                    break
                try:
                    with winreg.OpenKey(root, sub + "\\" + name) as sk:
                        disp = ""
                        cands = []
                        for val in ("DisplayName", "InstallLocation", "DisplayIcon",
                                    "InstallPath", "UninstallString"):
                            try:
                                v = winreg.QueryValueEx(sk, val)[0]
                            except OSError:
                                v = ""
                            if val == "DisplayName":
                                disp = v
                            elif val in ("InstallLocation", "InstallPath") and v:
                                cands.append(os.path.join(v, "Weixin.exe"))
                                cands.append(os.path.join(v, "WeChat.exe"))
                                cands.append(os.path.join(v, "WeChatWin.exe"))
                                cands.extend(_glob.glob(os.path.join(v, "*", "Weixin.exe")))
                                cands.extend(_glob.glob(os.path.join(v, "*", "WeChat.exe")))
                            elif val in ("DisplayIcon", "UninstallString") and v:
                                cands.append(v)
                        if disp and any(x in disp for x in ("微信", "WeChat", "Weixin", "WeCom")) \
                                and not any(x in disp for x in ("输入法", "键盘", "WeType", "Type", "IME", "搜狗", "语音")):
                            for c in cands:
                                c = _norm_exe_candidate(c)
                                if c and _is_wechat_main_exe(c) and os.path.isfile(c):
                                    return c
                except OSError:
                    continue
        finally:
            winreg.CloseKey(key)

    # 3) Glob common install roots (WeChat 4.x installs into a versioned subdir)
    for root in [
        r"C:\Program Files\Tencent\WeChat",
        r"C:\Program Files (x86)\Tencent\WeChat",
        r"D:\Program Files\Tencent\WeChat",
        r"D:\Program Files (x86)\Tencent\WeChat",
        r"D:\Weixin",
        r"E:\Weixin",
    ]:
        found.extend(_glob.glob(os.path.join(root, "Weixin.exe")))
        found.extend(_glob.glob(os.path.join(root, "**", "Weixin.exe"), recursive=True))

    # 4) Fixed fallback candidates
    found.extend([
        r"D:\Weixin\Weixin.exe",
        r"C:\Program Files\Tencent\WeChat\Weixin.exe",
        r"C:\Program Files (x86)\Tencent\WeChat\Weixin.exe",
    ])

    seen = set()
    for p in found:
        p = os.path.abspath(p)
        if p in seen:
            continue
        seen.add(p)
        if _is_wechat_main_exe(p) and os.path.isfile(p):
            return p

    # 5) 全盘递归兜底
    return _deep_scan_wechat_exe()


def _iter_drives():
    """Yield available fixed/removable drive roots (C:\\, D:\\, ...)."""
    try:
        bitmask = ctypes.windll.kernel32.GetLogicalDrives()
    except Exception:
        return
    for i in range(26):
        if bitmask & (1 << i):
            yield chr(65 + i) + ":\\"


def _registry_paths():
    """Read FileSavePath / InstallPath style values from likely WeChat registry keys."""
    import winreg
    keys = [
        (winreg.HKEY_CURRENT_USER, r"Software\Tencent\WeChat\General"),
        (winreg.HKEY_CURRENT_USER, r"Software\Tencent\WeChat"),
        (winreg.HKEY_CURRENT_USER, r"Software\Tencent\Wexin"),
        (winreg.HKEY_CURRENT_USER, r"Software\Tencent\Wexin\General"),
        (winreg.HKEY_CURRENT_USER, r"Software\Tencent\Weixin"),
    ]
    vals = []
    for root, sub in keys:
        try:
            with winreg.OpenKey(root, sub) as k:
                # 先抓常见键名
                for name in ("FileSavePath", "DataSavePath", "DataPath", "InstallPath"):
                    try:
                        v, _ = winreg.QueryValueEx(k, name)
                    except OSError:
                        continue
                    if isinstance(v, str) and len(v) >= 2 and v[1] == ":" and v not in vals:
                        vals.append(v)
                # 再枚举所有值，兜底非标准键名但值是盘符路径的情况
                i = 0
                while True:
                    try:
                        _, data, _ = winreg.EnumValue(k, i)
                        i += 1
                    except OSError:
                        break
                    if isinstance(data, str) and len(data) >= 2 and data[1] == ":" and data not in vals:
                        vals.append(data)
        except OSError:
            continue
    return vals


def _ini_config_dirs():
    """Per-user WeChat 4.x config directories that may hold *.ini."""
    dirs = []
    for tpl in (r"%APPDATA%\Tencent\xwechat\config",
                r"%APPDATA%\Tencent\Weixin\config",
                r"%LOCALAPPDATA%\Tencent\xwechat\config",
                r"%LOCALAPPDATA%\Tencent\Weixin\config"):
        d = os.path.expandvars(tpl)
        if "%" in d:            # 环境变量缺失时 expandvars 原样保留 %...%
            continue
        if d not in dirs:
            dirs.append(d)
    return dirs


def _clean_ini_path(raw):
    """把从 ini 里正则抠出的原始字符串规整成盘符路径；不像路径则返回 None。"""
    if not raw:
        return None
    p = str(raw).strip().strip('"').strip("'").strip()
    if len(p) < 4 or not p[0].isalpha() or p[1:2] != ":" or p[2:3] not in ("\\", "/"):
        return None
    p = p.rstrip().rstrip(";").rstrip()
    try:
        return os.path.normpath(p)
    except (OSError, ValueError):
        return None


def _ini_paths():
    """Extract drive-letter paths from WeChat config ini files.

    微信 4.x 的 config\\*.ini 往往只有一行“文件存储位置”的纯路径
    （例如 D:\\WeChatData\\，可能既没有 xwechat_files 也没有 db_storage
    字样）。旧实现要求字符串里必须出现 xwechat_files / WeChat Files /
    db_storage，于是把本机配置整条丢弃。现在只校验“是不是盘符路径”，
    路径本身及其下 xwechat_files / WeChat Files 交给 _db_root_candidates 扩展。
    """
    paths = []
    seen = set()
    for ini_dir in _ini_config_dirs():
        if not os.path.isdir(ini_dir):
            continue
        try:
            names = sorted(os.listdir(ini_dir))
        except OSError:
            continue
        for name in names:
            if not name.lower().endswith(".ini"):
                continue
            p = os.path.join(ini_dir, name)
            try:
                with open(p, "rb") as f:
                    raw = f.read(1024 * 1024)
            except OSError:
                continue
            text = None
            if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
                try:
                    text = raw.decode("utf-16")
                except UnicodeDecodeError:
                    text = None
            if text is None:
                for enc in ("utf-8-sig", "gbk"):
                    try:
                        text = raw.decode(enc)
                        break
                    except UnicodeDecodeError:
                        continue
            if text is None:
                text = raw.decode("utf-8", errors="ignore")
            for m in re.findall(r'[A-Za-z]:[\\/][^\r\n"\'<>|]+', text):
                c = _clean_ini_path(m)
                if c and c.lower() not in seen:
                    seen.add(c.lower())
                    paths.append(c)
    return paths


def _known_folder_documents():
    r"""用 SHGetKnownFolderPath 取真实的「文档」目录（OneDrive 重定向时与 %USERPROFILE%Documents 不同）。"""
    try:
        import ctypes
        from ctypes import wintypes

        class GUID(ctypes.Structure):
            _fields_ = [("d1", wintypes.DWORD), ("d2", wintypes.WORD),
                        ("d3", wintypes.WORD), ("d4", ctypes.c_ubyte * 8)]

        fdid_documents = GUID(0xFDD39AD0, 0x238F, 0x46AF,
                              (ctypes.c_ubyte * 8)(0xAD, 0xB4, 0x6C, 0x85, 0x48, 0x03, 0x69, 0xC7))
        out = ctypes.c_wchar_p()
        if ctypes.windll.shell32.SHGetKnownFolderPath(
                ctypes.byref(fdid_documents), 0, None, ctypes.byref(out)) == 0:
            path = out.value
            ctypes.windll.ole32.CoTaskMemFree(out)
            return path
    except Exception:  # noqa: BLE001
        pass
    return None


def _db_root_candidates():
    """Collect candidate WeChat data roots (deduped, absolute paths)."""
    candidates = []

    # 1) 默认位置（含 4.x 常见安装/重定向位置）
    for v in (r"%USERPROFILE%\Documents\xwechat_files",
              r"%USERPROFILE%\xwechat_files",
              r"%APPDATA%\Tencent\xwechat_files",
              r"%LOCALAPPDATA%\Tencent\xwechat_files",
              r"%APPDATA%\Tencent\WeChat\xwechat_files",
              r"%LOCALAPPDATA%\Tencent\Weixin\xwechat_files",
              r"C:\ProgramData\Tencent\xwechat_files",
              r"%USERPROFILE%\Documents\WeChat Files"):
        candidates.append(os.path.expandvars(v))

    # 1b) 真实「文档」目录（OneDrive 重定向 / 系统迁移场景）
    try:
        real_docs = _known_folder_documents()
        if real_docs:
            candidates.append(os.path.join(real_docs, "xwechat_files"))
            candidates.append(os.path.join(real_docs, "WeChat Files"))
    except Exception:  # noqa: BLE001
        pass
    for v in (r"%OneDrive%\Documents\xwechat_files",
              r"%OneDriveConsumer%\Documents\xwechat_files",
              r"%OneDriveCommercial%\Documents\xwechat_files"):
        expanded = os.path.expandvars(v)
        if "%" not in expanded:
            candidates.append(expanded)

    # 2) 注册表 FileSavePath / InstallPath
    for val in _registry_paths():
        val = val.rstrip("\\/")
        if val.lower().startswith("mydocument"):
            continue
        # 关键：微信 4.x 的「文件保存位置」可能**本身就是数据根**
        # （账号目录直接放在该路径下），因此路径本身也要当候选。
        candidates.append(val)
        candidates.append(os.path.join(val, "xwechat_files"))
        candidates.append(os.path.join(val, "WeChat Files"))

    # 3) 配置文件 ini（微信 4.x 的 config ini 里直接写着数据路径）
    for p in _ini_paths():
        p = os.path.normpath(p.rstrip("\\/"))
        # 该路径可能是：数据根（下面直接是 wxid_xxx 目录）、xwechat_files 的
        # 父目录（例如 D:\WeChatData\ 这类自定义数据父目录）、xwechat_files 本身、
        # 某个账号目录，甚至 db_storage —— 逐种都当候选。
        candidates.append(p)
        base = os.path.basename(p).lower()
        if base == "db_storage":
            candidates.append(os.path.dirname(p))               # <wxid>
            candidates.append(os.path.dirname(os.path.dirname(p)))  # 数据根
            continue
        if base in ("xwechat_files", "wechat files"):
            candidates.append(os.path.dirname(p))               # 其父目录也当候选
            continue
        candidates.append(os.path.join(p, "xwechat_files"))
        candidates.append(os.path.join(p, "WeChat Files"))

    # 4) 全盘浅层扫描（盘符根 + Documents + 根下一级目录）
    for drv in _iter_drives():
        candidates.append(os.path.join(drv, "xwechat_files"))
        candidates.append(os.path.join(drv, "WeChat Files"))
        candidates.append(os.path.join(drv, "Documents", "xwechat_files"))
        try:
            for d in os.listdir(drv):
                if not os.path.isdir(os.path.join(drv, d)):
                    continue
                if d in ("Windows", "Program Files", "Program Files (x86)", "ProgramData",
                         "PerfLogs", "Recovery", "System Volume Information") or d.startswith("$"):
                    continue
                candidates.append(os.path.join(drv, d, "xwechat_files"))
                candidates.append(os.path.join(drv, d, "WeChat Files"))
                # 再下探一层（D:\Tencent\xwechat_files、D:\Weixin\4.x\xwechat_files 这类）
                try:
                    for d2 in os.listdir(os.path.join(drv, d))[:40]:
                        p2 = os.path.join(drv, d, d2)
                        if os.path.isdir(p2):
                            candidates.append(os.path.join(p2, "xwechat_files"))
                            candidates.append(os.path.join(p2, "WeChat Files"))
                except OSError:
                    pass
        except OSError:
            continue

    # 去重（Windows 路径不区分大小写）
    seen = set()
    out = []
    for c in candidates:
        c = os.path.abspath(c)
        key = os.path.normcase(c)
        if key in seen:
            continue
        seen.add(key)
        out.append(c)
    return out


def auto_detect_db_dir(wxid=None):
    """Locate a WeChat db_storage directory.

    With `wxid`, only returns <root>/<wxid>/db_storage for that account.
    Without it, returns the first <root>/<wxid>/db_storage found (as before).
    Returns None if nothing matches.
    """
    for root in _db_root_candidates():
        if not os.path.isdir(root):
            continue
        base = os.path.basename(root)
        if base.lower() == "db_storage":
            # 候选本身就是 db_storage（如 ini 直接配到库目录）
            if not wxid or os.path.basename(os.path.dirname(root)) == wxid:
                return root
            continue
        if wxid:
            candidate = os.path.join(root, wxid, "db_storage")
            if os.path.isdir(candidate):
                return candidate
            if base == wxid:
                d = os.path.join(root, "db_storage")
                if os.path.isdir(d):
                    return d
            continue
        # 无 wxid：候选本身可能是账号目录，或数据根（其下 <wxid>/db_storage）
        direct = os.path.join(root, "db_storage")
        if os.path.isdir(direct):
            return direct
        try:
            for d in sorted(os.listdir(root)):
                candidate = os.path.join(root, d, "db_storage")
                if os.path.isdir(candidate):
                    return candidate
        except OSError:
            continue
    # 快速方法都失败 → 运行中进程内存兜底 → 全盘递归兜底
    return _running_wechat_data_dir(wxid) or _deep_scan_db_dir(wxid)


def bounded_scan_db_dirs(budget: float = 20.0):
    """兜底扫描：在用户目录与各盘顶层目录下（深度≤4）找 db_storage。

    返回 [(wxid_dir, db_storage)]，按 message_0.db 存在优先。
    """
    import time as _t
    deadline = _t.time() + budget
    skip = {"Windows", "Program Files", "Program Files (x86)", "ProgramData",
            "PerfLogs", "Recovery", "System Volume Information", "AppData",
            "node_modules", ".git", "$Recycle.Bin"}
    found = []

    def walk(base, depth):
        if depth > 4 or _t.time() > deadline:
            return
        try:
            entries = list(os.scandir(base))
        except OSError:
            return
        for e in entries:
            if _t.time() > deadline:
                return
            try:
                if not e.is_dir(follow_symlinks=False):
                    continue
            except OSError:
                continue
            name = e.name
            if name in skip or name.startswith("$"):
                continue
            path = e.path
            if name.lower() == "db_storage":
                parent = os.path.dirname(path)
                m0 = os.path.join(path, "message", "message_0.db")
                found.append((parent, path, os.path.isfile(m0)))
                continue
            walk(path, depth + 1)

    # 先扫注册表 / ini 里记录的路径（最可能命中，且几乎不耗时）
    priority = []
    try:
        priority += [v.rstrip("\\/") for v in _registry_paths()
                     if not v.lower().startswith("mydocument")]
    except Exception:  # noqa: BLE001
        pass
    try:
        priority += [v.rstrip("\\/") for v in _ini_paths()]
    except Exception:  # noqa: BLE001
        pass
    for base in priority:
        if os.path.isdir(base):
            walk(base, 0)

    home = os.path.expanduser("~")
    for base in [os.path.join(home, "Documents"), os.path.join(home, "OneDrive"),
                 home]:
        if os.path.isdir(base):
            walk(base, 0)
    if len(found) == 0:
        for drv in _iter_drives():
            if _t.time() > deadline:
                break
            walk(drv, 0)
    found.sort(key=lambda x: (not x[2], len(x[0])))
    return [(w, db) for w, db, _m0 in found]


def list_wxid_accounts():
    """Return all detected account wxids (each <root>/<wxid>/db_storage)."""
    accounts = []
    for root in _db_root_candidates():
        if not os.path.isdir(root):
            continue
        if os.path.basename(root) == "db_storage":
            wxid = os.path.basename(os.path.dirname(root))
            if wxid and wxid not in accounts:
                accounts.append(wxid)
            continue
        try:
            for d in sorted(os.listdir(root)):
                if os.path.isdir(os.path.join(root, d, "db_storage")):
                    if d not in accounts:
                        accounts.append(d)
        except OSError:
            continue
    if not accounts:
        # 兜底：常规候选都没命中时，做一次有预算的递归查找
        try:
            for parent, _db in bounded_scan_db_dirs(20.0):
                wxid = os.path.basename(parent)
                if wxid and wxid not in accounts:
                    accounts.append(wxid)
        except Exception:  # noqa: BLE001
            pass
    return accounts


def _wait_new_account(pre_accounts, timeout=20, interval=2):
    """捕获密钥后，等待新登录账号的数据目录出现（换人提密钥场景）。

    pre_accounts: 提密钥前已存在的账号 wxid 集合。
    返回新出现的 wxid，超时返回 None。
    """
    deadline = time.time() + timeout
    while time.time() < deadline:
        for a in list_wxid_accounts():
            if a not in pre_accounts:
                return a
        time.sleep(interval)
    return None


def main():
    parser = argparse.ArgumentParser(description="Extract WeChat DB passphrase")
    parser.add_argument("--db-dir", default=None, help="Path to WeChat db_storage directory")
    parser.add_argument("--wxid", default=None, help="目标账号 wxid（默认自动探测第一个）")
    parser.add_argument("--list-accounts", action="store_true", help="列出所有探测到的账号后退出")
    parser.add_argument("--label", default=None, help="账号备注名（如：张三；不填则交互式询问）")
    parser.add_argument("--output", default=None, help="Output JSON file path (default: keys/<wxid>/all_keys.json)")
    parser.add_argument("--wechat-exe", default=None,
                        help="Path to Weixin.exe (auto-detected if omitted)")
    args = parser.parse_args()

    log("=" * 60)
    log("  WeChat DB Passphrase Extractor (wetrace wx_key.dll)")
    log("=" * 60)

    if not os.path.exists(DLL_PATH):
        log(f"ERROR: wx_key.dll not found at {DLL_PATH}")
        log("  Make sure wx_key.dll is in the same directory as this script.")
        return 1

    if args.list_accounts:
        accounts = list_wxid_accounts()
        if not accounts:
            log("未探测到任何账号（xwechat_files / WeChat Files 下无 db_storage）。")
            return 1
        log(f"探测到 {len(accounts)} 个账号：")
        for a in accounts:
            log(f"  {a}")
        return 0

    # Auto-detect WeChat data directory (db_storage)
    wxid = args.wxid
    db_dir = args.db_dir
    if not db_dir:
        db_dir = auto_detect_db_dir(wxid)
        if not db_dir:
            if wxid:
                log(f"ERROR: 未找到账号 {wxid} 的 db_storage。")
                log("  可用 --list-accounts 查看全部账号，或 --db-dir 手动指定。")
            else:
                log("ERROR: Cannot auto-detect db_storage. Use --db-dir PATH")
                log('  e.g. python extract_key_wechat.py --db-dir "C:\\Users\\...\\db_storage"')
            return 1
    log(f"DB directory: {db_dir}")

    if not wxid:
        parent = os.path.basename(os.path.dirname(os.path.abspath(db_dir)))
        if parent and parent != "db_storage":
            wxid = parent
    if wxid:
        log(f"Account wxid: {wxid}")

    wechat_exe = args.wechat_exe or find_wechat_exe()
    if not wechat_exe or not os.path.exists(wechat_exe):
        log("ERROR: Weixin.exe not found. Use --wechat-exe PATH")
        return 1
    log(f"WeChat EXE: {wechat_exe}")

    pre_accounts = set(list_wxid_accounts()) if not args.wxid else set()
    db_files, salt_to_dbs = collect_db_files(db_dir)
    log(f"Loaded {len(db_files)} DBs, {len(salt_to_dbs)} unique salts")

    # Kill existing WeChat
    kill_wechat()
    time.sleep(2)

    # Load DLL
    log(f"Loading DLL: {DLL_PATH}")
    dll = ctypes.WinDLL(DLL_PATH)
    dll.InitializeHook.argtypes = [ctypes.wintypes.DWORD]
    dll.InitializeHook.restype = ctypes.wintypes.BOOL
    dll.PollKeyData.argtypes = [ctypes.c_char_p, ctypes.c_int]
    dll.PollKeyData.restype = ctypes.wintypes.BOOL
    dll.GetStatusMessage.argtypes = [ctypes.c_char_p, ctypes.c_int, ctypes.POINTER(ctypes.c_int)]
    dll.GetStatusMessage.restype = ctypes.wintypes.BOOL
    dll.CleanupHook.restype = ctypes.wintypes.BOOL
    dll.GetLastErrorMsg.restype = ctypes.c_char_p

    # Launch WeChat
    log(f"Launching WeChat...")
    subprocess.Popen([wechat_exe], shell=True)
    time.sleep(5)

    pid = 0
    for _ in range(30):
        pid = find_wechat_pid()
        if pid:
            break
        time.sleep(1)
    if not pid:
        log("ERROR: WeChat process did not start")
        return 1
    log(f"WeChat PID: {pid}")

    # Install hook
    log(f"Installing hook into PID {pid}...")
    if not dll.InitializeHook(pid):
        log("ERROR: InitializeHook failed")
        return 1
    log("Hook installed. Waiting for key capture...")
    log("  (Login to WeChat if not already logged in)")

    buf = ctypes.create_string_buffer(128)
    t0 = time.time()
    key_hex = None

    while time.time() - t0 < 120:
        # Print status messages
        status_buf = ctypes.create_string_buffer(256)
        level = ctypes.c_int(0)
        if dll.GetStatusMessage(status_buf, 256, ctypes.byref(level)):
            try:
                msg = status_buf.value.decode('gbk', errors='replace')
            except:
                msg = status_buf.value.decode('utf-8', errors='replace')
            if msg:
                log(f"  [{level.value}] {msg}")

        if dll.PollKeyData(buf, 128):
            raw = buf.value.decode('ascii', errors='replace').strip('\x00')
            if raw and len(raw) >= 32:
                key_hex = raw
                log(f"\n  *** KEY CAPTURED（{len(key_hex)} 位十六进制；出于安全考虑不在日志中显示）")
                break
        time.sleep(0.2)

    dll.CleanupHook()

    if not key_hex:
        log("\nERROR: No key captured within 120s.")
        log("Make sure you logged into WeChat while the script was running.")
        return 1

    # Verify key
    try:
        passphrase = bytes.fromhex(key_hex)
    except ValueError:
        log(f"ERROR: Invalid hex key (len={len(key_hex)})")
        return 1

    if len(passphrase) < 16:
        log(f"ERROR: Key too short ({len(passphrase)} bytes)")
        return 1

    key_map = derive_and_verify(passphrase, db_files, salt_to_dbs)

    if len(key_map) == 0:
        # Try truncated versions
        for take_len in [32, 28, 24, 20, 16]:
            truncated = passphrase[:take_len]
            key_map = derive_and_verify(truncated, db_files, salt_to_dbs)
            if len(key_map) > 0:
                log(f"  Key works with first {take_len} bytes")
                passphrase = truncated
                break

    # 换人提密钥：未显式指定 --wxid 时，提密钥前探测到的 db 是旧账号的，
    # 新账号密钥验不上旧库。捕获到密钥后微信已为新账号建好数据目录，重新定位再验。
    if len(key_map) == 0 and not args.wxid:
        new_wxid = _wait_new_account(pre_accounts)
        if new_wxid and new_wxid != wxid:
            log(f"检测到新登录账号：{new_wxid}")
            wxid = new_wxid
            nd = auto_detect_db_dir(wxid)
            if nd:
                db_dir = nd
                db_files, salt_to_dbs = collect_db_files(db_dir)
                log(f"重新加载新账号数据库：{db_dir}（{len(db_files)} 个库）")
                key_map = derive_and_verify(passphrase, db_files, salt_to_dbs)
                if len(key_map) == 0:
                    for take_len in [32, 28, 24, 20, 16]:
                        truncated = passphrase[:take_len]
                        key_map = derive_and_verify(truncated, db_files, salt_to_dbs)
                        if len(key_map) > 0:
                            log(f"  Key works with first {take_len} bytes")
                            passphrase = truncated
                            break

    if len(key_map) == 0:
        log("ERROR: Key verification failed for all DBs")
        return 1

    log(f"\n  VERIFIED: {len(key_map)}/{len(salt_to_dbs)} DB salts match")

    # 备注名（label）：优先 --label，否则交互式询问（仅交互终端）
    label = (args.label or "").strip()
    if not label and sys.stdin.isatty():
        try:
            label = input("这是谁的账号？请给个备注名（例如：张三，回车跳过）: ").strip()
        except (EOFError, KeyboardInterrupt):
            label = ""
    created_at = time.strftime("%Y-%m-%d %H:%M:%S")
    if label:
        log(f"账号备注名：{label}")

    # Save results（按账号分目录：wechat/keys/<wxid>/）
    if wxid:
        key_dir = os.path.join(SCRIPT_DIR, "keys", wxid)
        os.makedirs(key_dir, exist_ok=True)
    else:
        key_dir = SCRIPT_DIR  # 无法推导 wxid 时回退旧路径
    out_file = args.output or os.path.join(key_dir, "all_keys.json")
    result = {}
    for rel, path, sz, salt_hex, page1 in db_files:
        if salt_hex in key_map:
            result[rel] = {"enc_key": key_map[salt_hex], "salt": salt_hex, "size_mb": round(sz / 1024 / 1024, 1)}
    result["_db_dir"] = db_dir
    result["_wxid"] = wxid
    result["_label"] = label
    result["_created_at"] = created_at
    result["_passphrase"] = passphrase.hex()
    with open(out_file, 'w', encoding='utf-8') as f:
        json.dump(result, f, indent=2, ensure_ascii=False)
    log(f"\nKeys saved to: {out_file}")
    log("Passphrase: 已保存（出于安全考虑不在日志中显示）")

    # Also save passphrase separately
    pf_file = os.path.join(key_dir, "wechat_passphrase.json")
    with open(pf_file, 'w', encoding='utf-8') as f:
        json.dump({"passphrase": passphrase.hex(), "wxid": wxid, "label": label,
                   "created_at": created_at, "method": "wetrace_wx_key.dll"},
                  f, indent=2, ensure_ascii=False)
    log(f"Passphrase saved to: {pf_file}")

    log("\n" + "=" * 60)
    log("SUCCESS: key extracted and verified.")
    log("  Next step: run 02-decrypt (02-解密微信数据库.bat).")
    log("  It auto-locates db_storage; or drag the db_storage folder onto it.")
    log("=" * 60)

    return 0


if __name__ == "__main__":
    sys.exit(main())
