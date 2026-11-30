"""Bind Windows fleet frontend processes to the backend's lifetime.

This prevents an orphaned window retaining an old control display after a hard
backend crash. It cannot retain flight authority or replace autopilot failsafes.
"""

import sys

_job = None


def bind_frontend_lifetime():
    global _job
    if sys.platform != "win32" or _job is not None:
        return
    import ctypes as c
    from ctypes import wintypes as w

    class Basic(c.Structure):
        _fields_ = [
            ("process_time", c.c_int64),
            ("job_time", c.c_int64),
            ("flags", w.DWORD),
            ("min_working", c.c_size_t),
            ("max_working", c.c_size_t),
            ("processes", w.DWORD),
            ("affinity", c.c_size_t),
            ("priority", w.DWORD),
            ("scheduling", w.DWORD),
        ]

    class Counters(c.Structure):
        _fields_ = [
            (name, c.c_uint64)
            for name in (
                "read_ops",
                "write_ops",
                "other_ops",
                "read_bytes",
                "write_bytes",
                "other_bytes",
            )
        ]

    class Extended(c.Structure):
        _fields_ = [
            ("basic", Basic),
            ("io", Counters),
            ("process_memory", c.c_size_t),
            ("job_memory", c.c_size_t),
            ("peak_process", c.c_size_t),
            ("peak_job", c.c_size_t),
        ]

    api = c.WinDLL("kernel32", use_last_error=True)
    api.CreateJobObjectW.argtypes = [c.c_void_p, w.LPCWSTR]
    api.CreateJobObjectW.restype = w.HANDLE
    api.SetInformationJobObject.argtypes = [w.HANDLE, c.c_int, c.c_void_p, w.DWORD]
    api.SetInformationJobObject.restype = w.BOOL
    api.AssignProcessToJobObject.argtypes = [w.HANDLE, w.HANDLE]
    api.AssignProcessToJobObject.restype = w.BOOL
    api.GetCurrentProcess.restype = w.HANDLE
    api.CloseHandle.argtypes = [w.HANDLE]
    job = api.CreateJobObjectW(None, None)  # unnamed, non-inheritable handle
    if not job:
        raise c.WinError(c.get_last_error())
    limits = Extended()
    limits.basic.flags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    if not api.SetInformationJobObject(job, 9, c.byref(limits), c.sizeof(limits)):
        error = c.get_last_error()
        api.CloseHandle(job)
        raise c.WinError(error)
    if not api.AssignProcessToJobObject(job, api.GetCurrentProcess()):
        error = c.get_last_error()
        api.CloseHandle(job)
        raise c.WinError(error)
    # Keep this handle until process exit; explicitly closing it would also end
    # this process. Children inherit job membership, never ownership of the handle.
    _job = job
