"""阴阳师自动化精简 TUI 控制台（基于 Textual）。

特性：
- 内置两项即用任务（探索、结界突破），支持「简单配置」与「复杂配置」切换；
- 内置安全自定义脚本解释器（DSL），按 `e` 弹出编辑窗口编写并保存自定义配置，
  保存后与内置任务一样可直接选择并添加到「执行顺序」队列；
- 支持按任意顺序编排多个任务（上移 / 下移 / 删除 / 清空）；
- 提供清晰的运行开关按钮（启动/停止）与运行中暂停 / 继续控制；
- 默认展示精简明确的实时状态（场景、战绩、体力、突破券、动作进度），
  日志默认隐藏，切换至「运行日志」页签才显示；
- 紧凑响应式布局，支持小尺寸终端与双方向平滑滚动。
"""

from __future__ import annotations

from collections import deque
import logging
from pathlib import Path
import re
import threading
import time
from typing import Callable, Literal, Optional

from rich.text import Text
from textual import events, on
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, ScrollableContainer, Vertical
from textual.screen import ModalScreen
from textual.widgets import (
    Button,
    Checkbox,
    Footer,
    Input,
    Label,
    ListItem,
    ListView,
    Markdown,
    OptionList,
    RichLog,
    Select,
    Static,
    TabbedContent,
    TabPane,
    TextArea,
)
from textual.widgets.option_list import Option
from textual.widgets.text_area import Selection

from onmyoji.bot import Bot
from onmyoji.capturer import ADBCapturer
from onmyoji.controller import create_controller
from onmyoji.debug_recorder import DebugFlightRecorder
from onmyoji.dsl import (
    CompletionItem,
    DEFAULT_SCRIPTS_FILE,
    DEFAULT_SCRIPT_TEMPLATE,
    SCRIPT_API_DOCS,
    ScriptStore,
    ScriptSyntaxError,
    get_code_hint,
    get_completions,
    validate_script,
)
from onmyoji.dsl_frontend import is_high_level_dsl
from onmyoji.humanizer import HumanBehaviorGuard
from onmyoji.logger import DEFAULT_LOG_FILE, ROOT_LOGGER_NAME, get_logger, setup_logging
from onmyoji.scheduler import (
    AutoScheduleManager,
    DEFAULT_SCHEDULE_STATE_FILE,
    ScheduleProfile,
    normalize_schedule_profile,
)
from onmyoji.tasks import (
    AWAKENING_STAGE_OPTIONS,
    AwakeningDungeon,
    BonusType,
    MonsterBuff,
    SoulDungeon,
    stamina_cost_for_awakening_stage,
    stamina_cost_for_stage,
)
from onmyoji.tui.queue_store import DEFAULT_QUEUE_FILE, QueueStore
from onmyoji.tui.runner import (
    ConfigMode,
    CustomScriptConfig,
    ExecutionController,
    QueuedTask,
    QueueExecutor,
    RunState,
    RuntimeSnapshot,
    TUILogHandler,
    TaskStatus,
    TaskType,
    build_default_awakening_zone_config,
    build_default_equip_souls_config,
    build_default_exploration_config,
    build_default_realm_config,
    build_default_secret_zone_config,
    build_default_shikigami_challenge_config,
    build_default_soul_zone_config,
    build_default_wanted_quests_config,
    format_stamina_display,
    format_stamina_eta,
)
from onmyoji.types.types import Point

logger = get_logger("tui.app")

_SCRIPT_SELECT_PREFIX = "script:"
_TEXTUAL_CUTS_PATCHED = False


def _install_textual_cjk_overlay_fix() -> None:
    """修复 Textual 合成器被遮挡控件边界切碎顶层中文宽字符的问题。

    Textual 默认会收集同一行上所有控件（包括已被下拉菜单/弹窗完全遮挡的底层控件）
    的左右 X 坐标作为 `cuts`，并在绘制顶层悬浮层时按这些底层边界切分 `Strip`。
    一旦切分点恰好落在顶层 2 格宽的中文字符中间，该字符会被直接替换为空格（显示少字）。
    改为按从前到后的遮挡顺序忽略已被上层完全覆盖的内部切分点，即可彻底避免所有
    下拉菜单与悬浮层的中文截断。
    """
    global _TEXTUAL_CUTS_PATCHED
    if _TEXTUAL_CUTS_PATCHED:
        return
    try:
        from textual._compositor import Compositor
        from textual.geometry import Region
    except Exception:
        return
    if not hasattr(Compositor, "cuts"):
        return

    def _occluded_aware_cuts(self: Compositor) -> list[list[int]]:
        if self._cuts is not None:
            return self._cuts

        width, height = self.size
        cuts: list[list[int]] = [[0, width] for _ in range(height)]
        covered: list[list[tuple[int, int]]] = [[] for _ in range(height)]

        intersection = Region.intersection

        for region, clip in self.visible_widgets.values():
            x, y, region_width, region_height = intersection(region, clip)
            if region_width and region_height:
                x2 = x + region_width
                row_start = max(0, y)
                row_end = min(height, y + region_height)
                for row in range(row_start, row_end):
                    row_cov = covered[row]
                    row_cuts = cuts[row]
                    if not any(a < x < b for a, b in row_cov):
                        row_cuts.append(x)
                    if not any(a < x2 < b for a, b in row_cov):
                        row_cuts.append(x2)
                    row_cov.append((x, x2))

        self._cuts = [sorted(set(line_cuts)) for line_cuts in cuts]
        return self._cuts

    Compositor.cuts = property(_occluded_aware_cuts)  # type: ignore[assignment]
    _TEXTUAL_CUTS_PATCHED = True


_install_textual_cjk_overlay_fix()


def _default_bot_factory(*, sleep_fn: Callable[[float], None] = time.sleep) -> Bot:
    from onmyoji.device import connect_adb_device

    device = connect_adb_device(auto_launch_emulator=True, sleep_fn=sleep_fn)
    return Bot(ADBCapturer(device), create_controller(device))


def _parse_int(raw: str, default: int, *, minimum: int = 0) -> int:
    text = raw.strip()
    if not text:
        return default
    try:
        return max(minimum, int(text))
    except ValueError:
        return default


def _parse_optional_int(raw: str, *, minimum: int = 1) -> Optional[int]:
    text = raw.strip()
    if not text:
        return None
    try:
        val = int(text)
        return val if val >= minimum else None
    except ValueError:
        return None


def _parse_float(raw: str, default: float, *, minimum: float = 0.0) -> float:
    text = raw.strip()
    if not text:
        return default
    try:
        return max(minimum, float(text))
    except ValueError:
        return default


def _elapsed_seconds(
    started_at: Optional[float], finished_at: Optional[float] = None
) -> float:
    if started_at is None:
        return 0.0
    end = finished_at if finished_at is not None else time.monotonic()
    return max(0.0, end - started_at)


def _format_duration(
    started_at: Optional[float], finished_at: Optional[float] = None
) -> str:
    if started_at is None:
        return "00:00:00"
    elapsed = int(_elapsed_seconds(started_at, finished_at))
    h, rem = divmod(elapsed, 3600)
    m, s = divmod(rem, 60)
    return f"{h:02d}:{m:02d}:{s:02d}"


class TaskQueueItem(ListItem):
    """执行顺序列表中的单个任务项。"""

    def __init__(self, index: int, task: QueuedTask) -> None:
        super().__init__()
        self.task_index = index
        self.queued_task = task

    def compose(self) -> ComposeResult:
        badge_style = {
            TaskStatus.PENDING: "#8b949e",
            TaskStatus.RUNNING: "bold #3fb950",
            TaskStatus.PAUSED: "bold #d29922",
            TaskStatus.COMPLETED: "bold #58a6ff",
            TaskStatus.STOPPED: "#f85149",
            TaskStatus.FAILED: "bold #f85149",
        }[self.queued_task.status]

        line = Text()
        line.append(f"{self.task_index + 1:02d} ", style="bold #d4a373")
        line.append(f"{self.queued_task.task_type.label} ", style="bold #e6edf3")
        line.append(self.queued_task.config_summary(), style="#c9d1d9")
        line.append(" ")
        line.append(f"●{self.queued_task.status.value}", style=badge_style)
        if self.queued_task.result_summary:
            line.append(f" ({self.queued_task.result_summary})", style="#8b949e")
        yield Static(line)


from onmyoji.tui.code_editor import (  # noqa: E402,F401
    _DSL_TASK_NAMES,
    _DSL_STATE_NAMES,
    _DSL_ACTION_NAMES,
    _DSL_MODIFIER_NAMES,
    _DSL_KEYWORDS,
    _DSL_WORD_OPS,
    _OAS_TOKEN_RE,
    _highlight_oas_line,
    CodeEditorArea,
)
from onmyoji.tui.modals import (  # noqa: E402,F401
    RemoteControlModal,
    ScriptEditorModal,
)
from onmyoji.tui.theme import ONMYOJI_TUI_CSS  # noqa: E402

class OnmyojiTUI(App[None]):
    """阴阳师自动化精简 TUI 主界面。"""

    TITLE = "阴阳师 · 自动化控制台"
    CSS = ONMYOJI_TUI_CSS

    BINDINGS = [
        Binding("1", "show_dashboard", "概览", show=True),
        Binding("2", "show_logs", "日志", show=True),
        Binding("e", "open_script_editor", "脚本", show=True),
        Binding("r", "open_remote_modal", "遥控", show=True),
        Binding("a", "add_task", "添加", show=True),
        Binding("p", "toggle_pause", "暂停", show=True),
        Binding("q", "quit_app", "退出", show=True),
    ]

    def __init__(
        self,
        *,
        bot_factory: Callable[[], Bot] = _default_bot_factory,
        explore_runner_factory=None,
        realm_runner_factory=None,
        soul_zone_runner_factory=None,
        awakening_zone_runner_factory=None,
        secret_zone_runner_factory=None,
        shikigami_challenge_runner_factory=None,
        wanted_quests_runner_factory=None,
        equip_souls_runner_factory=None,
        log_file: Optional[Path] = DEFAULT_LOG_FILE,
        scripts_file: Optional[Path] = DEFAULT_SCRIPTS_FILE,
        queue_file: Optional[Path] = DEFAULT_QUEUE_FILE,
        schedule_state_file: Optional[Path] = DEFAULT_SCHEDULE_STATE_FILE,
        human_guard: Optional[HumanBehaviorGuard] = None,
    ) -> None:
        super().__init__()
        self._bot_factory = bot_factory
        self._explore_factory = explore_runner_factory
        self._realm_factory = realm_runner_factory
        self._soul_zone_factory = soul_zone_runner_factory
        self._awakening_zone_factory = awakening_zone_runner_factory
        self._secret_zone_factory = secret_zone_runner_factory
        self._shikigami_challenge_factory = shikigami_challenge_runner_factory
        self._wanted_quests_factory = wanted_quests_runner_factory
        self._equip_souls_factory = equip_souls_runner_factory
        self._log_file = log_file
        self._schedule_state_file = schedule_state_file
        self._human_guard = human_guard
        self._script_store = ScriptStore(scripts_file)
        self._queue_store = QueueStore(queue_file)

        self._tasks, self._return_to_courtyard = self._queue_store.load(
            script_store=self._script_store
        )
        self._schedule_profile: ScheduleProfile = (
            self._queue_store.load_schedule_profile()
        )
        self._active_schedule_manager: Optional[AutoScheduleManager] = None
        self._snapshot = RuntimeSnapshot(
            schedule_profile=self._schedule_profile.label,
        )
        self._controller = ExecutionController()
        self._worker: Optional[threading.Thread] = None
        self._live_log_progress: Optional[str] = None

        self._log_level_filter: int = logging.INFO
        self._log_buffer: deque[tuple[int, str]] = deque(maxlen=1500)
        self._tui_log_handler: Optional[TUILogHandler] = None
        self._notice_timer = None
        self._remote_manager: Optional[object] = None

    def _build_task_type_options(self) -> list[tuple[str, str]]:
        options: list[tuple[str, str]] = [
            ("探索副本", TaskType.EXPLORATION.value),
            ("结界突破", TaskType.REALM_RAID.value),
            ("御魂副本", TaskType.SOUL_ZONE.value),
            ("觉醒材料", TaskType.AWAKENING_ZONE.value),
            ("悬赏封印", TaskType.WANTED_QUESTS.value),
            ("秘闻副本", TaskType.SECRET_ZONE.value),
            ("式神挑战", TaskType.SHIKIGAMI_CHALLENGE.value),
            ("装备御魂", TaskType.EQUIP_SOULS.value),
        ]
        for script in self._script_store.list_all():
            options.append((f"📜 {script.name}", f"{_SCRIPT_SELECT_PREFIX}{script.name}"))
        return options

    def compose(self) -> ComposeResult:
        with Horizontal(id="top-bar"):
            yield Static("◈ 阴阳师", id="brand-title")
            yield Button(
                "▶ 启动运行",
                id="btn-run-toggle",
                variant="success",
                compact=True,
            )
            yield Button(
                "暂停",
                id="btn-pause",
                variant="warning",
                disabled=True,
                compact=True,
            )
            yield Select(
                [
                    ("模式:保守", ScheduleProfile.LIGHT.value),
                    ("模式:标准", ScheduleProfile.AUTO.value),
                    ("模式:高强", ScheduleProfile.EVENT.value),
                ],
                value=self._schedule_profile.value,
                allow_blank=False,
                compact=True,
                id="select-schedule-profile",
            )
            yield Static("", id="top-spacer")
            yield Static("● 待机", id="top-state-pill")

        with TabbedContent(initial="tab-dashboard", id="main-tabs"):
            with TabPane("概览与编排", id="tab-dashboard"):
                # 精简但明确的关键状态栏（3 行：状态/任务/场景/耗时 + 战绩/体力/券/原因 + 独占整行实时进度）
                with Vertical(id="status-card"):
                    with Horizontal(classes="status-row"):
                        yield Static("状态:待机", id="metric-state", classes="metric")
                        yield Static("任务:—", id="metric-task", classes="metric")
                        yield Static("场景:—", id="metric-scene", classes="metric")
                        yield Static("耗时:00:00:00", id="metric-elapsed", classes="metric-last")
                    with Horizontal(classes="status-row"):
                        yield Static("战:0", id="metric-battles", classes="metric")
                        yield Static("体力:—", id="metric-stamina", classes="metric")
                        yield Static("突破券:—", id="metric-tickets", classes="metric")
                        yield Static("停止:—", id="metric-reason", classes="metric-last")
                    with Horizontal(classes="status-row"):
                        yield Static("进度:等待启动", id="metric-progress")
                        yield Static("耗体:—", id="metric-eta")

                with Horizontal(id="workspace"):
                    # 左侧：任务配置（内置玩家常用参数 + 自定义脚本）
                    with Vertical(id="config-card"):
                        with Horizontal(classes="card-header"):
                            yield Static("配置", classes="card-title")
                            yield Select(
                                self._build_task_type_options(),
                                value=TaskType.EXPLORATION.value,
                                allow_blank=False,
                                compact=True,
                                id="select-task-type",
                            )

                        with ScrollableContainer(id="config-scroll"):
                            # --- 探索配置表单 ---
                            with Vertical(id="form-explore"):
                                with Horizontal(classes="form-row"):
                                    yield Label("章节难度", classes="field-label")
                                    yield Select(
                                        [("困难", "困难"), ("普通", "普通")],
                                        value="困难",
                                        allow_blank=False,
                                        compact=True,
                                        id="exp-difficulty",
                                        classes="field-input",
                                    )
                                with Horizontal(classes="form-row"):
                                    yield Label("刷取轮数", classes="field-label")
                                    yield Input(
                                        value="2",
                                        placeholder="0=不限",
                                        compact=True,
                                        id="exp-max-chapters",
                                        classes="field-input",
                                    )
                                with Horizontal(classes="form-row"):
                                    yield Label("体力上限", classes="field-label")
                                    yield Input(
                                        value="",
                                        placeholder="留空不限",
                                        compact=True,
                                        id="exp-max-stamina",
                                        classes="field-input",
                                    )
                                with Horizontal(classes="buff-row"):
                                    yield Label("目标Buff", classes="field-label")
                                    yield Checkbox("经验", value=False, compact=True, id="exp-buff-exp")
                                    yield Checkbox("金币", value=False, compact=True, id="exp-buff-coin")
                                    yield Checkbox("掉落", value=False, compact=True, id="exp-buff-drop")
                                with Horizontal(classes="form-row"):
                                    yield Label("使用阵容", classes="field-label")
                                    yield Input(
                                        value="",
                                        placeholder="留空不切，如:分组/阵容或阵容名",
                                        compact=True,
                                        id="exp-preset-team",
                                        classes="field-input",
                                    )
                                with Horizontal(classes="buff-row"):
                                    yield Label("自动加成", classes="field-label")
                                    yield Checkbox("金币50%", value=False, compact=True, id="exp-bonus-coin50")
                                    yield Checkbox("金币100%", value=False, compact=True, id="exp-bonus-coin100")
                                with Horizontal(classes="buff-row"):
                                    yield Label("", classes="field-label")
                                    yield Checkbox("经验100%", value=False, compact=True, id="exp-bonus-exp100")
                                    yield Checkbox("经验50%", value=False, compact=True, id="exp-bonus-exp50")
                                with Horizontal(classes="form-row"):
                                    yield Label("满券停止", classes="field-label")
                                    yield Checkbox(
                                        "30/30 自动停",
                                        value=True,
                                        compact=True,
                                        id="exp-stop-full-tickets",
                                    )



                            # --- 结界突破配置表单 ---
                            with Vertical(id="form-realm", classes="hidden"):
                                with Horizontal(classes="form-row"):
                                    yield Label("刷取轮数", classes="field-label")
                                    yield Input(
                                        value="0",
                                        placeholder="0=清光突破券",
                                        compact=True,
                                        id="realm-max-rounds",
                                        classes="field-input",
                                    )
                                with Horizontal(classes="form-row"):
                                    yield Label("同人最多试", classes="field-label")
                                    yield Input(
                                        value="2",
                                        compact=True,
                                        id="realm-max-attempts",
                                        classes="field-input",
                                    )
                                with Horizontal(classes="form-row"):
                                    yield Label("败即刷新", classes="field-label")
                                    yield Checkbox(
                                        "达上限即刷新",
                                        value=True,
                                        compact=True,
                                        id="realm-refresh-on-fail",
                                    )
                                with Horizontal(classes="form-row"):
                                    yield Label("最少留券", classes="field-label")
                                    yield Input(
                                        value="1",
                                        compact=True,
                                        id="realm-min-tickets",
                                        classes="field-input",
                                    )
                                with Horizontal(classes="form-row"):
                                    yield Label("使用阵容", classes="field-label")
                                    yield Input(
                                        value="",
                                        placeholder="留空不切，如:分组/阵容或阵容名",
                                        compact=True,
                                        id="realm-preset-team",
                                        classes="field-input",
                                    )
                                with Horizontal(classes="buff-row"):
                                    yield Label("自动加成", classes="field-label")
                                    yield Checkbox("金币50%", value=False, compact=True, id="realm-bonus-coin50")
                                    yield Checkbox("金币100%", value=False, compact=True, id="realm-bonus-coin100")
                                with Horizontal(classes="buff-row"):
                                    yield Label("", classes="field-label")
                                    yield Checkbox("经验100%", value=False, compact=True, id="realm-bonus-exp100")
                                    yield Checkbox("经验50%", value=False, compact=True, id="realm-bonus-exp50")



                            # --- 御魂副本配置表单 ---
                            with Vertical(id="form-soul-zone", classes="hidden"):
                                with Horizontal(classes="form-row"):
                                    yield Label("御魂副本", classes="field-label")
                                    yield Select(
                                        [
                                            ("八岐大蛇", SoulDungeon.OROCHI.value),
                                            ("业原火", SoulDungeon.SOUGENBI.value),
                                            ("日轮之陨", SoulDungeon.HIMIKO.value),
                                            ("永生之海", SoulDungeon.SEA.value),
                                        ],
                                        value=SoulDungeon.OROCHI.value,
                                        allow_blank=False,
                                        compact=True,
                                        id="soul-dungeon",
                                        classes="field-input",
                                    )
                                with Horizontal(classes="form-row"):
                                    yield Label("目标层数", classes="field-label")
                                    yield Select(
                                        list(SoulDungeon.OROCHI.stage_options),
                                        value=SoulDungeon.OROCHI.default_stage,
                                        allow_blank=False,
                                        compact=True,
                                        id="soul-stage",
                                        classes="field-input",
                                    )
                                with Horizontal(classes="form-row"):
                                    yield Label("刷取场数", classes="field-label")
                                    yield Input(
                                        value="20",
                                        placeholder="0=不限",
                                        compact=True,
                                        id="soul-max-battles",
                                        classes="field-input",
                                    )
                                with Horizontal(classes="form-row"):
                                    yield Label("体力上限", classes="field-label")
                                    yield Input(
                                        value="",
                                        placeholder="留空不限",
                                        compact=True,
                                        id="soul-max-stamina",
                                        classes="field-input",
                                    )
                                with Horizontal(classes="form-row"):
                                    yield Label("使用阵容", classes="field-label")
                                    yield Input(
                                        value="",
                                        placeholder="留空不切，如:分组/阵容或阵容名",
                                        compact=True,
                                        id="soul-preset-team",
                                        classes="field-input",
                                    )
                                with Horizontal(classes="buff-row"):
                                    yield Label("自动加成", classes="field-label")
                                    yield Checkbox("御魂", value=False, compact=True, id="soul-bonus-soul")
                                    yield Checkbox("金币50%", value=False, compact=True, id="soul-bonus-coin50")
                                    yield Checkbox("金币100%", value=False, compact=True, id="soul-bonus-coin100")
                                with Horizontal(classes="buff-row"):
                                    yield Label("", classes="field-label")
                                    yield Checkbox("经验100%", value=False, compact=True, id="soul-bonus-exp100")
                                    yield Checkbox("经验50%", value=False, compact=True, id="soul-bonus-exp50")
                                with Horizontal(classes="form-row"):
                                    yield Label("满仓停止", classes="field-label")
                                    yield Checkbox(
                                        "御魂满仓停",
                                        value=True,
                                        compact=True,
                                        id="soul-stop-storage-full",
                                    )

                            # --- 觉醒材料配置表单 ---
                            with Vertical(id="form-awakening-zone", classes="hidden"):
                                with Horizontal(classes="form-row"):
                                    yield Label("目标麒麟", classes="field-label")
                                    yield Select(
                                        [
                                            ("火麒麟", AwakeningDungeon.FIRE.value),
                                            ("风麒麟", AwakeningDungeon.WIND.value),
                                            ("水麒麟", AwakeningDungeon.WATER.value),
                                            ("雷麒麟", AwakeningDungeon.THUNDER.value),
                                        ],
                                        value=AwakeningDungeon.FIRE.value,
                                        allow_blank=False,
                                        compact=True,
                                        id="awakening-dungeon",
                                        classes="field-input",
                                    )
                                with Horizontal(classes="form-row"):
                                    yield Label("目标层数", classes="field-label")
                                    yield Select(
                                        list(AWAKENING_STAGE_OPTIONS),
                                        value="拾层",
                                        allow_blank=False,
                                        compact=True,
                                        id="awakening-stage",
                                        classes="field-input",
                                    )
                                with Horizontal(classes="form-row"):
                                    yield Label("刷取场数", classes="field-label")
                                    yield Input(
                                        value="20",
                                        placeholder="0=不限",
                                        compact=True,
                                        id="awakening-max-battles",
                                        classes="field-input",
                                    )
                                with Horizontal(classes="form-row"):
                                    yield Label("体力上限", classes="field-label")
                                    yield Input(
                                        value="",
                                        placeholder="留空不限",
                                        compact=True,
                                        id="awakening-max-stamina",
                                        classes="field-input",
                                    )
                                with Horizontal(classes="form-row"):
                                    yield Label("使用阵容", classes="field-label")
                                    yield Input(
                                        value="",
                                        placeholder="留空不切，如:分组/阵容或阵容名",
                                        compact=True,
                                        id="awakening-preset-team",
                                        classes="field-input",
                                    )
                                with Horizontal(classes="buff-row"):
                                    yield Label("自动加成", classes="field-label")
                                    yield Checkbox("觉醒", value=False, compact=True, id="awakening-bonus-awakening")
                                    yield Checkbox("金币50%", value=False, compact=True, id="awakening-bonus-coin50")
                                    yield Checkbox("金币100%", value=False, compact=True, id="awakening-bonus-coin100")
                                with Horizontal(classes="buff-row"):
                                    yield Label("", classes="field-label")
                                    yield Checkbox("经验100%", value=False, compact=True, id="awakening-bonus-exp100")
                                    yield Checkbox("经验50%", value=False, compact=True, id="awakening-bonus-exp50")

                            # --- 悬赏封印配置表单 ---
                            with Vertical(id="form-wanted-quests", classes="hidden"):
                                with Horizontal(classes="form-row"):
                                    yield Label("最多悬赏", classes="field-label")
                                    yield Input(
                                        value="4",
                                        placeholder="1~4",
                                        compact=True,
                                        id="wanted-max-bounties",
                                        classes="field-input",
                                    )
                                with Horizontal(classes="form-row"):
                                    yield Label("总战斗上限", classes="field-label")
                                    yield Input(
                                        value="0",
                                        placeholder="0=不限",
                                        compact=True,
                                        id="wanted-max-battles",
                                        classes="field-input",
                                    )
                                with Horizontal(classes="form-row"):
                                    yield Label("使用阵容", classes="field-label")
                                    yield Input(
                                        value="",
                                        placeholder="留空沿用各副本当前阵容",
                                        compact=True,
                                        id="wanted-preset-team",
                                        classes="field-input",
                                    )
                                with Horizontal(classes="buff-row"):
                                    yield Label("出处策略", classes="field-label")
                                    yield Checkbox("跳过妖气封印", value=True, compact=True, id="wanted-skip-demon-seal")
                                    yield Checkbox("允许式神挑战券", value=True, compact=True, id="wanted-allow-ticket")

                            # --- 秘闻副本配置表单 ---
                            with Vertical(id="form-secret-zone", classes="hidden"):
                                with Horizontal(classes="form-row"):
                                    yield Label("秘闻名称", classes="field-label")
                                    yield Input(
                                        value="",
                                        placeholder="留空=左上每周百战/竞速",
                                        compact=True,
                                        id="secret-zone-name",
                                        classes="field-input",
                                    )
                                with Horizontal(classes="form-row"):
                                    yield Label("目标层数", classes="field-label")
                                    yield Input(
                                        value="",
                                        placeholder="留空=当前高亮层(如:壹~拾)",
                                        compact=True,
                                        id="secret-zone-stage",
                                        classes="field-input",
                                    )
                                with Horizontal(classes="form-row"):
                                    yield Label("战斗次数", classes="field-label")
                                    yield Input(
                                        value="10",
                                        placeholder="0=不限",
                                        compact=True,
                                        id="secret-zone-max-battles",
                                        classes="field-input",
                                    )
                                with Horizontal(classes="form-row"):
                                    yield Label("使用阵容", classes="field-label")
                                    yield Input(
                                        value="",
                                        placeholder="留空不切，如:分组/阵容",
                                        compact=True,
                                        id="secret-zone-preset-team",
                                        classes="field-input",
                                    )
                                with Horizontal(classes="buff-row"):
                                    yield Label("战败策略", classes="field-label")
                                    yield Checkbox("战败即停止", value=True, compact=True, id="secret-zone-stop-defeat")

                            # --- 式神挑战配置表单 ---
                            with Vertical(id="form-shikigami-challenge", classes="hidden"):
                                with Horizontal(classes="form-row"):
                                    yield Label("章节名称", classes="field-label")
                                    yield Input(
                                        value="",
                                        placeholder="留空=当前章节(如:第五章)",
                                        compact=True,
                                        id="shikigami-chapter-name",
                                        classes="field-input",
                                    )
                                with Horizontal(classes="form-row"):
                                    yield Label("式神名称", classes="field-label")
                                    yield Input(
                                        value="",
                                        placeholder="留空=当前选中式神",
                                        compact=True,
                                        id="shikigami-target-name",
                                        classes="field-input",
                                    )
                                with Horizontal(classes="form-row"):
                                    yield Label("挑战次数", classes="field-label")
                                    yield Input(
                                        value="1",
                                        placeholder="消耗挑战券次数",
                                        compact=True,
                                        id="shikigami-max-battles",
                                        classes="field-input",
                                    )
                                with Horizontal(classes="form-row"):
                                    yield Label("使用阵容", classes="field-label")
                                    yield Input(
                                        value="",
                                        placeholder="留空不切，如:分组/阵容",
                                        compact=True,
                                        id="shikigami-preset-team",
                                        classes="field-input",
                                    )

                            # --- 装备御魂配置表单 ---
                            with Vertical(id="form-equip-souls", classes="hidden"):
                                with Horizontal(classes="form-row"):
                                    yield Label("分组名称", classes="field-label")
                                    yield Input(
                                        value="",
                                        placeholder="留空=当前分组(如:常用/御魂)",
                                        compact=True,
                                        id="equip-group-name",
                                        classes="field-input",
                                    )
                                with Horizontal(classes="form-row"):
                                    yield Label("阵容名称", classes="field-label")
                                    yield Input(
                                        value="",
                                        placeholder="必填(如:常用输出/魂土)",
                                        compact=True,
                                        id="equip-team-name",
                                        classes="field-input",
                                    )



                            # --- 自定义脚本预览区（选中已保存脚本时显示） ---
                            with Vertical(id="form-script", classes="hidden"):
                                yield Static("", id="script-preview")
                                yield Button(
                                    "✎ 编辑此脚本 (e)",
                                    id="btn-edit-current-script",
                                    compact=True,
                                )

                        yield Button(
                            "+ 添加到执行顺序",
                            id="btn-add-task",
                            variant="primary",
                            compact=True,
                        )

                    # 右侧：执行顺序队列
                    with Vertical(id="queue-card"):
                        with Horizontal(classes="card-header"):
                            yield Static("执行顺序", classes="card-title")
                            yield Static("", id="queue-header-spacer")
                            yield Checkbox(
                                "完后回庭院",
                                value=self._return_to_courtyard,
                                compact=True,
                                id="chk-return-courtyard",
                            )
                        yield Static(
                            "暂无任务，左侧配置后点「+ 添加到执行顺序」或按 e 写脚本",
                            id="queue-empty-hint",
                        )
                        yield ListView(id="queue-list")
                        with Horizontal(id="queue-actions"):
                            yield Button("↑ 上移", id="btn-move-up", compact=True)
                            yield Button("↓ 下移", id="btn-move-down", compact=True)
                            yield Button(
                                "× 删除", id="btn-remove", variant="error", compact=True
                            )
                            yield Button("清空", id="btn-clear", compact=True)

            # 日志页签：默认不显示，切换后可见
            with TabPane("运行日志", id="tab-logs"):
                with Horizontal(id="log-toolbar"):
                    yield Select(
                        [
                            ("INFO 及以上", logging.INFO),
                            ("DEBUG 全部", logging.DEBUG),
                            ("WARNING 及以上", logging.WARNING),
                        ],
                        value=logging.INFO,
                        allow_blank=False,
                        compact=True,
                        id="select-log-level",
                    )
                    yield Button("清空日志", id="btn-clear-log", compact=True)
                    hint = (
                        f"日志文件：{self._log_file}"
                        if self._log_file is not None
                        else "仅内存日志"
                    )
                    yield Static(hint, id="log-file-hint")
                yield RichLog(id="log-view", highlight=False, markup=False, auto_scroll=True)

        yield Static("", id="app-notice-bar", classes="hidden")
        yield Footer()

    def on_mount(self) -> None:
        self.theme = "catppuccin-macchiato"
        setup_logging(
            level=logging.DEBUG,
            log_file=self._log_file,
            console=False,
            force=True,
        )
        root_logger = logging.getLogger(ROOT_LOGGER_NAME)
        self._tui_log_handler = TUILogHandler(self._on_log_record, level=logging.DEBUG)
        root_logger.addHandler(self._tui_log_handler)

        self.set_interval(1.0, self._tick_elapsed)
        self.set_interval(2.0, self._sync_external_scripts)
        self._refresh_status_card()
        self._refresh_queue_view()
        logger.info("TUI 控制台已就绪")

    def _clear_notice(self) -> None:
        if self._notice_timer is not None:
            try:
                self._notice_timer.stop()
            except Exception:
                pass
            self._notice_timer = None
        if not self.is_mounted:
            return
        try:
            bar = self.query_one("#app-notice-bar", Static)
            bar.update("")
            bar.add_class("hidden")
            bar.remove_class("-information", "-warning", "-error")
        except Exception:
            pass

    @on(events.Click, "#app-notice-bar")
    def _handle_notice_click(self) -> None:
        self._clear_notice()

    def notify(
        self,
        message: str,
        *,
        title: str = "",
        severity: str = "information",
        timeout: Optional[float] = None,
        markup: bool = True,
    ) -> None:
        """使用底部独立单行提示条替代悬浮 Toast，防止重叠切字与重复堆叠。"""
        if not self.is_mounted:
            super().notify(
                message,
                title=title,
                severity=severity,
                timeout=timeout,
                markup=markup,
            )
            return
        try:
            bar = self.query_one("#app-notice-bar", Static)
        except Exception:
            super().notify(
                message,
                title=title,
                severity=severity,
                timeout=timeout,
                markup=markup,
            )
            return

        if self._notice_timer is not None:
            try:
                self._notice_timer.stop()
            except Exception:
                pass
            self._notice_timer = None

        text_body = f"{title}：{message}" if title else str(message)
        single_line = " ".join(text_body.splitlines()).strip()
        sev = severity if severity in ("information", "warning", "error") else "information"
        bar.remove_class("hidden", "-information", "-warning", "-error")
        bar.add_class(f"-{sev}")
        bar.update(Text(single_line, no_wrap=True, overflow="ellipsis"))

        duration = 4.0 if timeout is None else float(timeout)
        if duration > 0:
            self._notice_timer = self.set_timer(duration, self._clear_notice)

    def on_unmount(self) -> None:
        self._stop_remote_server()
        self._controller.request_stop()
        if self._worker is not None and self._worker.is_alive():
            self._worker.join(timeout=0.5)
        if self._tui_log_handler is not None:
            logging.getLogger(ROOT_LOGGER_NAME).removeHandler(self._tui_log_handler)
            self._tui_log_handler.close()
            self._tui_log_handler = None

    # ------------------------------------------------------------------
    # 日志接入
    # ------------------------------------------------------------------
    def _on_log_record(
        self, level: int, logger_name: str, raw_msg: str, formatted: str
    ) -> None:
        if threading.current_thread() is threading.main_thread():
            self._append_log_entry(level, logger_name, raw_msg, formatted)
        else:
            try:
                self.call_from_thread(
                    self._append_log_entry, level, logger_name, raw_msg, formatted
                )
            except RuntimeError:
                pass

    def _append_log_entry(
        self, level: int, logger_name: str, raw_msg: str, formatted: str
    ) -> None:
        if not self.is_mounted:
            return
        self._log_buffer.append((level, formatted))
        if level >= self._log_level_filter:
            self._write_log_line(level, formatted)
        self._push_remote_log(level, formatted)

        if (
            level >= logging.INFO
            and self._snapshot.run_state is RunState.RUNNING
            and not self._controller.is_paused
            and self._snapshot.current_scene not in ("已离线", "夜间休眠")
            and (
                logger_name.startswith("onmyoji.tasks")
                or logger_name.startswith("onmyoji.bot")
                or logger_name.startswith("onmyoji.dsl")
                or logger_name.startswith("onmyoji.humanizer")
                or logger_name.startswith("onmyoji.device")
            )
        ):
            line = raw_msg.strip().splitlines()[0]
            self._live_log_progress = line
            self._snapshot.progress_text = line
            try:
                self.query_one("#metric-progress", Static).update(Text(f"进度:{line}"))
            except Exception:
                pass

    def _write_log_line(self, level: int, message: str) -> None:
        style = {
            logging.DEBUG: "#6e7681",
            logging.INFO: "#c9d1d9",
            logging.WARNING: "#d29922",
            logging.ERROR: "#f85149",
            logging.CRITICAL: "bold #f85149",
        }.get(level, "#c9d1d9")
        try:
            log_view = self.query_one("#log-view", RichLog)
        except Exception:
            return
        log_view.write(Text(message, style=style))

    def _rerender_logs(self) -> None:
        log_view = self.query_one("#log-view", RichLog)
        log_view.clear()
        for level, message in self._log_buffer:
            if level >= self._log_level_filter:
                self._write_log_line(level, message)

    # ------------------------------------------------------------------
    # 快捷键、页签与自定义脚本编辑弹窗
    # ------------------------------------------------------------------
    def action_show_dashboard(self) -> None:
        self.query_one("#main-tabs", TabbedContent).active = "tab-dashboard"

    def action_show_logs(self) -> None:
        self.query_one("#main-tabs", TabbedContent).active = "tab-logs"

    def action_add_task(self) -> None:
        self._handle_add_task()

    def action_toggle_pause(self) -> None:
        if self._is_worker_alive():
            self._toggle_pause_state()

    def action_quit_app(self) -> None:
        self._stop_remote_server()
        self._controller.request_stop()
        self.exit()

    def action_open_remote_modal(self) -> None:
        self.push_screen(RemoteControlModal(self))

    def _get_remote_info(self) -> dict:
        mgr = self._remote_manager
        if mgr is None:
            return {
                "running": False,
                "local_url": "",
                "remote_urls": [],
                "remote_endpoints": [],
                "token": "",
                "tunnel": {},
            }
        return mgr.info()  # type: ignore[attr-defined]

    def _start_remote_server(self) -> dict:
        from onmyoji.gui_server.tui_remote import TuiRemoteManager

        if self._remote_manager is None:
            self._remote_manager = TuiRemoteManager(self)
        info = self._remote_manager.start()  # type: ignore[attr-defined]
        self._refresh_status_card()
        self.notify("手机远程遥控已开启", severity="information")
        logger.info("TUI 手机远程遥控已开启: %s", info.get("remote_urls") or info.get("local_url"))
        return info

    def _reset_remote_token(self) -> dict:
        mgr = self._remote_manager
        if mgr is None or not getattr(mgr, "is_running", False):
            raise RuntimeError("远程遥控尚未开启")
        info = mgr.reset_token()  # type: ignore[attr-defined]
        self.notify("配对令牌已重置，旧链接已失效", severity="information")
        logger.info("TUI 手机远程遥控令牌已重置")
        return info

    def _stop_remote_server(self) -> None:
        mgr = self._remote_manager
        if mgr is not None and getattr(mgr, "is_running", False):
            mgr.stop()  # type: ignore[attr-defined]
            if self.is_mounted:
                self._refresh_status_card()
                self.notify("手机远程遥控已关闭", severity="information")
            logger.info("TUI 手机远程遥控已关闭")

    def _push_remote_state(self) -> None:
        mgr = self._remote_manager
        if mgr is not None and getattr(mgr, "is_running", False):
            mgr.bridge.push_state()  # type: ignore[attr-defined]

    def _push_remote_log(self, level: int, formatted: str) -> None:
        mgr = self._remote_manager
        if mgr is not None and getattr(mgr, "is_running", False):
            mgr.bridge.push_log(level, formatted)  # type: ignore[attr-defined]

    def action_open_script_editor(self) -> None:
        selected = str(self.query_one("#select-task-type", Select).value)
        if selected.startswith(_SCRIPT_SELECT_PREFIX):
            name = selected[len(_SCRIPT_SELECT_PREFIX) :]
            existing = self._script_store.get(name)
            if existing is not None:
                self._open_editor_modal(
                    initial_name=existing.name,
                    initial_code=existing.code,
                    is_existing=True,
                )
                return
        self._open_editor_modal(
            initial_name="",
            initial_code=DEFAULT_SCRIPT_TEMPLATE,
            is_existing=False,
        )

    def _open_editor_modal(
        self, *, initial_name: str, initial_code: str, is_existing: bool
    ) -> None:
        modal = ScriptEditorModal(
            initial_name=initial_name,
            initial_code=initial_code,
            is_existing=is_existing,
        )
        self.push_screen(modal, self._on_script_modal_closed)

    def _on_script_modal_closed(
        self, result: Optional[tuple[str, str, str]]
    ) -> None:
        if result is None:
            return
        action, name, code = result
        select_widget = self.query_one("#select-task-type", Select)
        if action == "save":
            try:
                saved = self._script_store.save(name, code)
            except ScriptSyntaxError as exc:
                self.notify(f"脚本校验失败: {exc}", severity="error")
                return
            select_widget.set_options(self._build_task_type_options())
            target_val = f"{_SCRIPT_SELECT_PREFIX}{saved.name}"
            select_widget.value = target_val
            self._apply_task_type_visibility(target_val)
            # 同步更新执行顺序中同名的自定义脚本任务并持久化
            updated_queue = False
            for task in self._tasks:
                if (
                    isinstance(task.config, CustomScriptConfig)
                    and task.config.name == saved.name
                ):
                    task.config = CustomScriptConfig(name=saved.name, code=saved.code)
                    updated_queue = True
            if updated_queue:
                self._refresh_queue_view()
                self._persist_queue()
            self.notify(f"已保存自定义配置：{saved.name}", severity="information")
            logger.info("已保存自定义脚本配置: %s", saved.name)
        elif action == "delete":
            self._script_store.delete(name)
            select_widget.set_options(self._build_task_type_options())
            select_widget.value = TaskType.EXPLORATION.value
            self._apply_task_type_visibility(TaskType.EXPLORATION.value)
            self.notify(f"已删除自定义配置：{name}", severity="warning")
            logger.info("已删除自定义脚本配置: %s", name)

    def _sync_external_scripts(self) -> None:
        """检测 `configs/scripts/` 目录中的外部 DSL 文件变更并自动同步到界面与队列。"""
        if not self._script_store.reload_if_changed():
            return
        if not self.is_mounted:
            return
        select_widget = self.query_one("#select-task-type", Select)
        prev_val = str(select_widget.value)
        options = self._build_task_type_options()
        valid_vals = {val for _, val in options}
        select_widget.set_options(options)
        if prev_val in valid_vals:
            select_widget.value = prev_val
            self._apply_task_type_visibility(prev_val)
        else:
            select_widget.value = TaskType.EXPLORATION.value
            self._apply_task_type_visibility(TaskType.EXPLORATION.value)

        updated_queue = False
        for task in self._tasks:
            if isinstance(task.config, CustomScriptConfig):
                latest = self._script_store.get(task.config.name)
                if latest is not None and latest.code != task.config.code:
                    task.config = CustomScriptConfig(name=latest.name, code=latest.code)
                    updated_queue = True
        if updated_queue:
            self._refresh_queue_view()
            self._persist_queue()
        logger.info("检测到外部 DSL 脚本变更，已自动同步配置")

    @on(Button.Pressed, "#btn-edit-current-script")
    def _handle_edit_current_script(self) -> None:
        self.action_open_script_editor()

    # ------------------------------------------------------------------
    # 配置切换（任务类型 / 自定义脚本）
    # ------------------------------------------------------------------
    def _apply_task_type_visibility(self, value: str) -> None:
        is_explore = value == TaskType.EXPLORATION.value
        is_realm = value == TaskType.REALM_RAID.value
        is_soul_zone = value == TaskType.SOUL_ZONE.value
        is_awakening_zone = value == TaskType.AWAKENING_ZONE.value
        is_wanted = value == TaskType.WANTED_QUESTS.value
        is_secret = value == TaskType.SECRET_ZONE.value
        is_shikigami = value == TaskType.SHIKIGAMI_CHALLENGE.value
        is_equip = value == TaskType.EQUIP_SOULS.value
        is_script = value.startswith(_SCRIPT_SELECT_PREFIX)

        self.query_one("#form-explore", Vertical).set_class(not is_explore, "hidden")
        self.query_one("#form-realm", Vertical).set_class(not is_realm, "hidden")
        self.query_one("#form-soul-zone", Vertical).set_class(not is_soul_zone, "hidden")
        self.query_one("#form-awakening-zone", Vertical).set_class(not is_awakening_zone, "hidden")
        self.query_one("#form-wanted-quests", Vertical).set_class(not is_wanted, "hidden")
        self.query_one("#form-secret-zone", Vertical).set_class(not is_secret, "hidden")
        self.query_one("#form-shikigami-challenge", Vertical).set_class(not is_shikigami, "hidden")
        self.query_one("#form-equip-souls", Vertical).set_class(not is_equip, "hidden")
        self.query_one("#form-script", Vertical).set_class(not is_script, "hidden")

        if is_script:
            script_name = value[len(_SCRIPT_SELECT_PREFIX) :]
            script = self._script_store.get(script_name)
            preview = script.code if script is not None else ""
            self.query_one("#script-preview", Static).update(preview)

    @on(Select.Changed, "#select-task-type")
    def _handle_task_type_changed(self, event: Select.Changed) -> None:
        if not self.is_mounted:
            return
        self._apply_task_type_visibility(str(event.value))

    @on(Select.Changed, "#soul-dungeon")
    def _handle_soul_dungeon_changed(self, event: Select.Changed) -> None:
        if not self.is_mounted:
            return
        try:
            dungeon = SoulDungeon(str(event.value))
        except ValueError:
            return
        stage_select = self.query_one("#soul-stage", Select)
        stage_select.set_options(list(dungeon.stage_options))
        stage_select.value = dungeon.default_stage

    @on(Select.Changed, "#select-schedule-profile")
    def _handle_schedule_profile_changed(self, event: Select.Changed) -> None:
        if event.value is Select.BLANK or event.value is None:
            return
        profile = normalize_schedule_profile(str(event.value))
        if profile is self._schedule_profile:
            return
        self._schedule_profile = profile
        self._snapshot.schedule_profile = profile.label
        if self._active_schedule_manager is not None:
            self._active_schedule_manager.set_profile(profile)
            self._snapshot.schedule_daily_active_hours = (
                self._active_schedule_manager.expected_daily_active_hours
            )
        self._persist_queue()
        if self.is_mounted:
            self._refresh_status_card()

    @on(Select.Changed, "#select-log-level")
    def _handle_log_level_changed(self, event: Select.Changed) -> None:
        if isinstance(event.value, int):
            self._log_level_filter = event.value
            if self.is_mounted:
                self._rerender_logs()

    @on(Button.Pressed, "#btn-clear-log")
    def _handle_clear_log(self) -> None:
        self._log_buffer.clear()
        self.query_one("#log-view", RichLog).clear()

    # ------------------------------------------------------------------
    # 构建任务配置并管理执行顺序队列
    # ------------------------------------------------------------------
    def _build_task_from_form(self) -> QueuedTask:
        task_type_val = str(self.query_one("#select-task-type", Select).value)
        if task_type_val.startswith(_SCRIPT_SELECT_PREFIX):
            script_name = task_type_val[len(_SCRIPT_SELECT_PREFIX) :]
            script = self._script_store.get(script_name)
            if script is None:
                raise ScriptSyntaxError(f"未找到自定义脚本: {script_name}")
            return QueuedTask(
                task_type=TaskType.CUSTOM_SCRIPT,
                config=CustomScriptConfig(name=script.name, code=script.code),
                config_mode=ConfigMode.SIMPLE,
            )

        task_type = TaskType(task_type_val)

        if task_type is TaskType.EXPLORATION:
            diff_raw = self.query_one("#exp-difficulty", Select).value
            difficulty: Literal["困难", "普通"] = (
                "普通" if diff_raw == "普通" else "困难"
            )
            max_chapters = _parse_int(
                self.query_one("#exp-max-chapters", Input).value, 2, minimum=0
            )
            max_stamina = _parse_optional_int(
                self.query_one("#exp-max-stamina", Input).value, minimum=1
            )
            buffs: list[MonsterBuff] = []
            if self.query_one("#exp-buff-exp", Checkbox).value:
                buffs.append(MonsterBuff.EXP)
            if self.query_one("#exp-buff-coin", Checkbox).value:
                buffs.append(MonsterBuff.COIN)
            if self.query_one("#exp-buff-drop", Checkbox).value:
                buffs.append(MonsterBuff.DROP)
            stop_full = self.query_one("#exp-stop-full-tickets", Checkbox).value
            preset_team = self.query_one("#exp-preset-team", Input).value.strip()
            exp_bonuses: list[BonusType] = []
            if self.query_one("#exp-bonus-coin50", Checkbox).value:
                exp_bonuses.append(BonusType.COIN_50)
            if self.query_one("#exp-bonus-coin100", Checkbox).value:
                exp_bonuses.append(BonusType.COIN_100)
            if self.query_one("#exp-bonus-exp100", Checkbox).value:
                exp_bonuses.append(BonusType.EXP_100)
            if self.query_one("#exp-bonus-exp50", Checkbox).value:
                exp_bonuses.append(BonusType.EXP_50)

            cfg = build_default_exploration_config(
                difficulty=difficulty,
                max_chapters=max_chapters,
                target_buffs=tuple(buffs) if buffs else None,
                stop_on_realm_tickets_full=stop_full,
                max_stamina_consume=max_stamina,
                preset_team=preset_team,
                bonuses=tuple(exp_bonuses),
            )
            return QueuedTask(
                task_type=TaskType.EXPLORATION,
                config=cfg,
                config_mode=ConfigMode.SIMPLE,
            )

        if task_type is TaskType.REALM_RAID:
            max_rounds = _parse_int(
                self.query_one("#realm-max-rounds", Input).value, 0, minimum=0
            )
            max_attempts = _parse_int(
                self.query_one("#realm-max-attempts", Input).value, 2, minimum=1
            )
            refresh_on_fail = self.query_one("#realm-refresh-on-fail", Checkbox).value
            min_tickets = _parse_int(
                self.query_one("#realm-min-tickets", Input).value, 1, minimum=0
            )
            preset_team = self.query_one("#realm-preset-team", Input).value.strip()
            realm_bonuses: list[BonusType] = []
            if self.query_one("#realm-bonus-coin50", Checkbox).value:
                realm_bonuses.append(BonusType.COIN_50)
            if self.query_one("#realm-bonus-coin100", Checkbox).value:
                realm_bonuses.append(BonusType.COIN_100)
            if self.query_one("#realm-bonus-exp100", Checkbox).value:
                realm_bonuses.append(BonusType.EXP_100)
            if self.query_one("#realm-bonus-exp50", Checkbox).value:
                realm_bonuses.append(BonusType.EXP_50)

            cfg = build_default_realm_config(
                max_rounds=max_rounds,
                max_attempts_per_target=max_attempts,
                refresh_on_target_failed=refresh_on_fail,
                min_tickets=min_tickets,
                preset_team=preset_team,
                bonuses=tuple(realm_bonuses),
            )
            return QueuedTask(
                task_type=TaskType.REALM_RAID,
                config=cfg,
                config_mode=ConfigMode.SIMPLE,
            )

        if task_type is TaskType.SOUL_ZONE:
            dungeon_raw = str(self.query_one("#soul-dungeon", Select).value)
            dungeon = SoulDungeon(dungeon_raw)
            stage_raw = self.query_one("#soul-stage", Select).value
            stage = (
                str(stage_raw).strip()
                if stage_raw is not Select.BLANK and str(stage_raw).strip()
                else dungeon.default_stage
            )
            max_battles = _parse_int(
                self.query_one("#soul-max-battles", Input).value, 20, minimum=0
            )
            max_stamina = _parse_optional_int(
                self.query_one("#soul-max-stamina", Input).value, minimum=1
            )
            stop_storage_full = self.query_one(
                "#soul-stop-storage-full", Checkbox
            ).value
            preset_team = self.query_one("#soul-preset-team", Input).value.strip()
            soul_bonuses: list[BonusType] = []
            if self.query_one("#soul-bonus-soul", Checkbox).value:
                soul_bonuses.append(BonusType.SOUL)
            if self.query_one("#soul-bonus-coin50", Checkbox).value:
                soul_bonuses.append(BonusType.COIN_50)
            if self.query_one("#soul-bonus-coin100", Checkbox).value:
                soul_bonuses.append(BonusType.COIN_100)
            if self.query_one("#soul-bonus-exp100", Checkbox).value:
                soul_bonuses.append(BonusType.EXP_100)
            if self.query_one("#soul-bonus-exp50", Checkbox).value:
                soul_bonuses.append(BonusType.EXP_50)

            scfg = build_default_soul_zone_config(
                dungeon=dungeon,
                stage=stage,
                max_battles=max_battles,
                max_stamina_consume=max_stamina,
                min_stamina=stamina_cost_for_stage(dungeon, stage),
                stop_on_storage_full=stop_storage_full,
                preset_team=preset_team,
                bonuses=tuple(soul_bonuses),
            )
            return QueuedTask(
                task_type=TaskType.SOUL_ZONE,
                config=scfg,
                config_mode=ConfigMode.SIMPLE,
            )

        if task_type is TaskType.AWAKENING_ZONE:
            dungeon_raw = str(self.query_one("#awakening-dungeon", Select).value)
            dungeon = AwakeningDungeon(dungeon_raw)
            stage_raw = self.query_one("#awakening-stage", Select).value
            stage = (
                str(stage_raw).strip()
                if stage_raw is not Select.BLANK and str(stage_raw).strip()
                else "拾层"
            )
            max_battles = _parse_int(
                self.query_one("#awakening-max-battles", Input).value, 20, minimum=0
            )
            max_stamina = _parse_optional_int(
                self.query_one("#awakening-max-stamina", Input).value, minimum=1
            )
            preset_team = self.query_one("#awakening-preset-team", Input).value.strip()
            awk_bonuses: list[BonusType] = []
            if self.query_one("#awakening-bonus-awakening", Checkbox).value:
                awk_bonuses.append(BonusType.AWAKENING)
            if self.query_one("#awakening-bonus-coin50", Checkbox).value:
                awk_bonuses.append(BonusType.COIN_50)
            if self.query_one("#awakening-bonus-coin100", Checkbox).value:
                awk_bonuses.append(BonusType.COIN_100)
            if self.query_one("#awakening-bonus-exp100", Checkbox).value:
                awk_bonuses.append(BonusType.EXP_100)
            if self.query_one("#awakening-bonus-exp50", Checkbox).value:
                awk_bonuses.append(BonusType.EXP_50)

            acfg = build_default_awakening_zone_config(
                dungeon=dungeon,
                stage=stage,
                max_battles=max_battles,
                max_stamina_consume=max_stamina,
                min_stamina=stamina_cost_for_awakening_stage(stage),
                preset_team=preset_team,
                bonuses=tuple(awk_bonuses),
            )
            return QueuedTask(
                task_type=TaskType.AWAKENING_ZONE,
                config=acfg,
                config_mode=ConfigMode.SIMPLE,
            )

        if task_type is TaskType.WANTED_QUESTS:
            max_bounties = _parse_int(
                self.query_one("#wanted-max-bounties", Input).value, 4, minimum=1
            )
            max_battles = _parse_int(
                self.query_one("#wanted-max-battles", Input).value, 0, minimum=0
            )
            preset_team = self.query_one("#wanted-preset-team", Input).value.strip()
            skip_demon_seal = bool(
                self.query_one("#wanted-skip-demon-seal", Checkbox).value
            )
            allow_ticket = bool(
                self.query_one("#wanted-allow-ticket", Checkbox).value
            )
            wq_cfg = build_default_wanted_quests_config(
                skip_demon_seal=skip_demon_seal,
                allow_challenge_ticket=allow_ticket,
                max_bounties=max_bounties,
                max_battles=max_battles,
                preset_team=preset_team,
            )
            return QueuedTask(
                task_type=TaskType.WANTED_QUESTS,
                config=wq_cfg,
                config_mode=ConfigMode.SIMPLE,
            )

        if task_type is TaskType.SECRET_ZONE:
            zone_name = self.query_one("#secret-zone-name", Input).value.strip()
            stage = self.query_one("#secret-zone-stage", Input).value.strip()
            max_battles = _parse_int(
                self.query_one("#secret-zone-max-battles", Input).value, 10, minimum=0
            )
            preset_team = self.query_one("#secret-zone-preset-team", Input).value.strip()
            stop_defeat = bool(
                self.query_one("#secret-zone-stop-defeat", Checkbox).value
            )
            sz_cfg = build_default_secret_zone_config(
                zone_name=zone_name,
                stage=stage,
                max_battles=max_battles,
                stop_on_defeat=stop_defeat,
                preset_team=preset_team,
            )
            return QueuedTask(
                task_type=TaskType.SECRET_ZONE,
                config=sz_cfg,
                config_mode=ConfigMode.SIMPLE,
            )

        if task_type is TaskType.SHIKIGAMI_CHALLENGE:
            chapter_name = self.query_one("#shikigami-chapter-name", Input).value.strip()
            target_name = self.query_one("#shikigami-target-name", Input).value.strip()
            max_battles = _parse_int(
                self.query_one("#shikigami-max-battles", Input).value, 1, minimum=0
            )
            preset_team = self.query_one("#shikigami-preset-team", Input).value.strip()
            sc_cfg = build_default_shikigami_challenge_config(
                chapter_name=chapter_name,
                shikigami_name=target_name,
                max_battles=max_battles,
                preset_team=preset_team,
            )
            return QueuedTask(
                task_type=TaskType.SHIKIGAMI_CHALLENGE,
                config=sc_cfg,
                config_mode=ConfigMode.SIMPLE,
            )

        group_name = self.query_one("#equip-group-name", Input).value.strip()
        team_name = self.query_one("#equip-team-name", Input).value.strip()
        if not team_name:
            raise ValueError("请先填写目标阵容名称")
        ecfg = build_default_equip_souls_config(
            team_name=team_name,
            group_name=group_name,
        )
        return QueuedTask(
            task_type=TaskType.EQUIP_SOULS,
            config=ecfg,
            config_mode=ConfigMode.SIMPLE,
        )

    def _refresh_queue_view(self, select_index: Optional[int] = None) -> None:
        queue_list = self.query_one("#queue-list", ListView)
        empty_hint = self.query_one("#queue-empty-hint", Static)
        empty_hint.set_class(bool(self._tasks), "hidden")

        prev_index = queue_list.index if select_index is None else select_index
        queue_list.clear()
        for idx, task in enumerate(self._tasks):
            queue_list.append(TaskQueueItem(idx, task))

        if self._tasks:
            if prev_index is None:
                queue_list.index = len(self._tasks) - 1
            else:
                queue_list.index = max(0, min(prev_index, len(self._tasks) - 1))
        self._push_remote_state()

    def _persist_queue(self) -> None:
        if self.is_mounted:
            self._return_to_courtyard = self.query_one(
                "#chk-return-courtyard", Checkbox
            ).value
        self._queue_store.save(
            self._tasks,
            return_to_courtyard=self._return_to_courtyard,
            schedule_profile=self._schedule_profile,
        )

    @on(Checkbox.Changed, "#chk-return-courtyard")
    def _handle_return_courtyard_changed(self, event: Checkbox.Changed) -> None:
        if not self.is_mounted:
            return
        self._return_to_courtyard = event.value
        self._persist_queue()

    @on(Button.Pressed, "#btn-add-task")
    def _handle_add_task(self) -> None:
        if self._is_worker_alive():
            self.notify("运行中暂不支持修改队列，请先停止运行", severity="warning")
            return
        try:
            task = self._build_task_from_form()
        except ValueError as exc:
            self.notify(str(exc), severity="warning")
            return
        self._tasks.append(task)
        self._refresh_queue_view(select_index=len(self._tasks) - 1)
        self._persist_queue()
        logger.info(
            "已添加任务到执行顺序: %s (%s)",
            task.task_type.label,
            task.config_summary(),
        )

    @on(Button.Pressed, "#btn-move-up")
    def _handle_move_up(self) -> None:
        if self._is_worker_alive():
            return
        queue_list = self.query_one("#queue-list", ListView)
        idx = queue_list.index
        if idx is None or idx <= 0 or idx >= len(self._tasks):
            return
        self._tasks[idx - 1], self._tasks[idx] = self._tasks[idx], self._tasks[idx - 1]
        self._refresh_queue_view(select_index=idx - 1)
        self._persist_queue()

    @on(Button.Pressed, "#btn-move-down")
    def _handle_move_down(self) -> None:
        if self._is_worker_alive():
            return
        queue_list = self.query_one("#queue-list", ListView)
        idx = queue_list.index
        if idx is None or idx < 0 or idx >= len(self._tasks) - 1:
            return
        self._tasks[idx + 1], self._tasks[idx] = self._tasks[idx], self._tasks[idx + 1]
        self._refresh_queue_view(select_index=idx + 1)
        self._persist_queue()

    @on(Button.Pressed, "#btn-remove")
    def _handle_remove(self) -> None:
        if self._is_worker_alive():
            return
        queue_list = self.query_one("#queue-list", ListView)
        idx = queue_list.index
        if idx is None or idx < 0 or idx >= len(self._tasks):
            return
        removed = self._tasks.pop(idx)
        self._refresh_queue_view(select_index=min(idx, len(self._tasks) - 1))
        self._persist_queue()
        logger.info("已移除任务: %s (%s)", removed.task_type.label, removed.config_summary())

    @on(Button.Pressed, "#btn-clear")
    def _handle_clear_queue(self) -> None:
        if self._is_worker_alive():
            return
        self._tasks.clear()
        self._refresh_queue_view()
        self._persist_queue()
        logger.info("已清空执行顺序队列")

    # ------------------------------------------------------------------
    # 运行开关 & 暂停 / 恢复控制
    # ------------------------------------------------------------------
    def _is_worker_alive(self) -> bool:
        return self._worker is not None and self._worker.is_alive()

    def _sync_run_button(self, state: RunState) -> None:
        run_btn = self.query_one("#btn-run-toggle", Button)
        if state is RunState.IDLE:
            run_btn.label = "▶ 启动运行"
            run_btn.variant = "success"
            run_btn.disabled = False
        elif state is RunState.STOPPING:
            run_btn.label = "… 正在停止"
            run_btn.variant = "error"
            run_btn.disabled = True
        else:
            run_btn.label = "■ 停止运行"
            run_btn.variant = "error"
            run_btn.disabled = False

    @on(Button.Pressed, "#btn-run-toggle")
    def _handle_run_toggle(self) -> None:
        if self._is_worker_alive():
            self._stop_execution()
        else:
            self._start_execution()

    @on(Button.Pressed, "#btn-pause")
    def _handle_pause_button(self) -> None:
        self._toggle_pause_state()

    def _start_execution(self) -> None:
        if self._is_worker_alive():
            return
        self._sync_external_scripts()
        if not self._tasks:
            self.notify("请先向执行顺序中添加至少一个任务", severity="warning")
            return

        for task in self._tasks:
            task.status = TaskStatus.PENDING
            task.result_summary = ""
        self._refresh_queue_view()

        self._controller.reset()
        self._sync_run_button(RunState.RUNNING)
        pause_btn = self.query_one("#btn-pause", Button)
        pause_btn.disabled = False
        pause_btn.label = "暂停"
        pause_btn.variant = "warning"

        return_courtyard = self.query_one("#chk-return-courtyard", Checkbox).value
        kwargs = {}
        if self._explore_factory is not None:
            kwargs["explore_runner_factory"] = self._explore_factory
        if self._realm_factory is not None:
            kwargs["realm_runner_factory"] = self._realm_factory
        if self._soul_zone_factory is not None:
            kwargs["soul_zone_runner_factory"] = self._soul_zone_factory
        if self._awakening_zone_factory is not None:
            kwargs["awakening_zone_runner_factory"] = self._awakening_zone_factory
        if self._secret_zone_factory is not None:
            kwargs["secret_zone_runner_factory"] = self._secret_zone_factory
        if self._shikigami_challenge_factory is not None:
            kwargs["shikigami_challenge_runner_factory"] = self._shikigami_challenge_factory
        if self._wanted_quests_factory is not None:
            kwargs["wanted_quests_runner_factory"] = self._wanted_quests_factory
        if self._equip_souls_factory is not None:
            kwargs["equip_souls_runner_factory"] = self._equip_souls_factory
        if self._human_guard is not None:
            kwargs["human_guard"] = self._human_guard
        if self._log_file is not None:
            kwargs["debug_recorder"] = DebugFlightRecorder(
                base_dir=Path(self._log_file).parent / "incidents"
            )

        schedule_manager = AutoScheduleManager(
            profile=self._schedule_profile,
            state_path=self._schedule_state_file,
            on_profile_changed=self._on_worker_schedule_profile_changed,
        )
        self._active_schedule_manager = schedule_manager

        executor = QueueExecutor(
            self._bot_factory,
            self._controller,
            on_snapshot=self._on_worker_snapshot,
            on_task_update=self._on_worker_task_update,
            return_to_courtyard_on_finish=return_courtyard,
            schedule_manager=schedule_manager,
            on_schedule_profile_changed=self._on_worker_schedule_profile_changed,
            **kwargs,
        )
        run_tasks = list(self._tasks)

        def _worker_main() -> None:
            executor.run_queue(run_tasks)
            try:
                self.call_from_thread(self._on_worker_finished)
            except RuntimeError:
                pass

        self._worker = threading.Thread(
            target=_worker_main, name="onmyoji-tui-worker", daemon=True
        )
        self._worker.start()

    def _stop_execution(self) -> None:
        if not self._is_worker_alive():
            return
        self._controller.request_stop()
        self._snapshot.run_state = RunState.STOPPING
        self._snapshot.progress_text = "正在等待当前操作安全停止..."
        self._sync_run_button(RunState.STOPPING)
        self._refresh_status_card()
        logger.info("已关闭运行开关，请求停止当前任务队列")

    def _toggle_pause_state(self) -> None:
        if not self._is_worker_alive():
            return
        pause_btn = self.query_one("#btn-pause", Button)
        if self._controller.is_paused:
            self._controller.resume()
            pause_btn.label = "暂停"
            pause_btn.variant = "warning"
            self._snapshot.run_state = RunState.RUNNING
            self._snapshot.progress_text = "已恢复运行"
            for idx, task in enumerate(self._tasks):
                if task.status is TaskStatus.PAUSED:
                    task.status = TaskStatus.RUNNING
                    self._refresh_queue_view(select_index=idx)
            logger.info("任务已恢复运行")
        else:
            self._controller.pause()
            pause_btn.label = "继续"
            pause_btn.variant = "success"
            self._snapshot.run_state = RunState.PAUSED
            self._snapshot.progress_text = "已暂停（点击「继续」或按 p 恢复）"
            for idx, task in enumerate(self._tasks):
                if task.status is TaskStatus.RUNNING:
                    task.status = TaskStatus.PAUSED
                    self._refresh_queue_view(select_index=idx)
            logger.info("任务已暂停")
        self._refresh_status_card()

    def _on_worker_snapshot(self, snapshot: RuntimeSnapshot) -> None:
        try:
            self.call_from_thread(self._apply_snapshot, snapshot)
        except RuntimeError:
            pass

    def _on_worker_task_update(self, idx: int, task: QueuedTask) -> None:
        try:
            self.call_from_thread(self._refresh_queue_view, idx)
        except RuntimeError:
            pass

    def _on_worker_schedule_profile_changed(self, profile: ScheduleProfile) -> None:
        try:
            self.call_from_thread(self._apply_schedule_profile_from_worker, profile)
        except RuntimeError:
            pass

    def _apply_schedule_profile_from_worker(self, profile: ScheduleProfile) -> None:
        if not self.is_mounted:
            return
        self._schedule_profile = profile
        self._snapshot.schedule_profile = profile.label
        try:
            sel = self.query_one("#select-schedule-profile", Select)
            if sel.value != profile.value:
                sel.value = profile.value
        except Exception:
            pass
        self._persist_queue()
        self._refresh_status_card()

    def _apply_snapshot(self, snapshot: RuntimeSnapshot) -> None:
        if not self.is_mounted:
            return
        if snapshot.current_index != self._snapshot.current_index or snapshot.run_state is RunState.IDLE:
            self._live_log_progress = None
        if self._controller.is_paused and snapshot.run_state is RunState.RUNNING:
            snapshot.run_state = RunState.PAUSED
        elif (
            snapshot.run_state is RunState.RUNNING
            and self._live_log_progress
            and (
                snapshot.progress_text.startswith("探索中：")
                or snapshot.progress_text.startswith("结界突破中：")
                or snapshot.progress_text.startswith("御魂中：")
                or snapshot.progress_text.startswith("执行脚本：")
            )
        ):
            snapshot.progress_text = self._live_log_progress
        self._snapshot = snapshot
        self._sync_run_button(snapshot.run_state)
        self._refresh_status_card()

    def _on_worker_finished(self) -> None:
        self._active_schedule_manager = None
        if not self.is_mounted:
            return
        self._live_log_progress = None
        pause_btn = self.query_one("#btn-pause", Button)
        pause_btn.disabled = True
        pause_btn.label = "暂停"
        pause_btn.variant = "warning"
        self._sync_run_button(RunState.IDLE)
        self._refresh_status_card()
        self._refresh_queue_view()

    def _tick_elapsed(self) -> None:
        if self._snapshot.run_state in (RunState.RUNNING, RunState.PAUSED, RunState.STOPPING):
            elapsed = _elapsed_seconds(
                self._snapshot.started_at, self._snapshot.finished_at
            )
            self.query_one("#metric-elapsed", Static).update(
                f"耗时:{_format_duration(self._snapshot.started_at, self._snapshot.finished_at)}"
            )
            self.query_one("#metric-eta", Static).update(
                f"耗体:{format_stamina_eta(self._snapshot.stamina_consumed, elapsed, sec_per_stamina=self._snapshot.estimated_sec_per_stamina, daily_active_hours=self._snapshot.schedule_daily_active_hours)}"
            )

    def _refresh_status_card(self) -> None:
        snap = self._snapshot
        pill_colors = {
            RunState.IDLE: "#8b949e",
            RunState.RUNNING: "#3fb950",
            RunState.PAUSED: "#d29922",
            RunState.STOPPING: "#f85149",
        }
        color = pill_colors[snap.run_state]
        remote_on = self._remote_manager is not None and getattr(
            self._remote_manager, "is_running", False
        )
        pill_prefix = "📡 " if remote_on else ""
        self.query_one("#top-state-pill", Static).update(
            Text(f"{pill_prefix}● {snap.run_state.value}", style=f"bold {color}")
        )
        self._push_remote_state()
        state_text = (
            f"{snap.run_state.value}·{snap.attention_state}"
            if snap.run_state is RunState.RUNNING and snap.attention_state
            else snap.run_state.value
        )
        self.query_one("#metric-state", Static).update(
            Text.assemble(("状态:", "#8b949e"), (state_text, f"bold {color}"))
        )
        self.query_one("#metric-task", Static).update(
            f"任务:{snap.current_task_name}"
        )
        self.query_one("#metric-scene", Static).update(
            f"场景:{snap.current_scene}"
        )
        self.query_one("#metric-elapsed", Static).update(
            f"耗时:{_format_duration(snap.started_at, snap.finished_at)}"
        )
        if snap.total_wins > 0 or snap.total_losses > 0:
            battles_text = (
                f"战:{snap.total_battles}(胜{snap.total_wins}/负{snap.total_losses})"
            )
        else:
            battles_text = f"战:{snap.total_battles}"
        self.query_one("#metric-battles", Static).update(battles_text)
        self.query_one("#metric-stamina", Static).update(
            f"体力:{format_stamina_display(snap.current_stamina, snap.stamina_consumed)}"
        )
        self.query_one("#metric-tickets", Static).update(
            f"突破券:{snap.realm_tickets}"
        )
        self.query_one("#metric-reason", Static).update(
            f"停止:{snap.last_stop_reason}"
        )
        self.query_one("#metric-progress", Static).update(
            Text(f"进度:{snap.progress_text}")
        )
        elapsed = _elapsed_seconds(snap.started_at, snap.finished_at)
        self.query_one("#metric-eta", Static).update(
            f"耗体:{format_stamina_eta(snap.stamina_consumed, elapsed, sec_per_stamina=snap.estimated_sec_per_stamina, daily_active_hours=snap.schedule_daily_active_hours)}"
        )


def run_tui(*, log_file: Optional[Path] = DEFAULT_LOG_FILE) -> None:
    """启动阴阳师自动化 TUI 界面。"""
    app = OnmyojiTUI(log_file=log_file)
    app.run()
