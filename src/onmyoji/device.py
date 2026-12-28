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


def ensure_adb_executable() -> Optional[str]:
    """确保 adbutils 能找到 adb 可执行文件（兼容精简 PATH 环境）。"""
    env_path = os.environ.get("ADBUTILS_ADB_PATH", "").strip()
    if env_path and Path(env_path).is_file():
        return env_path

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
) -> adbutils.AdbDevice:
    """获取可用 ADB 设备；若当前未连接，则自动探测并连接 MuMu 模拟器。"""
    ensure_adb_executable()
    client = adb_client if adb_client is not None else adbutils.adb

    target_serial = (serial or os.environ.get("ONMYOJI_ADB_ADDR") or "").strip() or None
    devices = _list_devices_safe(client)

    # 1) 已有在线设备时直接复用
    if target_serial is not None:
        if any(
            d.serial == target_serial and getattr(d, "state", None) == "device"
            for d in devices
        ):
            return client.device(serial=target_serial)
    else:
        existing = _find_online_serial(devices)
        if existing is not None:
            return client.device(serial=existing)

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
    ports_tuple = tuple(candidate_ports)
    if target_serial is not None:
        candidate_addrs = [target_serial]
    else:
        candidate_addrs = discover_mumu_addresses(
            host=host,
            ports=ports_tuple,
            probe_fn=probe_fn,
        )

    # 4) 依次尝试 adb connect 并确认设备进入 online (state == "device")
    last_error: Optional[str] = None
    for addr in candidate_addrs:
        logger.info("未检测到已连接设备，尝试自动连接 MuMu ADB: %s", addr)
        try:
            reply = client.connect(addr, timeout=connect_timeout)
            logger.debug("adb connect %s -> %s", addr, reply)
        except Exception as exc:
            last_error = f"{addr}: {exc}"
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
            return client.device(serial=online_serial)
        last_error = f"{addr}: 连接后设备未进入在线状态"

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


_MUMU_TOOL_PATHS: tuple[str, ...] = (
    "/Applications/MuMuPlayer.app/Contents/MacOS/mumutool",
    "/Applications/MuMuPlayer.app/Contents/MacOS/MuMuEmulator.app/Contents/MacOS/mumutool",
    "/Applications/MuMu模拟器.app/Contents/MacOS/mumutool",
)
_MUMU_MAC_APP_NAMES: tuple[str, ...] = (
    "MuMuPlayer",
    "MuMuEmulator",
    "MuMuAndroidDevice",
    "MuMu模拟器",
)
_ADB_SHELL_ERROR_MARKERS: tuple[str, ...] = (
    "permission denied",
    "not permitted",
    "not found",
    "inaccessible",
    "error",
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
    for cmd in (
        "dumpsys window windows | grep -E 'mCurrentFocus|mFocusedApp'",
        "dumpsys activity activities | grep -E 'topResumedActivity|mResumedActivity'",
    ):
        try:
            out = str(device.shell(cmd) or "")
        except Exception:
            out = ""
        fg = _parse_foreground_package(out)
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


