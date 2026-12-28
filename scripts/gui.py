"""启动阴阳师跨平台极简 Web GUI 与手机远程遥控服务。

用法：
    # 本机桌面模式（仅监听 127.0.0.1，自动打开浏览器）
    .venv/bin/python scripts/gui.py

    # 开启局域网 / Tailscale 手机远程遥控（输出一次性配对链接与令牌）
    .venv/bin/python scripts/gui.py --remote
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
import webbrowser

_ROOT = Path(__file__).resolve().parents[1]
_SRC = _ROOT / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from onmyoji.gui_server import GuiBackendService, create_gui_server
from onmyoji.logger import DEFAULT_LOG_FILE, setup_logging


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="阴阳师跨平台极简 GUI 与手机远程遥控")
    parser.add_argument(
        "--remote",
        action="store_true",
        help="允许局域网 / Tailscale 手机远程遥控（监听 0.0.0.0，强制令牌鉴权）",
    )
    parser.add_argument(
        "--host",
        default=None,
        help="自定义监听地址（默认本地 127.0.0.1；指定 --remote 时为 0.0.0.0）",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=17890,
        help="监听端口（默认 17890）",
    )
    parser.add_argument(
        "--token",
        default=None,
        help="自定义远程访问令牌（留空则每次启动自动生成安全随机令牌）",
    )
    parser.add_argument(
        "--no-open",
        action="store_true",
        help="启动后不自动打开系统浏览器",
    )
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    setup_logging(log_file=DEFAULT_LOG_FILE)
    host = args.host or ("0.0.0.0" if args.remote else "127.0.0.1")

    from onmyoji.gui_server import build_pairing_payload

    service = GuiBackendService()
    server, local_url, remote_urls, token = create_gui_server(
        service,
        host=host,
        port=args.port,
        token=args.token,
    )
    pairing = build_pairing_payload(
        port=server.server_address[1],
        token=token,
        remote_enabled=server.remote_enabled,
    )

    print(f"\n◈ 阴阳师控制台已启动")
    print(f"  本机访问：{local_url}")
    if pairing["remote_endpoints"]:
        print(f"  固定令牌：{token}（已持久化，可在网页端或 TUI 一键重置）")
        print("  手机遥控（支持添加到主屏幕 PWA）：")
        for ep in pairing["remote_endpoints"]:
            print(f"    [{ep['label']}] {ep['url']}")
    elif args.remote:
        print(f"  固定令牌：{token}")
        print("  提示：未探测到 Tailscale 或局域网 IP，请检查 Wi-Fi / Tailscale 连接")
    else:
        print("  提示：如需手机远程遥控，请使用 --remote 参数启动")
    print("  按 Ctrl+C 退出服务\n")

    if not args.no_open:
        try:
            webbrowser.open(local_url)
        except Exception:
            pass

    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n正在安全停止服务...")
    finally:
        server.shutdown()
        server.server_close()
        service.close()


if __name__ == "__main__":
    main()
