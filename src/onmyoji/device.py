from __future__ import annotations

import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import time
from typing import Any, Callable, Iterable, Optional

import adbutils

from onmyoji.logger import get_logger

logger = get_logger(__name__)

# MuMu 模拟器常见本地 ADB 端口（按优先级排序）：
# - 16384, 16416, 16448, 16480: MuMu 12 / MuMu Pro（macOS & Windows）多开端口 (16384 + 32*n)
# - 7555: MuMu 6 / 旧版 macOS MuMu
# - 5555: 通用模拟器 / MuMu 备用端口
DEFAULT_MUMU_PORTS: tuple[int, ...] = (16384, 16416, 16448, 16480, 7555, 5555)

_COMMON_ADB_PATHS: tuple[str, ...] = (
    "/opt/homebrew/bin/adb",
    "/usr/local/bin/adb",
    "/Applications/MuMuPlayer.app/Contents/MacOS/tools/adb",
    "/Applications/MuMuPlayer.app/Contents/MacOS/MuMuEmulator.app/Contents/MacOS/tools/adb",
)

_MUMU_TOOL_PATHS: tuple[str, ...] = (
    "/Applications/MuMuPlayer.app/Contents/MacOS/mumutool",
    "/Applications/MuMuPlayer.app/Contents/MacOS/MuMuEmulator.app/Contents/MacOS/mumutool",
    "/Applications/MuMuPlayer Pro.app/Contents/MacOS/mumutool",
    "/Applications/MuMuPlayerPro.app/Contents/MacOS/mumutool",
    "/Applications/MuMu模拟器.app/Contents/MacOS/mumutool",
    "/Applications/MuMu安卓设备.app/Contents/MacOS/mumutool",
)
_MUMU_MAC_APP_PATHS: tuple[str, ...] = (
    "/Applications/MuMuPlayer.app",
    "/Applications/MuMuPlayer Pro.app",
    "/Applications/MuMuPlayerPro.app",
    "/Applications/MuMu模拟器.app",
    "/Applications/MuMu安卓设备.app",
)
_MUMU_MAC_APP_NAMES: tuple[str, ...] = (
    "MuMuPlayer",
    "MuMuPlayer Pro",
    "MuMuEmulator",
    "MuMuAndroidDevice",
    "MuMu模拟器",
    "MuMu安卓设备",
)
_MUMU_MAC_LAUNCH_APP_NAMES: tuple[str, ...] = (
    "MuMuPlayer",
    "MuMuPlayer Pro",
    "MuMuPlayerPro",
    "MuMu模拟器",
    "MuMu安卓设备",
)


def _discover_macos_mumu_apps(
    search_dirs: Iterable[Path] = (Path("/Applications"), Path.home() / "Applications"),
) -> list[str]:
    """扫描 macOS 应用目录，动态发现所有名称包含 MuMu 的 .app 路径。"""
    found: list[str] = []
    seen: set[str] = set()
    for base in search_dirs:
        try:
            entries = sorted(base.iterdir(), key=lambda p: p.name.lower())
        except OSError:
            continue
        for entry in entries:
            name_low = entry.name.lower()
            if name_low.endswith(".app") and "mumu" in name_low:
                path_str = str(entry)
                if path_str not in seen:
                    seen.add(path_str)
                    found.append(path_str)
    return found
_ADB_SHELL_ERROR_MARKERS: tuple[str, ...] = (
    "permission denied",
    "not permitted",
    "not found",
    "inaccessible",
    "error",
)


_WINDOWS_MUMU_SUBDIRS: tuple[str, ...] = (
    r"Netease\MuMuPlayer-12.0",
    r"Netease\MuMu Player 12",
    r"Netease\MuMuPlayerGlobal-12.0",
    r"Netease\MuMuPlayer",
)


def _windows_mumu_base_dirs() -> list[str]:
    """构造 Windows 上 MuMu 模拟器的常见安装根目录候选列表。"""
    roots: list[str] = []
    for env_key in ("ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA"):
        val = os.environ.get(env_key, "").strip().rstrip("\\/")
        if val:
            roots.append(val)
    for drive in ("C", "D", "E", "F"):
        roots.append(f"{drive}:\\Program Files")
        roots.append(f"{drive}:\\Program Files (x86)")
        roots.append(f"{drive}:")

    dirs: list[str] = []
    seen: set[str] = set()
    for root in roots:
        for sub in _WINDOWS_MUMU_SUBDIRS:
            candidate = f"{root}\\{sub}"
            key = candidate.lower()
            if key not in seen:
                seen.add(key)
                dirs.append(candidate)
    return dirs


def ensure_adb_executable(*, platform: Optional[str] = None) -> Optional[str]:
    """确保 adbutils 能找到 adb 可执行文件（兼容精简 PATH 环境与 Windows/macOS）。"""
    env_path = os.environ.get("ADBUTILS_ADB_PATH", "").strip()
    if env_path and Path(env_path).is_file():
        return env_path

    plat = sys.platform if platform is None else platform
    if plat == "win32":
        for name in ("adb.exe", "adb"):
            which_adb = shutil.which(name)
            if which_adb:
                return which_adb

        win_candidates: list[str] = []
        for base in _windows_mumu_base_dirs():
            win_candidates.append(f"{base}\\shell\\adb.exe")
            win_candidates.append(f"{base}\\nx_main\\adb.exe")
        local_app_data = os.environ.get("LOCALAPPDATA", "").strip().rstrip("\\/")
        if local_app_data:
            win_candidates.append(f"{local_app_data}\\Android\\Sdk\\platform-tools\\adb.exe")
        try:
            bundled = Path(adbutils.__file__).resolve().parent / "binaries" / "adb.exe"
            win_candidates.append(str(bundled))
        except Exception:
            pass

        for path in win_candidates:
            try:
                if Path(path).is_file():
                    os.environ["ADBUTILS_ADB_PATH"] = path
                    logger.debug("自动定位 Windows adb 可执行文件: %s", path)
                    return path
            except OSError:
                continue
        return None

    which_adb = shutil.which("adb")
    if which_adb:
        return which_adb

    candidates = [
        *_COMMON_ADB_PATHS,
        str(Path.home() / "Library" / "Android" / "sdk" / "platform-tools" / "adb"),
    ]
    for path in candidates:
        if Path(path).is_file():
            os.environ["ADBUTILS_ADB_PATH"] = path
            logger.debug("自动定位 adb 可执行文件: %s", path)
            return path
    return None


def probe_tcp_port(host: str, port: int, timeout: float = 0.15) -> bool:
    """快速探测本地 TCP 端口是否正在监听，避免对未启动端口阻塞等待 adb connect。"""
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def discover_mumu_addresses(
    *,
    host: str = "127.0.0.1",
    ports: Iterable[int] = DEFAULT_MUMU_PORTS,
    probe_fn: Callable[[str, int, float], bool] = probe_tcp_port,
    probe_timeout: float = 0.15,
) -> list[str]:
    """按优先级探测本机正在监听的 MuMu / 模拟器 ADB 地址列表。"""
    found: list[str] = []
    seen: set[int] = set()
    for port in ports:
        if port in seen:
            continue
        seen.add(port)
        if probe_fn(host, port, probe_timeout):
            found.append(f"{host}:{port}")
    return found


def _list_devices_safe(adb_client: Any) -> list[Any]:
    return list(adb_client.list())


def _find_online_serial(
    devices: Iterable[Any], preferred_serial: Optional[str] = None
) -> Optional[str]:
    online = [d.serial for d in devices if getattr(d, "state", None) == "device"]
    if not online:
        return None
    if preferred_serial and preferred_serial in online:
        return preferred_serial
    return online[0]


def _wait_device_online(
    adb_client: Any,
    preferred_serial: str,
    *,
    timeout: float,
    poll_interval: float,
    sleep_fn: Callable[[float], None],
    time_fn: Callable[[], float],
) -> Optional[str]:
    deadline = time_fn() + max(0.0, timeout)
    while True:
        serial = _find_online_serial(_list_devices_safe(adb_client), preferred_serial)
        if serial is not None:
            return serial
        if time_fn() >= deadline:
            return None
        sleep_fn(poll_interval)


def find_mumu_tool(
    *,
    platform: Optional[str] = None,
    exists_fn: Callable[[str], bool] = lambda p: Path(p).is_file(),
    which_fn: Callable[[str], Optional[str]] = shutil.which,
    discover_apps_fn: Callable[[], list[str]] = _discover_macos_mumu_apps,
) -> Optional[str]:
    """定位 MuMu 模拟器命令行工具（macOS: mumutool / Windows: MuMuManager.exe）。"""
    env_tool = os.environ.get("ONMYOJI_MUMU_TOOL", "").strip()
    if env_tool and exists_fn(env_tool):
        return env_tool

    plat = sys.platform if platform is None else platform
    if plat == "darwin":
        found = which_fn("mumutool")
        if found:
            return found
        candidates: list[str] = list(_MUMU_TOOL_PATHS)
        for app_path in discover_apps_fn():
            candidates.append(f"{app_path}/Contents/MacOS/mumutool")
            candidates.append(
                f"{app_path}/Contents/MacOS/MuMuEmulator.app/Contents/MacOS/mumutool"
            )
        seen: set[str] = set()
        for path in candidates:
            if path in seen:
                continue
            seen.add(path)
            try:
                if exists_fn(path):
                    return path
            except OSError:
                continue
        return None

    if plat == "win32":
        for name in ("MuMuManager", "MuMuManager.exe"):
            found = which_fn(name)
            if found:
                return found
        win_candidates: list[str] = []
        for base in _windows_mumu_base_dirs():
            win_candidates.append(f"{base}\\shell\\MuMuManager.exe")
            win_candidates.append(f"{base}\\nx_main\\MuMuManager.exe")
        for path in win_candidates:
            try:
                if exists_fn(path):
                    return path
            except OSError:
                continue
    return None


def _parse_mumu_default_index(info_output: str) -> str:
    """从 `mumutool info all` 输出中解析首个可用实例索引，失败时回退到 '0'。"""
    import json
    import re

    text = (info_output or "").strip()
    if not text:
        return "0"
    try:
        parsed = json.loads(text)
        if isinstance(parsed, dict):
            if "index" in parsed:
                return str(parsed["index"])
            for key in parsed.keys():
                if str(key).isdigit():
                    return str(key)
        elif isinstance(parsed, list):
            for item in parsed:
                if isinstance(item, dict) and "index" in item:
                    return str(item["index"])
    except Exception:
        pass

    match = re.search(r'"index"\s*:\s*"?(\d+)"?', text)
    if match:
        return match.group(1)
    match = re.search(r"^\s*(\d+)\s*[:|\t ]", text, flags=re.MULTILINE)
    if match:
        return match.group(1)
    return "0"


def start_emulator(
    *,
    instance_index: Optional[str] = None,
    run_cmd: Callable[..., Any] = subprocess.run,
    platform: Optional[str] = None,
    find_tool_fn: Optional[Callable[..., Optional[str]]] = None,
    exists_fn: Callable[[str], bool] = lambda p: Path(p).exists(),
    discover_apps_fn: Callable[[], list[str]] = _discover_macos_mumu_apps,
) -> bool:
    """自动启动 MuMu 模拟器及安卓实例（模拟器未开时自动打开，已开但安卓未启动时直接启动安卓）。"""
    plat = sys.platform if platform is None else platform
    explicit_index = (
        (instance_index or "").strip()
        or os.environ.get("ONMYOJI_MUMU_INDEX", "").strip()
        or None
    )
    tool_finder = find_tool_fn if find_tool_fn is not None else find_mumu_tool
    tool = tool_finder(platform=plat)

    launched = False
    if plat == "darwin":
        if tool:
            target_idx = explicit_index
            if target_idx is None:
                try:
                    info_res = run_cmd(
                        [tool, "info", "all"],
                        capture_output=True,
                        text=True,
                        timeout=4.0,
                        check=False,
                    )
                    target_idx = _parse_mumu_default_index(
                        getattr(info_res, "stdout", "") or ""
                    )
                except Exception as exc:
                    logger.debug("查询 mumutool 实例列表失败，回退默认索引 0: %s", exc)
                    target_idx = "0"

            for arg in (target_idx, "all") if target_idx != "all" else ("all",):
                try:
                    res = run_cmd(
                        [tool, "open", arg],
                        capture_output=True,
                        text=True,
                        timeout=10.0,
                        check=False,
                    )
                    if getattr(res, "returncode", 1) == 0:
                        logger.info("已通过 mumutool 启动 MuMu 安卓实例: %s", arg)
                        launched = True
                        break
                    logger.debug(
                        "mumutool open %s 返回码 %s: %s",
                        arg,
                        getattr(res, "returncode", None),
                        getattr(res, "stderr", "") or getattr(res, "stdout", ""),
                    )
                except Exception as exc:
                    logger.debug("调用 mumutool open %s 失败: %s", arg, exc)

        if not launched:
            # 兜底：通过 macOS `open` 拉起 MuMu 模拟器应用（含动态扫描结果）
            candidate_apps: list[str] = []
            seen_apps: set[str] = set()
            for app_path in (*_MUMU_MAC_APP_PATHS, *discover_apps_fn()):
                if app_path not in seen_apps:
                    seen_apps.add(app_path)
                    candidate_apps.append(app_path)
            for app_path in candidate_apps:
                try:
                    has_app = exists_fn(app_path)
                except OSError:
                    has_app = False
                if has_app:
                    try:
                        res = run_cmd(
                            ["open", app_path],
                            capture_output=True,
                            text=True,
                            timeout=6.0,
                            check=False,
                        )
                        if getattr(res, "returncode", 1) == 0:
                            logger.info("已通过 open 启动模拟器应用: %s", app_path)
                            launched = True
                            break
                    except Exception as exc:
                        logger.debug("open %s 失败: %s", app_path, exc)

        if not launched:
            for app_name in _MUMU_MAC_LAUNCH_APP_NAMES:
                try:
                    res = run_cmd(
                        ["open", "-a", app_name],
                        capture_output=True,
                        text=True,
                        timeout=6.0,
                        check=False,
                    )
                    if getattr(res, "returncode", 1) == 0:
                        logger.info("已通过 open -a 启动模拟器应用: %s", app_name)
                        launched = True
                        break
                except Exception as exc:
                    logger.debug("open -a %s 失败: %s", app_name, exc)

    elif plat == "win32":
        win_kwargs: dict[str, Any] = {}
        if sys.platform == "win32":
            no_window = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            if no_window:
                win_kwargs["creationflags"] = no_window
        if tool:
            target_idx = explicit_index or "0"
            try:
                res = run_cmd(
                    [tool, "control", "-v", target_idx, "launch"],
                    capture_output=True,
                    text=True,
                    timeout=10.0,
                    check=False,
                    **win_kwargs,
                )
                if getattr(res, "returncode", 1) == 0:
                    logger.info("已通过 MuMuManager 启动安卓实例: %s", target_idx)
                    launched = True
            except Exception as exc:
                logger.debug("调用 MuMuManager 启动失败: %s", exc)

        if not launched:
            for base in _windows_mumu_base_dirs():
                for rel_exe in (r"shell\MuMuPlayer.exe", r"nx_main\MuMuNxMain.exe"):
                    exe_path = f"{base}\\{rel_exe}"
                    try:
                        has_exe = exists_fn(exe_path)
                    except OSError:
                        has_exe = False
                    if has_exe:
                        try:
                            subprocess.Popen(
                                [exe_path],
                                stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL,
                                **win_kwargs,
                            )
                            logger.info("已直接拉起 Windows MuMu 模拟器: %s", exe_path)
                            launched = True
                            break
                        except Exception as exc:
                            logger.debug("启动 %s 失败: %s", exe_path, exc)
                if launched:
                    break

    if not launched:
        logger.warning(
            "未能自动启动 MuMu 模拟器：未找到可用的 mumutool 或模拟器应用"
            "（若当前在受限沙盒环境运行，请改在系统终端启动；或设置 ONMYOJI_MUMU_TOOL）"
        )
    return launched


def wait_android_boot_completed(
    device: Any,
    *,
    timeout: float = 60.0,
    poll_interval: float = 1.0,
    sleep_fn: Callable[[float], None] = time.sleep,
    time_fn: Callable[[], float] = time.monotonic,
) -> bool:
    """等待模拟器内安卓系统完全启动（sys.boot_completed == 1 且开机动画结束）。"""
    if device is None:
        return False
    deadline = time_fn() + max(0.0, timeout)
    while True:
        try:
            boot_done = str(device.shell("getprop sys.boot_completed") or "").strip()
        except Exception:
            boot_done = ""
        if boot_done == "1":
            try:
                bootanim = str(device.shell("getprop init.svc.bootanim") or "").strip()
            except Exception:
                bootanim = ""
            if bootanim != "running":
                logger.info("安卓系统已启动完成")
                return True
        if time_fn() >= deadline:
            logger.warning("等待安卓系统启动完成超时（%.0fs），继续尝试后续步骤", timeout)
            return False
        sleep_fn(poll_interval)


_POPUP_ACCESSIBILITY_WARNED = False

_MUMU_MACOS_POPUP_APPLESCRIPT = r'''
tell application "System Events"
    repeat with proc in (every application process whose background only is false)
        try
            set pname to name of proc
            if pname contains "MuMu" or pname contains "mumu" or pname contains "MUMU" then
                repeat with win in windows of proc
                    try
                        repeat with elem in entire contents of win
                            try
                                if class of elem is button then
                                    set btitle to ""
                                    try
                                        set btitle to (title of elem) as text
                                    end try
                                    if btitle is "" then
                                        try
                                            set btitle to (name of elem) as text
                                        end try
                                    end if
                                    if btitle is "" then
                                        try
                                            set btitle to (description of elem) as text
                                        end try
                                    end if
                                    if (btitle contains "知道了" or btitle contains "继续") and (btitle does not contain "退出") then
                                        click elem
                                        return "CLICKED:" & btitle
                                    end if
                                end if
                            end try
                        end repeat
                    end try
                end repeat
            end if
        end try
    end repeat
end tell
return "NONE"
'''


def dismiss_mumu_startup_popup(
    *,
    run_cmd: Callable[..., Any] = subprocess.run,
    platform: Optional[str] = None,
) -> bool:
    """在 macOS 上自动检测并点击 MuMu 启动时的提示弹窗（「知道了，继续」）；若未弹出则静默返回 False。"""
    global _POPUP_ACCESSIBILITY_WARNED
    plat = sys.platform if platform is None else platform
    if plat != "darwin":
        return False
    try:
        res = run_cmd(
            ["osascript", "-e", _MUMU_MACOS_POPUP_APPLESCRIPT],
            capture_output=True,
            text=True,
            timeout=2.5,
            check=False,
        )
    except Exception as exc:
        logger.debug("检测 MuMu 启动弹窗失败: %s", exc)
        return False

    stdout = (getattr(res, "stdout", "") or "").strip()
    stderr = (getattr(res, "stderr", "") or "").strip()
    if getattr(res, "returncode", 1) == 0 and stdout.startswith("CLICKED:"):
        btn_label = stdout.split(":", 1)[1].strip() or "知道了，继续"
        logger.info("检测到 MuMu 启动提示弹窗，已自动点击「%s」", btn_label)
        return True

    if stderr and (
        "not allowed assistive access" in stderr.lower()
        or "assistive" in stderr.lower()
        or "1002" in stderr
    ):
        if not _POPUP_ACCESSIBILITY_WARNED:
            _POPUP_ACCESSIBILITY_WARNED = True
            logger.warning(
                "无法自动检测/点击 MuMu 启动弹窗（缺少 macOS 辅助功能权限）；"
                "若屏幕上出现「知道了，继续」弹窗请手动点击，或在「系统设置 -> 隐私与安全性 -> 辅助功能」中授权当前终端"
            )
    return False


def connect_adb_device(
    *,
    adb_client: Any = None,
    serial: Optional[str] = None,
    host: str = "127.0.0.1",
    candidate_ports: Iterable[int] = DEFAULT_MUMU_PORTS,
    connect_timeout: float = 3.0,
    ready_timeout: float = 2.0,
    poll_interval: float = 0.15,
    probe_fn: Callable[[str, int, float], bool] = probe_tcp_port,
    sleep_fn: Callable[[float], None] = time.sleep,
    time_fn: Callable[[], float] = time.monotonic,
    auto_launch_emulator: bool = False,
    emulator_launch_timeout: float = 90.0,
    android_boot_timeout: float = 60.0,
    start_emulator_fn: Optional[Callable[[], bool]] = None,
    dismiss_popup_fn: Optional[Callable[[], bool]] = None,
) -> adbutils.AdbDevice:
    """获取可用 ADB 设备；若当前未连接，则自动探测并连接 MuMu 模拟器（可选自动拉起模拟器与安卓）。"""
    ensure_adb_executable()
    client = adb_client if adb_client is not None else adbutils.adb

    target_serial = (serial or os.environ.get("ONMYOJI_ADB_ADDR") or "").strip() or None
    ports_tuple = tuple(candidate_ports)

    def _try_connect_once() -> tuple[Optional[adbutils.AdbDevice], Optional[str]]:
        devices = _list_devices_safe(client)

        # 1) 已有在线设备时直接复用
        if target_serial is not None:
            if any(
                d.serial == target_serial and getattr(d, "state", None) == "device"
                for d in devices
            ):
                return client.device(serial=target_serial), None
        else:
            existing = _find_online_serial(devices)
            if existing is not None:
                return client.device(serial=existing), None

        # 2) 清理残留的 offline 本地连接（如重启 MuMu 后遗留的僵尸连接）
        for dev in devices:
            dev_serial = getattr(dev, "serial", "")
            if getattr(dev, "state", None) == "offline" and (
                dev_serial == target_serial
                or dev_serial.startswith("127.0.0.1:")
                or dev_serial.startswith("localhost:")
            ):
                logger.info("清理离线 ADB 连接: %s", dev_serial)
                try:
                    client.disconnect(dev_serial, raise_error=False)
                except Exception as exc:
                    logger.debug("断开离线连接 %s 失败（可忽略）: %s", dev_serial, exc)

        # 3) 构造待自动连接的候选地址列表
        if target_serial is not None:
            candidate_addrs = [target_serial]
        else:
            candidate_addrs = discover_mumu_addresses(
                host=host,
                ports=ports_tuple,
                probe_fn=probe_fn,
            )

        # 4) 依次尝试 adb connect 并确认设备进入 online (state == "device")
        last_err: Optional[str] = None
        for addr in candidate_addrs:
            logger.info("未检测到已连接设备，尝试自动连接 MuMu ADB: %s", addr)
            try:
                reply = client.connect(addr, timeout=connect_timeout)
                logger.debug("adb connect %s -> %s", addr, reply)
            except Exception as exc:
                last_err = f"{addr}: {exc}"
                logger.warning("自动连接 ADB %s 失败: %s", addr, exc)
                continue

            online_serial = _wait_device_online(
                client,
                addr,
                timeout=ready_timeout,
                poll_interval=poll_interval,
                sleep_fn=sleep_fn,
                time_fn=time_fn,
            )
            if online_serial is not None:
                logger.info("已自动连接 ADB 设备: %s", online_serial)
                return client.device(serial=online_serial), None
            last_err = f"{addr}: 连接后设备未进入在线状态"
        return None, last_err

    device, last_error = _try_connect_once()
    if device is not None:
        return device

    # 5) 若启用自动启动模拟器，则拉起 MuMu 模拟器与安卓实例并等待 ADB 就绪与系统启动完成
    if auto_launch_emulator:
        launcher = start_emulator_fn if start_emulator_fn is not None else start_emulator
        logger.info("未检测到运行中的模拟器，正在自动启动 MuMu 模拟器与安卓...")
        launched = False
        try:
            launched = bool(launcher())
        except Exception as exc:
            logger.warning("自动启动 MuMu 模拟器失败: %s", exc)

        if launched:
            logger.info("已触发模拟器启动，正在等待安卓与 ADB 就绪...")
            start_ts = time_fn()
            deadline = start_ts + max(0.0, emulator_launch_timeout)
            retried_boot = False
            popup_dismissed = False
            last_popup_check = start_ts - 2.0
            # 仅在真实启动流程（或显式注入）时轮询检测 macOS 启动提示弹窗，未弹出时无副作用
            popup_checker = (
                dismiss_popup_fn
                if dismiss_popup_fn is not None
                else (dismiss_mumu_startup_popup if start_emulator_fn is None and sys.platform == "darwin" else None)
            )
            while time_fn() < deadline:
                sleep_fn(max(poll_interval, 1.0))
                now_ts = time_fn()
                if (
                    popup_checker is not None
                    and not popup_dismissed
                    and (now_ts - start_ts) <= 30.0
                    and (now_ts - last_popup_check) >= 2.0
                ):
                    last_popup_check = now_ts
                    try:
                        if popup_checker():
                            popup_dismissed = True
                    except Exception:
                        pass
                device, last_error = _try_connect_once()
                if device is not None:
                    logger.info("模拟器 ADB 已就绪，正在等待安卓系统启动完成...")
                    wait_android_boot_completed(
                        device,
                        timeout=android_boot_timeout,
                        poll_interval=1.0,
                        sleep_fn=sleep_fn,
                        time_fn=time_fn,
                    )
                    return device
                # 若仅拉起了模拟器外层窗口但安卓未自动起，约 10 秒后补发一次启动指令
                if not retried_boot and (time_fn() - start_ts) >= 10.0:
                    retried_boot = True
                    try:
                        launcher()
                    except Exception:
                        pass

    if target_serial is not None:
        detail = f"（{last_error}）" if last_error else ""
        raise RuntimeError(
            f"无法自动连接到指定 ADB 设备 {target_serial}{detail}，请确认模拟器已启动。"
        )

    ports_desc = ", ".join(str(p) for p in ports_tuple)
    detail = f"（最后错误: {last_error}）" if last_error else ""
    raise RuntimeError(
        f"未检测到已连接的 ADB 设备，也未发现正在运行的 MuMu 模拟器"
        f"（已探测端口: {ports_desc}）{detail}。请先启动 MuMu 模拟器后重试。"
    )


def _is_device_still_online(adb_client: Any, serial: str) -> bool:
    if not serial:
        return False
    try:
        return any(
            getattr(d, "serial", None) == serial
            and getattr(d, "state", None) == "device"
            for d in _list_devices_safe(adb_client)
        )
    except Exception:
        return False


def shutdown_emulator(
    device: Any = None,
    *,
    adb_client: Any = None,
    wait_seconds: float = 2.5,
    poll_interval: float = 0.25,
    sleep_fn: Callable[[float], None] = time.sleep,
    time_fn: Callable[[], float] = time.monotonic,
    run_cmd: Callable[..., Any] = subprocess.run,
    platform: Optional[str] = None,
) -> bool:
    """关闭安卓模拟器：先通过 ADB 优雅关机，必要时在 macOS 上通过 MuMu 工具或 AppleScript 优雅退出窗口。"""
    plat = sys.platform if platform is None else platform
    serial = str(getattr(device, "serial", "") or "")
    adb_sent = False

    # 1. 通过 ADB 触发模拟器内部 Android 系统关机
    if device is not None:
        for cmd in ("reboot -p", "svc power shutdown"):
            try:
                out = device.shell(cmd)
                out_str = str(out or "").strip()
                out_low = out_str.lower()
                if out_str and any(m in out_low for m in _ADB_SHELL_ERROR_MARKERS):
                    logger.debug("ADB 关机命令 `%s` 返回提示: %s", cmd, out_str)
                    continue
                logger.info("已向模拟器发送 ADB 关机命令: %s", cmd)
                adb_sent = True
                break
            except Exception as exc:
                # reboot -p 立即断连抛异常通常表示模拟器已开始关机
                logger.info("ADB 关机命令 `%s` 触发设备断开 (%s)", cmd, exc)
                adb_sent = True
                break

    # 2. 短暂等待 ADB 断开；若是原生 AVD (emulator-xxxx) 仍在线则尝试 `adb emu kill`
    if adb_sent and wait_seconds > 0:
        deadline = time_fn() + wait_seconds
        client = adb_client if adb_client is not None else adbutils.adb
        if serial:
            while time_fn() < deadline:
                if not _is_device_still_online(client, serial):
                    break
                sleep_fn(poll_interval)
        else:
            sleep_fn(min(wait_seconds, 1.5))

    if serial.startswith("emulator-"):
        client = adb_client if adb_client is not None else adbutils.adb
        if _is_device_still_online(client, serial):
            adb_bin = ensure_adb_executable() or "adb"
            try:
                run_cmd(
                    [adb_bin, "-s", serial, "emu", "kill"],
                    capture_output=True,
                    text=True,
                    timeout=5.0,
                    check=False,
                )
                adb_sent = True
                logger.info("已发送 AVD 关闭命令: %s -s %s emu kill", adb_bin, serial)
            except Exception as exc:
                logger.debug("执行 adb emu kill 失败: %s", exc)

    # 3. macOS 兜底：优雅退出仍在运行的 MuMu 外壳窗口（避免安卓已黑屏但外壳常驻）
    host_closed = False
    if plat == "darwin":
        for tool in _MUMU_TOOL_PATHS:
            try:
                has_tool = Path(tool).is_file()
            except OSError:
                has_tool = False
            if has_tool:
                try:
                    res = run_cmd(
                        [tool, "close", "all"],
                        capture_output=True,
                        text=True,
                        timeout=5.0,
                        check=False,
                    )
                    if getattr(res, "returncode", 1) == 0:
                        logger.info("已通过 mumutool 关闭模拟器实例")
                        host_closed = True
                        break
                except Exception as exc:
                    logger.debug("调用 mumutool 失败: %s", exc)

        for app_name in _MUMU_MAC_APP_NAMES:
            script = (
                f'if application "{app_name}" is running then '
                f'tell application "{app_name}" to quit'
            )
            try:
                res = run_cmd(
                    ["osascript", "-e", script],
                    capture_output=True,
                    text=True,
                    timeout=5.0,
                    check=False,
                )
                if getattr(res, "returncode", 1) == 0:
                    host_closed = True
            except Exception as exc:
                logger.debug("osascript 优雅退出 %s 失败: %s", app_name, exc)
    elif plat == "win32":
        win_tool = find_mumu_tool(platform="win32")
        if win_tool:
            win_kwargs: dict[str, Any] = {}
            if sys.platform == "win32":
                no_window = getattr(subprocess, "CREATE_NO_WINDOW", 0)
                if no_window:
                    win_kwargs["creationflags"] = no_window
            try:
                res = run_cmd(
                    [win_tool, "control", "-v", "all", "shutdown"],
                    capture_output=True,
                    text=True,
                    timeout=5.0,
                    check=False,
                    **win_kwargs,
                )
                if getattr(res, "returncode", 1) == 0:
                    logger.info("已通过 MuMuManager 关闭模拟器实例")
                    host_closed = True
            except Exception as exc:
                logger.debug("调用 MuMuManager 关闭失败: %s", exc)

    return adb_sent or host_closed


_ONMYOJI_PACKAGE_PREFIXES: tuple[str, ...] = (
    "com.netease.onmyoji",
)
_DEFAULT_ONMYOJI_PACKAGE = "com.netease.onmyoji"


def _parse_foreground_package(shell_output: str) -> Optional[str]:
    """从 `dumpsys window` / `dumpsys activity` 输出中解析前台包名。"""
    import re

    for pattern in (
        r"mCurrentFocus=Window\{[^}]*\s([A-Za-z0-9_.]+)/",
        r"mFocusedApp=AppWindowToken\{[^}]*\s([A-Za-z0-9_.]+)/",
        r"topResumedActivity=ActivityRecord\{[^}]*\s([A-Za-z0-9_.]+)/",
        r"mResumedActivity:\s*ActivityRecord\{[^}]*\s([A-Za-z0-9_.]+)/",
    ):
        match = re.search(pattern, shell_output)
        if match:
            pkg = match.group(1).strip()
            if pkg and "." in pkg:
                return pkg
    return None


def get_foreground_package(device: Any) -> Optional[str]:
    """探测当前安卓前台窗口所属应用包名。"""
    if device is None:
        return None
    for cmd in (
        "dumpsys window windows | grep -E 'mCurrentFocus|mFocusedApp'",
        "dumpsys activity activities | grep -E 'topResumedActivity|mResumedActivity'",
    ):
        try:
            out = str(device.shell(cmd) or "")
        except Exception:
            out = ""
        fg = _parse_foreground_package(out)
        if fg:
            return fg
    return None


def is_game_in_foreground(
    device: Any,
    *,
    package: Optional[str] = None,
) -> tuple[bool, Optional[str]]:
    """判断阴阳师是否已在前台运行，返回 `(是否在前台, 当前前台包名)`。"""
    if device is None:
        return False, None
    fg = get_foreground_package(device)
    if not fg:
        return False, None
    explicit = (
        (package or "").strip()
        or os.environ.get("ONMYOJI_GAME_PACKAGE", "").strip()
    )
    if explicit:
        return fg == explicit, fg
    return any(fg.startswith(p) for p in _ONMYOJI_PACKAGE_PREFIXES), fg


def detect_game_package(
    device: Any,
    *,
    preferred_package: Optional[str] = None,
) -> Optional[str]:
    """自动识别阴阳师游戏包名：环境变量/显式参数 > 前台运行包名 > 已安装官服/渠道服包名。"""
    explicit = (
        (preferred_package or "").strip()
        or os.environ.get("ONMYOJI_GAME_PACKAGE", "").strip()
    )
    if explicit:
        return explicit

    if device is None:
        return None

    # 1) 优先探测当前前台包名（若匹配阴阳师前缀则直接采用，避免误杀桌面/其他应用）
    fg = get_foreground_package(device)
    if fg and any(fg.startswith(p) for p in _ONMYOJI_PACKAGE_PREFIXES):
        logger.debug("从前台窗口识别到阴阳师包名: %s", fg)
        return fg

    # 2) 回退到已安装第三方包列表匹配 `com.netease.onmyoji*`
    try:
        pkg_out = str(device.shell("pm list packages -3") or "")
    except Exception:
        pkg_out = ""
    candidates: list[str] = []
    for line in pkg_out.splitlines():
        line = line.strip()
        if line.startswith("package:"):
            pkg = line[len("package:") :].strip()
            if any(pkg.startswith(p) for p in _ONMYOJI_PACKAGE_PREFIXES):
                candidates.append(pkg)
    if _DEFAULT_ONMYOJI_PACKAGE in candidates:
        return _DEFAULT_ONMYOJI_PACKAGE
    if candidates:
        candidates.sort(key=len)
        return candidates[0]
    return None


def stop_game_app(
    device: Any,
    *,
    package: Optional[str] = None,
) -> Optional[str]:
    """通过 ADB `am force-stop` 彻底关闭游戏进程，返回被关闭的包名（失败返回 None）。"""
    if device is None:
        return None
    pkg = detect_game_package(device, preferred_package=package)
    if not pkg:
        logger.warning("未能识别阴阳师游戏包名，跳过关闭游戏进程（可通过 ONMYOJI_GAME_PACKAGE 指定）")
        return None
    try:
        device.shell(f"am force-stop {pkg}")
        logger.info("已关闭游戏进程以彻底断线: %s", pkg)
        return pkg
    except Exception as exc:
        logger.warning("关闭游戏进程 %s 失败: %s", pkg, exc)
        return None


def launch_game_app(
    device: Any,
    *,
    package: Optional[str] = None,
) -> Optional[str]:
    """通过 ADB 拉起游戏主入口，返回启动的包名（失败返回 None）。"""
    if device is None:
        return None
    pkg = detect_game_package(device, preferred_package=package)
    if not pkg:
        logger.warning("未能识别阴阳师游戏包名，跳过拉起游戏（可通过 ONMYOJI_GAME_PACKAGE 指定）")
        return None
    try:
        out = str(
            device.shell(
                f"monkey -p {pkg} -c android.intent.category.LAUNCHER 1"
            )
            or ""
        )
        if "No activities found" in out:
            device.shell(
                f"am start -a android.intent.action.MAIN -c android.intent.category.LAUNCHER {pkg}"
            )
        logger.info("已自动拉起游戏进程: %s", pkg)
        return pkg
    except Exception as exc:
        logger.warning("拉起游戏进程 %s 失败: %s", pkg, exc)
        return None


def ensure_game_running(
    device: Any,
    *,
    package: Optional[str] = None,
    wait_timeout: float = 20.0,
    poll_interval: float = 0.8,
    sleep_fn: Callable[[float], None] = time.sleep,
    time_fn: Callable[[], float] = time.monotonic,
) -> tuple[bool, Optional[str]]:
    """确保阴阳师已在前台运行；若未在前台则自动启动并等待切至前台。

    返回 `(是否触发了自动启动, 游戏包名)`。
    """
    if device is None:
        return False, None

    in_fg, fg_pkg = is_game_in_foreground(device, package=package)
    if in_fg:
        logger.debug("阴阳师已在前台运行: %s", fg_pkg)
        return False, fg_pkg

    logger.info("未检测到阴阳师在前台，正在自动启动游戏...")
    launched_pkg = launch_game_app(device, package=package)
    if not launched_pkg:
        return False, None

    deadline = time_fn() + max(0.0, wait_timeout)
    while time_fn() < deadline:
        in_fg, _ = is_game_in_foreground(device, package=launched_pkg)
        if in_fg:
            logger.info("阴阳师已切换至前台: %s", launched_pkg)
            return True, launched_pkg
        sleep_fn(poll_interval)
    return True, launched_pkg
