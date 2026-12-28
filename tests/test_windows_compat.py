"""Windows 跨平台兼容性单元测试（确保 Windows 适配且不影响 macOS）。"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import cv2
import numpy as np

from onmyoji.debug_recorder import _write_image_unicode
from onmyoji.device import (
    _windows_mumu_base_dirs,
    find_mumu_tool,
    shutdown_emulator,
    start_emulator,
)
from onmyoji.gui_server.http_server import _classify_ipv4, _parse_ipconfig_output
from onmyoji.gui_server.tunnel import _windows_cloudflared_candidates
from onmyoji.types.template import Template


def test_unicode_path_template_read_and_debug_write(tmp_path: Path) -> None:
    cn_dir = tmp_path / "阴阳师目录" / "模板素材"
    cn_dir.mkdir(parents=True, exist_ok=True)
    img_path = cn_dir / "测试按钮.png"

    expected = np.full((24, 36, 3), (40, 120, 210), dtype=np.uint8)
    assert _write_image_unicode(img_path, expected) is True
    assert img_path.is_file()

    tpl = Template(path=str(img_path))
    loaded = tpl.image
    assert loaded.shape == (24, 36, 3)
    assert int(loaded[0, 0, 0]) == 40
    assert int(loaded[0, 0, 1]) == 120
    assert int(loaded[0, 0, 2]) == 210


def test_windows_mumu_discovery_and_lifecycle(monkeypatch) -> None:
    dirs = _windows_mumu_base_dirs()
    assert any(r"Netease\MuMuPlayer-12.0" in d for d in dirs)
    assert any(r"Netease\MuMu Player 12" in d for d in dirs)

    fake_mgr = r"D:\Program Files\Netease\MuMuPlayer-12.0\nx_main\MuMuManager.exe"
    found = find_mumu_tool(
        platform="win32",
        exists_fn=lambda p: p == fake_mgr,
        which_fn=lambda _name: None,
    )
    assert found == fake_mgr

    calls: list[list[str]] = []

    def fake_run(cmd, **_kwargs):
        calls.append(list(cmd))
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    ok = start_emulator(
        platform="win32",
        run_cmd=fake_run,
        find_tool_fn=lambda **_kw: fake_mgr,
    )
    assert ok is True
    assert calls == [[fake_mgr, "control", "-v", "0", "launch"]]

    calls.clear()
    monkeypatch.setattr("onmyoji.device.find_mumu_tool", lambda **_kw: fake_mgr)
    closed = shutdown_emulator(
        device=None,
        platform="win32",
        run_cmd=fake_run,
    )
    assert closed is True
    assert calls == [[fake_mgr, "control", "-v", "all", "shutdown"]]


def test_parse_windows_ipconfig_zh_and_en() -> None:
    sample = """
Windows IP 配置

以太网适配器 VMware Network Adapter VMnet8:
   IPv4 地址 . . . . . . . . . . . . : 192.168.137.1

无线局域网适配器 WLAN:
   IPv4 地址 . . . . . . . . . . . . : 192.168.1.42

Ethernet adapter vEthernet (WSL):
   IPv4 Address. . . . . . . . . . . : 172.25.16.1

Unknown adapter Tailscale:
   IPv4 Address. . . . . . . . . . . : 100.88.12.34
"""
    parsed = _parse_ipconfig_output(sample)
    kept = []
    for iface, ip in parsed:
        cls = _classify_ipv4(ip, iface)
        if cls is not None:
            kept.append((cls[1], ip))
    assert ("lan", "192.168.1.42") in kept
    assert ("tailscale", "100.88.12.34") in kept
    assert all(ip != "192.168.137.1" for _, ip in kept)
    assert all(ip != "172.25.16.1" for _, ip in kept)


def test_windows_cloudflared_candidates_include_local_bin() -> None:
    cands = _windows_cloudflared_candidates()
    assert any(c.endswith("cloudflared.exe") for c in cands)
