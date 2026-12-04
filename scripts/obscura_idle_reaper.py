#!/usr/bin/env python3
"""
Obscura 空闲自动关闭守护进程
监控 obscura.real serve 进程，若 30 分钟无活跃 CDP 会话，则自动终止。

由 obscura wrapper 拉起，通过环境变量注入两个 PID：
  OBSCURA_WRAPPER_PID  父进程（wrapper）PID，用于反向监控
  OBSCURA_PID          浏览器进程（obscura.real）PID，避免误杀

设计要点：
- 父进程存活检查为高频（5 秒），wrapper 被 SIGKILL 也能在 5 秒内发现并清理
- CDP 活跃度检查为低频（5 分钟），避免频繁请求
- 进程定位优先用注入的 PID，兜底扫 /proc 精确匹配 argv，不用 pgrep
"""

import time
import signal
import subprocess
import sys
import os
import json
import urllib.request
from datetime import datetime

OBSCURA_PORT = int(os.environ.get("OBSCURA_PORT", "9222") or 9222)
IDLE_TIMEOUT = int(os.environ.get("OBSCURA_IDLE_TIMEOUT", "1800") or 1800)
CHECK_INTERVAL = 5           # 高频：父进程存活检查（秒）
IDLE_CHECK_INTERVAL = int(os.environ.get("OBSCURA_IDLE_CHECK_INTERVAL", "300") or 300)  # 低频：CDP 活跃度检查（秒）
LOG_FILE = "/home/ecs-assist-user/.hermes/logs/obscura_idle_reaper.log"

WRAPPER_PID = int(os.environ.get("OBSCURA_WRAPPER_PID", "0") or 0)
OBSCURA_PID = int(os.environ.get("OBSCURA_PID", "0") or 0)

REAL_OBSCURA = "/usr/local/bin/obscura.real"


def _alive(pid: int) -> bool:
    """进程是否存活。pid<=0 视为未设置，返回 True。"""
    if pid <= 0:
        return True
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


class ObscuraIdleReaper:
    def __init__(self):
        self.last_activity = None
        self.obscura_pid = None

    def log(self, msg: str):
        ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        line = f"[{ts}] {msg}"
        print(line, flush=True)
        try:
            os.makedirs(os.path.dirname(LOG_FILE), exist_ok=True)
            with open(LOG_FILE, "a") as f:
                f.write(line + "\n")
        except Exception:
            pass

    def find_obscura_pid(self):
        """定位浏览器进程 PID。优先注入值，兜底扫 /proc 精确匹配 argv[0]+argv[1]。"""
        if OBSCURA_PID and _alive(OBSCURA_PID):
            return OBSCURA_PID

        target = os.path.realpath(REAL_OBSCURA)
        self_pid = os.getpid()
        try:
            entries = os.listdir("/proc")
        except Exception:
            return None

        for entry in entries:
            if not entry.isdigit():
                continue
            pid = int(entry)
            if pid in (self_pid, WRAPPER_PID):
                continue
            try:
                with open(f"/proc/{pid}/cmdline", "rb") as f:
                    raw = f.read()
            except Exception:
                continue
            argv = [a.decode(errors="replace") for a in raw.split(b"\0") if a]
            if len(argv) >= 2 and argv[1] == "serve":
                try:
                    if os.path.realpath(argv[0]) == target:
                        return pid
                except Exception:
                    continue
        return None

    def check_cdp_activity(self) -> bool:
        """检查 CDP 端点是否存在真实页面。about:blank 视为空闲。"""
        try:
            req = urllib.request.Request(
                f"http://127.0.0.1:{OBSCURA_PORT}/json/list",
                method="GET",
            )
            with urllib.request.urlopen(req, timeout=5) as resp:
                pages = json.loads(resp.read().decode())
            for p in pages:
                url = (p.get("url") or "").strip()
                if url and not url.startswith("about:"):
                    return True
            return False
        except Exception:
            return False

    def kill_obscura(self):
        """终止浏览器进程"""
        pid = self.find_obscura_pid()
        if not pid:
            return
        try:
            os.kill(pid, signal.SIGTERM)
            self.log(f"已发送 SIGTERM 给空闲 obscura serve PID={pid}")
            time.sleep(5)
            try:
                os.kill(pid, 0)
                os.kill(pid, signal.SIGKILL)
                self.log(f"已强制 SIGKILL obscura serve PID={pid}")
            except ProcessLookupError:
                self.log(f"obscura serve PID={pid} 已正常退出")
        except ProcessLookupError:
            self.log(f"obscura serve PID={pid} 已不存在")
        except Exception as e:
            self.log(f"终止进程失败: {e}")

    def run(self):
        self.log(
            f"Obscura 空闲守护启动 空闲超时={IDLE_TIMEOUT}s "
            f"高频检查={CHECK_INTERVAL}s 活跃检查={IDLE_CHECK_INTERVAL}s "
            f"wrapper={WRAPPER_PID or '未注入'} obscura={OBSCURA_PID or '未注入'}"
        )
        last_idle_check = 0.0

        while True:
            # 高频：父进程一旦消失（含 SIGKILL），清理残留后自杀
            if not _alive(WRAPPER_PID):
                self.log(f"父进程 wrapper PID={WRAPPER_PID} 已退出，清理残留")
                self.kill_obscura()
                self.log("监控脚本退出")
                return

            now = time.monotonic()

            # 低频：CDP 活跃度与空闲计时
            if now - last_idle_check >= IDLE_CHECK_INTERVAL:
                last_idle_check = now
                pid = self.find_obscura_pid()
                if pid:
                    self.obscura_pid = pid
                    if self.check_cdp_activity():
                        self.last_activity = now
                        self.log(f"检测到活跃 CDP 会话，PID={pid}")
                    else:
                        if self.last_activity is None:
                            self.last_activity = now
                        idle = now - self.last_activity
                        if idle > IDLE_TIMEOUT:
                            self.log(f"空闲 {idle:.0f}s 超过 {IDLE_TIMEOUT}s，终止 PID={pid}")
                            self.kill_obscura()
                            self.last_activity = None
                            self.obscura_pid = None
                        else:
                            self.log(f"当前空闲 {idle:.0f}s，未超时")
                else:
                    self.obscura_pid = None
                    self.last_activity = None

            time.sleep(CHECK_INTERVAL)


if __name__ == "__main__":
    reaper = ObscuraIdleReaper()
    try:
        reaper.run()
    except KeyboardInterrupt:
        reaper.log("守护进程已手动停止")