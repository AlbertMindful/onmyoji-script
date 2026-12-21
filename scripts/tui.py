"""启动阴阳师自动化精简 TUI 控制台。

用法：
    .venv/bin/python scripts/tui.py
"""

from __future__ import annotations

from onmyoji.tui import run_tui


def main() -> None:
    run_tui()


if __name__ == "__main__":
    main()
