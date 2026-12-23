"""The name a process shows in top, ps -e, pgrep and ss -p (Linux: its comm, at most 15 bytes; a full command line, as
ps aux or htop show it, still shows the command that started it), so whoever looks at the model
server's machine sees what each process is: the front door as "<app>-server", a model worker as "<app>-worker"
(engines keep their own names: llama-server, breeze-server). Elsewhere (macOS) it does nothing: the app and its helpers
carry their own names there.

    name_process("waudio-server") -> True if the system took it
(The model server's own copy of the app's procname.py (server split phase 3): the server runs without the app's code.)
"""
import ctypes, ctypes.util, sys

PR_SET_NAME = 15  # prctl's option for the calling thread's name; the main thread's is the process's comm
COMM_MAX = 15  # bytes, the kernel's TASK_COMM_LEN less its ending zero


def name_process(name, libc=None, platform=None):
    """libc / platform: stand-ins for a check (the C library, sys.platform)."""
    if (platform or sys.platform) != "linux":
        return False
    raw = name.encode("ascii", "replace")[:COMM_MAX]
    try:
        lib = libc or ctypes.CDLL(ctypes.util.find_library("c") or "libc.so.6", use_errno=True)
        return lib.prctl(PR_SET_NAME, ctypes.c_char_p(raw), 0, 0, 0) == 0
    except (OSError, AttributeError):
        return False
