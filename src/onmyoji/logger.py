"""项目统一日志系统（基于标准库 logging，支持彩色控制台输出与按大小轮转的文件日志）。"""

from __future__ import annotations

import logging
from logging.handlers import RotatingFileHandler
from pathlib import Path
import sys
from typing import Optional, TextIO, Union

ROOT_LOGGER_NAME = "onmyoji"
DEFAULT_LOG_DIR = Path.cwd() / "logs"
DEFAULT_LOG_FILE = DEFAULT_LOG_DIR / "onmyoji.log"
DEFAULT_FORMAT = "%(asctime)s | %(levelname)-8s | %(name)s | %(message)s"
DEFAULT_DATE_FORMAT = "%Y-%m-%d %H:%M:%S"

_LEVEL_COLORS: dict[int, str] = {
    logging.DEBUG: "\033[36m",     # Cyan
    logging.INFO: "\033[32m",      # Green
    logging.WARNING: "\033[33m",   # Yellow
    logging.ERROR: "\033[31m",     # Red
    logging.CRITICAL: "\033[1;31m",  # Bold Red
}
_RESET = "\033[0m"


class ColorFormatter(logging.Formatter):
    """控制台彩色日志格式化器（仅在启用颜色时包裹 ANSI 转义码）。"""

    def __init__(
        self,
        fmt: str = DEFAULT_FORMAT,
        datefmt: str = DEFAULT_DATE_FORMAT,
        *,
        use_color: bool = True,
    ) -> None:
        super().__init__(fmt=fmt, datefmt=datefmt)
        self.use_color = use_color

    def format(self, record: logging.LogRecord) -> str:
        formatted = super().format(record)
        if not self.use_color:
            return formatted
        color = _LEVEL_COLORS.get(record.levelno, "")
        if not color:
            return formatted
        return f"{color}{formatted}{_RESET}"


def _resolve_level(level: Union[int, str]) -> int:
    if isinstance(level, int):
        return level
    resolved = logging.getLevelName(level.upper())
    if isinstance(resolved, int):
        return resolved
    raise ValueError(f"Unsupported log level: {level!r}")


def get_logger(name: Optional[str] = None) -> logging.Logger:
    """获取归属于 onmyoji 命名空间的 logger。"""
    root = logging.getLogger(ROOT_LOGGER_NAME)
    if not root.handlers:
        root.addHandler(logging.NullHandler())

    if not name or name == ROOT_LOGGER_NAME:
        return root
    if name.startswith(f"{ROOT_LOGGER_NAME}."):
        return logging.getLogger(name)
    return logging.getLogger(f"{ROOT_LOGGER_NAME}.{name}")


def setup_logging(
    level: Union[int, str] = logging.INFO,
    *,
    log_file: Optional[Union[str, Path]] = DEFAULT_LOG_FILE,
    console: bool = True,
    stream: Optional[TextIO] = None,
    color: Optional[bool] = None,
    max_bytes: int = 5 * 1024 * 1024,
    backup_count: int = 5,
    force: bool = False,
) -> logging.Logger:
    """初始化项目统一日志处理器（默认同时输出到彩色控制台与轮转日志文件）。"""
    root = logging.getLogger(ROOT_LOGGER_NAME)
    numeric_level = _resolve_level(level)

    # 已配置过真实 handler 且未要求 force 时，仅更新日志级别避免重复输出
    has_real_handlers = any(
        not isinstance(h, logging.NullHandler) for h in root.handlers
    )
    if has_real_handlers and not force:
        root.setLevel(numeric_level)
        for handler in root.handlers:
            handler.setLevel(numeric_level)
        return root

    for handler in list(root.handlers):
        root.removeHandler(handler)
        try:
            handler.close()
        except Exception:
            pass

    root.setLevel(numeric_level)
    root.propagate = False

    if console:
        target_stream = stream if stream is not None else sys.stdout
        use_color = (
            bool(getattr(target_stream, "isatty", lambda: False)())
            if color is None
            else color
        )
        console_handler = logging.StreamHandler(target_stream)
        console_handler.setLevel(numeric_level)
        console_handler.setFormatter(ColorFormatter(use_color=use_color))
        root.addHandler(console_handler)

    if log_file is not None:
        log_path = Path(log_file)
        log_path.parent.mkdir(parents=True, exist_ok=True)
        file_handler = RotatingFileHandler(
            log_path,
            maxBytes=max_bytes,
            backupCount=backup_count,
            encoding="utf-8",
        )
        file_handler.setLevel(numeric_level)
        file_handler.setFormatter(
            logging.Formatter(fmt=DEFAULT_FORMAT, datefmt=DEFAULT_DATE_FORMAT)
        )
        root.addHandler(file_handler)

    if not root.handlers:
        root.addHandler(logging.NullHandler())

    return root
