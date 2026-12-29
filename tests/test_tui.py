from __future__ import annotations

import asyncio
import threading
import time

import numpy as np
from textual.widgets import Button, Checkbox, Input, ListView, RichLog, Select, TabbedContent

from onmyoji.logger import get_logger
from onmyoji.tasks import (
    ExplorationStats,
    MonsterBuff,
    RealmRaidStats,
    RealmRaidStopReason,
    StopReason,
)
from onmyoji.tui import (
    ConfigMode,
    ExecutionController,
    OnmyojiTUI,
    QueuedTask,
    QueueExecutor,
    RunState,
    TaskStatus,
    TaskType,
)
from onmyoji.tui.runner import (
    build_default_exploration_config,
    build_default_realm_config,
)
from onmyoji.types.scene import Scene


class _FakeBot:
    def __init__(self, scene: Scene = Scene.COURTYARD) -> None:
        self.current_scene = scene
        self.navigated: list[Scene] = []

    def detect_current_scene(self) -> tuple[Scene, np.ndarray]:
        return self.current_scene, np.zeros((900, 1600, 3), dtype=np.uint8)

    def navigate_to(self, target: Scene) -> None:
        self.navigated.append(target)
        self.current_scene = target


def test_queue_executor_runs_exploration_and_realm_in_order() -> None:
    bot = _FakeBot(Scene.COURTYARD)
    controller = ExecutionController()
    seen_order: list[str] = []

    class StubExplore:
        def __init__(self, b, cfg, sleep_fn=None) -> None:
            self.cfg = cfg

        def run(self) -> ExplorationStats:
            seen_order.append(f"explore:{self.cfg.difficulty}:{self.cfg.max_chapters}")
            return ExplorationStats(
                chapters_completed=2,
                battles_completed=6,
                stamina_consumed=18,
                last_realm_tickets=(28, 30),
                stopped_scene=Scene.EXPLORATION_MAP,
                stop_reason=StopReason.MAX_CHAPTERS_REACHED,
            )

    class StubRealm:
        def __init__(self, b, cfg, sleep_fn=None) -> None:
            self.cfg = cfg

        def run(self) -> RealmRaidStats:
            seen_order.append(f"realm:{self.cfg.max_rounds}:{self.cfg.max_attempts_per_target}")
            return RealmRaidStats(
                battles_attempted=9,
                battles_won=9,
                battles_lost=0,
                refreshes=1,
                last_tickets=(19, 30),
                stopped_scene=Scene.REALM_RAID,
                stop_reason=RealmRaidStopReason.MAX_ROUNDS_REACHED,
            )

    tasks = [
        QueuedTask(
            task_type=TaskType.EXPLORATION,
            config=build_default_exploration_config(difficulty="困难", max_chapters=2),
            config_mode=ConfigMode.SIMPLE,
        ),
        QueuedTask(
            task_type=TaskType.REALM_RAID,
            config=build_default_realm_config(max_rounds=1, max_attempts_per_target=2),
            config_mode=ConfigMode.ADVANCED,
        ),
    ]

    executor = QueueExecutor(
        lambda: bot,  # type: ignore[arg-type]
        controller,
        explore_runner_factory=StubExplore,
        realm_runner_factory=StubRealm,
        return_to_courtyard_on_finish=True,
    )
    snap = executor.run_queue(tasks)

    assert seen_order == ["explore:困难:2", "realm:1:2"]
    assert bot.navigated == [
        Scene.EXPLORATION_MAP,
        Scene.REALM_RAID,
        Scene.COURTYARD,
    ]
    assert all(t.status is TaskStatus.COMPLETED for t in tasks)
    assert snap.run_state is RunState.IDLE
    assert snap.completed_tasks == 2
    assert snap.total_battles == 15
    assert snap.total_wins == 9
    assert snap.stamina_consumed == 18
    assert snap.realm_tickets == "19/30"
    assert snap.current_scene == "庭院"
    assert snap.last_stop_reason == "达突破轮数"


def test_execution_controller_pause_resume_and_stop() -> None:
    controller = ExecutionController()
    entered_sleep = threading.Event()
    finished = threading.Event()

    def worker() -> None:
        entered_sleep.set()
        controller.sleep(0.05)
        finished.set()

    controller.pause()
    t = threading.Thread(target=worker, daemon=True)
    t.start()
    assert entered_sleep.wait(timeout=1.0)
    time.sleep(0.15)
    assert not finished.is_set()

    controller.resume()
    assert finished.wait(timeout=1.5)


def test_tui_default_hides_logs_supports_simple_advanced_queue_and_run_pause() -> None:
    async def _run() -> None:
        gate = threading.Event()
        started = threading.Event()
        live_updated = threading.Event()

        class BlockingExplore:
            def __init__(self, b, cfg, sleep_fn=None) -> None:
                self._bot = b
                self._sleep = sleep_fn or time.sleep
                self.stats = ExplorationStats()

            def run(self) -> ExplorationStats:
                self.stats = ExplorationStats(
                    chapters_completed=0,
                    battles_completed=2,
                    stamina_consumed=6,
                    last_realm_tickets=(24, 30),
                )
                self._bot.current_scene = Scene.EXPLORATION_STAGE
                self._bot.detect_current_scene()
                get_logger("onmyoji.tasks.exploration").info("点击探索怪物 (800, 450)")
                started.set()
                live_updated.set()
                while not gate.is_set():
                    self._sleep(0.05)
                self.stats.chapters_completed = 1
                self.stats.battles_completed = 3
                self.stats.stamina_consumed = 9
                self.stats.stopped_scene = Scene.EXPLORATION_MAP
                self.stats.stop_reason = StopReason.MAX_CHAPTERS_REACHED
                return self.stats

        from onmyoji.humanizer import HumanBehaviorGuard, HumanizerConfig

        app = OnmyojiTUI(
            bot_factory=lambda: _FakeBot(Scene.COURTYARD),  # type: ignore[arg-type]
            explore_runner_factory=BlockingExplore,
            log_file=None,
            queue_file=None,
            human_guard=HumanBehaviorGuard(HumanizerConfig(enabled=False)),
        )

        async with app.run_test(size=(120, 40)) as pilot:
            # 1. 默认停留在概览页签，不区分简单/复杂配置，无底层高级参数区
            tabs = app.query_one("#main-tabs", TabbedContent)
            assert tabs.active == "tab-dashboard"
            assert len(app.query("#select-config-mode")) == 0
            assert len(app.query("#explore-advanced")) == 0

            # 2. 添加一个探索（勾选经验 buff）
            app.query_one("#exp-buff-exp", Checkbox).value = True
            await pilot.click("#btn-add-task")
            await pilot.pause()
            assert len(app._tasks) == 1
            assert app._tasks[0].task_type is TaskType.EXPLORATION
            assert app._tasks[0].config.target_buffs == (MonsterBuff.EXP,)

            # 3. 切换为结界突破并添加到队列
            app.query_one("#select-task-type", Select).value = TaskType.REALM_RAID.value
            await pilot.pause()
            assert len(app.query("#realm-advanced")) == 0
            app.query_one("#realm-max-attempts", Input).value = "2"
            await pilot.click("#btn-add-task")
            await pilot.pause()
            assert len(app._tasks) == 2
            assert app._tasks[1].task_type is TaskType.REALM_RAID

            # 4. 测试执行顺序上移
            q_list = app.query_one("#queue-list", ListView)
            q_list.index = 1
            await pilot.click("#btn-move-up")
            await pilot.pause()
            assert app._tasks[0].task_type is TaskType.REALM_RAID
            assert app._tasks[1].task_type is TaskType.EXPLORATION

            # 删除结界突破仅保留探索，验证运行开关 + 实时状态同步 + 暂停/继续 + 完成
            q_list.index = 0
            await pilot.click("#btn-remove")
            await pilot.pause()
            assert len(app._tasks) == 1

            # 5. 点击启动运行 -> 验证任务进行中的实时状态同步
            await pilot.click("#btn-run-toggle")
            await pilot.pause(0.1)
            assert started.wait(timeout=2.0)
            assert live_updated.wait(timeout=2.0)
            await pilot.pause(0.15)
            assert app._snapshot.current_scene == "探索副本"
            assert app._snapshot.total_battles == 2
            assert app._snapshot.stamina_consumed == 6
            assert app._snapshot.realm_tickets == "24/30"
            assert "点击探索怪物" in app._snapshot.progress_text

            pause_btn = app.query_one("#btn-pause", Button)
            assert not pause_btn.disabled
            await pilot.click("#btn-pause")
            await pilot.pause(0.25)
            assert app._controller.is_paused
            assert app._snapshot.run_state is RunState.PAUSED

            await pilot.click("#btn-pause")
            await pilot.pause(0.25)
            assert not app._controller.is_paused

            gate.set()
            for _ in range(30):
                await pilot.pause(0.05)
                if not app._is_worker_alive():
                    break
            assert not app._is_worker_alive()
            assert app._tasks[0].status is TaskStatus.COMPLETED
            assert app._snapshot.total_battles == 3

            # 6. 切换到运行日志页签，确认后台采集的日志消息正常展示
            get_logger("onmyoji.tui_test").info("tui-visible-log-line")
            await pilot.press("2")
            await pilot.pause()
            assert tabs.active == "tab-logs"
            log_view = app.query_one("#log-view", RichLog)
            assert any("tui-visible-log-line" in line.text for line in log_view.lines)

    asyncio.run(_run())


def test_tui_compact_80x24_terminal_keeps_all_controls_visible() -> None:
    async def _run() -> None:
        app = OnmyojiTUI(
            bot_factory=lambda: _FakeBot(Scene.COURTYARD),  # type: ignore[arg-type]
            log_file=None,
            queue_file=None,
        )
        async with app.run_test(size=(80, 24)) as pilot:
            await pilot.pause()
            for selector in (
                "#btn-run-toggle",
                "#btn-pause",
                "#metric-progress",
                "#metric-eta",
                "#config-scroll",
                "#btn-add-task",
                "#queue-list",
                "#btn-move-up",
                "#btn-clear",
            ):
                widget = app.query_one(selector)
                assert widget.region.height >= 1, f"{selector} 被压缩不可见: {widget.region}"
                assert widget.region.bottom <= 24, f"{selector} 超出 24 行屏幕: {widget.region}"

            # 80×24 终端下直接点击「添加到执行顺序」按钮必须可用
            await pilot.click("#btn-add-task")
            await pilot.pause()
            assert len(app._tasks) == 1

            # 80×24 终端下，精简后的配置表单应完整渲染在 #config-scroll 内
            scroll = app.query_one("#config-scroll")
            assert scroll.virtual_size.height >= 1

    asyncio.run(_run())


def test_tui_script_editor_modal_saves_queues_and_executes(tmp_path) -> None:
    from textual.widgets import TextArea

    scripts_file = tmp_path / "custom_scripts.json"
    executed: list[str] = []

    class StubExplore:
        def __init__(self, b, cfg, sleep_fn=None) -> None:
            self.cfg = cfg

        def run(self) -> ExplorationStats:
            executed.append(f"explore:{self.cfg.difficulty}:{self.cfg.max_chapters}")
            return ExplorationStats(
                chapters_completed=1,
                battles_completed=2,
                stamina_consumed=6,
                last_realm_tickets=(30, 30),
                stopped_scene=Scene.EXPLORATION_MAP,
                stop_reason=StopReason.REALM_TICKETS_FULL,
            )

    class StubRealm:
        def __init__(self, b, cfg, sleep_fn=None) -> None:
            self.cfg = cfg

        def run(self) -> RealmRaidStats:
            executed.append(f"realm:{self.cfg.max_rounds}")
            return RealmRaidStats(
                battles_attempted=3,
                battles_won=3,
                last_tickets=(0, 30),
                stopped_scene=Scene.REALM_RAID,
                stop_reason=RealmRaidStopReason.NO_TICKETS,
            )

    async def _run() -> None:
        app = OnmyojiTUI(
            bot_factory=lambda: _FakeBot(Scene.COURTYARD),  # type: ignore[arg-type]
            explore_runner_factory=StubExplore,
            realm_runner_factory=StubRealm,
            log_file=None,
            scripts_file=scripts_file,
            queue_file=None,
        )
        async with app.run_test(size=(120, 40)) as pilot:
            # 1. 按 e 弹出脚本编辑窗口，写入自定义脚本并保存
            await pilot.press("e")
            await pilot.pause()
            modal = app.screen
            modal.query_one("#script-name-input", Input).value = "explore_realm_loop"
            modal.query_one("#script-code-editor", TextArea).text = (
                "explore.run_when(not tickets_full, difficulty='hard', chapters=1)\n"
                "realm_raid.run_when(has_tickets, rounds=0)\n"
            )
            await pilot.click("#btn-script-save")
            await pilot.pause()

            # 2. 保存后自动选中该自定义脚本，可直接点击添加到执行顺序
            assert app.query_one("#select-task-type", Select).value == "script:explore_realm_loop"
            await pilot.click("#btn-add-task")
            await pilot.pause()
            assert len(app._tasks) == 1
            assert app._tasks[0].task_type is TaskType.CUSTOM_SCRIPT

            # 3. 启动运行并等待完成
            await pilot.click("#btn-run-toggle")
            for _ in range(40):
                await pilot.pause(0.05)
                if not app._is_worker_alive() and app._tasks[0].status is TaskStatus.COMPLETED:
                    break
            assert app._tasks[0].status is TaskStatus.COMPLETED
            assert executed == ["explore:困难:1", "realm:0"]
            assert app._snapshot.total_battles == 5
            assert app._snapshot.total_wins == 3

    asyncio.run(_run())


def test_tui_script_editor_syntax_highlighting_completion_docs_and_vim_mode(tmp_path) -> None:
    from onmyoji.tui.app import CodeEditorArea

    async def _run() -> None:
        app = OnmyojiTUI(
            bot_factory=lambda: _FakeBot(Scene.COURTYARD),  # type: ignore[arg-type]
            log_file=None,
            scripts_file=tmp_path / "custom_scripts.json",
            queue_file=None,
        )
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.press("e")
            await pilot.pause()
            modal = app.screen
            editor = modal.query_one("#script-code-editor", CodeEditorArea)

            # 1. .oas 专用语法高亮与默认 Vim NORMAL 模式（验证真实高亮映射非空）
            assert editor.language is None
            assert editor.theme == "vscode_dark"
            assert editor.vim_enabled is True
            assert editor.vim_mode == "NORMAL"
            assert any(editor._highlights.values())

            # 2. Vim 模式基本编辑：i 进入 INSERT，输入代码，Esc 回 NORMAL，dd 删行，p 粘贴
            editor.focus()
            editor.text = "alpha\nbeta"
            editor.move_cursor((0, 0))
            await pilot.pause()

            await pilot.press("j")  # 移动到第 2 行 (beta)
            await pilot.pause()
            assert editor.cursor_location[0] == 1

            await pilot.press("d", "d")  # 删除 beta 行并存入寄存器
            await pilot.pause()
            assert editor.text == "alpha"

            await pilot.press("p")  # 粘贴回下方
            await pilot.pause()
            assert editor.text == "alpha\nbeta"

            # 2b. Vim INSERT 模式下：jk 输出字面量 j 且保持 INSERT，jj 删去 j 并退回 NORMAL
            editor.text = ""
            editor.move_cursor((0, 0))
            await pilot.press("i")
            await pilot.pause()
            assert editor.vim_mode == "INSERT"

            await pilot.press("j", "k")
            await pilot.pause()
            assert editor.vim_mode == "INSERT"
            assert editor.text == "j"

            await pilot.press("j", "j")
            await pilot.pause()
            assert editor.vim_mode == "NORMAL"
            assert editor.text == "j"

            # 3. INSERT 模式下输入 `explore.` 触发代码补全，按 Tab 确认并更新实时代码提示
            editor.text = ""
            editor.move_cursor((0, 0))
            await pilot.press("i")
            await pilot.pause()
            assert editor.vim_mode == "INSERT"

            for ch in "explore.":
                await pilot.press(ch)
            await pilot.pause()
            assert modal.has_active_completions()

            # 下移两次选到 run_until，按 Tab 补全
            await pilot.press("down", "down", "tab")
            await pilot.pause()
            assert editor.text == "explore.run_until("
            assert not modal.has_active_completions()
            hint_text = str(modal.query_one("#script-hint-bar").render())
            assert "explore.run_until(" in hint_text

            # 4. Esc 从 INSERT 回到 NORMAL（同时立即触发实时语法校验）
            await pilot.press("escape")
            await pilot.pause()
            assert editor.vim_mode == "NORMAL"
            # 输入未闭合括号 -> 退出 INSERT 时应自动报错，改回合法代码后自动恢复通过
            status_text = str(modal.query_one("#script-validation-msg").render())
            assert "✕" in status_text

            editor.text = "explore.run()\n"
            await pilot.pause(0.55)  # 等待防抖自动校验完成
            status_text = str(modal.query_one("#script-validation-msg").render())
            assert "✓" in status_text

            # 4b. 在窗口末尾回车时，视图必须自动向下滚动，保持新光标行在可见区域内
            editor.text = "\n".join(f"x_{i} = {i}" for i in range(1, 35))
            editor.move_cursor((33, len("x_34 = 34")))
            await pilot.pause()
            await pilot.press("A")  # 行尾进入 INSERT
            await pilot.pause()
            for _ in range(3):
                await pilot.press("enter")
                await pilot.pause()
                cursor_row = editor.cursor_location[0]
                visible_top = int(editor.scroll_y)
                visible_bottom = visible_top + editor.size.height - 1
                assert visible_top <= cursor_row <= visible_bottom, (
                    f"光标行 {cursor_row} 超出可见区 [{visible_top}, {visible_bottom}]"
                )
            await pilot.press("escape")
            await pilot.pause()

            # 5. F1 打开 / 关闭内置接口帮助文档
            await pilot.press("f1")
            await pilot.pause()
            assert not modal.query_one("#script-docs-scroll").has_class("hidden")
            assert editor.has_class("hidden")

            await pilot.press("f1")
            await pilot.pause()
            assert modal.query_one("#script-docs-scroll").has_class("hidden")
            assert not editor.has_class("hidden")

            # 6. F2 关闭 Vim 模式回到标准编辑模式
            await pilot.press("f2")
            await pilot.pause()
            assert editor.vim_enabled is False

    asyncio.run(_run())


def test_tui_stamina_and_battles_status_display() -> None:
    from textual.widgets import Static
    from onmyoji.tui.runner import RuntimeSnapshot, format_stamina_display

    assert format_stamina_display(None, 0) == "—"
    assert format_stamina_display(None, 6) == "--(-6)"
    assert format_stamina_display(1250, 6) == "1250(-6)"
    assert format_stamina_display(41000, 27) == "4.1万(-27)"

    async def _run() -> None:
        app = OnmyojiTUI(
            bot_factory=lambda: _FakeBot(Scene.COURTYARD),  # type: ignore[arg-type]
            log_file=None,
            queue_file=None,
        )
        async with app.run_test(size=(120, 40)) as pilot:
            # 纯探索阶段：不显示误导性的 (胜0/负0)，同时展示余量与消耗，且进度中括号不被 Rich 吞掉
            app._apply_snapshot(
                RuntimeSnapshot(
                    run_state=RunState.RUNNING,
                    total_battles=9,
                    total_wins=0,
                    total_losses=0,
                    current_stamina=41000,
                    stamina_consumed=27,
                    progress_text="[test] 探索(困难)",
                )
            )
            await pilot.pause()
            assert str(app.query_one("#metric-battles", Static).render()) == "战:9"
            assert str(app.query_one("#metric-stamina", Static).render()) == "体力:4.1万(-27)"
            assert str(app.query_one("#metric-progress", Static).render()) == "进度:[test] 探索(困难)"

            # 结界突破产生胜负后：显示 (胜/负)
            app._apply_snapshot(
                RuntimeSnapshot(
                    run_state=RunState.RUNNING,
                    total_battles=12,
                    total_wins=2,
                    total_losses=1,
                    current_stamina=1250,
                    stamina_consumed=27,
                    progress_text="[test] 结界突破",
                )
            )
            await pilot.pause()
            assert str(app.query_one("#metric-battles", Static).render()) == "战:12(胜2/负1)"
            assert str(app.query_one("#metric-stamina", Static).render()) == "体力:1250(-27)"

    asyncio.run(_run())


def test_tui_queue_persistence_restores_tasks_and_return_courtyard(tmp_path) -> None:
    """添加/排序/切换完后回庭院会自动持久化，重新打开 TUI 后原样恢复。"""
    from textual.widgets import TextArea

    scripts_file = tmp_path / "custom_scripts.json"
    queue_file = tmp_path / "tui_queue.json"

    async def _run() -> None:
        # 第一次打开：添加探索、结界突破、自定义脚本，调整顺序并关闭「完后回庭院」
        app1 = OnmyojiTUI(
            bot_factory=lambda: _FakeBot(Scene.COURTYARD),  # type: ignore[arg-type]
            log_file=None,
            scripts_file=scripts_file,
            queue_file=queue_file,
        )
        async with app1.run_test(size=(120, 40)) as pilot:
            # 1. 添加探索（勾选经验/掉落 Buff，刷取 3 轮）
            app1.query_one("#exp-max-chapters", Input).value = "3"
            app1.query_one("#exp-buff-exp", Checkbox).value = True
            app1.query_one("#exp-buff-drop", Checkbox).value = True
            await pilot.click("#btn-add-task")
            await pilot.pause()

            # 2. 添加结界突破（同人最多试 3 次）
            app1.query_one("#select-task-type", Select).value = TaskType.REALM_RAID.value
            await pilot.pause()
            app1.query_one("#realm-max-attempts", Input).value = "3"
            await pilot.click("#btn-add-task")
            await pilot.pause()

            # 3. 保存并添加一个自定义脚本
            await pilot.press("e")
            await pilot.pause()
            modal = app1.screen
            modal.query_one("#script-name-input", Input).value = "daily_loop"
            modal.query_one("#script-code-editor", TextArea).text = "explore.run()\n"
            await pilot.click("#btn-script-save")
            await pilot.pause()
            await pilot.click("#btn-add-task")
            await pilot.pause()

            # 4. 将自定义脚本上移到第 2 位，并取消勾选「完后回庭院」
            q_list = app1.query_one("#queue-list", ListView)
            q_list.index = 2
            await pilot.click("#btn-move-up")
            await pilot.pause()
            app1.query_one("#chk-return-courtyard", Checkbox).value = False
            await pilot.pause()

            assert queue_file.exists()

        # 第二次重新打开 TUI：应自动恢复 3 个任务的顺序、参数与「完后回庭院」状态
        app2 = OnmyojiTUI(
            bot_factory=lambda: _FakeBot(Scene.COURTYARD),  # type: ignore[arg-type]
            log_file=None,
            scripts_file=scripts_file,
            queue_file=queue_file,
        )
        async with app2.run_test(size=(120, 40)) as pilot:
            await pilot.pause()
            assert app2.query_one("#chk-return-courtyard", Checkbox).value is False
            assert len(app2._tasks) == 3
            assert [t.task_type for t in app2._tasks] == [
                TaskType.EXPLORATION,
                TaskType.CUSTOM_SCRIPT,
                TaskType.REALM_RAID,
            ]
            assert app2._tasks[0].config.max_chapters == 3
            assert app2._tasks[0].config.target_buffs == (MonsterBuff.EXP, MonsterBuff.DROP)
            assert app2._tasks[1].config.name == "daily_loop"
            assert app2._tasks[2].config.max_attempts_per_target == 3
            assert all(t.status is TaskStatus.PENDING for t in app2._tasks)
            # 队列列表已渲染且隐藏空提示
            assert app2.query_one("#queue-empty-hint").has_class("hidden")
            assert len(app2.query_one("#queue-list", ListView).children) == 3

            # 清空后持久化也同步更新
            await pilot.click("#btn-clear")
            await pilot.pause()

        app3 = OnmyojiTUI(
            bot_factory=lambda: _FakeBot(Scene.COURTYARD),  # type: ignore[arg-type]
            log_file=None,
            scripts_file=scripts_file,
            queue_file=queue_file,
        )
        async with app3.run_test(size=(120, 40)) as pilot:
            await pilot.pause()
            assert len(app3._tasks) == 0
            assert app3.query_one("#chk-return-courtyard", Checkbox).value is False

    asyncio.run(_run())


def test_tui_stamina_eta_display() -> None:
    from textual.widgets import Static
    from onmyoji.tui.runner import RuntimeSnapshot, format_stamina_eta

    assert format_stamina_eta(0, 120.0) == "—"
    assert format_stamina_eta(30, 0.0) == "—"
    # 1 小时消耗 400 体力 -> 1000 体力 2.5h, 10000 体力 25.0h
    assert format_stamina_eta(400, 3600.0) == "1k:2.5h/1w:25.0h"
    # 7分28秒(448s)消耗 27 体力 -> 1k:4.6h / 1w:46.1h
    assert format_stamina_eta(27, 448.0) == "1k:4.6h/1w:46.1h"

    async def _run() -> None:
        app = OnmyojiTUI(
            bot_factory=lambda: _FakeBot(Scene.COURTYARD),  # type: ignore[arg-type]
            log_file=None,
            queue_file=None,
        )
        async with app.run_test(size=(120, 40)) as pilot:
            now = time.monotonic()
            app._apply_snapshot(
                RuntimeSnapshot(
                    run_state=RunState.RUNNING,
                    stamina_consumed=200,
                    started_at=now - 1800.0,
                    finished_at=now,
                )
            )
            await pilot.pause()
            assert str(app.query_one("#metric-eta", Static).render()) == "耗体:1k:2.5h/1w:25.0h"

    asyncio.run(_run())


def test_tui_vim_indent_and_dedent(tmp_path) -> None:
    """验证 Vim 模式下的缩进/反缩进操作（>>、<<、>j/<j 以及 VISUAL 模式 >/< 与撤销）。"""
    from onmyoji.tui.app import CodeEditorArea

    async def _run() -> None:
        app = OnmyojiTUI(
            bot_factory=lambda: _FakeBot(Scene.COURTYARD),  # type: ignore[arg-type]
            log_file=None,
            scripts_file=tmp_path / "custom_scripts.json",
            queue_file=None,
        )
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.press("e")
            await pilot.pause()
            modal = app.screen
            editor = modal.query_one("#script-code-editor", CodeEditorArea)
            editor.focus()

            # 1. NORMAL 模式 >> 与 <<
            editor.text = "a = 1\nb = 2\nc = 3"
            editor.move_cursor((0, 0))
            await pilot.pause()

            await pilot.press(">", ">")
            await pilot.pause()
            assert editor.text == "    a = 1\nb = 2\nc = 3"
            assert editor.cursor_location == (0, 4)

            await pilot.press(">", ">")
            await pilot.pause()
            assert editor.text == "        a = 1\nb = 2\nc = 3"
            assert editor.cursor_location == (0, 8)

            await pilot.press("<", "<")
            await pilot.pause()
            assert editor.text == "    a = 1\nb = 2\nc = 3"
            assert editor.cursor_location == (0, 4)

            await pilot.press("<", "<")
            await pilot.pause()
            assert editor.text == "a = 1\nb = 2\nc = 3"
            assert editor.cursor_location == (0, 0)

            # 不足 4 空格缩进时 << 应清零而不误删代码
            editor.text = "  a = 1\nb = 2"
            editor.move_cursor((0, 0))
            await pilot.pause()
            await pilot.press("<", "<")
            await pilot.pause()
            assert editor.text == "a = 1\nb = 2"

            # 2. NORMAL 模式 >j 与 <j（缩进当前行及下一行）
            editor.text = "line1\nline2\nline3"
            editor.move_cursor((0, 0))
            await pilot.pause()
            await pilot.press(">", "j")
            await pilot.pause()
            assert editor.text == "    line1\n    line2\nline3"
            await pilot.press("<", "j")
            await pilot.pause()
            assert editor.text == "line1\nline2\nline3"

            # 3. VISUAL 模式多行 > 与 <（空行不插入尾随空格，且完成后退回 NORMAL）
            editor.text = "x = 1\n\ny = 2\nz = 3"
            editor.move_cursor((0, 0))
            await pilot.pause()
            await pilot.press("v", "j", "j", ">")
            await pilot.pause()
            assert editor.vim_mode == "NORMAL"
            assert editor.text == "    x = 1\n\n    y = 2\nz = 3"

            # 单步 u 撤销整块缩进
            await pilot.press("u")
            await pilot.pause()
            assert editor.text == "x = 1\n\ny = 2\nz = 3"

            # VISUAL 模式反缩进 <
            editor.text = "    x = 1\n    y = 2\nz = 3"
            editor.move_cursor((0, 0))
            await pilot.pause()
            await pilot.press("v", "j", "<")
            await pilot.pause()
            assert editor.vim_mode == "NORMAL"
            assert editor.text == "x = 1\ny = 2\nz = 3"

    asyncio.run(_run())


def test_tui_vim_operators_and_text_objects(tmp_path) -> None:
    """验证完善后的 Vim 操作：dw/cw/yw/ds/diw/ci\"/da(/df/r/~/%%/计数/V 行选。"""
    from onmyoji.tui.app import CodeEditorArea

    async def _run() -> None:
        app = OnmyojiTUI(
            bot_factory=lambda: _FakeBot(Scene.COURTYARD),  # type: ignore[arg-type]
            log_file=None,
            scripts_file=tmp_path / "custom_scripts.json",
            queue_file=None,
        )
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.press("e")
            await pilot.pause()

            editor = app.screen.query_one("#script-code-editor", CodeEditorArea)
            editor.focus()
            await pilot.pause()

            # 1. dw 删除单词、2dw 删除两个单词、cw 修改单词保留空格
            editor.text = "alpha beta gamma delta"
            editor.move_cursor((0, 0))
            await pilot.pause()
            await pilot.press("d", "w")
            await pilot.pause()
            assert editor.text == "beta gamma delta"
            assert editor.vim_mode == "NORMAL"

            await pilot.press("2", "d", "w")
            await pilot.pause()
            assert editor.text == "delta"

            editor.text = "foo bar baz"
            editor.move_cursor((0, 0))
            await pilot.pause()
            await pilot.press("c", "w")
            await pilot.pause()
            assert editor.vim_mode == "INSERT"
            assert editor.text == " bar baz"
            await pilot.press("escape")
            await pilot.pause()

            # 2. ds 删除句子（英文句号、中文句号、以及代码语句忽略属性点号）
            editor.text = "First sentence. Second sentence."
            editor.move_cursor((0, 2))
            await pilot.pause()
            await pilot.press("d", "s")
            await pilot.pause()
            assert editor.text == "Second sentence."

            editor.text = "第一句。第二句。"
            editor.move_cursor((0, 1))
            await pilot.pause()
            await pilot.press("d", "s")
            await pilot.pause()
            assert editor.text == "第二句。"

            editor.text = "soul_zone.run(dungeon='orochi')"
            editor.move_cursor((0, 5))
            await pilot.pause()
            await pilot.press("d", "s")
            await pilot.pause()
            assert editor.text == ""

            # 3. 文本对象：diw、ci"、da(
            editor.text = 'run_task(name="orochi", count=5)'
            editor.move_cursor((0, 2))
            await pilot.pause()
            await pilot.press("d", "i", "w")
            await pilot.pause()
            assert editor.text == '(name="orochi", count=5)'

            editor.move_cursor((0, 8))
            await pilot.pause()
            await pilot.press("c", "i", '"')
            await pilot.pause()
            assert editor.vim_mode == "INSERT"
            assert editor.text == '(name="", count=5)'
            await pilot.press("escape")
            await pilot.pause()

            editor.move_cursor((0, 4))
            await pilot.pause()
            await pilot.press("d", "a", "(")
            await pilot.pause()
            assert editor.text == ""

            # 4. f/t 查找 + df) + r 替换 + ~ 大小写切换 + 2dd + V 行选删除
            editor.text = "abc(123)xyz"
            editor.move_cursor((0, 3))
            await pilot.pause()
            await pilot.press("d", "f", ")")
            await pilot.pause()
            assert editor.text == "abcxyz"

            editor.move_cursor((0, 0))
            await pilot.pause()
            await pilot.press("r", "Z")
            await pilot.pause()
            assert editor.text == "Zbcxyz"

            await pilot.press("~")
            await pilot.pause()
            assert editor.text == "zbcxyz"

            editor.text = "a\nb\nc\nd"
            editor.move_cursor((0, 0))
            await pilot.pause()
            await pilot.press("2", "d", "d")
            await pilot.pause()
            assert editor.text == "c\nd"

            await pilot.press("V", "j", "d")
            await pilot.pause()
            assert editor.vim_mode == "NORMAL"
            assert editor.text == ""

    asyncio.run(_run())


def test_tui_oas_line_highlighter_and_smart_indent() -> None:
    from onmyoji.tui.app import _highlight_oas_line

    line = "whenever tickets full:  # 满券自动清理"
    spans = _highlight_oas_line(line)
    styles = {s for _, _, s in spans}
    assert "conditional" in styles
    assert "constant.builtin" in styles
    assert "comment" in styles
    # 验证多字节中文注释的 UTF-8 字节偏移准确
    comment_span = next((a, b) for a, b, s in spans if s == "comment")
    assert line.encode("utf-8")[comment_span[0]:comment_span[1]].decode("utf-8") == "# 满券自动清理"

    hl_action = _highlight_oas_line("explore hard (exp, drop) -> 30m")
    action_styles = {s for _, _, s in hl_action}
    assert "function.call" in action_styles
    assert "type.builtin" in action_styles
    assert "operator" in action_styles
    assert "number" in action_styles

    ir_line = _highlight_oas_line("explore.run_until(difficulty='hard')")
    ir_styles = {s for _, _, s in ir_line}
    assert "class" in ir_styles
    assert "function.call" in ir_styles
    assert "string" in ir_styles


def test_stamina_rate_estimator_priors_and_deviation_correction() -> None:
    import pytest
    from onmyoji.tui.runner import (
        CustomScriptConfig,
        StaminaRateEstimator,
        _detect_workload_overhead_flags,
        format_stamina_eta,
    )

    # 1. 纯探索速率（无额外任务先验）
    pure = StaminaRateEstimator()
    pure.begin_segment("explore", 0.0)
    # 实测 180s 消耗 30 体力 -> 6.0 s/体力
    assert pure.estimate_sec_per_stamina(live_stamina_delta=30, now=180.0) == pytest.approx(6.0)
    pure.end_segment(180.0, stamina_delta=30, tickets_gained=3)
    assert pure.estimate_sec_per_stamina() == pytest.approx(6.0)

    # 2. 探索 + 结界突破：开局即计入突破先验额外耗时 (1/9) * 20.0 ≈ 2.222 s/体力
    mixed = StaminaRateEstimator(has_raid=True)
    mixed.begin_segment("explore", 0.0)
    mixed.end_segment(180.0, stamina_delta=30, tickets_gained=3)
    expected_prior = 6.0 + (1.0 / 9.0) * 20.0
    assert mixed.estimate_sec_per_stamina() == pytest.approx(expected_prior)

    # 3. 突破实测偏差 <= 20%（如 18s/场 vs 先验 20s/场，偏差 10%）保持先验不变，避免抖动
    mixed.begin_segment("raid", 200.0)
    mixed.end_segment(290.0, raid_battles=5)  # 90 / 5 = 18.0s/场
    assert mixed.est_raid_sec_per_ticket == pytest.approx(20.0)

    # 4. 突破实测偏差 > 20%（如 36s/场，整体均摊后显著高于 20s）触发平滑修正
    mixed.begin_segment("raid", 300.0)
    mixed.end_segment(660.0, raid_battles=10)  # 累计 450s / 15场 = 30.0s/场 (偏差 50% > 20%)
    # 0.5 * 20.0 + 0.5 * 30.0 = 25.0
    assert mixed.est_raid_sec_per_ticket == pytest.approx(25.0)
    assert mixed.estimate_sec_per_stamina() == pytest.approx(6.0 + (1.0 / 9.0) * 25.0)

    # 5. 其他额外任务（业原火 / 切御魂）先验与实测大偏差修正
    extra = StaminaRateEstimator(has_sougenbi=True, has_equip=True)
    extra.begin_segment("explore", 0.0)
    extra.end_segment(300.0, stamina_delta=50, tickets_gained=5)
    prior_other = (
        StaminaRateEstimator.DEFAULT_SOUGENBI_OVERHEAD_PER_STAMINA
        + StaminaRateEstimator.DEFAULT_EQUIP_OVERHEAD_PER_STAMINA
    )
    assert extra.estimate_sec_per_stamina() == pytest.approx(6.0 + prior_other)
    # 实测其他任务共耗时 100s / 50 体力 = 2.0 s/体力（偏差远超 20%）-> 平滑修正
    extra.begin_segment("other", 300.0)
    extra.end_segment(400.0)
    assert extra.est_other_sec_per_stamina == pytest.approx(0.5 * prior_other + 0.5 * 2.0)

    # 6. 队列/脚本源码任务特征自动识别
    script_task = QueuedTask(
        task_type=TaskType.CUSTOM_SCRIPT,
        config=CustomScriptConfig(
            name="daily",
            code="equip '探索'\nexplore hard -> 30m\nwhenever tickets full:\n    raid\n",
        ),
    )
    assert _detect_workload_overhead_flags([script_task]) == (True, False, True)

    # 7. format_stamina_eta 支持外部传入综合速率 sec_per_stamina
    assert format_stamina_eta(0, 0.0, sec_per_stamina=9.0) == "1k:2.5h/1w:25.0h"


def test_queue_executor_shutdown_emulator_skips_return_courtyard_and_stops_queue() -> None:
    from onmyoji.tui.runner import CustomScriptConfig

    bot = _FakeBot(Scene.COURTYARD)
    controller = ExecutionController()
    shutdown_calls: list[object] = []
    realm_ran: list[bool] = []

    class StubExplore:
        def __init__(self, b, cfg, sleep_fn=None) -> None:
            self.cfg = cfg

        def run(self) -> ExplorationStats:
            return ExplorationStats(
                chapters_completed=1,
                battles_completed=2,
                stamina_consumed=6,
                stopped_scene=Scene.EXPLORATION_MAP,
                stop_reason=StopReason.MAX_CHAPTERS_REACHED,
            )

    class StubRealm:
        def __init__(self, b, cfg, sleep_fn=None) -> None:
            self.cfg = cfg

        def run(self) -> RealmRaidStats:
            realm_ran.append(True)
            return RealmRaidStats()

    tasks = [
        QueuedTask(
            task_type=TaskType.CUSTOM_SCRIPT,
            config=CustomScriptConfig(
                name="timed_shutdown",
                code="explore hard for 1 chapter\nfinally:\n    shutdown\n",
            ),
        ),
        QueuedTask(
            task_type=TaskType.REALM_RAID,
            config=build_default_realm_config(max_rounds=1),
        ),
    ]

    executor = QueueExecutor(
        lambda: bot,  # type: ignore[arg-type]
        controller,
        explore_runner_factory=StubExplore,
        realm_runner_factory=StubRealm,
        return_to_courtyard_on_finish=True,
        shutdown_emulator_fn=lambda dev: shutdown_calls.append(dev) or True,
    )
    snap = executor.run_queue(tasks)

    assert len(shutdown_calls) == 1
    assert realm_ran == []
    assert Scene.COURTYARD not in bot.navigated
    assert tasks[0].status is TaskStatus.COMPLETED
    assert tasks[1].status is TaskStatus.PENDING
    assert snap.current_scene == "已关机"
    assert snap.last_stop_reason == "模拟器已关机"
    assert "模拟器已关机" in snap.progress_text


def test_tui_select_overlay_preserves_full_cjk_option_labels() -> None:
    """展开任务下拉菜单时，底层表单控件边界不得切碎顶层中文宽字符。"""
    async def _run() -> None:
        app = OnmyojiTUI(
            bot_factory=lambda: _FakeBot(Scene.COURTYARD),  # type: ignore[arg-type]
            log_file=None,
            queue_file=None,
        )
        async with app.run_test(size=(90, 28)) as pilot:
            sel = app.query_one("#select-task-type", Select)
            sel.value = TaskType.REALM_RAID.value
            await pilot.pause()
            sel.expanded = True
            await pilot.pause()

            strips = app.screen._compositor.render_strips(app.screen.size)
            rendered = "\n".join(strip.text for strip in strips)
            for label in ("探索副本", "结界突破", "御魂副本", "装备御魂"):
                assert label in rendered, f"下拉选项中文字符被截断，缺少 {label!r}"

    asyncio.run(_run())


def test_tui_remote_control_modal_shortcut_preserves_layout(tmp_path) -> None:
    """按 r 打开手机远程遥控弹窗，不破坏原有 TUI 主界面布局。"""
    from onmyoji.tui.app import RemoteControlModal

    async def _run() -> None:
        app = OnmyojiTUI(
            bot_factory=lambda: _FakeBot(Scene.COURTYARD),  # type: ignore[arg-type]
            log_file=None,
            scripts_file=tmp_path / "scripts.json",
            queue_file=None,
        )
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.pause()
            # 原有主界面结构保持不变
            assert app.query_one("#main-tabs", TabbedContent).active == "tab-dashboard"
            assert app.query_one("#config-scroll") is not None
            assert app.query_one("#queue-list", ListView) is not None

            # 按 r 弹出远程遥控弹窗
            await pilot.press("r")
            await pilot.pause()
            assert isinstance(app.screen, RemoteControlModal)
            assert app.screen.query_one("#btn-remote-toggle", Button) is not None
            assert app.screen.query_one("#remote-status-line") is not None

            # Esc 正常关闭回到主界面
            await pilot.press("escape")
            await pilot.pause()
            assert not isinstance(app.screen, RemoteControlModal)

    asyncio.run(_run())


def test_queue_executor_skips_intro_when_game_already_running_on_unknown_animation() -> None:
    """手动点开游戏正在放开场动画时（game_launched=False 且处于 UNKNOWN），应主动点击跳过并进入庭院。"""
    from onmyoji.humanizer import HumanBehaviorGuard, HumanizerConfig
    from onmyoji.types.types import Point, Size

    class _FakeCtrl:
        def __init__(self, on_click) -> None:
            self.device = object()
            self.clicks: list[Point] = []
            self._on_click = on_click

        def click(self, pt: Point, size: Size) -> Point:
            self.clicks.append(pt)
            self._on_click(pt)
            return pt

    class _IntroBot:
        def __init__(self) -> None:
            self.current_scene = Scene.UNKNOWN
            self.navigated: list[Scene] = []
            self.controller = _FakeCtrl(self._handle_click)

        def _handle_click(self, _pt: Point) -> None:
            if self.current_scene == Scene.UNKNOWN:
                self.current_scene = Scene.TITLE_SCREEN

        def detect_current_scene(self) -> tuple[Scene, np.ndarray]:
            return self.current_scene, np.zeros((900, 1600, 3), dtype=np.uint8)

        def navigate_to(self, target: Scene) -> None:
            self.navigated.append(target)
            self.current_scene = target

    bot = _IntroBot()
    controller = ExecutionController()

    class StubExplore:
        def __init__(self, b, cfg, sleep_fn=None) -> None:
            self.cfg = cfg

        def run(self) -> ExplorationStats:
            return ExplorationStats(
                chapters_completed=1,
                battles_completed=1,
                stamina_consumed=3,
                stopped_scene=Scene.EXPLORATION_MAP,
                stop_reason=StopReason.MAX_CHAPTERS_REACHED,
            )

    guard = HumanBehaviorGuard(HumanizerConfig(enabled=False))
    guard.sample_intro_skip_initial_delay = lambda: 0.0  # type: ignore[method-assign]
    guard.sample_intro_skip_retry_interval = lambda: 0.0  # type: ignore[method-assign]
    guard.should_trigger_intro_skip_rage_click = lambda: False  # type: ignore[method-assign]
    tasks = [
        QueuedTask(
            task_type=TaskType.EXPLORATION,
            config=build_default_exploration_config(difficulty="困难", max_chapters=1),
        )
    ]

    executor = QueueExecutor(
        lambda: bot,  # type: ignore[arg-type]
        controller,
        explore_runner_factory=StubExplore,
        human_guard=guard,
        ensure_game_running_fn=lambda dev, sleep_fn=None: (False, "com.netease.onmyoji"),
        game_boot_timeout=5.0,
    )
    snap = executor.run_queue(tasks)

    assert len(bot.controller.clicks) >= 1
    assert Scene.COURTYARD in bot.navigated
    assert Scene.EXPLORATION_MAP in bot.navigated
    assert tasks[0].status is TaskStatus.COMPLETED
    assert snap.completed_tasks == 1


def test_navigate_with_control_actively_recovers_during_prolonged_unknown() -> None:
    """导航等待期间若长时间处于 UNKNOWN（如动画/弹窗遮挡），应主动调用 recover_from_unknown_scene 脱困。"""
    from onmyoji.tui.runner import _navigate_with_control

    class _RecoverBot:
        def __init__(self) -> None:
            self.current_scene = Scene.UNKNOWN
            self.recover_calls = 0
            self.navigated: list[Scene] = []

        def detect_current_scene(self) -> tuple[Scene, np.ndarray]:
            return self.current_scene, np.zeros((900, 1600, 3), dtype=np.uint8)

        def recover_from_unknown_scene(self, *, max_steps: int = 4, step_delay: float = 0.5) -> Scene:
            self.recover_calls += 1
            self.current_scene = Scene.COURTYARD
            return self.current_scene

        def navigate_to(self, target: Scene) -> None:
            self.navigated.append(target)
            self.current_scene = target

    bot = _RecoverBot()
    controller = ExecutionController()
    _navigate_with_control(
        bot,
        Scene.EXPLORATION_MAP,
        controller,
        scene_wait_timeout=3.0,
        unknown_recover_after=0.0,
        unknown_recover_interval=0.5,
    )
    assert bot.recover_calls == 1
    assert bot.navigated == [Scene.EXPLORATION_MAP]

