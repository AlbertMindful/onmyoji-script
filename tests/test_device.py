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
