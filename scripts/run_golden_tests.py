#!/usr/bin/env python3
"""统一运行舟序（Zhouxu）黄金测试集。

默认执行离线契约 + 架构门禁测试；传入 --live http://127.0.0.1:18080 时执行全量真机端到端验收。
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def main() -> int:
    parser = argparse.ArgumentParser(description="运行舟序黄金测试集")
    parser.add_argument("--live", default="", help="在线验收地址，例如 http://127.0.0.1:18080")
    parser.add_argument("--pattern", default="test_*.py", help="测试文件匹配模式")
    args = parser.parse_args()

    env = dict(os.environ)
    env["PYTHONPATH"] = str(ROOT)
    if args.live:
        env["ZHOUXU_LIVE_BASE_URL"] = args.live.rstrip("/")

    cmd = [
        sys.executable,
        "-m",
        "unittest",
        "discover",
        "-s",
        str(ROOT / "tests" / "golden"),
        "-p",
        args.pattern,
        "-v",
    ]
    proc = subprocess.run(cmd, cwd=str(ROOT), env=env)
    return proc.returncode


if __name__ == "__main__":
    raise SystemExit(main())
