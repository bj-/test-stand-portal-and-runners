"""A process and its descendants; output is deliberately never captured."""
import os
import signal
import subprocess


class Process:
    def __init__(self, argv, cwd, env):
        self.native = None
        if os.name == "nt":
            self.native = WindowsProcess(argv, cwd, env)
        else:
            self.child = subprocess.Popen(argv, cwd=cwd, env=env, stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, shell=False,
                start_new_session=True, close_fds=True)

    def poll(self):
        return self.native.poll() if self.native else self.child.poll()

    def close(self):
        if self.native:
            self.native.close()
        else:
            # Kill the group even if its leader has already exited.
            try:
                os.killpg(self.child.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            self.child.wait(timeout=5)


class WindowsProcess:
    """Assign a suspended child to a kill-on-close Job before any code runs."""
    def __init__(self, argv, cwd, env):
        import ctypes as c
        from ctypes import wintypes as w
        self.c = c
        self.k = c.WinDLL("kernel32", use_last_error=True)
        k = self.k
        class SI(c.Structure):
            _fields_ = [("cb", w.DWORD), ("reserved", w.LPWSTR), ("desktop", w.LPWSTR),
                ("title", w.LPWSTR), ("x", w.DWORD), ("y", w.DWORD), ("xs", w.DWORD),
                ("ys", w.DWORD), ("xc", w.DWORD), ("yc", w.DWORD), ("fill", w.DWORD),
                ("flags", w.DWORD), ("show", w.WORD), ("reserved2", w.WORD),
                ("reservedptr", c.c_void_p), ("stdin", w.HANDLE), ("stdout", w.HANDLE), ("stderr", w.HANDLE)]
        class PI(c.Structure):
            _fields_ = [("process", w.HANDLE), ("thread", w.HANDLE), ("pid", w.DWORD), ("tid", w.DWORD)]
        class BASIC(c.Structure):
            _fields_ = [("process_time", c.c_longlong), ("job_time", c.c_longlong),
                ("flags", w.DWORD), ("min_ws", c.c_size_t), ("max_ws", c.c_size_t),
                ("active", w.DWORD), ("affinity", c.c_size_t), ("priority", w.DWORD), ("scheduling", w.DWORD)]
        class IO(c.Structure):
            _fields_ = [(n, c.c_ulonglong) for n in ("read", "write", "other", "rb", "wb", "ob")]
        class LIMIT(c.Structure):
            _fields_ = [("basic", BASIC), ("io", IO), ("pm", c.c_size_t), ("jm", c.c_size_t),
                ("peakp", c.c_size_t), ("peakj", c.c_size_t)]
        k.CreateJobObjectW.argtypes = [c.c_void_p, w.LPCWSTR]
        k.CreateJobObjectW.restype = w.HANDLE
        k.SetInformationJobObject.argtypes = [w.HANDLE, c.c_int, c.c_void_p, w.DWORD]
        k.AssignProcessToJobObject.argtypes = [w.HANDLE, w.HANDLE]
        k.CreateProcessW.argtypes = [w.LPCWSTR, w.LPWSTR, c.c_void_p, c.c_void_p, w.BOOL,
            w.DWORD, c.c_void_p, w.LPCWSTR, c.POINTER(SI), c.POINTER(PI)]
        k.ResumeThread.argtypes = [w.HANDLE]
        k.ResumeThread.restype = w.DWORD
        k.GetExitCodeProcess.argtypes = [w.HANDLE, c.POINTER(w.DWORD)]
        k.WaitForSingleObject.argtypes = [w.HANDLE, w.DWORD]
        k.TerminateProcess.argtypes = [w.HANDLE, w.UINT]
        k.CloseHandle.argtypes = [w.HANDLE]
        self.job = k.CreateJobObjectW(None, None)
        self.handle = None
        if not self.job:
            raise OSError("process containment unavailable")
        info = LIMIT()
        info.basic.flags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        try:
            if not k.SetInformationJobObject(self.job, 9, c.byref(info), c.sizeof(info)):
                raise OSError("process containment unavailable")
            si, pi = SI(), PI()
            si.cb = c.sizeof(si)
            si.flags = 1  # STARTF_USESHOWWINDOW; child has no console and no inherited std handles
            si.show = 0
            block = c.create_unicode_buffer("\0".join(f"{key}={value}" for key, value in sorted(env.items())) + "\0\0")
            command = c.create_unicode_buffer(subprocess.list2cmdline(argv))
            if not k.CreateProcessW(argv[0], command, None, None, False,
                    0x08000000 | 0x00000004 | 0x00000400, block, cwd, c.byref(si), c.byref(pi)):
                raise OSError("process creation failed")
            self.handle = pi.process
            try:
                if not k.AssignProcessToJobObject(self.job, pi.process):
                    k.TerminateProcess(pi.process, 1)
                    raise OSError("process containment unavailable")
                if k.ResumeThread(pi.thread) == 0xFFFFFFFF:
                    raise OSError("process resume failed")
            finally:
                k.CloseHandle(pi.thread)
        except BaseException:
            self.close()
            raise

    def poll(self):
        from ctypes import wintypes as w
        # STILL_ACTIVE (259) can also be a legitimate exit code.
        if self.k.WaitForSingleObject(self.handle, 0) == 0x102:
            return None
        result = w.DWORD()
        if not self.k.GetExitCodeProcess(self.handle, self.c.byref(result)):
            raise OSError("process status unavailable")
        return self.c.c_int32(result.value).value

    def close(self):
        if self.job:
            self.k.CloseHandle(self.job)
            self.job = None
        if self.handle:
            self.k.WaitForSingleObject(self.handle, 5000)
            self.k.CloseHandle(self.handle)
            self.handle = None
