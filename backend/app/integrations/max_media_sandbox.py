"""Resource limits and a fail-closed Linux network filter for local media tools.

Invoked in an isolated interpreter before exec, never via preexec_fn in the threaded server.
"""

from __future__ import annotations

import ctypes
import errno
import os
import resource
import sys


def isolate() -> None:
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    resource.setrlimit(resource.RLIMIT_CPU, (160, 165))
    resource.setrlimit(resource.RLIMIT_FSIZE, (128 << 20, 128 << 20))
    if sys.platform != "linux":
        return

    resource.setrlimit(resource.RLIMIT_AS, (1536 << 20, 1536 << 20))
    lib = ctypes.CDLL("libseccomp.so.2")
    lib.seccomp_init.restype = ctypes.c_void_p
    policy = ctypes.c_void_p(lib.seccomp_init(0x7FFF0000))  # SCMP_ACT_ALLOW
    if not policy:
        raise RuntimeError("cannot initialize local media isolation")
    deny = 0x00050000 | errno.EPERM  # SCMP_ACT_ERRNO
    for name in [b"socket", b"connect", b"bind", b"listen", b"accept", b"io_uring_setup"]:
        syscall = lib.seccomp_syscall_resolve_name(name)
        if syscall < 0 or lib.seccomp_rule_add(policy, deny, syscall, 0):
            raise RuntimeError("cannot restrict local media process")
    if lib.seccomp_load(policy):
        raise RuntimeError("cannot isolate local media process")
    lib.seccomp_release(policy)


if __name__ == "__main__":
    isolate()
    os.execvp(sys.argv[1], sys.argv[1:])
