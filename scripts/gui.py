"""启动阴阳师跨平台极简 Web GUI 与手机远程遥控服务。

用法：
    # 本机桌面模式（仅监听 127.0.0.1，自动打开浏览器；网页内也可随时一键开启 Cloudflare 公网隧道）
    .venv/bin/python scripts/gui.py

    # 开启手机远程遥控（自动建立 Cloudflare 公网隧道 + 局域网访问，强制令牌鉴权）
    .venv/bin/python scripts/gui.py --remote

    # 仅开启局域网遥控（不启动 Cloudflare 公网隧道）
    .venv/bin/python scripts/gui.py --remote --no-tunnel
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

from onmyoji.gui_server import (
    GuiBackendService,
    build_pairing_payload,
    create_gui_server,
)
from onmyoji.logger import DEFAULT_LOG_FILE, setup_logging


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="阴阳师跨平台极简 GUI 与手机远程遥控")
    parser.add_argument(
        "--remote",
        action="store_true",
        help="开启手机远程遥控（自动建立 Cloudflare 公网隧道并允许局域网访问，强制令牌鉴权）",
    )
    parser.add_argument(
        "--no-tunnel",
        action="store_true",
        help="与 --remote 同用时跳过 Cloudflare 公网隧道，仅开启局域网访问",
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
        help="自定义远程访问令牌（留空则读取或自动生成持久化令牌）",
    )
    parser.add_argument(
        "--no-open",
        action="store_true",
        help="启动后不自动打开系统浏览器",
    )
    return parser.parse_args()


def main() -> None:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass
    args = parse_args()
    setup_logging(log_file=DEFAULT_LOG_FILE)
    host = args.host or ("0.0.0.0" if args.remote else "127.0.0.1")

    service = GuiBackendService()
    server, local_url, _remote_urls, token = create_gui_server(
        service,
        host=host,
        port=args.port,
        token=args.token,
    )

    if args.remote and not args.no_tunnel:
        print("\n正在建立 Cloudflare 公网隧道，请稍候...")
        server.tunnel_manager.start(server.server_address[1], wait_seconds=15.0)

    tunnel_status = server.tunnel_manager.status_dict(token=token)
    pairing = build_pairing_payload(
        port=server.server_address[1],
        token=token,
        remote_enabled=server.remote_enabled,
        tunnel=tunnel_status,
    )

    print("\n◈ Onmyoji Script 已启动")
    print(f"  本机访问：{local_url}")
    if pairing["remote_endpoints"]:
        print(f"  固定令牌：{token}（已持久化，可在网页端或 TUI 一键重置）")
        print("  手机遥控（支持添加到主屏幕 PWA）：")
        for ep in pairing["remote_endpoints"]:
            print(f"    [{ep['label']}] {ep['url']}")
    elif args.remote:
        print(f"  固定令牌：{token}")
    else:
        print("  提示：如需外出手机遥控，可加 --remote 启动，或在网页左下角点击「手机远程遥控」一键开启")

    if args.remote and not args.no_tunnel and not tunnel_status.get("running"):
        err = tunnel_status.get("error") or "隧道尚未就绪（仍在后台连接或网络受限）"
        print(f"  Cloudflare 隧道提示：{err}")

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
