from __future__ import annotations

import io
import logging
from pathlib import Path
import re

from onmyoji.logger import ROOT_LOGGER_NAME, get_logger, setup_logging


def test_get_logger_normalizes_namespace() -> None:
    assert get_logger().name == ROOT_LOGGER_NAME
    assert get_logger("onmyoji").name == ROOT_LOGGER_NAME
    assert get_logger("onmyoji.bot").name == "onmyoji.bot"
    assert get_logger("scripts.demo").name == "onmyoji.scripts.demo"


def test_setup_logging_writes_to_stream_and_file(tmp_path: Path) -> None:
    buf = io.StringIO()
    log_file = tmp_path / "run.log"

    setup_logging(
        level="DEBUG",
        log_file=log_file,
        console=True,
        stream=buf,
        color=False,
        force=True,
    )
    logger = get_logger("onmyoji.test_case")
    logger.debug("debug-msg")
    logger.info("info-msg")
    logger.warning("warn-msg")

    console_out = buf.getvalue()
    file_out = log_file.read_text(encoding="utf-8")
    for text in (console_out, file_out):
        assert "debug-msg" in text
        assert "info-msg" in text
        assert "warn-msg" in text
        assert "onmyoji.test_case" in text


def test_setup_logging_level_filtering_and_no_ansi_in_file(tmp_path: Path) -> None:
    buf = io.StringIO()
    log_file = tmp_path / "colored.log"

    setup_logging(
        level=logging.WARNING,
        log_file=log_file,
        console=True,
        stream=buf,
        color=True,
        force=True,
    )
    logger = get_logger("onmyoji.filter_test")
    logger.info("hidden-info")
    logger.warning("visible-warn")

    assert "hidden-info" not in buf.getvalue()
    assert "visible-warn" in buf.getvalue()
    assert "\033[" in buf.getvalue()

    file_text = log_file.read_text(encoding="utf-8")
    assert "hidden-info" not in file_text
    assert "visible-warn" in file_text
    assert "\033[" not in file_text


def test_no_raw_print_in_package_or_runtime_scripts() -> None:
    """确保核心包与运行脚本中所有消息均走统一日志系统而非裸 print。"""
    root = Path(__file__).resolve().parents[1]
    targets = list((root / "src" / "onmyoji").rglob("*.py")) + [
        root / "scripts" / "demo_daily_routine.py",
        root / "scripts" / "snap.py",
    ]
    print_pattern = re.compile(r"(?<!\.)\bprint\s*\(")
    offenders: list[str] = []
    for path in targets:
        content = path.read_text(encoding="utf-8")
        if print_pattern.search(content):
            offenders.append(str(path.relative_to(root)))
    assert offenders == []
