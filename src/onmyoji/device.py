from __future__ import annotations

import os
from pathlib import Path
import shutil
import socket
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
