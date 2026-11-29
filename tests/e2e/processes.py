"""OS-owned containment, independent of a child's continued parenthood/PID."""

import ctypes
import os
import signal
import subprocess
import time
from ctypes import wintypes as w


class _BasicLimits(ctypes.Structure):
    _fields_ = [
        ("process_time", ctypes.c_int64),
        ("job_time", ctypes.c_int64),
        ("flags", w.DWORD),
        ("minimum", ctypes.c_size_t),
        ("maximum", ctypes.c_size_t),
        ("active_limit", w.DWORD),
        ("affinity", ctypes.c_size_t),
        ("priority", w.DWORD),
        ("scheduling", w.DWORD),
    ]


class _ExtendedLimits(ctypes.Structure):
    _fields_ = [
        ("basic", _BasicLimits),
        ("io", ctypes.c_uint64 * 6),
        ("process_memory", ctypes.c_size_t),
        ("job_memory", ctypes.c_size_t),
        ("peak_process", ctypes.c_size_t),
        ("peak_job", ctypes.c_size_t),
    ]


class _Accounting(ctypes.Structure):
    _fields_ = [
        ("times", ctypes.c_int64 * 4),
        ("page_faults", w.DWORD),
        ("total", w.DWORD),
        ("active", w.DWORD),
        ("terminated", w.DWORD),
    ]


class _Startup(ctypes.Structure):
    _fields_ = [
        ("cb", w.DWORD),
        ("reserved", w.LPWSTR),
        ("desktop", w.LPWSTR),
        ("title", w.LPWSTR),
        ("geometry", w.DWORD * 7),
        ("flags", w.DWORD),
        ("show", w.WORD),
        ("reserved_size", w.WORD),
        ("reserved_bytes", ctypes.c_void_p),
        ("stdin", w.HANDLE),
        ("stdout", w.HANDLE),
        ("stderr", w.HANDLE),
    ]


class _StartupEx(ctypes.Structure):
    _fields_ = [("startup", _Startup), ("attributes", ctypes.c_void_p)]


class _ProcessInfo(ctypes.Structure):
    _fields_ = [
        ("process", w.HANDLE),
        ("thread", w.HANDLE),
        ("pid", w.DWORD),
        ("tid", w.DWORD),
    ]


class _Security(ctypes.Structure):
    _fields_ = [
        ("length", w.DWORD),
        ("descriptor", ctypes.c_void_p),
        ("inherit", w.BOOL),
    ]


def _kernel():
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    signatures = {
        "CreateJobObjectW": ([ctypes.c_void_p, w.LPCWSTR], w.HANDLE),
        "SetInformationJobObject": (
            [w.HANDLE, ctypes.c_int, ctypes.c_void_p, w.DWORD],
            w.BOOL,
        ),
        "QueryInformationJobObject": (
            [w.HANDLE, ctypes.c_int, ctypes.c_void_p, w.DWORD, ctypes.c_void_p],
            w.BOOL,
        ),
        "AssignProcessToJobObject": ([w.HANDLE, w.HANDLE], w.BOOL),
        "TerminateJobObject": ([w.HANDLE, w.UINT], w.BOOL),
        "CloseHandle": ([w.HANDLE], w.BOOL),
        "WaitForSingleObject": ([w.HANDLE, w.DWORD], w.DWORD),
        "GetExitCodeProcess": ([w.HANDLE, ctypes.POINTER(w.DWORD)], w.BOOL),
        "TerminateProcess": ([w.HANDLE, w.UINT], w.BOOL),
        "ResumeThread": ([w.HANDLE], w.DWORD),
        "CreateFileW": (
            [w.LPCWSTR, w.DWORD, w.DWORD, ctypes.c_void_p, w.DWORD, w.DWORD, w.HANDLE],
            w.HANDLE,
        ),
        "InitializeProcThreadAttributeList": (
            [ctypes.c_void_p, w.DWORD, w.DWORD, ctypes.POINTER(ctypes.c_size_t)],
            w.BOOL,
        ),
        "UpdateProcThreadAttribute": (
            [
                ctypes.c_void_p,
                w.DWORD,
                ctypes.c_size_t,
                ctypes.c_void_p,
                ctypes.c_size_t,
                ctypes.c_void_p,
                ctypes.c_void_p,
            ],
            w.BOOL,
        ),
        "DeleteProcThreadAttributeList": ([ctypes.c_void_p], None),
        "CreateProcessW": (
            [
                w.LPCWSTR,
                w.LPWSTR,
                ctypes.c_void_p,
                ctypes.c_void_p,
                w.BOOL,
                w.DWORD,
                ctypes.c_void_p,
                w.LPCWSTR,
                ctypes.POINTER(_StartupEx),
                ctypes.POINTER(_ProcessInfo),
            ],
            w.BOOL,
        ),
    }
    for name, (args, result) in signatures.items():
        function = getattr(kernel, name)
        function.argtypes, function.restype = args, result
    return kernel


def _check(success):
    if not success:
        # Never expose a command line, environment block or OS error string.
        raise OSError("Owned Windows process containment operation failed")


class _WindowsProcess:
    """Minimal Popen interface backed by pinned native process/job handles."""

    def __init__(self, argv, *, env, cwd):
        self.kernel = kernel = _kernel()
        self.returncode = None
        self.job = kernel.CreateJobObjectW(None, None)  # Unnamed, non-inheritable.
        _check(self.job)
        limits = _ExtendedLimits()
        limits.basic.flags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE; no breakaway.
        info = _ProcessInfo()
        null = None
        attributes = None
        attributes_ready = False
        try:
            _check(
                kernel.SetInformationJobObject(
                    self.job, 9, ctypes.byref(limits), ctypes.sizeof(limits)
                )
            )
            security = _Security(ctypes.sizeof(_Security), None, True)
            null = kernel.CreateFileW(
                "NUL", 0xC0000000, 3, ctypes.byref(security), 3, 0, None
            )
            _check(null and null != ctypes.c_void_p(-1).value)
            size = ctypes.c_size_t()
            kernel.InitializeProcThreadAttributeList(None, 1, 0, ctypes.byref(size))
            attributes = ctypes.create_string_buffer(size.value)
            _check(
                kernel.InitializeProcThreadAttributeList(
                    attributes, 1, 0, ctypes.byref(size)
                )
            )
            attributes_ready = True
            handles = (w.HANDLE * 1)(null)
            _check(
                kernel.UpdateProcThreadAttribute(
                    attributes, 0, 0x20002, handles, ctypes.sizeof(handles), None, None
                )
            )
            startup = _StartupEx()
            startup.startup.cb = ctypes.sizeof(startup)
            startup.startup.flags = 0x100  # STARTF_USESTDHANDLES, NUL only.
            startup.startup.stdin = startup.startup.stdout = startup.startup.stderr = (
                null
            )
            startup.attributes = ctypes.addressof(attributes)
            block = ctypes.create_unicode_buffer(
                "\0".join(
                    f"{k}={v}"
                    for k, v in sorted(env.items(), key=lambda item: item[0].upper())
                )
                + "\0\0"
            )
            command = ctypes.create_unicode_buffer(subprocess.list2cmdline(argv))
            # Suspend BEFORE any executable code can spawn descendants. Assignment
            # failure is fatal; there is deliberately no uncontained fallback.
            flags = 0x4 | 0x400 | 0x80000 | 0x8000000
            _check(
                kernel.CreateProcessW(
                    None,
                    command,
                    None,
                    None,
                    True,
                    flags,
                    block,
                    str(cwd),
                    ctypes.byref(startup),
                    ctypes.byref(info),
                )
            )
            _check(kernel.AssignProcessToJobObject(self.job, info.process))
            _check(kernel.ResumeThread(info.thread) != 0xFFFFFFFF)
            self.handle, self.pid = info.process, info.pid
        except BaseException:
            if info.process:
                kernel.TerminateProcess(info.process, 1)
                kernel.WaitForSingleObject(info.process, 5000)
                kernel.CloseHandle(info.process)
            kernel.CloseHandle(self.job)
            raise
        finally:
            if info.thread:
                kernel.CloseHandle(info.thread)
            if attributes_ready and attributes is not None:
                kernel.DeleteProcThreadAttributeList(attributes)
            if null and null != ctypes.c_void_p(-1).value:
                kernel.CloseHandle(null)

    def poll(self):
        if (
            self.returncode is None
            and self.kernel.WaitForSingleObject(self.handle, 0) == 0
        ):
            code = w.DWORD()
            _check(self.kernel.GetExitCodeProcess(self.handle, ctypes.byref(code)))
            self.returncode = code.value
        return self.returncode

    def wait(self, timeout=None):
        if self.returncode is None:
            milliseconds = (
                0xFFFFFFFF if timeout is None else min(int(timeout * 1000), 0xFFFFFFFE)
            )
            result = self.kernel.WaitForSingleObject(self.handle, milliseconds)
            if result == 0x102:
                raise subprocess.TimeoutExpired("owned-child", timeout or 0.0)
            _check(result == 0)
        return self.poll()

    def stop(self):
        try:
            _check(self.kernel.TerminateJobObject(self.job, 1))
            deadline = time.monotonic() + 10
            while True:
                accounting = _Accounting()
                _check(
                    self.kernel.QueryInformationJobObject(
                        self.job,
                        1,
                        ctypes.byref(accounting),
                        ctypes.sizeof(accounting),
                        None,
                    )
                )
                if accounting.active == 0:
                    break
                if time.monotonic() >= deadline:
                    raise AssertionError("Owned Windows job did not become empty")
                time.sleep(0.02)
            self.wait(timeout=2)
        finally:
            self.kernel.CloseHandle(self.job)  # Also kills on any cleanup error.
            self.kernel.CloseHandle(self.handle)


class Child:
    def __init__(self, argv, *, env, cwd):
        self.stopped = False
        argv = [str(a) for a in argv]
        if os.name == "nt":
            self.process = _WindowsProcess(argv, env=env, cwd=cwd)
        else:
            self.process = subprocess.Popen(
                argv,
                cwd=cwd,
                env=env,
                start_new_session=True,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        self.group = self.process.pid

    def stop(self):
        if self.stopped:
            return
        self.stopped = True
        if isinstance(self.process, _WindowsProcess):
            self.process.stop()  # Even if the root already exited.
            return
        # A session/group ID is owned at spawn, never reconstructed from a PID's
        # current descendants. Unrelated sibling groups are never signalled.
        assert self.group != getattr(os, "getpgrp")()
        for sig in (signal.SIGTERM, getattr(signal, "SIGKILL")):
            try:
                getattr(os, "killpg")(self.group, sig)
            except ProcessLookupError:
                pass
            if sig == signal.SIGTERM:
                time.sleep(0.1)
        self.process.wait(timeout=8)
        import psutil

        deadline = time.monotonic() + 5
        while True:
            active = False
            for process in psutil.process_iter(["pid", "status"]):
                try:
                    if (
                        process.status() != psutil.STATUS_ZOMBIE
                        and getattr(os, "getpgid")(process.pid) == self.group
                        and getattr(os, "getsid")(process.pid) == self.group
                    ):
                        active = True
                except (ProcessLookupError, psutil.NoSuchProcess):
                    pass
            if not active:
                return
            if time.monotonic() >= deadline:
                raise AssertionError("Owned Unix process group did not become empty")
            time.sleep(0.02)
