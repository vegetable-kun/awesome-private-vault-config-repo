#!/usr/bin/env python3
"""
Obscura 托管启动器（wrapper）
供 Hermes 的 browser-obscura 插件通过 OBSCURA_BIN 调用。

职责：
1. 启动真正的 Obscura 二进制（obscura.real serve ...），透传所有命令行参数
2. 同时启动空闲监控脚本（obscura_idle_reaper.py），并注入本进程 PID
3. 阻塞等待 Obscura 退出
4. Obscura 退出后，强制终止监控脚本，确保两者一起关闭

本进程被 SIGKILL 时无法执行 finally，此时由监控脚本通过
OBSCURA_WRAPPER_PID 检测到父进程消失，自行清理并退出。
"""

import subprocess
import sys
import os
import signal

# 真正的 Obscura 二进制（被本 wrapper 替换后重命名）
REAL_OBSCURA = "/usr/local/bin/obscura.real"
# 空闲监控守护脚本
REAPER_SCRIPT = "/home/ecs-assist-user/.hermes/scripts/obscura_idle_reaper.py"


def main() -> int:
    # 启动真正的 obscura serve，透传 Hermes 传入的所有参数（如 --port, --stealth）
    obscura_proc = subprocess.Popen([REAL_OBSCURA] + sys.argv[1:])

    # 同步启动空闲监控脚本，注入 wrapper PID 与浏览器 PID 供其精确监控
    reaper_env = os.environ.copy()
    reaper_env["OBSCURA_WRAPPER_PID"] = str(os.getpid())
    reaper_env["OBSCURA_PID"] = str(obscura_proc.pid)
    reaper_proc = subprocess.Popen(
        [sys.executable, REAPER_SCRIPT],
        env=reaper_env,
    )

    try:
        # 阻塞等待 Obscura 进程退出
        obscura_proc.wait()
    finally:
        # Obscura 已退出，确保监控脚本也被终止
        if reaper_proc.poll() is None:
            reaper_proc.send_signal(signal.SIGTERM)
            try:
                reaper_proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                reaper_proc.kill()
                reaper_proc.wait()

    return obscura_proc.returncode


if __name__ == "__main__":
    sys.exit(main())
