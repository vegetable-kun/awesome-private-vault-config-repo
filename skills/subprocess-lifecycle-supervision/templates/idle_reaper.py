#!/usr/bin/env python3
"""Idle reaper: stop the child after N seconds with no real activity.

Env contract (set by the wrapper):
  FOO_WRAPPER_PID   wrapper PID; when it disappears, clean up and exit
  FOO_PID           child PID; preferred over any process scan
  FOO_IDLE_TIMEOUT  seconds of inactivity before killing (default 1800)
  FOO_CHECK_INTERVAL    seconds between parent-liveness checks (default 5)
  FOO_PROBE_INTERVAL    seconds between activity probes (default 300)
  FOO_PORT          port for the activity probe (default 9222)

Replace has_activity() with the real probe. Keep it cheap: it runs on the slow
tick, not the fast one.
"""
import json
import os
import signal
import time
import urllib.request

WRAPPER_PID = int(os.environ.get("FOO_WRAPPER_PID", "0") or 0)
CHILD_PID = int(os.environ.get("FOO_PID", "0") or 0)
IDLE_TIMEOUT = int(os.environ.get("FOO_IDLE_TIMEOUT", "1800") or 1800)
CHECK_INTERVAL = int(os.environ.get("FOO_CHECK_INTERVAL", "5") or 5)
PROBE_INTERVAL = int(os.environ.get("FOO_PROBE_INTERVAL", "300") or 300)
PORT = int(os.environ.get("FOO_PORT", "9222") or 9222)

REAL_BINARY = "/usr/local/bin/foo.real"


def alive(pid: int) -> bool:
    """pid <= 0 means unset, treated as alive."""
    if pid <= 0:
        return True
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def find_child():
    """Prefer the injected PID; fall back to an exact /proc argv match.

    Never use pgrep -f: it matches any command line containing the string,
    including the wrapper, this monitor and the invoking shell.
    """
    if CHILD_PID and alive(CHILD_PID):
        return CHILD_PID
    target = os.path.realpath(REAL_BINARY)
    me = os.getpid()
    try:
        entries = os.listdir("/proc")
    except OSError:
        return None
    for entry in entries:
        if not entry.isdigit():
            continue
        pid = int(entry)
        if pid in (me, WRAPPER_PID):
            continue
        try:
            with open(f"/proc/{pid}/cmdline", "rb") as fh:
                raw = fh.read()
        except OSError:
            continue
        argv = [a.decode(errors="replace") for a in raw.split(b"\0") if a]
        if len(argv) >= 2 and argv[1] == "serve":
            try:
                if os.path.realpath(argv[0]) == target:
                    return pid
            except OSError:
                continue
    return None


def has_activity() -> bool:
    """True only for real work. A startup placeholder must count as idle."""
    try:
        with urllib.request.urlopen(
            f"http://127.0.0.1:{PORT}/json/list", timeout=5
        ) as resp:
            pages = json.loads(resp.read().decode())
    except Exception:
        return False
    for page in pages:
        url = (page.get("url") or "").strip()
        if url and not url.startswith("about:"):
            return True
    return False


def kill_child() -> None:
    pid = find_child()
    if not pid:
        return
    try:
        os.kill(pid, signal.SIGTERM)
        time.sleep(5)
        try:
            os.kill(pid, 0)
            os.kill(pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
    except ProcessLookupError:
        pass


def main() -> None:
    last_activity = None
    last_probe = 0.0
    while True:
        # Fast tick: the only reliable way to survive a SIGKILL'd wrapper.
        if not alive(WRAPPER_PID):
            kill_child()
            return

        now = time.monotonic()
        if now - last_probe >= PROBE_INTERVAL:
            last_probe = now
            if find_child() and has_activity():
                last_activity = now
            elif find_child():
                if last_activity is None:
                    last_activity = now
                if now - last_activity > IDLE_TIMEOUT:
                    kill_child()
                    last_activity = None

        time.sleep(CHECK_INTERVAL)


if __name__ == "__main__":
    main()
