"""跨平台 Web GUI、Tauri 桌面端与手机远程遥控服务（零第三方 Web 依赖）。"""

from onmyoji.gui_server.http_server import create_gui_server, discover_remote_hosts
from onmyoji.gui_server.service import GuiBackendService
from onmyoji.gui_server.tui_remote import TuiRemoteBridge, TuiRemoteManager

__all__ = [
    "GuiBackendService",
    "TuiRemoteBridge",
    "TuiRemoteManager",
    "create_gui_server",
    "discover_remote_hosts",
]
