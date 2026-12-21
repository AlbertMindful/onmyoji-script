"""轻量级 ADB 一键截屏脚本：运行一次自动保存一张原生分辨率整图。

用法：
    .venv/bin/python scripts/snap.py              # 立即截 1 张图并退出
    .venv/bin/python scripts/snap.py --loop       # 连续模式：每按一次回车截 1 张，输入 q 退出
"""

from __future__ import annotations

import argparse
from datetime import datetime
from pathlib import Path

import adbutils

from onmyoji.logger import get_logger, setup_logging

OUTPUT_DIR = Path(__file__).resolve().parent.parent / "captures"
logger = get_logger("scripts.snap")


def capture_one(device: adbutils.AdbDevice, out_dir: Path, tag: str = "") -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    ts = datetime.now().strftime("%Y%m%d_%H%M%S_%f")[:-3]
    suffix = f"_{tag}" if tag else ""
    path = out_dir / f"snap_{ts}{suffix}.png"
    img = device.screenshot()
    img.save(path)
    logger.info("已保存: %s (%dx%d)", path, img.width, img.height)
    return path


def main() -> None:
    parser = argparse.ArgumentParser(description="ADB 一键截屏并自动命名保存")
    parser.add_argument("tag", nargs="?", default="", help="可选：文件名后缀标签")
    parser.add_argument(
        "--out",
        type=Path,
        default=OUTPUT_DIR,
        help=f"保存目录（默认: {OUTPUT_DIR}）",
    )
    parser.add_argument(
        "--loop",
        action="store_true",
        help="连续截屏模式：每按回车截一张，输入 q 回车退出",
    )
    args = parser.parse_args()
    setup_logging(log_file=None)

    device = adbutils.device()
    if not args.loop:
        capture_one(device, args.out, args.tag)
        return

    logger.info("连续截屏模式已启动：切好画面后按 [回车] 截屏，输入 q 回车退出。")
    while True:
        cmd = input("> ").strip().lower()
        if cmd in {"q", "quit", "exit"}:
            break
        capture_one(device, args.out, cmd or args.tag)


if __name__ == "__main__":
    main()
