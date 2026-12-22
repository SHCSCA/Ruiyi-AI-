"""Keep the private OpenSSH transport in the same lifetime as its Windows PC runner."""
import os


def bind_child_lifetime():
    if os.name!='nt':
        return
    import ctypes as ct
    from ctypes import wintypes as w

    class Basic(ct.Structure):
        _fields_=[("process_time",ct.c_longlong),("job_time",ct.c_longlong),("flags",w.DWORD),
                  ("min_working_set",ct.c_size_t),("max_working_set",ct.c_size_t),
                  ("active_limit",w.DWORD),("affinity",ct.c_size_t),("priority",w.DWORD),("scheduling",w.DWORD)]

    class Extended(ct.Structure):
        _fields_=[("basic",Basic),("io_counters",ct.c_ulonglong*6),
                  ("process_memory",ct.c_size_t),("job_memory",ct.c_size_t),
                  ("peak_process",ct.c_size_t),("peak_job",ct.c_size_t)]

    kernel=ct.WinDLL('kernel32',use_last_error=True)
    kernel.CreateJobObjectW.argtypes=[w.LPVOID,w.LPCWSTR]
    kernel.CreateJobObjectW.restype=w.HANDLE
    kernel.SetInformationJobObject.argtypes=[w.HANDLE,ct.c_int,w.LPVOID,w.DWORD]
    kernel.SetInformationJobObject.restype=w.BOOL
    kernel.AssignProcessToJobObject.argtypes=[w.HANDLE,w.HANDLE]
    kernel.AssignProcessToJobObject.restype=w.BOOL
    kernel.GetCurrentProcess.argtypes=[]
    kernel.GetCurrentProcess.restype=w.HANDLE
    kernel.CloseHandle.argtypes=[w.HANDLE]
    kernel.CloseHandle.restype=w.BOOL
    job=kernel.CreateJobObjectW(None,None)
    if not job:
        raise ct.WinError(ct.get_last_error())
    info=Extended()
    info.basic.flags=0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    if not kernel.SetInformationJobObject(job,9,ct.byref(info),ct.sizeof(info)) or not kernel.AssignProcessToJobObject(
            job,kernel.GetCurrentProcess()):
        error=ct.get_last_error()
        kernel.CloseHandle(job)
        raise ct.WinError(error)
    # Deliberately hold this unnamed, non-inheritable job handle until the
    # runner exits. Windows closes it even if the scheduler stops the runner.
    return job
