#!/usr/bin/env python3
"""Wrapper: bind a monitor's lifetime to the child process it watches.

Install at the path the host application spawns, after renaming the real
binary (e.g. /usr/local/bin/foo -> /usr/local/bin/foo.real). The host passes
its usual argv; everything is forwarded verbatim so its readiness probe still
works.
"""
import os
import signal
import subprocess
import sys

REAL_BINARY = "/usr/local/bin/foo.real"     # the renamed original
MONITOR_SCRIPT = "/opt/foo/idle_reaper.py"  # the monitor kept in sync


def main() -> int:
    child = subprocess.Popen([REAL_BINARY] + sys.argv[1:])

    env = os.environ.copy()
    env["FOO_WRAPPER_PID"] = str(os.getpid())
    env["FOO_PID"] = str(child.pid)
    monitor = subprocess.Popen([sys.executable, MONITOR_SCRIPT], env=env)

    try:
        child.wait()
    finally:
        # SIGKILL on this wrapper skips finally. The monitor covers that case by
        # watching FOO_WRAPPER_PID itself.
        if monitor.poll() is None:
            monitor.send_signal(signal.SIGTERM)
            try:
                monitor.wait(timeout=5)
            except subprocess.TimeoutExpired:
                monitor.kill()
                monitor.wait()

    return child.returncode


if __name__ == "__main__":
    sys.exit(main())
