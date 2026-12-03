"""v5.4's Windows helpers, unchanged; silent no-ops elsewhere. Replaced by honest platform services in Phase 1 Task 14 (plan §9.2).

Extracted verbatim from v5.4 (camrec.testing.legacy.v54) in Phase 1 Task 4."""

from __future__ import annotations

import ctypes
import os
import shutil
import threading
from pathlib import Path

from camrec.core.log import log

# ---------------------------------------------------------------------------
# Windows helpers (all no-ops elsewhere)
# ---------------------------------------------------------------------------

IS_WINDOWS = os.name == "nt"

HIGH_PRIORITY_CLASS = 0x00000080
BELOW_NORMAL_PRIORITY_CLASS = 0x00004000
CREATE_NO_WINDOW = 0x08000000
THREAD_PRIORITY_ABOVE_NORMAL = 1
THREAD_PRIORITY_HIGHEST = 2
ES_CONTINUOUS = 0x80000000
ES_SYSTEM_REQUIRED = 0x00000001
WIN_DISK_FULL_ERRORS = {39, 112}   # ERROR_HANDLE_DISK_FULL, ERROR_DISK_FULL

if IS_WINDOWS:
    from ctypes import wintypes

    _k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _ntdll = ctypes.WinDLL("ntdll")
    _HANDLE = wintypes.HANDLE

    _k32.GetCurrentProcess.argtypes = []
    _k32.GetCurrentProcess.restype = _HANDLE
    _k32.SetPriorityClass.argtypes = [_HANDLE, wintypes.DWORD]
    _k32.SetPriorityClass.restype = wintypes.BOOL
    _k32.GetCurrentThread.argtypes = []
    _k32.GetCurrentThread.restype = _HANDLE
    _k32.SetThreadPriority.argtypes = [_HANDLE, ctypes.c_int]
    _k32.SetThreadPriority.restype = wintypes.BOOL
    _k32.SetThreadExecutionState.argtypes = [wintypes.DWORD]
    _k32.SetThreadExecutionState.restype = wintypes.DWORD
    _k32.SetFileInformationByHandle.argtypes = [_HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
    _k32.SetFileInformationByHandle.restype = wintypes.BOOL
    _k32.GetVolumePathNameW.argtypes = [wintypes.LPCWSTR, wintypes.LPWSTR, wintypes.DWORD]
    _k32.GetVolumePathNameW.restype = wintypes.BOOL
    _k32.GetVolumeInformationW.argtypes = [
        wintypes.LPCWSTR, wintypes.LPWSTR, wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD), ctypes.POINTER(wintypes.DWORD),
        ctypes.POINTER(wintypes.DWORD), wintypes.LPWSTR, wintypes.DWORD,
    ]
    _k32.GetVolumeInformationW.restype = wintypes.BOOL
    _k32.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
    _k32.CreateJobObjectW.restype = _HANDLE
    _k32.SetInformationJobObject.argtypes = [_HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
    _k32.SetInformationJobObject.restype = wintypes.BOOL
    _k32.AssignProcessToJobObject.argtypes = [_HANDLE, _HANDLE]
    _k32.AssignProcessToJobObject.restype = wintypes.BOOL
    _ntdll.NtSuspendProcess.argtypes = [_HANDLE]
    _ntdll.NtSuspendProcess.restype = ctypes.c_long
    _ntdll.NtResumeProcess.argtypes = [_HANDLE]
    _ntdll.NtResumeProcess.restype = ctypes.c_long
    _k32.GetProcessWorkingSetSize.argtypes = [_HANDLE, ctypes.POINTER(ctypes.c_size_t),
                                              ctypes.POINTER(ctypes.c_size_t)]
    _k32.GetProcessWorkingSetSize.restype = wintypes.BOOL
    _k32.SetProcessWorkingSetSize.argtypes = [_HANDLE, ctypes.c_size_t, ctypes.c_size_t]
    _k32.SetProcessWorkingSetSize.restype = wintypes.BOOL
    _k32.VirtualLock.argtypes = [ctypes.c_void_p, ctypes.c_size_t]
    _k32.VirtualLock.restype = wintypes.BOOL
    _k32.GetLogicalDrives.argtypes = []
    _k32.GetLogicalDrives.restype = wintypes.DWORD
    _k32.GetDriveTypeW.argtypes = [wintypes.LPCWSTR]
    _k32.GetDriveTypeW.restype = ctypes.c_uint

    class _MEMORYSTATUSEX(ctypes.Structure):
        _fields_ = [
            ("dwLength", wintypes.DWORD),
            ("dwMemoryLoad", wintypes.DWORD),
            ("ullTotalPhys", ctypes.c_uint64),
            ("ullAvailPhys", ctypes.c_uint64),
            ("ullTotalPageFile", ctypes.c_uint64),
            ("ullAvailPageFile", ctypes.c_uint64),
            ("ullTotalVirtual", ctypes.c_uint64),
            ("ullAvailVirtual", ctypes.c_uint64),
            ("ullAvailExtendedVirtual", ctypes.c_uint64),
        ]

    _k32.GlobalMemoryStatusEx.argtypes = [ctypes.POINTER(_MEMORYSTATUSEX)]
    _k32.GlobalMemoryStatusEx.restype = wintypes.BOOL

    class _FILE_ALLOCATION_INFO(ctypes.Structure):
        _fields_ = [("AllocationSize", ctypes.c_int64)]

    class _JOBOBJECT_BASIC_LIMIT_INFORMATION(ctypes.Structure):
        _fields_ = [
            ("PerProcessUserTimeLimit", ctypes.c_int64),
            ("PerJobUserTimeLimit", ctypes.c_int64),
            ("LimitFlags", wintypes.DWORD),
            ("MinimumWorkingSetSize", ctypes.c_size_t),
            ("MaximumWorkingSetSize", ctypes.c_size_t),
            ("ActiveProcessLimit", wintypes.DWORD),
            ("Affinity", ctypes.c_size_t),
            ("PriorityClass", wintypes.DWORD),
            ("SchedulingClass", wintypes.DWORD),
        ]

    class _IO_COUNTERS(ctypes.Structure):
        _fields_ = [
            (n, ctypes.c_uint64) for n in (
                "ReadOperationCount", "WriteOperationCount", "OtherOperationCount",
                "ReadTransferCount", "WriteTransferCount", "OtherTransferCount",
            )
        ]

    class _JOBOBJECT_EXTENDED_LIMIT_INFORMATION(ctypes.Structure):
        _fields_ = [
            ("BasicLimitInformation", _JOBOBJECT_BASIC_LIMIT_INFORMATION),
            ("IoInfo", _IO_COUNTERS),
            ("ProcessMemoryLimit", ctypes.c_size_t),
            ("JobMemoryLimit", ctypes.c_size_t),
            ("PeakProcessMemoryUsed", ctypes.c_size_t),
            ("PeakJobMemoryUsed", ctypes.c_size_t),
        ]


def win_set_priority_class(cls) -> bool:
    if not IS_WINDOWS:
        return False
    try:
        return bool(_k32.SetPriorityClass(_k32.GetCurrentProcess(), cls))
    except Exception:
        return False


def win_set_thread_priority(level) -> bool:
    """Applies to the calling thread."""
    if not IS_WINDOWS:
        return False
    try:
        return bool(_k32.SetThreadPriority(_k32.GetCurrentThread(), level))
    except Exception:
        return False


ES_DISPLAY_REQUIRED = 0x00000002
_POWER_REQUEST = None          # handle from PowerCreateRequest (kept for the whole run)
_POWER_REASON = None           # keeps the reason string alive
_POWER_STATE = (False, False)


def win_keep_awake(on: bool, display: bool = False, reason: str = "Basler IR Recorder: recording / converting video"):
    """Stop Windows from going to sleep or hibernating by itself (idle
    timeout) while recording or converting - also with the screen locked.
    Uses a power request (shown by 'powercfg /requests' with the reason) and
    the thread execution state. On Modern Standby PCs (screen off = standby)
    display=True also keeps the screen from switching off.

    What NO program can block: closing a laptop lid set to 'sleep', the power
    button, Start > Sleep, critical battery, a forced update restart. Those
    are checked and warned about before START (power_warnings).

    Always called from the long-lived GUI thread (execution state is per thread)."""
    global _POWER_REQUEST, _POWER_REASON, _POWER_STATE
    if not IS_WINDOWS:
        return
    try:
        flags = ES_CONTINUOUS
        if on:
            flags |= ES_SYSTEM_REQUIRED | (ES_DISPLAY_REQUIRED if display else 0)
        _k32.SetThreadExecutionState(flags)
    except Exception:
        pass
    try:
        if _POWER_REQUEST is None:
            class _REASON(ctypes.Structure):
                _fields_ = [("Version", ctypes.c_ulong), ("Flags", ctypes.c_ulong),
                            ("SimpleReasonString", ctypes.c_wchar_p), ("_pad", ctypes.c_ubyte * 16)]
            _POWER_REASON = _REASON(0, 1, reason)        # POWER_REQUEST_CONTEXT_SIMPLE_STRING
            _k32.PowerCreateRequest.argtypes = [ctypes.c_void_p]
            _k32.PowerCreateRequest.restype = wintypes.HANDLE
            _k32.PowerSetRequest.argtypes = [wintypes.HANDLE, ctypes.c_int]
            _k32.PowerSetRequest.restype = wintypes.BOOL
            _k32.PowerClearRequest.argtypes = [wintypes.HANDLE, ctypes.c_int]
            _k32.PowerClearRequest.restype = wintypes.BOOL
            h = _k32.PowerCreateRequest(ctypes.byref(_POWER_REASON))
            if not h or h == wintypes.HANDLE(-1).value:
                return
            _POWER_REQUEST = h
        want = (on, on and display)
        old_sys, old_disp = _POWER_STATE
        # 1 = SystemRequired, 3 = ExecutionRequired (not suspended under Modern Standby), 0 = DisplayRequired
        for kind, now, before in ((1, want[0], old_sys), (3, want[0], old_sys), (0, want[1], old_disp)):
            if now and not before:
                _k32.PowerSetRequest(_POWER_REQUEST, kind)
            elif before and not now:
                _k32.PowerClearRequest(_POWER_REQUEST, kind)
        _POWER_STATE = want
    except Exception:
        pass


def power_info() -> dict:
    """What the power setup of this PC means for a long recording."""
    out = {"on_battery": None, "battery_percent": None, "lid_present": None, "lid_action_ac": None,
           "lid_action_dc": None, "modern_standby": None}
    if not IS_WINDOWS:
        return out
    try:
        class _SPS(ctypes.Structure):
            _fields_ = [("ACLineStatus", ctypes.c_ubyte), ("BatteryFlag", ctypes.c_ubyte),
                        ("BatteryLifePercent", ctypes.c_ubyte), ("SystemStatusFlag", ctypes.c_ubyte),
                        ("BatteryLifeTime", wintypes.DWORD), ("BatteryFullLifeTime", wintypes.DWORD)]
        s = _SPS()
        if _k32.GetSystemPowerStatus(ctypes.byref(s)):
            has_battery = s.BatteryFlag != 128 and s.BatteryFlag != 255
            out["on_battery"] = bool(has_battery and s.ACLineStatus == 0)
            out["battery_percent"] = s.BatteryLifePercent if s.BatteryLifePercent <= 100 else None
    except Exception:
        pass
    try:
        pp = ctypes.WinDLL("powrprof")
        caps = (ctypes.c_ubyte * 128)()
        if pp.GetPwrCapabilities(ctypes.byref(caps)):
            out["lid_present"] = bool(caps[2])          # SYSTEM_POWER_CAPABILITIES.LidPresent
            out["modern_standby"] = bool(caps[20])      # .AoAc (S0 low power idle)
        if out["lid_present"]:
            class _GUID(ctypes.Structure):
                _fields_ = [("a", ctypes.c_ulong), ("b", ctypes.c_ushort), ("c", ctypes.c_ushort),
                            ("d", ctypes.c_ubyte * 8)]

            def guid(s):
                import uuid
                u = uuid.UUID(s)
                g = _GUID(u.time_low, u.time_mid, u.time_hi_version)
                g.d[:] = list(u.bytes[8:])
                return g
            scheme = ctypes.POINTER(_GUID)()
            if pp.PowerGetActiveScheme(None, ctypes.byref(scheme)) == 0:
                sub = guid("4f971e89-eebd-4455-a8de-9e59040e7347")     # SUB_BUTTONS
                lid = guid("5ca83367-6e45-459f-a27b-476b1d01c936")     # LIDACTION
                for key, fn in (("lid_action_ac", pp.PowerReadACValueIndex), ("lid_action_dc", pp.PowerReadDCValueIndex)):
                    v = wintypes.DWORD()
                    if fn(None, scheme, ctypes.byref(sub), ctypes.byref(lid), ctypes.byref(v)) == 0:
                        out[key] = int(v.value)                        # 0 nothing 1 sleep 2 hibernate 3 shut down
                ctypes.windll.kernel32.LocalFree(scheme)
    except Exception:
        pass
    return out


_LID_ACTIONS = {0: "do nothing", 1: "sleep", 2: "hibernate", 3: "shut down"}


def power_warnings(info: dict | None = None) -> list[str]:
    """Things that would stop a long recording and that no program can block."""
    i = info or power_info()
    w = []
    if i.get("on_battery"):
        w.append(f"The PC is running on BATTERY ({i.get('battery_percent') or '?'} %). Plug in the charger: on "
                 "low battery Windows hibernates or shuts down and the recording stops.")
    for key, where in (("lid_action_ac", "on the charger"), ("lid_action_dc", "on battery")):
        a = i.get(key)
        if a in (1, 2, 3) and (key == "lid_action_ac" or i.get("on_battery")):
            w.append(f"Closing the laptop LID makes this PC {_LID_ACTIONS[a].upper()} ({where}), which STOPS the "
                     "recording - no program can prevent that. Keep the lid open, or set 'When I close the lid: "
                     "Do nothing' (Control Panel > Power Options > Choose what closing the lid does).")
            break
    return w


def windows_shutdown_blocker(root, is_recording, on_power_event=None):
    """While recording, a Windows shutdown / restart / log-off is held with
    the reason 'recording in progress' (Windows shows it and offers Cancel),
    instead of the program being closed silently. Sleep and resume are
    reported to on_power_event('sleep' | 'resume'). Returns an object whose
    .set_reason(text | None) updates the reason, or None if unavailable."""
    if not IS_WINDOWS:
        return None
    try:
        u32 = ctypes.WinDLL("user32")
        cc = ctypes.WinDLL("comctl32")
        LRESULT = ctypes.c_ssize_t
        SUBCLASSPROC = ctypes.WINFUNCTYPE(LRESULT, wintypes.HWND, wintypes.UINT, wintypes.WPARAM,
                                          wintypes.LPARAM, ctypes.c_size_t, ctypes.c_size_t)
        cc.SetWindowSubclass.argtypes = [wintypes.HWND, SUBCLASSPROC, ctypes.c_size_t, ctypes.c_size_t]
        cc.SetWindowSubclass.restype = wintypes.BOOL
        cc.DefSubclassProc.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
        cc.DefSubclassProc.restype = LRESULT
        u32.GetAncestor.argtypes = [wintypes.HWND, wintypes.UINT]
        u32.GetAncestor.restype = wintypes.HWND
        u32.ShutdownBlockReasonCreate.argtypes = [wintypes.HWND, wintypes.LPCWSTR]
        u32.ShutdownBlockReasonDestroy.argtypes = [wintypes.HWND]
        root.update_idletasks()
        hwnd = u32.GetAncestor(root.winfo_id(), 2) or root.winfo_id()      # GA_ROOT: the real top-level window

        class Blocker:
            def __init__(self):
                self.hwnd = hwnd
                self.reason = None

                def proc(h, msg, wp, lp, _uid, _ref):
                    try:
                        if msg == 0x0011 and is_recording():                  # WM_QUERYENDSESSION
                            log.critical("Windows wants to shut down / restart / log off DURING A RECORDING: "
                                         "held (Windows shows 'Recording in progress').")
                            return 0
                        if msg == 0x0218 and on_power_event is not None:      # WM_POWERBROADCAST
                            if wp == 0x0004:                                   # PBT_APMSUSPEND
                                on_power_event("sleep")
                            elif wp in (0x0007, 0x0012):                       # resume
                                on_power_event("resume")
                    except Exception:
                        pass
                    return cc.DefSubclassProc(h, msg, wp, lp)
                self._proc = SUBCLASSPROC(proc)                                # keep a reference
                if not cc.SetWindowSubclass(hwnd, self._proc, 0xB45E, 0):
                    raise OSError("SetWindowSubclass failed")

            def set_reason(self, text):
                if text == self.reason:
                    return
                if text:
                    u32.ShutdownBlockReasonCreate(self.hwnd, text)
                else:
                    u32.ShutdownBlockReasonDestroy(self.hwnd)
                self.reason = text
        return Blocker()
    except Exception as exc:
        log.warning(f"Shutdown protection not available: {exc}")
        return None


def win_set_dpi_awareness():
    if not IS_WINDOWS:
        return
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except Exception:
        pass


def win_preallocate(fileobj, nbytes) -> bool:
    """Reserve disk clusters for a file without moving its end-of-file.

    Keeps the RAW chunk contiguous on an HDD (no fragmentation from the MKV
    growing at the same time) and fails early if the disk is too full."""
    if not IS_WINDOWS or nbytes <= 0:
        return False
    try:
        import msvcrt
        h = msvcrt.get_osfhandle(fileobj.fileno())
        info = _FILE_ALLOCATION_INFO(int(nbytes))
        return bool(_k32.SetFileInformationByHandle(h, 5, ctypes.byref(info), ctypes.sizeof(info)))
    except Exception:
        return False


def win_suspend(proc) -> bool:
    if not IS_WINDOWS:
        return False
    try:
        return _ntdll.NtSuspendProcess(int(proc._handle)) >= 0
    except Exception:
        return False


def win_resume(proc) -> bool:
    if not IS_WINDOWS:
        return False
    try:
        return _ntdll.NtResumeProcess(int(proc._handle)) >= 0
    except Exception:
        return False


_JOB = None
_JOB_LOCK = threading.Lock()


def win_bind_child_lifetime(proc) -> bool:
    """Put a child process in a kill-on-close job: if this program dies,
    Windows kills ffmpeg too, so no orphaned (possibly suspended) ffmpeg
    keeps a half-written MKV locked."""
    global _JOB
    if not IS_WINDOWS:
        return False
    try:
        with _JOB_LOCK:
            if _JOB is None:
                job = _k32.CreateJobObjectW(None, None)
                if not job:
                    return False
                info = _JOBOBJECT_EXTENDED_LIMIT_INFORMATION()
                info.BasicLimitInformation.LimitFlags = 0x2000   # KILL_ON_JOB_CLOSE
                if not _k32.SetInformationJobObject(job, 9, ctypes.byref(info), ctypes.sizeof(info)):
                    return False
                _JOB = job
        return bool(_k32.AssignProcessToJobObject(_JOB, int(proc._handle)))
    except Exception:
        return False


def available_ram_bytes() -> int | None:
    if not IS_WINDOWS:
        return None
    try:
        st = _MEMORYSTATUSEX()
        st.dwLength = ctypes.sizeof(st)
        if _k32.GlobalMemoryStatusEx(ctypes.byref(st)):
            return int(st.ullAvailPhys)
    except Exception:
        pass
    return None


def volume_filesystem(path) -> str | None:
    if not IS_WINDOWS:
        return None
    try:
        p = Path(path)
        while not p.exists() and p.parent != p:
            p = p.parent
        vol = ctypes.create_unicode_buffer(300)
        if not _k32.GetVolumePathNameW(str(p), vol, 300):
            return None
        fs = ctypes.create_unicode_buffer(300)
        if not _k32.GetVolumeInformationW(vol.value, None, 0, None, None, None, fs, 300):
            return None
        return fs.value
    except Exception:
        return None


_WS_BASE = None


def win_lock_memory(arrays) -> int:
    """Pin the recording buffer in physical RAM (VirtualLock), so that on a
    low-RAM PC Windows cannot page it out to disk mid-recording. Best effort;
    returns the number of bytes locked."""
    global _WS_BASE
    if not IS_WINDOWS or not arrays:
        return 0
    try:
        h = _k32.GetCurrentProcess()
        if _WS_BASE is None:
            mn, mx = ctypes.c_size_t(), ctypes.c_size_t()
            if not _k32.GetProcessWorkingSetSize(h, ctypes.byref(mn), ctypes.byref(mx)):
                return 0
            _WS_BASE = (mn.value, mx.value)
        total = sum(a.nbytes for a in arrays)
        new_min = _WS_BASE[0] + total + 64 * 1024 * 1024
        new_max = max(_WS_BASE[1], new_min) + 512 * 1024 * 1024
        if not _k32.SetProcessWorkingSetSize(h, new_min, new_max):
            return 0
        locked = 0
        for a in arrays:
            if not _k32.VirtualLock(ctypes.c_void_p(a.ctypes.data), a.nbytes):
                break
            locked += a.nbytes
        return locked
    except Exception:
        return 0


def win_working_set() -> tuple[int, int] | None:
    """(minimum, maximum) working-set size of this process, or None (not Windows / failed)."""
    if not IS_WINDOWS:
        return None
    try:
        mn, mx = ctypes.c_size_t(), ctypes.c_size_t()
        if not _k32.GetProcessWorkingSetSize(_k32.GetCurrentProcess(), ctypes.byref(mn), ctypes.byref(mx)):
            return None
        return mn.value, mx.value
    except Exception:
        return None


def win_set_working_set(minimum: int, maximum: int) -> bool:
    if not IS_WINDOWS:
        return False
    try:
        return bool(_k32.SetProcessWorkingSetSize(_k32.GetCurrentProcess(), ctypes.c_size_t(minimum),
                                                  ctypes.c_size_t(maximum)))
    except Exception:
        return False


def win_virtual_lock(array, lock: bool = True) -> bool:
    """VirtualLock (or VirtualUnlock) one numpy array's memory."""
    if not IS_WINDOWS:
        return False
    try:
        fn = _k32.VirtualLock if lock else _k32.VirtualUnlock
        return bool(fn(ctypes.c_void_p(array.ctypes.data), ctypes.c_size_t(array.nbytes)))
    except Exception:
        return False


def fixed_drives() -> list[tuple[str, int]]:
    """[(root, free_bytes)] of local hard disks, largest free space first."""
    out = []
    if not IS_WINDOWS:
        return out
    try:
        mask = _k32.GetLogicalDrives()
        for i in range(26):
            if mask & (1 << i):
                root = f"{chr(65 + i)}:\\"
                if _k32.GetDriveTypeW(root) == 3:          # DRIVE_FIXED
                    try:
                        out.append((root, shutil.disk_usage(root).free))
                    except OSError:
                        pass
    except Exception:
        pass
    return sorted(out, key=lambda t: -t[1])


def windows_restart_pending() -> bool:
    """True if Windows Update is waiting to restart the PC (it may do so by
    itself in the middle of a long recording)."""
    if not IS_WINDOWS:
        return False
    try:
        import winreg
        for key in (r"SOFTWARE\Microsoft\Windows\CurrentVersion\WindowsUpdate\Auto Update\RebootRequired",
                    r"SOFTWARE\Microsoft\Windows\CurrentVersion\Component Based Servicing\RebootPending"):
            try:
                winreg.CloseKey(winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, key))
                return True
            except OSError:
                pass
    except Exception:
        pass
    return False
