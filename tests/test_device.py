from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

import pytest

from onmyoji.device import (
    DEFAULT_MUMU_PORTS,
    connect_adb_device,
    discover_mumu_addresses,
)


@dataclass
class _FakeDeviceInfo:
    serial: str
    state: str = "device"


class _FakeAdbClient:
    def __init__(
        self,
        initial: Optional[list[_FakeDeviceInfo]] = None,
        *,
        fail_addrs: Optional[set[str]] = None,
    ) -> None:
        self.devices: list[_FakeDeviceInfo] = list(initial or [])
        self.fail_addrs: set[str] = set(fail_addrs or ())
        self.connect_calls: list[str] = []
        self.disconnect_calls: list[str] = []
        self.device_calls: list[Optional[str]] = []

    def list(self) -> list[_FakeDeviceInfo]:
        return list(self.devices)

    def connect(self, addr: str, timeout: Optional[float] = None) -> str:
        self.connect_calls.append(addr)
        if addr in self.fail_addrs:
            raise RuntimeError(f"refused: {addr}")
        self.devices = [d for d in self.devices if d.serial != addr]
        self.devices.append(_FakeDeviceInfo(serial=addr, state="device"))
        return f"connected to {addr}"

    def disconnect(self, addr: str, raise_error: bool = False) -> str:
        self.disconnect_calls.append(addr)
        self.devices = [d for d in self.devices if d.serial != addr]
        return f"disconnected {addr}"

    def device(self, serial: Optional[str] = None) -> str:
        self.device_calls.append(serial)
        return f"device:{serial}"


def test_reuses_existing_online_device_without_probing() -> None:
    client = _FakeAdbClient([_FakeDeviceInfo("127.0.0.1:16384", "device")])
    probed: list[int] = []

    dev = connect_adb_device(
        adb_client=client,
        probe_fn=lambda host, port, timeout: probed.append(port) or False,
        sleep_fn=lambda _: None,
    )

    assert dev == "device:127.0.0.1:16384"
    assert client.connect_calls == []
    assert probed == []


def test_auto_connects_mumu_port_16384_in_priority_order() -> None:
    client = _FakeAdbClient([])
    open_ports = {16384, 5555}

    dev = connect_adb_device(
        adb_client=client,
        probe_fn=lambda host, port, timeout: port in open_ports,
        sleep_fn=lambda _: None,
    )

    assert dev == "device:127.0.0.1:16384"
    assert client.connect_calls == ["127.0.0.1:16384"]


def test_cleans_stale_offline_mumu_device_before_reconnecting() -> None:
    client = _FakeAdbClient([_FakeDeviceInfo("127.0.0.1:16384", "offline")])

    dev = connect_adb_device(
        adb_client=client,
        probe_fn=lambda host, port, timeout: port == 16384,
        sleep_fn=lambda _: None,
    )

    assert dev == "device:127.0.0.1:16384"
    assert client.disconnect_calls == ["127.0.0.1:16384"]
    assert client.connect_calls == ["127.0.0.1:16384"]


def test_falls_back_to_next_open_port_on_connect_error() -> None:
    client = _FakeAdbClient([], fail_addrs={"127.0.0.1:16384"})
    open_ports = {16384, 5555}

    dev = connect_adb_device(
        adb_client=client,
        probe_fn=lambda host, port, timeout: port in open_ports,
        sleep_fn=lambda _: None,
    )

    assert dev == "device:127.0.0.1:5555"
    assert client.connect_calls == ["127.0.0.1:16384", "127.0.0.1:5555"]


def test_honors_explicit_env_adb_addr(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ONMYOJI_ADB_ADDR", "127.0.0.1:16416")
    client = _FakeAdbClient([])

    dev = connect_adb_device(
        adb_client=client,
        probe_fn=lambda host, port, timeout: False,
        sleep_fn=lambda _: None,
    )

    assert dev == "device:127.0.0.1:16416"
    assert client.connect_calls == ["127.0.0.1:16416"]


def test_raises_clear_error_when_no_mumu_ports_listening(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("ONMYOJI_ADB_ADDR", raising=False)
    client = _FakeAdbClient([])

    with pytest.raises(RuntimeError, match="MuMu 模拟器"):
        connect_adb_device(
            adb_client=client,
            probe_fn=lambda host, port, timeout: False,
            sleep_fn=lambda _: None,
        )


def test_discover_mumu_addresses_deduplicates_and_preserves_order() -> None:
    addrs = discover_mumu_addresses(
        ports=(16384, 16384, 7555, 5555),
        probe_fn=lambda host, port, timeout: port in (16384, 5555),
    )
    assert addrs == ["127.0.0.1:16384", "127.0.0.1:5555"]
    assert DEFAULT_MUMU_PORTS[0] == 16384


class _FakeShutdownDevice:
    def __init__(self, serial: str, replies: dict[str, str | Exception]) -> None:
        self.serial = serial
        self._replies = replies
        self.commands: list[str] = []

    def shell(self, cmd: str) -> str:
        self.commands.append(cmd)
        reply = self._replies.get(cmd, "")
        if isinstance(reply, Exception):
            raise reply
        return reply


def test_shutdown_emulator_sends_reboot_p_and_succeeds() -> None:
    from onmyoji.device import shutdown_emulator

    dev = _FakeShutdownDevice("127.0.0.1:16384", {"reboot -p": ""})
    client = _FakeAdbClient([])  # 设备立即离线
    ran_cmds: list[list[str]] = []

    ok = shutdown_emulator(
        dev,
        adb_client=client,
        wait_seconds=0.5,
        sleep_fn=lambda _: None,
        run_cmd=lambda cmd, **kw: ran_cmds.append(list(cmd)),
        platform="linux",
    )

    assert ok is True
    assert dev.commands == ["reboot -p"]
    assert ran_cmds == []


def test_shutdown_emulator_falls_back_to_svc_power_shutdown_on_permission_denied() -> None:
    from onmyoji.device import shutdown_emulator

    dev = _FakeShutdownDevice(
        "127.0.0.1:16384",
        {"reboot -p": "reboot: Permission denied", "svc power shutdown": ""},
    )
    client = _FakeAdbClient([])

    ok = shutdown_emulator(
        dev,
        adb_client=client,
        wait_seconds=0.0,
        sleep_fn=lambda _: None,
        platform="linux",
    )

    assert ok is True
    assert dev.commands == ["reboot -p", "svc power shutdown"]


def test_shutdown_emulator_macos_osascript_fallback_when_no_device() -> None:
    from types import SimpleNamespace
    from onmyoji.device import shutdown_emulator

    ran_cmds: list[list[str]] = []

    def fake_run(cmd, **kw):
        ran_cmds.append(list(cmd))
        return SimpleNamespace(returncode=0)

    ok = shutdown_emulator(
        None,
        wait_seconds=0.0,
        run_cmd=fake_run,
        platform="darwin",
    )

    assert ok is True
    assert any(cmd[0] == "osascript" and "MuMuPlayer" in cmd[2] for cmd in ran_cmds)

