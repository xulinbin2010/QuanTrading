"""锁屏保活每分钟心跳测试脚本（纯标准库）。"""
from __future__ import annotations

import os
import re
import subprocess
from datetime import datetime
from zoneinfo import ZoneInfo

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LOG_PATH = os.path.join(ROOT, 'logs', 'lock_heartbeat.log')
TZ = ZoneInfo('Asia/Shanghai')


def _parse_last_timestamp(log_path: str) -> datetime | None:
    """读取日志最后一行开头的时间戳（YYYY-MM-DD HH:MM:SS），无记录返回 None。"""
    if not os.path.exists(log_path):
        return None
    try:
        with open(log_path, 'r', encoding='utf-8') as f:
            lines = [line.strip() for line in f if line.strip()]
        if not lines:
            return None
        last_line = lines[-1]
        m = re.match(r'^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})', last_line)
        if not m:
            return None
        return datetime.strptime(m.group(1), '%Y-%m-%d %H:%M:%S').replace(tzinfo=TZ)
    except Exception:
        return None


def _detect_screen_locked() -> str:
    """尽力检测 macOS 锁屏状态，返回 'True' / 'False' / 'unknown'。"""
    try:
        res = subprocess.run(
            ['ioreg', '-n', 'Root', '-d1'],
            capture_output=True,
            text=True,
            timeout=2,
        )
        if res.returncode != 0:
            return 'unknown'
        out = res.stdout
        if re.search(r'CGSSessionScreenIsLocked"?\s*=\s*Yes', out) or re.search(
            r'IOConsoleLocked"?\s*=\s*Yes', out
        ):
            return 'True'
        if 'CGSSessionScreenIsLocked' in out or 'IOConsoleUsers' in out:
            return 'False'
        return 'unknown'
    except Exception:
        return 'unknown'


def main() -> None:
    os.makedirs(os.path.dirname(LOG_PATH), exist_ok=True)
    now = datetime.now(TZ)
    prev_ts = _parse_last_timestamp(LOG_PATH)

    gap_tag = ''
    if prev_ts is None:
        delta_str = 'first'
    else:
        delta_s = (now - prev_ts).total_seconds()
        delta_str = f'{delta_s:.1f}s'
        if delta_s > 90:
            gap_tag = ' [GAP_DETECTED]'

    locked = _detect_screen_locked()
    load_1m = os.getloadavg()[0]
    line = (
        f"{now.strftime('%Y-%m-%d %H:%M:%S %z')} | "
        f"pid={os.getpid()} | "
        f"delta={delta_str} | "
        f"locked={locked} | "
        f"load={load_1m:.2f}{gap_tag}"
    )

    with open(LOG_PATH, 'a', encoding='utf-8') as f:
        f.write(line + '\n')
    print(line, flush=True)


if __name__ == '__main__':
    main()
