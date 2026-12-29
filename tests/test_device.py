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


def test_start_emulator_uses_mumutool_info_and_open_on_macos() -> None:
    from types import SimpleNamespace
    from onmyoji.device import start_emulator

    ran_cmds: list[list[str]] = []

    def fake_run(cmd, **kw):
        ran_cmds.append(list(cmd))
        if cmd[1] == "info":
            return SimpleNamespace(returncode=0, stdout='{"index": 0, "name": "MuMu"}', stderr="")
        return SimpleNamespace(returncode=0, stdout="ok", stderr="")

    ok = start_emulator(
        run_cmd=fake_run,
        platform="darwin",
        find_tool_fn=lambda platform=None: "/Applications/MuMuPlayer.app/Contents/MacOS/mumutool",
    )

    assert ok is True
    assert ran_cmds == [
        ["/Applications/MuMuPlayer.app/Contents/MacOS/mumutool", "info", "all"],
        ["/Applications/MuMuPlayer.app/Contents/MacOS/mumutool", "open", "0"],
    ]


def test_start_emulator_falls_back_to_macos_open_app_when_no_mumutool() -> None:
    from types import SimpleNamespace
    from onmyoji.device import start_emulator

    ran_cmds: list[list[str]] = []

    def fake_run(cmd, **kw):
        ran_cmds.append(list(cmd))
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    ok = start_emulator(
        run_cmd=fake_run,
        platform="darwin",
        find_tool_fn=lambda platform=None: None,
        exists_fn=lambda p: p == "/Applications/MuMuPlayer.app",
    )

    assert ok is True
    assert ran_cmds == [["open", "/Applications/MuMuPlayer.app"]]


def test_find_mumu_tool_discovers_custom_macos_mumu_app_bundle() -> None:
    from onmyoji.device import find_mumu_tool

    custom_tool = "/Applications/MuMu Custom.app/Contents/MacOS/mumutool"
    found = find_mumu_tool(
        platform="darwin",
        which_fn=lambda _: None,
        discover_apps_fn=lambda: ["/Applications/MuMu Custom.app"],
        exists_fn=lambda p: p == custom_tool,
    )

    assert found == custom_tool


def test_wait_android_boot_completed_waits_for_boot_and_bootanim() -> None:
    from onmyoji.device import wait_android_boot_completed

    class _BootingDevice:
        def __init__(self) -> None:
            self.calls = 0

        def shell(self, cmd: str) -> str:
            if cmd == "getprop sys.boot_completed":
                self.calls += 1
                return "0" if self.calls == 1 else "1"
            if cmd == "getprop init.svc.bootanim":
                return "running" if self.calls == 2 else "stopped"
            return ""

    dev = _BootingDevice()
    now = [0.0]

    def fake_sleep(sec: float) -> None:
        now[0] += sec

    ok = wait_android_boot_completed(
        dev,
        timeout=10.0,
        poll_interval=1.0,
        sleep_fn=fake_sleep,
        time_fn=lambda: now[0],
    )

    assert ok is True
    assert dev.calls == 3


def test_connect_adb_device_auto_launches_emulator_and_waits_boot(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("ONMYOJI_ADB_ADDR", raising=False)

    class _BootReadyDevice:
        def __init__(self, serial: str) -> None:
            self.serial = serial
            self.cmds: list[str] = []

        def shell(self, cmd: str) -> str:
            self.cmds.append(cmd)
            if cmd == "getprop sys.boot_completed":
                return "1"
            if cmd == "getprop init.svc.bootanim":
                return "stopped"
            return ""

    class _AutoBootAdbClient(_FakeAdbClient):
        def device(self, serial: Optional[str] = None) -> _BootReadyDevice:
            self.device_calls.append(serial)
            return _BootReadyDevice(serial or "127.0.0.1:16384")

    client = _AutoBootAdbClient([])
    launched = [False]
    now = [0.0]

    def fake_probe(host: str, port: int, timeout: float) -> bool:
        return launched[0] and port == 16384

    def fake_start() -> bool:
        launched[0] = True
        return True

    def fake_sleep(sec: float) -> None:
        now[0] += sec

    dev = connect_adb_device(
        adb_client=client,
        probe_fn=fake_probe,
        sleep_fn=fake_sleep,
        time_fn=lambda: now[0],
        auto_launch_emulator=True,
        emulator_launch_timeout=30.0,
        android_boot_timeout=10.0,
        start_emulator_fn=fake_start,
    )

    assert launched[0] is True
    assert dev.serial == "127.0.0.1:16384"
    assert "getprop sys.boot_completed" in dev.cmds
    assert client.connect_calls == ["127.0.0.1:16384"]


def test_ensure_game_running_skips_launch_when_already_in_foreground() -> None:
    from onmyoji.device import ensure_game_running

    class _FgGameDevice:
        def __init__(self) -> None:
            self.cmds: list[str] = []

        def shell(self, cmd: str) -> str:
            self.cmds.append(cmd)
            if "dumpsys window" in cmd:
                return "mCurrentFocus=Window{abc u0 com.netease.onmyoji/com.netease.onmyoji.MainActivity}"
            return ""

    dev = _FgGameDevice()
    launched, pkg = ensure_game_running(dev, sleep_fn=lambda _: None)

    assert launched is False
    assert pkg == "com.netease.onmyoji"
    assert not any("monkey" in c or "am start" in c for c in dev.cmds)


def test_ensure_game_running_launches_and_waits_for_foreground() -> None:
    from onmyoji.device import ensure_game_running

    class _LauncherThenGameDevice:
        def __init__(self) -> None:
            self.cmds: list[str] = []
            self.in_game = False

        def shell(self, cmd: str) -> str:
            self.cmds.append(cmd)
            if "dumpsys window" in cmd:
                if self.in_game:
                    return "mCurrentFocus=Window{abc u0 com.netease.onmyoji/com.netease.onmyoji.MainActivity}"
                return "mCurrentFocus=Window{abc u0 com.android.launcher3/com.android.launcher3.Launcher}"
            if cmd == "pm list packages -3":
                return "package:com.netease.onmyoji\n"
            if cmd.startswith("monkey -p com.netease.onmyoji"):
                self.in_game = True
                return "Events injected: 1"
            return ""

    dev = _LauncherThenGameDevice()
    now = [0.0]

    def fake_sleep(sec: float) -> None:
        now[0] += sec

    launched, pkg = ensure_game_running(
        dev,
        wait_timeout=10.0,
        poll_interval=0.5,
        sleep_fn=fake_sleep,
        time_fn=lambda: now[0],
    )

    assert launched is True
    assert pkg == "com.netease.onmyoji"
    assert any(c.startswith("monkey -p com.netease.onmyoji") for c in dev.cmds)


def test_queue_executor_auto_launches_game_and_enters_courtyard() -> None:
    from types import SimpleNamespace
    from onmyoji.tui.runner import (
        ExecutionController,
        QueueExecutor,
        QueuedTask,
        TaskType,
        build_default_exploration_config,
    )
    from onmyoji.tasks import ExplorationStats
    from onmyoji.types.scene import Scene

    class _FakeStartupBot:
        def __init__(self) -> None:
            self.controller = SimpleNamespace(device=object())
            self.capturer = SimpleNamespace(device=self.controller.device)
            self.scenes = [Scene.UNKNOWN, Scene.TITLE_SCREEN, Scene.TITLE_SCREEN]
            self.navigated: list[Scene] = []
            self.cur_scene = Scene.UNKNOWN

        def detect_current_scene(self):
            if self.scenes:
                self.cur_scene = self.scenes.pop(0)
            return self.cur_scene, None

        def navigate_to(self, target: Scene):
            self.navigated.append(target)
            self.cur_scene = target

    class _FakeExploreRunner:
        def __init__(self, bot, cfg, **kwargs) -> None:
            self.stats = ExplorationStats(
                chapters_completed=1,
                battles_completed=1,
                stamina_consumed=3,
                stop_reason=None,
                stopped_scene=Scene.EXPLORATION_MAP,
            )

        def run(self) -> ExplorationStats:
            return self.stats

    bot = _FakeStartupBot()
    ensure_calls: list[object] = []

    def fake_ensure(device, *, sleep_fn=None):
        ensure_calls.append(device)
        return True, "com.netease.onmyoji"

    controller = ExecutionController()
    controller.sleep = lambda _: None  # type: ignore[method-assign]
    executor = QueueExecutor(
        lambda: bot,  # type: ignore[arg-type]
        controller,
        explore_runner_factory=_FakeExploreRunner,
        ensure_game_running_fn=fake_ensure,
        game_boot_timeout=5.0,
    )
    task = QueuedTask(
        task_type=TaskType.EXPLORATION,
        config=build_default_exploration_config(max_chapters=1),
    )
    snap = executor.run_queue([task])

    assert len(ensure_calls) == 1
    assert Scene.COURTYARD in bot.navigated
    assert snap.completed_tasks == 1


def test_game_boot_intro_skip_single_tap_and_impatient_rage_click() -> None:
    import random
    from types import SimpleNamespace
    from onmyoji.humanizer import HumanBehaviorGuard, HumanizerConfig
    from onmyoji.tasks import ExplorationStats
    from onmyoji.tui.runner import (
        ExecutionController,
        QueueExecutor,
        QueuedTask,
        TaskType,
        build_default_exploration_config,
    )
    from onmyoji.types.scene import Scene

    class _TapTrackingController:
        def __init__(self) -> None:
            self.device = object()
            self.clicks: list[tuple[object, object]] = []
            self.tap_samples: list[object] = []

        def click(self, point, size=None):
            self.clicks.append((point, size))
            return point

        def tap_sample(self, sample, post_delay=True):
            self.tap_samples.append((sample, post_delay))
            return sample.down_point

    class _IntroBot:
        def __init__(self, ctrl: _TapTrackingController) -> None:
            self.controller = ctrl
            self.capturer = SimpleNamespace(device=ctrl.device)
            # 第 1 次 detect 返回 UNKNOWN，sleep 后第 2 次仍 UNKNOWN 触发跳过点击，
            # 下一次 detect 进入 TITLE_SCREEN
            self.scenes = [
                Scene.UNKNOWN,
                Scene.UNKNOWN,
                Scene.TITLE_SCREEN,
                Scene.TITLE_SCREEN,
            ]
            self.navigated: list[Scene] = []
            self.cur_scene = Scene.UNKNOWN

        def detect_current_scene(self):
            if self.scenes:
                self.cur_scene = self.scenes.pop(0)
            return self.cur_scene, None

        def navigate_to(self, target: Scene):
            self.navigated.append(target)
            self.cur_scene = target

    class _FakeExploreRunner:
        def __init__(self, bot, cfg, **kwargs) -> None:
            self.stats = ExplorationStats(
                chapters_completed=1,
                battles_completed=1,
                stamina_consumed=3,
                stop_reason=None,
                stopped_scene=Scene.EXPLORATION_MAP,
            )

        def run(self) -> ExplorationStats:
            return self.stats

    # 1) 普通单点跳过启动动画
    ctrl_single = _TapTrackingController()
    bot_single = _IntroBot(ctrl_single)
    guard_single = HumanBehaviorGuard(
        HumanizerConfig(
            intro_skip_rage_click_prob=0.0,
            intro_skip_initial_delay_seconds=(0.0, 0.0),
            intro_skip_retry_interval_seconds=(0.0, 0.0),
            visual_reaction_enabled=False,
        ),
        rng=random.Random(1),
    )
    ec1 = ExecutionController()
    ec1.sleep = lambda _: None  # type: ignore[method-assign]
    exec1 = QueueExecutor(
        lambda: bot_single,  # type: ignore[arg-type]
        ec1,
        explore_runner_factory=_FakeExploreRunner,
        human_guard=guard_single,
        ensure_game_running_fn=lambda dev, *, sleep_fn=None: (True, "com.netease.onmyoji"),
        game_boot_timeout=5.0,
    )
    snap1 = exec1.run_queue(
        [QueuedTask(task_type=TaskType.EXPLORATION, config=build_default_exploration_config(max_chapters=1))]
    )
    assert snap1.completed_tasks == 1
    assert len(ctrl_single.clicks) == 1
    assert len(ctrl_single.tap_samples) == 0
    assert Scene.COURTYARD in bot_single.navigated

    # 2) 触发拟人不耐烦连点跳过启动动画（首点 + 2 次补点 = 3 连点，熔断器记 1 次逻辑点击）
    ctrl_rage = _TapTrackingController()
    bot_rage = _IntroBot(ctrl_rage)
    guard_rage = HumanBehaviorGuard(
        HumanizerConfig(
            intro_skip_rage_click_prob=1.0,
            intro_skip_initial_delay_seconds=(0.0, 0.0),
            intro_skip_retry_interval_seconds=(0.0, 0.0),
            rage_click_extra_tap_weights=((2, 1.0),),
            visual_reaction_enabled=False,
        ),
        rng=random.Random(2),
    )
    ec2 = ExecutionController()
    ec2.sleep = lambda _: None  # type: ignore[method-assign]
    exec2 = QueueExecutor(
        lambda: bot_rage,  # type: ignore[arg-type]
        ec2,
        explore_runner_factory=_FakeExploreRunner,
        human_guard=guard_rage,
        ensure_game_running_fn=lambda dev, *, sleep_fn=None: (True, "com.netease.onmyoji"),
        game_boot_timeout=5.0,
    )
    snap2 = exec2.run_queue(
        [QueuedTask(task_type=TaskType.EXPLORATION, config=build_default_exploration_config(max_chapters=1))]
    )
    assert snap2.completed_tasks == 1
    assert len(ctrl_rage.tap_samples) == 3
    for sample, post_delay in ctrl_rage.tap_samples:
        assert post_delay is False
        assert 35 <= sample.press_duration_ms <= 65
    assert Scene.COURTYARD in bot_rage.navigated




def test_dismiss_mumu_startup_popup_handles_present_absent_and_permission_denied() -> None:
    from types import SimpleNamespace
    import onmyoji.device as dev_mod
    from onmyoji.device import dismiss_mumu_startup_popup

    # 1) 弹窗出现 -> 自动点击并返回 True
    clicked = dismiss_mumu_startup_popup(
        platform="darwin",
        run_cmd=lambda *a, **kw: SimpleNamespace(returncode=0, stdout="CLICKED:知道了，继续\n", stderr=""),
    )
    assert clicked is True

    # 2) 弹窗未出现 -> 静默返回 False
    absent = dismiss_mumu_startup_popup(
        platform="darwin",
        run_cmd=lambda *a, **kw: SimpleNamespace(returncode=0, stdout="NONE\n", stderr=""),
    )
    assert absent is False

    # 3) 非 macOS 平台 -> 直接跳过不调用命令
    called = []
    assert dismiss_mumu_startup_popup(platform="win32", run_cmd=lambda *a, **kw: called.append(a)) is False
    assert not called

    # 4) 缺少辅助功能权限 -> 优雅返回 False 不抛异常
    dev_mod._POPUP_ACCESSIBILITY_WARNED = False
    denied = dismiss_mumu_startup_popup(
        platform="darwin",
        run_cmd=lambda *a, **kw: SimpleNamespace(
            returncode=1, stdout="", stderr="osascript is not allowed assistive access. (-1719)"
        ),
    )
    assert denied is False
    assert dev_mod._POPUP_ACCESSIBILITY_WARNED is True
