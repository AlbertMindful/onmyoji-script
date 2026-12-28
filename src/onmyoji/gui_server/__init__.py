"""跨平台极简 Web GUI 与手机远程遥控服务（零第三方 Web 依赖，Tauri 2 就绪）。"""

from onmyoji.gui_server.http_server import create_gui_server, discover_remote_hosts
from onmyoji.gui_server.service import GuiBackendService

__all__ = [
    "GuiBackendService",
    "create_gui_server",
    "discover_remote_hosts",
]
