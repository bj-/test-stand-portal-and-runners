"""SCM entry point for a dedicated Windows service identity, without pywin32."""
import ctypes as c
from ctypes import wintypes as w
import sys
import threading


def dispatch(config, run):
    dll = c.WinDLL("advapi32", use_last_error=True)
    stop = threading.Event()
    name = "TestPortalScheduler"
    handler_type = c.WINFUNCTYPE(None, w.DWORD)
    main_type = c.WINFUNCTYPE(None, w.DWORD, c.POINTER(w.LPWSTR))

    class Entry(c.Structure):
        _fields_ = [("name", w.LPWSTR), ("start", main_type)]

    class Status(c.Structure):
        _fields_ = [(key, w.DWORD) for key in (
            "kind", "state", "accept", "error", "specific", "checkpoint", "wait")]

    dll.StartServiceCtrlDispatcherW.argtypes = [c.POINTER(Entry)]
    dll.StartServiceCtrlDispatcherW.restype = w.BOOL
    dll.RegisterServiceCtrlHandlerW.argtypes = [w.LPCWSTR, handler_type]
    dll.RegisterServiceCtrlHandlerW.restype = w.HANDLE
    dll.SetServiceStatus.argtypes = [w.HANDLE, c.POINTER(Status)]
    dll.SetServiceStatus.restype = w.BOOL
    current = Status(16, 2, 0, 0, 0, 1, 30000)
    handle = None

    @handler_type
    def handler(code):
        if code in (1, 5):  # Stop and system shutdown.
            current.state, current.accept = 3, 0
            current.checkpoint, current.wait = 1, 30000
            dll.SetServiceStatus(handle, c.byref(current))
            stop.set()
        elif code == 4:
            dll.SetServiceStatus(handle, c.byref(current))

    @main_type
    def start(argc, argv):
        nonlocal handle
        handle = dll.RegisterServiceCtrlHandlerW(name, handler)
        if not handle:
            return
        current.state, current.accept = 4, 5
        current.checkpoint, current.wait = 0, 0
        dll.SetServiceStatus(handle, c.byref(current))
        result = 1
        try:
            result = run(["--config", config], stop_event=stop)
        finally:
            current.state, current.accept = 1, 0
            current.checkpoint, current.wait = 0, 0
            current.error, current.specific = (1066, result) if result else (0, 0)
            dll.SetServiceStatus(handle, c.byref(current))

    table = (Entry * 2)(Entry(name, start), Entry())
    if not dll.StartServiceCtrlDispatcherW(table):
        raise c.WinError(c.get_last_error())


if __name__ == "__main__":
    from worker import main
    dispatch(sys.argv[1], main)
