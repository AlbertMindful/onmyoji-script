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


def _default_bot_factory() -> Bot:
    from onmyoji.device import connect_adb_device

    device = connect_adb_device(auto_launch_emulator=True)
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


_DSL_TASK_NAMES = frozenset({
    "explore",
    "realm_raid",
    "soul_zone",
    "awakening_zone",
    "secret_zone",
    "shikigami_challenge",
    "wanted_quests",
    "equip_souls",
    "state",
})
_DSL_STATE_NAMES = frozenset(
    {
        "tickets",
        "ticket_cap",
        "tickets_full",
        "tickets_empty",
        "has_tickets",
        "challenge_tickets",
        "orochi_scales",
        "orochi_scales_cap",
        "golden_scales",
        "awakening_high",
        "awakening_mid",
        "awakening_low",
        "fire_high",
        "fire_mid",
        "fire_low",
        "wind_high",
        "wind_mid",
        "wind_low",
        "water_high",
        "water_mid",
        "water_low",
        "thunder_high",
        "thunder_mid",
        "thunder_low",
        "stamina",
        "stamina_spent",
        "has_stamina",
        "battles",
        "wins",
        "losses",
        "win_rate",
        "elapsed_seconds",
        "elapsed_minutes",
        "elapsed_hours",
        "wall_elapsed_seconds",
        "wall_elapsed_minutes",
        "wall_elapsed_hours",
        "excluded_seconds",
        "clock",
        "clock_hour",
        "clock_minute",
        "stamina_per_hour",
        "current_team",
        "current_group",
        "schedule_profile",
        "last_stop_reason",
        "rounds",
        "spent",
        "elapsed",
        "wall_elapsed",
        "storage_full",
        "battle_loss",
        "disconnect",
        "error",
        "stamina_low",
    }
)
_DSL_ACTION_NAMES = frozenset(
    {
        "explore",
        "raid",
        "orochi",
        "soul",
        "souls",
        "yuhun",
        "equip",
        "use",
        "run",
        "run_when",
        "run_until",
        "run_while",
        "preset",
        "ensure",
        "farm_cycle",
        "refresh",
        "schedule",
        "set_schedule",
        "after",
        "before",
        "between",
        "wait",
        "sleep",
        "log",
        "return_courtyard",
        "shutdown",
        "shutdown_emulator",
    }
)
_DSL_MODIFIER_NAMES = frozenset(
    {
        "hard",
        "normal",
        "solo",
        "leader",
        "member",
        "light",
        "medium",
        "heavy",
        "auto",
        "event",
        "manual",
        "team",
        "group",
        "exp",
        "drop",
        "gold",
        "boss",
        "all",
        "clear",
        "once",
        "fast",
    }
)
_CONDITIONAL_KEYWORDS = frozenset({"if", "elif", "else", "when", "whenever", "on", "unless"})
_REPEAT_KEYWORDS = frozenset({"repeat", "while", "for", "until", "break", "continue", "stop"})
_DSL_KEYWORDS = frozenset(
    {
        "params",
        "keep",
        "task",
        "finally",
        "try",
        "def",
        "return",
        "as",
        "pass",
        "with",
        "bonus",
        "from",
        "to",
    }
)
_DSL_WORD_OPS = frozenset({"and", "or", "not", "in", "is"})

_OAS_TOKEN_RE = re.compile(
    r"(?P<comment>#[^\n]*)"
    r"|(?P<string>f?(?:\"(?:\\.|[^\"\\])*\"|'(?:\\.|[^'\\])*'))"
    r"|(?P<phrase>\b(?:stop\s+when|return\s+courtyard|shutdown\s+emulator|tickets\s+full|tickets\s+empty)\b)"
    r"|(?P<unit>\b\d+(?:\.\d+)?(?:ms|min|s|m|h|x)\b)"
    r"|(?P<float>\b\d+\.\d+\b)"
    r"|(?P<number>\b\d+\b)"
    r"|(?P<op>->|>=|<=|==|!=|[+\-*/%<>=])"
    r"|(?P<bracket>[()\[\]{}])"
    r"|(?P<delim>[:,.])"
    r"|(?P<ident>[A-Za-z_][A-Za-z0-9_]*)"
)


def _highlight_oas_line(line: str) -> list[tuple[int, int, str]]:
    """单趟正则高亮单行 .oas 代码（同时兼容高层语法与底层 IR），返回 UTF-8 字节区间列表。"""
    if not line:
        return []
    spans: list[tuple[int, int, str]] = []
    char_pos = 0
    byte_pos = 0
    line_len = len(line)
    for match in _OAS_TOKEN_RE.finditer(line):
        start, end = match.span()
        if start > char_pos:
            byte_pos += len(line[char_pos:start].encode("utf-8"))
        token_text = match.group(0)
        token_bytes = len(token_text.encode("utf-8"))
        byte_start = byte_pos
        byte_end = byte_pos + token_bytes
        char_pos = end
        byte_pos = byte_end

        kind = match.lastgroup
        style: Optional[str] = None
        if kind == "comment":
            style = "comment"
        elif kind == "string":
            style = "string"
        elif kind == "phrase":
            norm = " ".join(token_text.split())
            style = "constant.builtin" if norm.startswith("tickets") else "keyword"
        elif kind in ("unit", "number"):
            style = "number"
        elif kind == "float":
            style = "float"
        elif kind == "op":
            style = "operator"
        elif kind == "bracket":
            style = "punctuation.bracket"
        elif kind == "delim":
            style = "punctuation.delimiter"
        elif kind == "ident":
            if token_text in ("True", "False", "true", "false"):
                style = "boolean"
            elif token_text == "None":
                style = "constant.builtin"
            elif token_text in _CONDITIONAL_KEYWORDS:
                style = "conditional"
            elif token_text in _REPEAT_KEYWORDS:
                style = "repeat"
            elif token_text in _DSL_WORD_OPS:
                style = "keyword.operator"
            elif token_text in _DSL_KEYWORDS:
                style = "keyword"
            elif token_text in _DSL_TASK_NAMES and end < line_len and line[end] == ".":
                style = "class"
            elif token_text in _DSL_ACTION_NAMES:
                style = "function.call"
            elif token_text in _DSL_STATE_NAMES:
                style = "constant.builtin"
            elif token_text in _DSL_MODIFIER_NAMES:
                style = "type.builtin"
            elif end < line_len and line[end] == "(":
                style = "function"
        if style is not None:
            spans.append((byte_start, byte_end, style))
    return spans


class CodeEditorArea(TextArea):
    """支持 .oas 高层/底层双语法高亮、智能缩进、Vim 模式（含 jj/jk 映射）与代码补全的编辑框。"""

    _VIM_INSERT_MAP_TIMEOUT: float = 0.45
    _VIM_INDENT_WIDTH: int = 4

    def __init__(self, text: str = "", *, vim_enabled: bool = True, **kwargs) -> None:
        super().__init__(
            text,
            language=None,
            theme="vscode_dark",
            show_line_numbers=True,
            **kwargs,
        )
        self.vim_enabled: bool = vim_enabled
        self.vim_mode: Literal["NORMAL", "INSERT", "VISUAL"] = (
            "NORMAL" if vim_enabled else "INSERT"
        )
        self._vim_pending: str = ""
        self._vim_register: str = ""
        self._vim_register_linewise: bool = False
        self._vim_last_find: Optional[tuple[str, str]] = None
        self._visual_anchor: Optional[tuple[int, int]] = None
        self._visual_linewise: bool = False
        self._insert_j_time: float = 0.0
        self._insert_j_loc: Optional[tuple[int, int]] = None
        self._build_highlight_map()

    def _build_highlight_map(self) -> None:
        super()._build_highlight_map()
        if not self.text:
            return
        highlights = self._highlights
        highlights.clear()
        for row, line in enumerate(self.text.split("\n")):
            spans = _highlight_oas_line(line)
            if spans:
                highlights[row] = spans

    def _indent_after_line(self, line: str) -> str:
        base = line[: len(line) - len(line.lstrip())]
        code_part = line.split("#", 1)[0].rstrip()
        if code_part.endswith(":"):
            return base + (" " * self._VIM_INDENT_WIDTH)
        return base

    def _ensure_cursor_visible(self) -> None:
        self.scroll_cursor_visible(animate=False)
        self.call_after_refresh(self.scroll_cursor_visible, animate=False)

    def _clear_insert_j(self) -> None:
        self._insert_j_time = 0.0
        self._insert_j_loc = None

    def set_vim_enabled(self, enabled: bool) -> None:
        self.vim_enabled = enabled
        self._vim_pending = ""
        self._visual_anchor = None
        self._visual_linewise = False
        self._clear_insert_j()
        self.vim_mode = "NORMAL" if enabled else "INSERT"
        self._notify_mode_change()

    def _set_vim_mode(self, mode: Literal["NORMAL", "INSERT", "VISUAL"]) -> None:
        prev_mode = self.vim_mode
        self.vim_mode = mode
        self._vim_pending = ""
        self._clear_insert_j()
        if mode != "VISUAL":
            self._visual_anchor = None
            self._visual_linewise = False
            loc = self.cursor_location
            self.selection = Selection(loc, loc)
        self._notify_mode_change()
        if prev_mode == "INSERT" and mode == "NORMAL":
            screen = self.screen
            if isinstance(screen, ScriptEditorModal):
                screen.run_live_check()

    def _notify_mode_change(self) -> None:
        screen = self.screen
        if isinstance(screen, ScriptEditorModal):
            screen.update_vim_indicator()

    def _lines(self) -> list[str]:
        return self.text.split("\n")

    def _clamp_loc(self, row: int, col: int, *, insert_mode: bool = False) -> tuple[int, int]:
        lines = self._lines()
        row = max(0, min(row, len(lines) - 1))
        line_len = len(lines[row])
        max_col = line_len if insert_mode else max(0, line_len - 1)
        col = max(0, min(col, max_col))
        return row, col

    def _move_to(self, row: int, col: int, *, insert_mode: bool = False) -> None:
        target = self._clamp_loc(row, col, insert_mode=insert_mode)
        if self.vim_mode == "VISUAL" and self._visual_anchor is not None:
            self.selection = Selection(self._visual_anchor, target)
        else:
            self.move_cursor(target)
        self._ensure_cursor_visible()

    def _word_forward(self, row: int, col: int) -> tuple[int, int]:
        lines = self._lines()
        line = lines[row]
        i = col
        n = len(line)
        if i < n and (line[i].isalnum() or line[i] == "_"):
            while i < n and (line[i].isalnum() or line[i] == "_"):
                i += 1
        elif i < n and not line[i].isspace():
            while i < n and not line[i].isspace() and not (line[i].isalnum() or line[i] == "_"):
                i += 1
        while i < n and line[i].isspace():
            i += 1
        if i < n:
            return row, i
        if row + 1 < len(lines):
            next_line = lines[row + 1]
            j = 0
            while j < len(next_line) and next_line[j].isspace():
                j += 1
            return row + 1, min(j, max(0, len(next_line) - 1))
        return row, max(0, n - 1)

    def _word_backward(self, row: int, col: int) -> tuple[int, int]:
        lines = self._lines()
        if col == 0:
            if row == 0:
                return 0, 0
            row -= 1
            col = len(lines[row])
        line = lines[row]
        i = min(col - 1, len(line) - 1)
        while i > 0 and line[i].isspace():
            i -= 1
        if i >= 0 and (line[i].isalnum() or line[i] == "_"):
            while i > 0 and (line[i - 1].isalnum() or line[i - 1] == "_"):
                i -= 1
        elif i >= 0 and not line[i].isspace():
            while i > 0 and not line[i - 1].isspace() and not (line[i - 1].isalnum() or line[i - 1] == "_"):
                i -= 1
        return row, max(0, i)

    def _word_end(self, row: int, col: int) -> tuple[int, int]:
        lines = self._lines()
        line = lines[row]
        n = len(line)
        i = min(col + 1, max(0, n - 1))
        while i < n and line[i].isspace():
            i += 1
        if i < n and (line[i].isalnum() or line[i] == "_"):
            while i + 1 < n and (line[i + 1].isalnum() or line[i + 1] == "_"):
                i += 1
        elif i < n:
            while i + 1 < n and not line[i + 1].isspace() and not (line[i + 1].isalnum() or line[i + 1] == "_"):
                i += 1
        return row, min(i, max(0, n - 1))

    @staticmethod
    def _is_word_char(ch: str) -> bool:
        return ch.isalnum() or ch == "_"

    def _big_word_forward(self, row: int, col: int) -> tuple[int, int]:
        lines = self._lines()
        line = lines[row]
        i = col
        n = len(line)
        while i < n and not line[i].isspace():
            i += 1
        while i < n and line[i].isspace():
            i += 1
        if i < n:
            return row, i
        if row + 1 < len(lines):
            next_line = lines[row + 1]
            j = 0
            while j < len(next_line) and next_line[j].isspace():
                j += 1
            return row + 1, min(j, max(0, len(next_line) - 1))
        return row, max(0, n - 1)

    def _big_word_backward(self, row: int, col: int) -> tuple[int, int]:
        lines = self._lines()
        if col == 0:
            if row == 0:
                return 0, 0
            row -= 1
            col = len(lines[row])
        line = lines[row]
        i = min(col - 1, len(line) - 1)
        while i > 0 and line[i].isspace():
            i -= 1
        while i > 0 and not line[i - 1].isspace():
            i -= 1
        return row, max(0, i)

    def _big_word_end(self, row: int, col: int) -> tuple[int, int]:
        lines = self._lines()
        line = lines[row]
        n = len(line)
        i = min(col + 1, max(0, n - 1))
        while i < n and line[i].isspace():
            i += 1
        while i + 1 < n and not line[i + 1].isspace():
            i += 1
        return row, min(i, max(0, n - 1))

    def _find_char_on_line(
        self, row: int, col: int, cmd: str, target_char: str, count: int = 1
    ) -> Optional[tuple[int, int]]:
        lines = self._lines()
        line = lines[row]
        if not line or not target_char:
            return None
        pos = col
        if cmd in ("f", "t"):
            for _ in range(max(1, count)):
                idx = line.find(target_char, pos + 1)
                if idx == -1:
                    return None
                pos = idx
            return (row, pos - 1) if cmd == "t" else (row, pos)
        if cmd in ("F", "T"):
            for _ in range(max(1, count)):
                idx = line.rfind(target_char, 0, pos)
                if idx == -1:
                    return None
                pos = idx
            return (row, pos + 1) if cmd == "T" else (row, pos)
        return None

    def _match_bracket(self, row: int, col: int) -> Optional[tuple[int, int]]:
        lines = self._lines()
        line = lines[row]
        pairs = {"(": ")", "[": "]", "{": "}"}
        reverse_pairs = {")": "(", "]": "[", "}": "{"}
        start_col = None
        for idx in range(min(col, len(line)), len(line)):
            if line[idx] in pairs or line[idx] in reverse_pairs:
                start_col = idx
                break
        if start_col is None:
            return None
        ch = line[start_col]
        if ch in pairs:
            target = pairs[ch]
            depth = 0
            for r in range(row, len(lines)):
                cur = lines[r]
                c_start = start_col if r == row else 0
                for c in range(c_start, len(cur)):
                    if cur[c] == ch:
                        depth += 1
                    elif cur[c] == target:
                        depth -= 1
                        if depth == 0:
                            return (r, c)
            return None
        target = reverse_pairs[ch]
        depth = 0
        for r in range(row, -1, -1):
            cur = lines[r]
            c_start = start_col if r == row else len(cur) - 1
            for c in range(c_start, -1, -1):
                if cur[c] == ch:
                    depth += 1
                elif cur[c] == target:
                    depth -= 1
                    if depth == 0:
                        return (r, c)
        return None

    def _extract_text(
        self, start: tuple[int, int], end: tuple[int, int]
    ) -> str:
        lines = self._lines()
        sr, sc = start
        er, ec = end
        if sr == er:
            return lines[sr][sc:ec]
        parts = [lines[sr][sc:]]
        for r in range(sr + 1, er):
            parts.append(lines[r])
        parts.append(lines[er][:ec])
        return "\n".join(parts)

    def _delete_lines(self, start_row: int, end_row: int) -> None:
        lines = self._lines()
        start_row = max(0, min(start_row, len(lines) - 1))
        end_row = max(start_row, min(end_row, len(lines) - 1))
        self._vim_register = "\n".join(lines[start_row : end_row + 1])
        self._vim_register_linewise = True
        if start_row == 0 and end_row == len(lines) - 1:
            self.replace("", start=(0, 0), end=(end_row, len(lines[end_row])))
            self.move_cursor((0, 0))
        elif end_row == len(lines) - 1:
            prev_len = len(lines[start_row - 1])
            self.replace(
                "",
                start=(start_row - 1, prev_len),
                end=(end_row, len(lines[end_row])),
            )
            self.move_cursor((start_row - 1, 0))
        else:
            self.replace("", start=(start_row, 0), end=(end_row + 1, 0))
            self.move_cursor((start_row, 0))

    def _delete_line(self, row: int) -> None:
        self._delete_lines(row, row)

    def _indent_lines(self, start_row: int, end_row: int, delta: int) -> None:
        """Vim 缩进/反缩进指定行区间（含首尾），delta=+1 增加一级缩进，delta=-1 减少一级缩进。"""
        lines = self._lines()
        if not lines or delta == 0:
            return
        start_row = max(0, min(start_row, len(lines) - 1))
        end_row = max(start_row, min(end_row, len(lines) - 1))
        width = self._VIM_INDENT_WIDTH
        target_slice = lines[start_row : end_row + 1]
        new_slice: list[str] = []

        for line in target_slice:
            if delta > 0:
                if line.strip():
                    new_slice.append((" " * (width * delta)) + line)
                else:
                    new_slice.append("")
            else:
                to_remove = width * (-delta)
                idx = 0
                removed = 0
                while idx < len(line) and removed < to_remove:
                    if line[idx] == " ":
                        idx += 1
                        removed += 1
                    elif line[idx] == "\t":
                        idx += 1
                        removed += width
                    else:
                        break
                new_slice.append(line[idx:])

        if new_slice != target_slice:
            self.replace(
                "\n".join(new_slice),
                start=(start_row, 0),
                end=(end_row, len(lines[end_row])),
            )
        first_line = new_slice[0]
        first_non_blank = len(first_line) - len(first_line.lstrip())
        self._move_to(start_row, min(first_non_blank, max(0, len(first_line) - 1)))

    def _apply_vim_operator(
        self,
        op: str,
        start: tuple[int, int],
        end: tuple[int, int],
        *,
        linewise: bool = False,
    ) -> None:
        lines = self._lines()
        if linewise:
            sr, er = sorted((start[0], end[0]))
            sr = max(0, min(sr, len(lines) - 1))
            er = max(sr, min(er, len(lines) - 1))
            if op == ">":
                self._indent_lines(sr, er, 1)
                return
            if op == "<":
                self._indent_lines(sr, er, -1)
                return
            if op == "y":
                self._vim_register = "\n".join(lines[sr : er + 1])
                self._vim_register_linewise = True
                return
            if op == "d":
                self._delete_lines(sr, er)
                return
            if op == "c":
                indent = len(lines[sr]) - len(lines[sr].lstrip())
                self._vim_register = "\n".join(lines[sr : er + 1])
                self._vim_register_linewise = True
                self.replace(
                    lines[sr][:indent],
                    start=(sr, 0),
                    end=(er, len(lines[er])),
                )
                self.move_cursor((sr, indent))
                self._set_vim_mode("INSERT")
                return
            return

        if op in (">", "<"):
            sr, er = sorted((start[0], end[0]))
            self._indent_lines(sr, er, 1 if op == ">" else -1)
            return

        if start > end:
            start, end = end, start
        if start == end:
            if op == "c":
                self._set_vim_mode("INSERT")
            return

        self._vim_register = self._extract_text(start, end)
        self._vim_register_linewise = False
        if op == "y":
            self._move_to(start[0], start[1])
            return
        self.replace("", start=start, end=end)
        if op == "c":
            self._set_vim_mode("INSERT")
            self.move_cursor(self._clamp_loc(start[0], start[1], insert_mode=True))
        else:
            self._move_to(start[0], start[1])

    def _resolve_word_object(
        self, row: int, col: int, *, inner: bool, big: bool = False
    ) -> Optional[tuple[tuple[int, int], tuple[int, int]]]:
        line = self._lines()[row]
        n = len(line)
        if n == 0:
            return None
        col = min(col, n - 1)

        if big:
            if line[col].isspace():
                start = col
                while start > 0 and line[start - 1].isspace():
                    start -= 1
                end = col + 1
                while end < n and line[end].isspace():
                    end += 1
            else:
                start = col
                while start > 0 and not line[start - 1].isspace():
                    start -= 1
                end = col + 1
                while end < n and not line[end].isspace():
                    end += 1
        else:
            ch = line[col]
            if ch.isspace():
                start = col
                while start > 0 and line[start - 1].isspace():
                    start -= 1
                end = col + 1
                while end < n and line[end].isspace():
                    end += 1
            elif self._is_word_char(ch):
                start = col
                while start > 0 and self._is_word_char(line[start - 1]):
                    start -= 1
                end = col + 1
                while end < n and self._is_word_char(line[end]):
                    end += 1
            else:
                start = col
                while (
                    start > 0
                    and not line[start - 1].isspace()
                    and not self._is_word_char(line[start - 1])
                ):
                    start -= 1
                end = col + 1
                while (
                    end < n
                    and not line[end].isspace()
                    and not self._is_word_char(line[end])
                ):
                    end += 1

        if not inner:
            if not line[col].isspace():
                trailing = end
                while trailing < n and line[trailing].isspace():
                    trailing += 1
                if trailing > end:
                    end = trailing
                else:
                    leading = start
                    while leading > 0 and line[leading - 1].isspace():
                        leading -= 1
                    start = leading
            else:
                if end < n:
                    if big:
                        while end < n and not line[end].isspace():
                            end += 1
                    elif self._is_word_char(line[end]):
                        while end < n and self._is_word_char(line[end]):
                            end += 1
                    else:
                        while (
                            end < n
                            and not line[end].isspace()
                            and not self._is_word_char(line[end])
                        ):
                            end += 1
        return (row, start), (row, end)

    def _resolve_sentence_object(
        self, row: int, col: int, *, inner: bool
    ) -> Optional[tuple[tuple[int, int], tuple[int, int]]]:
        """解析当前句子/语句范围（同时支持中英文句末标点与 Python 单行/分号语句）。"""
        line = self._lines()[row]
        n = len(line)
        if n == 0:
            return None
        col = min(col, n - 1)

        def _is_sentence_end(idx: int) -> bool:
            ch = line[idx]
            if ch in ("。", "！", "？", ";", "；"):
                return True
            if ch in (".", "!", "?"):
                # 忽略代码中的属性访问/小数点（如 soul_zone.run / 3.5）
                j = idx + 1
                while j < n and line[j] in ('"', "'", ")", "]", "}", "”", "’", "）", "》"):
                    j += 1
                return j >= n or line[j].isspace()
            return False

        spans: list[tuple[int, int]] = []
        seg_start = 0
        while seg_start < n and line[seg_start].isspace():
            seg_start += 1
        idx = seg_start
        while idx < n:
            if _is_sentence_end(idx):
                end_excl = idx + 1
                while end_excl < n and line[end_excl] in (
                    '"', "'", ")", "]", "}", "”", "’", "）", "》"
                ):
                    end_excl += 1
                spans.append((seg_start, end_excl))
                nxt = end_excl
                while nxt < n and line[nxt].isspace():
                    nxt += 1
                seg_start = nxt
                idx = nxt
            else:
                idx += 1
        if seg_start < n:
            end_excl = n
            while end_excl > seg_start and line[end_excl - 1].isspace():
                end_excl -= 1
            if end_excl > seg_start:
                spans.append((seg_start, end_excl))

        if not spans:
            return (row, 0), (row, n)

        chosen_idx = len(spans) - 1
        for i, (s, e) in enumerate(spans):
            next_s = spans[i + 1][0] if i + 1 < len(spans) else n
            if col < next_s:
                chosen_idx = i
                break

        s, e = spans[chosen_idx]
        if not inner:
            trailing = e
            while trailing < n and line[trailing].isspace():
                trailing += 1
            if trailing > e:
                e = trailing
            elif chosen_idx > 0:
                leading = s
                while leading > 0 and line[leading - 1].isspace():
                    leading -= 1
                s = leading
        return (row, s), (row, e)

    def _resolve_quote_object(
        self, row: int, col: int, quote: str, *, inner: bool
    ) -> Optional[tuple[tuple[int, int], tuple[int, int]]]:
        line = self._lines()[row]
        positions = [
            i for i, ch in enumerate(line)
            if ch == quote and (i == 0 or line[i - 1] != "\\")
        ]
        if len(positions) < 2:
            return None
        pairs = [(positions[i], positions[i + 1]) for i in range(0, len(positions) - 1, 2)]
        chosen: Optional[tuple[int, int]] = None
        for left, right in pairs:
            if left <= col <= right:
                chosen = (left, right)
                break
        if chosen is None:
            for left, right in pairs:
                if left > col:
                    chosen = (left, right)
                    break
        if chosen is None:
            return None
        left, right = chosen
        if inner:
            return (row, left + 1), (row, right)
        return (row, left), (row, right + 1)

    def _resolve_pair_object(
        self, row: int, col: int, open_ch: str, close_ch: str, *, inner: bool
    ) -> Optional[tuple[tuple[int, int], tuple[int, int]]]:
        lines = self._lines()
        open_loc: Optional[tuple[int, int]] = None
        depth = 0
        for r in range(row, -1, -1):
            cur = lines[r]
            c_start = min(col, len(cur) - 1) if r == row else len(cur) - 1
            for c in range(c_start, -1, -1):
                ch = cur[c]
                if ch == close_ch and not (r == row and c == col):
                    depth += 1
                elif ch == open_ch:
                    if depth == 0:
                        open_loc = (r, c)
                        break
                    depth -= 1
            if open_loc is not None:
                break

        if open_loc is None:
            cur = lines[row]
            idx = cur.find(open_ch, col)
            if idx == -1:
                return None
            open_loc = (row, idx)

        close_loc: Optional[tuple[int, int]] = None
        depth = 0
        for r in range(open_loc[0], len(lines)):
            cur = lines[r]
            c_start = open_loc[1] if r == open_loc[0] else 0
            for c in range(c_start, len(cur)):
                if cur[c] == open_ch:
                    depth += 1
                elif cur[c] == close_ch:
                    depth -= 1
                    if depth == 0:
                        close_loc = (r, c)
                        break
            if close_loc is not None:
                break

        if close_loc is None:
            return None
        if inner:
            return (open_loc[0], open_loc[1] + 1), close_loc
        return open_loc, (close_loc[0], close_loc[1] + 1)

    def _resolve_text_object(
        self, row: int, col: int, obj_char: str, *, inner: bool
    ) -> Optional[tuple[tuple[int, int], tuple[int, int]]]:
        if obj_char == "w":
            return self._resolve_word_object(row, col, inner=inner, big=False)
        if obj_char == "W":
            return self._resolve_word_object(row, col, inner=inner, big=True)
        if obj_char == "s":
            return self._resolve_sentence_object(row, col, inner=inner)
        if obj_char in ('"', "'", "`"):
            return self._resolve_quote_object(row, col, obj_char, inner=inner)
        if obj_char in ("(", ")", "b"):
            return self._resolve_pair_object(row, col, "(", ")", inner=inner)
        if obj_char in ("[", "]"):
            return self._resolve_pair_object(row, col, "[", "]", inner=inner)
        if obj_char in ("{", "}", "B"):
            return self._resolve_pair_object(row, col, "{", "}", inner=inner)
        return None

    def _resolve_motion_target(
        self,
        char: str,
        row: int,
        col: int,
        *,
        count: int = 1,
        has_explicit_count: bool = False,
    ) -> Optional[tuple[int, int]]:
        lines = self._lines()
        if char == "h":
            return self._clamp_loc(row, col - count)
        if char == "l":
            return self._clamp_loc(row, col + count)
        if char == "j":
            return self._clamp_loc(row + count, col)
        if char == "k":
            return self._clamp_loc(row - count, col)
        if char == "0":
            return (row, 0)
        if char == "^":
            line = lines[row]
            first = len(line) - len(line.lstrip())
            return (row, min(first, max(0, len(line) - 1)))
        if char == "$":
            return (row, max(0, len(lines[row]) - 1))
        if char == "w":
            r, c = row, col
            for _ in range(count):
                r, c = self._word_forward(r, c)
            return (r, c)
        if char == "b":
            r, c = row, col
            for _ in range(count):
                r, c = self._word_backward(r, c)
            return (r, c)
        if char == "e":
            r, c = row, col
            for _ in range(count):
                r, c = self._word_end(r, c)
            return (r, c)
        if char == "W":
            r, c = row, col
            for _ in range(count):
                r, c = self._big_word_forward(r, c)
            return (r, c)
        if char == "B":
            r, c = row, col
            for _ in range(count):
                r, c = self._big_word_backward(r, c)
            return (r, c)
        if char == "E":
            r, c = row, col
            for _ in range(count):
                r, c = self._big_word_end(r, c)
            return (r, c)
        if char == "G":
            target_row = (
                max(0, min(count - 1, len(lines) - 1))
                if has_explicit_count
                else len(lines) - 1
            )
            return (target_row, 0)
        if char == "%":
            return self._match_bracket(row, col)
        if char in (";", ",") and self._vim_last_find is not None:
            last_cmd, last_target = self._vim_last_find
            if char == ",":
                flip = {"f": "F", "F": "f", "t": "T", "T": "t"}
                last_cmd = flip[last_cmd]
            return self._find_char_on_line(row, col, last_cmd, last_target, count)
        return None

    def _handle_vim_motion(
        self,
        char: str,
        row: int,
        col: int,
        *,
        count: int = 1,
        has_explicit_count: bool = False,
    ) -> bool:
        target = self._resolve_motion_target(
            char, row, col, count=count, has_explicit_count=has_explicit_count
        )
        if target is None:
            return False
        self._move_to(target[0], target[1])
        return True

    def _resolve_operator_motion(
        self,
        op: str,
        motion: str,
        row: int,
        col: int,
        count: int,
    ) -> Optional[tuple[tuple[int, int], tuple[int, int], bool]]:
        """解析操作符 + 移动命令的 (start, end, linewise) 作用范围。"""
        lines = self._lines()
        line = lines[row]

        if motion in ("j", "k", "G"):
            if motion == "j":
                end_row = min(row + count, len(lines) - 1)
            elif motion == "k":
                end_row = max(0, row - count)
            else:
                end_row = len(lines) - 1
            return (row, 0), (end_row, 0), True

        if motion == "w":
            if op == "c" and col < len(line) and not line[col].isspace():
                r, c = row, col
                for _ in range(count):
                    r, c = self._word_end(r, c)
                return (row, col), (r, min(c + 1, len(lines[r]))), False
            r, c = row, col
            for step in range(count):
                nr, nc = self._word_forward(r, c)
                if nr > r:
                    if step == count - 1:
                        return (row, col), (r, len(lines[r])), False
                    r, c = nr, nc
                elif (nr, nc) == (r, c):
                    return (row, col), (r, len(lines[r])), False
                else:
                    r, c = nr, nc
            return (row, col), (r, c), False

        if motion == "W":
            if op == "c" and col < len(line) and not line[col].isspace():
                r, c = row, col
                for _ in range(count):
                    r, c = self._big_word_end(r, c)
                return (row, col), (r, min(c + 1, len(lines[r]))), False
            r, c = row, col
            for step in range(count):
                nr, nc = self._big_word_forward(r, c)
                if nr > r:
                    if step == count - 1:
                        return (row, col), (r, len(lines[r])), False
                    r, c = nr, nc
                elif (nr, nc) == (r, c):
                    return (row, col), (r, len(lines[r])), False
                else:
                    r, c = nr, nc
            return (row, col), (r, c), False

        if motion in ("e", "E"):
            r, c = row, col
            fn = self._word_end if motion == "e" else self._big_word_end
            for _ in range(count):
                r, c = fn(r, c)
            return (row, col), (r, min(c + 1, len(lines[r]))), False

        if motion in ("b", "B"):
            r, c = row, col
            fn = self._word_backward if motion == "b" else self._big_word_backward
            for _ in range(count):
                r, c = fn(r, c)
            return (r, c), (row, col), False

        if motion == "$":
            return (row, col), (row, len(line)), False
        if motion == "0":
            return (row, 0), (row, col), False
        if motion == "^":
            first = len(line) - len(line.lstrip())
            return (row, min(first, col)), (row, max(first, col)), False
        if motion == "h":
            return (row, max(0, col - count)), (row, col), False
        if motion == "l":
            return (row, col), (row, min(len(line), col + count)), False
        if motion == "%":
            target = self._match_bracket(row, col)
            if target is None:
                return None
            if target >= (row, col):
                return (row, col), (target[0], min(target[1] + 1, len(lines[target[0]]))), False
            return target, (row, min(col + 1, len(line))), False
        if motion in (";", ",") and self._vim_last_find is not None:
            last_cmd, last_target = self._vim_last_find
            if motion == ",":
                flip = {"f": "F", "F": "f", "t": "T", "T": "t"}
                last_cmd = flip[last_cmd]
            target = self._find_char_on_line(row, col, last_cmd, last_target, count)
            if target is None:
                return None
            if last_cmd in ("f", "t"):
                return (row, col), (row, min(target[1] + 1, len(line))), False
            return target, (row, col), False

        return None

    @staticmethod
    def _split_vim_pending(pending: str) -> tuple[str, str, str]:
        """将 pending 拆分为 (前置数字, 操作符/单键前缀, 后续修饰符)。"""
        i = 0
        while i < len(pending) and pending[i].isdigit():
            i += 1
        pre_digits = pending[:i]
        rest = pending[i:]
        if not rest:
            return pre_digits, "", ""
        return pre_digits, rest[0], rest[1:]

    def _handle_vim_normal_key(self, event: events.Key) -> bool:
        key = event.key
        char = event.character or ""
        row, col = self.cursor_location
        lines = self._lines()
        line = lines[row]

        # Allow arrow keys & page navigation natively
        if key in ("up", "down", "left", "right", "home", "end", "pageup", "pagedown"):
            self._vim_pending = ""
            return False

        # Pass through modal shortcuts (Ctrl+S, F1, F2, Ctrl+Space)
        if key in ("ctrl+s", "f1", "f2", "ctrl+@", "ctrl+space"):
            return False

        if key == "ctrl+r":
            self.redo()
            return True

        if key == "escape":
            if self._vim_pending:
                self._vim_pending = ""
                self._notify_mode_change()
                return True
            return False

        pre_digits, head, tail = self._split_vim_pending(self._vim_pending)
        pre_count = int(pre_digits) if pre_digits else 1
        has_pre_count = bool(pre_digits)

        # 1) 正在等待操作符/单键前缀的后续输入
        if head:
            # 1a) r{c}: 替换光标下字符
            if head == "r":
                self._vim_pending = ""
                self._notify_mode_change()
                if char and col < len(line):
                    end_col = min(len(line), col + pre_count)
                    span_len = end_col - col
                    self.replace(char * span_len, start=(row, col), end=(row, end_col))
                    self._move_to(row, max(col, end_col - 1))
                return True

            # 1b) f/F/t/T + {c}: 行内字符查找
            if head in ("f", "F", "t", "T"):
                self._vim_pending = ""
                self._notify_mode_change()
                if char:
                    self._vim_last_find = (head, char)
                    target = self._find_char_on_line(row, col, head, char, pre_count)
                    if target is not None:
                        self._move_to(target[0], target[1])
                return True

            # 1c) g + g: 跳转到文件首行（或指定行号 count gg）
            if head == "g":
                self._vim_pending = ""
                self._notify_mode_change()
                if char == "g":
                    target_row = (
                        max(0, min(pre_count - 1, len(lines) - 1))
                        if has_pre_count
                        else 0
                    )
                    self._move_to(target_row, 0)
                return True

            # 1d) 操作符等待态: d / c / y / > / <
            if head in ("d", "c", "y", ">", "<"):
                op = head
                j = 0
                while j < len(tail) and tail[j].isdigit():
                    j += 1
                op_digits = tail[:j]
                mod = tail[j:]
                total_count = pre_count * (int(op_digits) if op_digits else 1)

                # 允许在操作符后继续输入数字计数（如 d2w、2d3w）
                if not mod and char.isdigit() and (char != "0" or op_digits):
                    self._vim_pending += char
                    self._notify_mode_change()
                    return True

                # 正在等待文本对象字符（diw / daw / dis / das / ci" / da( ...）
                if mod in ("i", "a"):
                    self._vim_pending = ""
                    self._notify_mode_change()
                    if op in ("d", "c", "y") and char:
                        obj = self._resolve_text_object(
                            row, col, char, inner=(mod == "i")
                        )
                        if obj is not None:
                            self._apply_vim_operator(op, obj[0], obj[1], linewise=False)
                    return True

                # 正在等待行内字符查找目标（df) / dt, / cf" / yT( ...）
                if mod in ("f", "F", "t", "T"):
                    self._vim_pending = ""
                    self._notify_mode_change()
                    if op in ("d", "c", "y") and char:
                        self._vim_last_find = (mod, char)
                        target = self._find_char_on_line(row, col, mod, char, total_count)
                        if target is not None:
                            if mod in ("f", "t"):
                                self._apply_vim_operator(
                                    op,
                                    (row, col),
                                    (row, min(target[1] + 1, len(line))),
                                    linewise=False,
                                )
                            else:
                                self._apply_vim_operator(
                                    op, target, (row, col), linewise=False
                                )
                    return True

                # 正在等待第二个 g（dgg / cgg / ygg / >gg / <gg）
                if mod == "g":
                    self._vim_pending = ""
                    self._notify_mode_change()
                    if char == "g":
                        self._apply_vim_operator(op, (0, 0), (row, 0), linewise=True)
                    return True

                # 双写操作符：dd / cc / yy / >> / <<（支持计数如 3dd、2>>）
                if char == op:
                    self._vim_pending = ""
                    self._notify_mode_change()
                    end_row = min(row + total_count - 1, len(lines) - 1)
                    self._apply_vim_operator(op, (row, 0), (end_row, 0), linewise=True)
                    return True

                if op in ("d", "c", "y") and char in ("i", "a", "f", "F", "t", "T", "g"):
                    self._vim_pending += char
                    self._notify_mode_change()
                    return True

                if op in (">", "<") and char == "g":
                    self._vim_pending += char
                    self._notify_mode_change()
                    return True

                # ds / cs / ys：快捷删除/修改/复制当前句子（语句）
                if op in ("d", "c", "y") and char == "s":
                    self._vim_pending = ""
                    self._notify_mode_change()
                    obj = self._resolve_sentence_object(row, col, inner=(op == "c"))
                    if obj is not None:
                        self._apply_vim_operator(op, obj[0], obj[1], linewise=False)
                    return True

                # 操作符 + 移动（dw / db / de / dW / d$ / d0 / d^ / dj / dk / dG / d% / >j / <k ...）
                self._vim_pending = ""
                self._notify_mode_change()
                resolved = self._resolve_operator_motion(op, char, row, col, total_count)
                if resolved is not None:
                    start_loc, end_loc, is_linewise = resolved
                    self._apply_vim_operator(op, start_loc, end_loc, linewise=is_linewise)
                return True

            self._vim_pending = ""
            self._notify_mode_change()
            return True

        # 2) 累积前置数字计数（注意：0 仅在已有计数时作为数字，否则为行首移动）
        if char.isdigit() and (char != "0" or has_pre_count):
            self._vim_pending += char
            self._notify_mode_change()
            return True

        # 3) 进入等待后续按键的操作符/前缀状态
        if char in ("g", "d", "y", "c", ">", "<", "f", "F", "t", "T", "r"):
            self._vim_pending += char
            self._notify_mode_change()
            return True

        if has_pre_count:
            self._vim_pending = ""
            self._notify_mode_change()

        if self._handle_vim_motion(
            char, row, col, count=pre_count, has_explicit_count=has_pre_count
        ):
            return True

        if char == "v":
            self._visual_anchor = (row, col)
            self._visual_linewise = False
            self._set_vim_mode("VISUAL")
            self.selection = Selection((row, col), (row, col))
            return True

        if char == "V":
            self._visual_anchor = (row, 0)
            self._visual_linewise = True
            self._set_vim_mode("VISUAL")
            self.selection = Selection((row, 0), (row, len(line)))
            return True

        if char == "i":
            self._set_vim_mode("INSERT")
            return True
        if char == "a":
            self._set_vim_mode("INSERT")
            self.move_cursor((row, min(col + 1, len(line))))
            return True
        if char == "I":
            first = len(line) - len(line.lstrip())
            self._set_vim_mode("INSERT")
            self.move_cursor((row, first))
            return True
        if char == "A":
            self._set_vim_mode("INSERT")
            self.move_cursor((row, len(line)))
            return True
        if char == "o":
            indent = self._indent_after_line(line)
            self.replace(f"\n{indent}", start=(row, len(line)), end=(row, len(line)))
            self._set_vim_mode("INSERT")
            self.move_cursor((row + 1, len(indent)))
            return True
        if char == "O":
            indent = line[: len(line) - len(line.lstrip())]
            self.replace(f"{indent}\n", start=(row, 0), end=(row, 0))
            self._set_vim_mode("INSERT")
            self.move_cursor((row, len(indent)))
            return True
        if char == "s":
            if col < len(line):
                end_col = min(len(line), col + pre_count)
                self._vim_register = line[col:end_col]
                self._vim_register_linewise = False
                self.replace("", start=(row, col), end=(row, end_col))
            self._set_vim_mode("INSERT")
            return True
        if char == "S":
            end_row = min(row + pre_count - 1, len(lines) - 1)
            self._apply_vim_operator("c", (row, 0), (end_row, 0), linewise=True)
            return True
        if char == "Y":
            end_row = min(row + pre_count - 1, len(lines) - 1)
            self._apply_vim_operator("y", (row, 0), (end_row, 0), linewise=True)
            return True
        if char == "C":
            self._vim_register = line[col:]
            self._vim_register_linewise = False
            self.replace("", start=(row, col), end=(row, len(line)))
            self._set_vim_mode("INSERT")
            return True
        if char == "D":
            self._vim_register = line[col:]
            self._vim_register_linewise = False
            self.replace("", start=(row, col), end=(row, len(line)))
            self._move_to(row, max(0, col - 1))
            return True
        if char == "x":
            if col < len(line):
                end_col = min(len(line), col + pre_count)
                self._vim_register = line[col:end_col]
                self._vim_register_linewise = False
                self.replace("", start=(row, col), end=(row, end_col))
                self._move_to(row, col)
            return True
        if char == "X":
            if col > 0:
                start_col = max(0, col - pre_count)
                self._vim_register = line[start_col:col]
                self._vim_register_linewise = False
                self.replace("", start=(row, start_col), end=(row, col))
                self._move_to(row, start_col)
            return True
        if char == "~":
            if col < len(line):
                end_col = min(len(line), col + pre_count)
                swapped = line[col:end_col].swapcase()
                self.replace(swapped, start=(row, col), end=(row, end_col))
                self._move_to(row, min(end_col, max(0, len(line) - 1)))
            return True
        if char == "p":
            if self._vim_register:
                for _ in range(pre_count):
                    cur_r, cur_c = self.cursor_location
                    cur_line = self._lines()[cur_r]
                    if self._vim_register_linewise:
                        self.replace(
                            f"\n{self._vim_register}",
                            start=(cur_r, len(cur_line)),
                            end=(cur_r, len(cur_line)),
                        )
                        self._move_to(cur_r + 1, 0)
                    else:
                        ins_col = min(cur_c + 1, len(cur_line))
                        self.replace(
                            self._vim_register,
                            start=(cur_r, ins_col),
                            end=(cur_r, ins_col),
                        )
                        self._move_to(cur_r, ins_col + len(self._vim_register) - 1)
            return True
        if char == "P":
            if self._vim_register:
                for _ in range(pre_count):
                    cur_r, cur_c = self.cursor_location
                    if self._vim_register_linewise:
                        self.replace(
                            f"{self._vim_register}\n",
                            start=(cur_r, 0),
                            end=(cur_r, 0),
                        )
                        self._move_to(cur_r, 0)
                    else:
                        self.replace(
                            self._vim_register,
                            start=(cur_r, cur_c),
                            end=(cur_r, cur_c),
                        )
                        self._move_to(cur_r, cur_c)
            return True
        if char == "J":
            for _ in range(pre_count):
                cur_lines = self._lines()
                cur_r = self.cursor_location[0]
                if cur_r + 1 >= len(cur_lines):
                    break
                cur_line = cur_lines[cur_r]
                next_trimmed = cur_lines[cur_r + 1].lstrip()
                sep = " " if cur_line and next_trimmed else ""
                self.replace(
                    f"{sep}{next_trimmed}",
                    start=(cur_r, len(cur_line)),
                    end=(cur_r + 1, len(cur_lines[cur_r + 1])),
                )
            return True
        if char == "u":
            for _ in range(pre_count):
                self.undo()
            return True

        # Swallow all other printable keys in NORMAL mode so text isn't accidentally inserted
        return bool(char) or key in ("backspace", "delete", "enter", "tab")

    def _handle_vim_visual_key(self, event: events.Key) -> bool:
        key = event.key
        char = event.character or ""
        row, col = self.cursor_location

        if key in ("ctrl+s", "f1", "f2"):
            return False
        if (
            key == "escape"
            or (char == "v" and not self._visual_linewise)
            or (char == "V" and self._visual_linewise)
        ):
            self._set_vim_mode("NORMAL")
            return True

        if self._vim_pending:
            pending = self._vim_pending
            self._vim_pending = ""
            self._notify_mode_change()
            if pending == "g" and char == "g":
                self._move_to(0, 0)
                return True
            if pending in ("f", "F", "t", "T") and char:
                self._vim_last_find = (pending, char)
                target = self._find_char_on_line(row, col, pending, char, 1)
                if target is not None:
                    self._move_to(target[0], target[1])
                return True
            return True

        if char in ("g", "f", "F", "t", "T"):
            self._vim_pending = char
            self._notify_mode_change()
            return True

        if self._handle_vim_motion(char, row, col):
            return True

        start, end = sorted((self.selection.start, self.selection.end))
        lines = self._lines()
        if self._visual_linewise:
            sr, er = start[0], end[0]
            if char == ">":
                self._indent_lines(sr, er, 1)
                self._set_vim_mode("NORMAL")
                return True
            if char == "<":
                self._indent_lines(sr, er, -1)
                self._set_vim_mode("NORMAL")
                return True
            if char in ("y", "d", "x", "c"):
                op = "d" if char == "x" else char
                self._apply_vim_operator(op, (sr, 0), (er, 0), linewise=True)
                if op != "c":
                    self._set_vim_mode("NORMAL")
                return True
            return bool(char) or key in ("backspace", "delete", "enter", "tab")

        # Include the character under cursor in Vim character-wise visual mode
        end_r, end_c = end
        if end_c < len(lines[end_r]):
            end_inc = (end_r, end_c + 1)
        else:
            end_inc = (end_r, end_c)

        if char == ">":
            self._indent_lines(start[0], end[0], 1)
            self._set_vim_mode("NORMAL")
            return True
        if char == "<":
            self._indent_lines(start[0], end[0], -1)
            self._set_vim_mode("NORMAL")
            return True
        if char == "~":
            selected = self._extract_text(start, end_inc)
            self.replace(selected.swapcase(), start=start, end=end_inc)
            self._set_vim_mode("NORMAL")
            self._move_to(start[0], start[1])
            return True

        if char in ("y", "d", "x", "c"):
            self.selection = Selection(start, end_inc)
            self._vim_register = self.selected_text
            self._vim_register_linewise = False
            if char in ("d", "x", "c"):
                self.replace("", start=start, end=end_inc)
                self.move_cursor(start)
                self._set_vim_mode("INSERT" if char == "c" else "NORMAL")
            else:
                self._set_vim_mode("NORMAL")
            return True

        return bool(char) or key in ("backspace", "delete", "enter", "tab")

    async def _on_key(self, event: events.Key) -> None:
        screen = self.screen
        if isinstance(screen, ScriptEditorModal):
            if event.key in ("ctrl+@", "ctrl+space"):
                event.prevent_default()
                event.stop()
                if self.vim_enabled and self.vim_mode != "INSERT":
                    self._set_vim_mode("INSERT")
                screen.trigger_completions(explicit=True)
                return
            if screen.has_active_completions():
                if event.key == "down":
                    event.prevent_default()
                    event.stop()
                    screen.move_completion_selection(1)
                    return
                if event.key == "up":
                    event.prevent_default()
                    event.stop()
                    screen.move_completion_selection(-1)
                    return
                if event.key in ("tab", "enter"):
                    event.prevent_default()
                    event.stop()
                    screen.accept_completion()
                    return
                if event.key == "escape":
                    event.prevent_default()
                    event.stop()
                    screen.hide_completions()
                    return

            if self.vim_enabled:
                if self.vim_mode == "INSERT":
                    if event.key == "escape":
                        event.prevent_default()
                        event.stop()
                        row, col = self.cursor_location
                        self._set_vim_mode("NORMAL")
                        self._move_to(row, max(0, col - 1))
                        return

                    char = event.character or ""
                    now = time.monotonic()
                    if (
                        self._insert_j_loc is not None
                        and (now - self._insert_j_time) <= self._VIM_INSERT_MAP_TIMEOUT
                    ):
                        j_row, j_col = self._insert_j_loc
                        lines = self._lines()
                        j_valid = (
                            self.cursor_location == (j_row, j_col + 1)
                            and j_row < len(lines)
                            and j_col < len(lines[j_row])
                            and lines[j_row][j_col] == "j"
                        )
                        if j_valid and char == "j":
                            event.prevent_default()
                            event.stop()
                            self._clear_insert_j()
                            self.replace("", start=(j_row, j_col), end=(j_row, j_col + 1))
                            screen.hide_completions()
                            self._set_vim_mode("NORMAL")
                            self._move_to(j_row, max(0, j_col - 1))
                            return
                        if j_valid and char == "k":
                            event.prevent_default()
                            event.stop()
                            self._clear_insert_j()
                            self._ensure_cursor_visible()
                            return
                    self._clear_insert_j()
                    if char == "j":
                        self._insert_j_time = now
                        self._insert_j_loc = self.cursor_location
                elif self.vim_mode == "NORMAL":
                    if self._handle_vim_normal_key(event):
                        event.prevent_default()
                        event.stop()
                        self._ensure_cursor_visible()
                        return
                elif self.vim_mode == "VISUAL":
                    if self._handle_vim_visual_key(event):
                        event.prevent_default()
                        event.stop()
                        self._ensure_cursor_visible()
                        return

            if event.key == "enter" and (not self.vim_enabled or self.vim_mode == "INSERT"):
                event.prevent_default()
                event.stop()
                self._clear_insert_j()
                start, end = sorted((self.selection.start, self.selection.end))
                lines = self._lines()
                cur_line = lines[start[0]] if start[0] < len(lines) else ""
                indent = self._indent_after_line(cur_line[: start[1]])
                self.replace(f"\n{indent}", start=start, end=end)
                self.move_cursor((start[0] + 1, len(indent)))
                self._ensure_cursor_visible()
                return

        await super()._on_key(event)
        self._ensure_cursor_visible()


class ScriptEditorModal(ModalScreen[Optional[tuple[str, str, str]]]):
    """快捷键 `e` 弹出的自定义脚本编辑器（语法高亮 / Vim 模式 / 代码补全 / 实时提示 / 帮助文档）。"""

    BINDINGS = [
        Binding("escape", "cancel", "取消", show=True),
        Binding("ctrl+s", "save_script", "保存", show=True),
        Binding("f1", "toggle_docs", "帮助文档", show=True),
        Binding("f2", "toggle_vim", "Vim开关", show=True),
    ]

    CSS = """
    ScriptEditorModal {
        align: center middle;
        background: rgba(17, 17, 27, 0.72);
    }

    #script-dialog {
        width: 96%;
        max-width: 128;
        height: 92%;
        background: #1e1e2e;
        border: round #b4befe;
        padding: 1 2;
    }

    #script-name-row {
        height: 1;
        margin-bottom: 1;
        align: left middle;
    }

    #script-dialog-title {
        width: auto;
        height: 1;
        color: #f9e2af;
        text-style: bold;
        margin-right: 1;
    }

    #script-name-input {
        width: 1fr;
    }

    #script-shortcuts {
        width: auto;
        height: 1;
        color: #9399b2;
        margin-left: 1;
    }

    #script-hint-bar {
        height: 1;
        color: #94e2d5;
        background: #181825;
        border-left: thick #b4befe;
        padding: 0 1;
        margin-bottom: 1;
    }

    #script-code-editor {
        height: 1fr;
        min-height: 7;
        background: #181825;
        border: round #45475a;
    }

    #script-code-editor:focus {
        border: round #b4befe;
    }

    #script-completions {
        height: auto;
        max-height: 6;
        background: #181825;
        border: round #f9e2af;
        margin-top: 0;
    }

    #script-docs-scroll {
        height: 1fr;
        min-height: 7;
        background: #181825;
        border: round #89b4fa;
        padding: 0 1;
        overflow-y: auto;
        overflow-x: auto;
    }

    #script-status-row {
        height: 1;
        margin-top: 0;
        align: left middle;
    }

    #script-vim-badge {
        width: auto;
        margin-right: 2;
    }

    #script-validation-msg {
        width: 1fr;
        color: #9399b2;
    }

    #script-dialog-actions {
        height: 1;
        margin-top: 1;
        align: right middle;
    }

    #script-dialog-actions Button {
        min-width: 8;
        height: 1;
        margin-left: 1;
        border: none;
        background: #313244;
        color: #cdd6f4;
    }

    #script-dialog-actions Button:hover {
        background: #45475a;
    }

    #script-dialog-actions Button.-primary {
        background: #313244;
        color: #b4befe;
        text-style: bold;
    }

    #script-dialog-actions Button.-error {
        background: #3b222c;
        color: #f38ba8;
    }

    .hidden {
        display: none;
    }
    """

    def __init__(
        self,
        *,
        initial_name: str = "",
        initial_code: str = DEFAULT_SCRIPT_TEMPLATE,
        is_existing: bool = False,
        vim_enabled: bool = True,
    ) -> None:
        super().__init__()
        self._initial_name = initial_name
        self._initial_code = initial_code
        self._is_existing = is_existing
        self._vim_enabled = vim_enabled
        self._completion_items: list[CompletionItem] = []
        self._completion_start_col: int = 0
        self._suppress_auto_complete: bool = False
        self._docs_visible: bool = False
        self._check_timer = None
        self._last_checked_code: Optional[str] = None
        self._last_check_ok: bool = True

    _AUTO_CHECK_DEBOUNCE: float = 0.45

    def compose(self) -> ComposeResult:
        with Vertical(id="script-dialog"):
            with Horizontal(id="script-name-row"):
                yield Static("◈ 脚本:", id="script-dialog-title")
                yield Input(
                    value=self._initial_name,
                    placeholder="配置名称，如 daily_explore_realm",
                    compact=True,
                    id="script-name-input",
                )
                yield Static("^S保存 F1文档 F2Vim", id="script-shortcuts")
            yield Static(
                "提示: Tab/Enter 补全 · ↑↓ 选择 · Ctrl+Space 触发 · F1 文档",
                id="script-hint-bar",
            )
            yield CodeEditorArea(
                self._initial_code,
                vim_enabled=self._vim_enabled,
                id="script-code-editor",
            )
            yield OptionList(id="script-completions", classes="hidden")
            with ScrollableContainer(id="script-docs-scroll", classes="hidden"):
                yield Markdown(SCRIPT_API_DOCS, id="script-docs-md")
            with Horizontal(id="script-status-row"):
                yield Static("", id="script-vim-badge")
                yield Static("", id="script-validation-msg")
            with Horizontal(id="script-dialog-actions"):
                yield Button("Vim: ON (F2)", id="btn-script-vim", compact=True)
                yield Button("帮助文档 (F1)", id="btn-script-docs", compact=True)
                yield Button(
                    "删除",
                    id="btn-script-delete",
                    variant="error",
                    disabled=not self._is_existing,
                    compact=True,
                )
                yield Button("取消", id="btn-script-cancel", compact=True)
                yield Button(
                    "保存配置",
                    id="btn-script-save",
                    variant="primary",
                    compact=True,
                )

    def on_mount(self) -> None:
        self.update_vim_indicator()
        self._refresh_hint()
        self.run_live_check()

    def on_unmount(self) -> None:
        self._cancel_check_timer()

    def _set_status(self, message: str, color: str = "#8b949e") -> None:
        self.query_one("#script-validation-msg", Static).update(
            Text(message, style=color)
        )

    def update_vim_indicator(self) -> None:
        if not self.is_mounted:
            return
        editor = self.query_one("#script-code-editor", CodeEditorArea)
        badge = self.query_one("#script-vim-badge", Static)
        vim_btn = self.query_one("#btn-script-vim", Button)
        if not editor.vim_enabled:
            badge.update(Text("[STD]", style="bold #8b949e"))
            vim_btn.label = "Vim: OFF (F2)"
            return
        vim_btn.label = "Vim: ON (F2)"
        colors = {
            "NORMAL": "bold #d4a373",
            "INSERT": "bold #3fb950",
            "VISUAL": "bold #d2a8ff",
        }
        pending = f" ({editor._vim_pending})" if editor._vim_pending else ""
        badge.update(
            Text(f"[VIM: {editor.vim_mode}{pending}]", style=colors[editor.vim_mode])
        )

    # ------------------------------------------------------------------
    # 代码补全与实时代码提示
    # ------------------------------------------------------------------
    def has_active_completions(self) -> bool:
        comp_list = self.query_one("#script-completions", OptionList)
        return (not comp_list.has_class("hidden")) and bool(self._completion_items)

    def hide_completions(self) -> None:
        self._completion_items = []
        comp_list = self.query_one("#script-completions", OptionList)
        comp_list.clear_options()
        comp_list.add_class("hidden")

    def _refresh_hint(self) -> None:
        editor = self.query_one("#script-code-editor", CodeEditorArea)
        row, col = editor.cursor_location
        hint = get_code_hint(editor.text, row, col)
        self.query_one("#script-hint-bar", Static).update(hint)

    def trigger_completions(self, *, explicit: bool = False) -> None:
        if self._docs_visible:
            return
        editor = self.query_one("#script-code-editor", CodeEditorArea)
        if not explicit and editor.vim_enabled and editor.vim_mode != "INSERT":
            self.hide_completions()
            return
        row, col = editor.cursor_location
        start_col, items = get_completions(editor.text, row, col, explicit=explicit)
        comp_list = self.query_one("#script-completions", OptionList)
        if not items:
            self.hide_completions()
            return
        self._completion_start_col = start_col
        self._completion_items = items[:12]
        comp_list.clear_options()
        kind_colors = {
            "task": "#d4a373",
            "method": "#79c0ff",
            "param": "#ffa657",
            "state": "#3fb950",
            "func": "#d2a8ff",
            "keyword": "#ff7b72",
            "value": "#a5d6ff",
            "unit": "#7ee787",
            "event": "#f0883e",
            "var": "#c9d1d9",
        }
        for item in self._completion_items:
            color = kind_colors.get(item.kind, "#c9d1d9")
            prompt = Text()
            prompt.append(f"[{item.kind:<6}] ", style=color)
            prompt.append(item.label, style=f"bold {color}")
            if item.detail:
                prompt.append(f"  {item.detail}", style="#8b949e")
            if item.doc:
                prompt.append(f"  — {item.doc}", style="#6e7681")
            comp_list.add_option(Option(prompt))
        comp_list.highlighted = 0
        comp_list.remove_class("hidden")

    def move_completion_selection(self, delta: int) -> None:
        if not self.has_active_completions():
            return
        comp_list = self.query_one("#script-completions", OptionList)
        count = len(self._completion_items)
        cur = comp_list.highlighted if comp_list.highlighted is not None else 0
        comp_list.highlighted = (cur + delta) % count

    def accept_completion(self, index: Optional[int] = None) -> None:
        if not self.has_active_completions():
            return
        comp_list = self.query_one("#script-completions", OptionList)
        idx = comp_list.highlighted if index is None else index
        if idx is None or not (0 <= idx < len(self._completion_items)):
            return
        item = self._completion_items[idx]
        editor = self.query_one("#script-code-editor", CodeEditorArea)
        row, col = editor.cursor_location
        self._suppress_auto_complete = True
        try:
            editor.replace(
                item.insert_text,
                start=(row, self._completion_start_col),
                end=(row, col),
            )
            editor.move_cursor((row, self._completion_start_col + len(item.insert_text)))
        finally:
            self._suppress_auto_complete = False
        self.hide_completions()
        self._refresh_hint()
        editor.focus()

    @on(TextArea.Changed, "#script-code-editor")
    def _on_editor_changed(self) -> None:
        if not self.is_mounted:
            return
        editor = self.query_one("#script-code-editor", CodeEditorArea)
        editor._ensure_cursor_visible()
        self._refresh_hint()
        self._schedule_live_check()
        if not self._suppress_auto_complete:
            self.trigger_completions(explicit=False)

    @on(TextArea.SelectionChanged, "#script-code-editor")
    def _on_editor_selection_changed(self) -> None:
        if not self.is_mounted:
            return
        editor = self.query_one("#script-code-editor", CodeEditorArea)
        editor._ensure_cursor_visible()
        self._refresh_hint()

    @on(OptionList.OptionSelected, "#script-completions")
    def _on_completion_selected(self, event: OptionList.OptionSelected) -> None:
        self.accept_completion(index=event.option_index)

    # ------------------------------------------------------------------
    # 内置帮助文档 / Vim 切换 / 校验保存
    # ------------------------------------------------------------------
    def action_toggle_vim(self) -> None:
        editor = self.query_one("#script-code-editor", CodeEditorArea)
        editor.set_vim_enabled(not editor.vim_enabled)
        if not editor.vim_enabled:
            self.hide_completions()
        editor.focus()

    def action_toggle_docs(self) -> None:
        self._docs_visible = not self._docs_visible
        editor = self.query_one("#script-code-editor", CodeEditorArea)
        docs = self.query_one("#script-docs-scroll", ScrollableContainer)
        btn = self.query_one("#btn-script-docs", Button)
        if self._docs_visible:
            self.hide_completions()
            editor.add_class("hidden")
            docs.remove_class("hidden")
            btn.label = "返回编辑 (F1)"
            docs.focus()
        else:
            docs.add_class("hidden")
            editor.remove_class("hidden")
            btn.label = "帮助文档 (F1)"
            editor.focus()

    def action_cancel(self) -> None:
        if self.has_active_completions():
            self.hide_completions()
            return
        if self._docs_visible:
            self.action_toggle_docs()
            return
        self.dismiss(None)

    def action_save_script(self) -> None:
        self._do_save()

    def _cancel_check_timer(self) -> None:
        if self._check_timer is not None:
            self._check_timer.stop()
            self._check_timer = None

    def _schedule_live_check(self) -> None:
        self._cancel_check_timer()
        self._check_timer = self.set_timer(
            self._AUTO_CHECK_DEBOUNCE, self.run_live_check
        )

    def run_live_check(self, *, force: bool = False) -> bool:
        self._cancel_check_timer()
        if not self.is_mounted:
            return False
        code = self.query_one("#script-code-editor", CodeEditorArea).text
        if not force and code == self._last_checked_code:
            return self._last_check_ok
        self._last_checked_code = code
        if not code.strip():
            self._last_check_ok = False
            self._set_status("待输入脚本内容", "#8b949e")
            return False
        try:
            validate_script(code)
            self._last_check_ok = True
            mode_label = "高层 .oas" if is_high_level_dsl(code) else "底层 IR"
            self._set_status(f"✓ {mode_label} 语法正常", "#3fb950")
            return True
        except ScriptSyntaxError as exc:
            self._last_check_ok = False
            self._set_status(f"✕ {exc}", "#f85149")
            return False

    def _do_save(self) -> None:
        name = self.query_one("#script-name-input", Input).value.strip()
        if not name:
            self._set_status("✕ 请先填写配置名称", "#f85149")
            return
        if not self.run_live_check():
            return
        code = self.query_one("#script-code-editor", CodeEditorArea).text
        self.dismiss(("save", name, code))

    @on(Button.Pressed, "#btn-script-vim")
    def _on_vim_button(self) -> None:
        self.action_toggle_vim()

    @on(Button.Pressed, "#btn-script-docs")
    def _on_docs_button(self) -> None:
        self.action_toggle_docs()

    @on(Button.Pressed, "#btn-script-save")
    def _on_save(self) -> None:
        self._do_save()

    @on(Button.Pressed, "#btn-script-delete")
    def _on_delete(self) -> None:
        if self._initial_name:
            self.dismiss(("delete", self._initial_name, ""))

    @on(Button.Pressed, "#btn-script-cancel")
    def _on_cancel(self) -> None:
        self.dismiss(None)


class RemoteControlModal(ModalScreen[None]):
    """快捷键 `r` 弹出的手机远程遥控面板（不改变 TUI 主界面布局）。"""

    BINDINGS = [
        Binding("escape", "close_modal", "关闭", show=True),
    ]

    CSS = """
    RemoteControlModal {
        align: center middle;
        background: rgba(17, 17, 27, 0.72);
    }

    #remote-dialog {
        width: 74;
        max-width: 92%;
        height: auto;
        max-height: 84%;
        background: #1e2030;
        border: round #b7bdf8;
        padding: 1 2;
    }

    #remote-title {
        color: #eed49f;
        text-style: bold;
        margin-bottom: 1;
    }

    #remote-status-line {
        color: #cad3f5;
        margin-bottom: 1;
    }

    #remote-urls-box {
        background: #24273a;
        border: round #494d64;
        padding: 1;
        color: #8bd5ca;
        margin-bottom: 1;
    }

    #remote-hint {
        color: #939ab7;
        margin-bottom: 1;
    }

    #remote-actions {
        height: 1;
        align: right middle;
    }

    #remote-actions Button {
        min-width: 10;
        height: 1;
        margin-left: 1;
        border: none;
        background: #363a4f;
        color: #cad3f5;
    }

    #remote-actions Button:hover {
        background: #494d64;
    }

    #btn-remote-toggle.-success {
        background: #274038;
        color: #a6da95;
        text-style: bold;
    }

    #btn-remote-toggle.-error {
        background: #442733;
        color: #ed8796;
        text-style: bold;
    }
    """

    def __init__(self, tui_app: "OnmyojiTUI") -> None:
        super().__init__()
        self._tui = tui_app
        self._poll_timer = None

    def compose(self) -> ComposeResult:
        with Vertical(id="remote-dialog"):
            yield Static("◈ 手机远程遥控（Cloudflare 公网隧道 · 与 TUI 实时同步）", id="remote-title")
            yield Static("", id="remote-status-line")
            yield Static("", id="remote-urls-box")
            yield Static(
                "开启后会自动建立 Cloudflare 公网隧道，外出用手机流量打开链接即可同步控制，关闭弹窗不影响后台运行。",
                id="remote-hint",
            )
            with Horizontal(id="remote-actions"):
                yield Button("复制链接", id="btn-remote-copy", compact=True)
                yield Button("重置令牌", id="btn-remote-reset", compact=True)
                yield Button("开启遥控", id="btn-remote-toggle", variant="success", compact=True)
                yield Button("关闭 (Esc)", id="btn-remote-close", compact=True)

    def on_mount(self) -> None:
        self._refresh_view()
        self._poll_timer = self.set_interval(0.6, self._poll_tunnel)

    def on_unmount(self) -> None:
        if self._poll_timer is not None:
            self._poll_timer.stop()
            self._poll_timer = None

    def _poll_tunnel(self) -> None:
        info = self._tui._get_remote_info()
        tunnel = info.get("tunnel") or {}
        if info.get("running") and tunnel.get("status") == "starting":
            self._refresh_view()
        elif info.get("running") and tunnel.get("status") in ("running", "error"):
            self._refresh_view()
            if self._poll_timer is not None:
                self._poll_timer.stop()
                self._poll_timer = None

    def _ensure_polling(self) -> None:
        if self._poll_timer is None and self.is_mounted:
            self._poll_timer = self.set_interval(0.6, self._poll_tunnel)

    def _refresh_view(self) -> None:
        info = self._tui._get_remote_info()
        running = bool(info["running"])
        tunnel = info.get("tunnel") or {}
        t_status = tunnel.get("status", "stopped")
        status_el = self.query_one("#remote-status-line", Static)
        urls_el = self.query_one("#remote-urls-box", Static)
        toggle_btn = self.query_one("#btn-remote-toggle", Button)
        copy_btn = self.query_one("#btn-remote-copy", Button)
        reset_btn = self.query_one("#btn-remote-reset", Button)

        if running:
            if t_status == "running":
                status_el.update(
                    Text("● 远程遥控已开启 · Cloudflare 公网隧道已就绪", style="bold #a6da95")
                )
            elif t_status == "starting":
                status_el.update(
                    Text("◌ 远程遥控已开启 · 正在建立 Cloudflare 公网隧道...", style="bold #eed49f")
                )
                self._ensure_polling()
            elif t_status == "error":
                err = tunnel.get("error") or "连接失败"
                status_el.update(
                    Text(f"● 局域网遥控已开启（Cloudflare 隧道异常：{err}）", style="bold #f5a97f")
                )
            else:
                status_el.update(
                    Text("● 远程遥控已开启（固定令牌已保存）", style="bold #a6da95")
                )

            lines: list[str] = []
            endpoints = info.get("remote_endpoints") or []
            remote_urls = info.get("remote_urls") or []
            if t_status == "starting":
                lines.append("  [Cloudflare 公网] 正在分配临时 HTTPS 域名，请稍候 2~5 秒...")
            if endpoints:
                if not lines:
                    lines.append("手机配对链接（外出用 Cloudflare 公网，在家可用局域网）：")
                for ep in endpoints:
                    label = ep.get("label") or "网络"
                    lines.append(f"  [{label}] {ep['url']}")
            elif remote_urls:
                for u in remote_urls:
                    lines.append(f"  {u}")
            if info.get("local_url"):
                lines.append(f"本机访问：{info['local_url']}")
            lines.append(f"固定令牌：{info.get('token', '')}")
            urls_el.update("\n".join(lines))
            toggle_btn.label = "关闭遥控"
            toggle_btn.variant = "error"
            copy_btn.disabled = False
            reset_btn.disabled = False
        else:
            status_el.update(Text("○ 远程遥控未开启", style="bold #939ab7"))
            urls_el.update("点击下方「开启遥控」即可自动建立 Cloudflare 公网隧道并生成配对链接。")
            toggle_btn.label = "开启遥控"
            toggle_btn.variant = "success"
            copy_btn.disabled = True
            reset_btn.disabled = True

    def action_close_modal(self) -> None:
        self.dismiss(None)

    @on(Button.Pressed, "#btn-remote-toggle")
    def _on_toggle(self) -> None:
        try:
            if self._tui._get_remote_info()["running"]:
                self._tui._stop_remote_server()
            else:
                self._tui._start_remote_server()
        except Exception as exc:
            self._tui.notify(f"远程遥控切换失败：{exc}", severity="error")
        self._refresh_view()

    @on(Button.Pressed, "#btn-remote-reset")
    def _on_reset(self) -> None:
        try:
            self._tui._reset_remote_token()
        except Exception as exc:
            self._tui.notify(f"重置令牌失败：{exc}", severity="error")
        self._refresh_view()

    @on(Button.Pressed, "#btn-remote-copy")
    def _on_copy(self) -> None:
        info = self._tui._get_remote_info()
        urls = info.get("remote_urls") or []
        target = urls[0] if urls else info.get("local_url", "")
        if not target:
            return
        try:
            self._tui.copy_to_clipboard(target)
            self._tui.notify("已复制配对链接", severity="information")
        except Exception:
            self._tui.notify(f"请手动复制：{target}", severity="information")

    @on(Button.Pressed, "#btn-remote-close")
    def _on_close(self) -> None:
        self.dismiss(None)


class OnmyojiTUI(App[None]):
    """阴阳师自动化精简 TUI 主界面。"""

    TITLE = "阴阳师 · 自动化控制台"
    CSS = """
    /* Catppuccin Macchiato 柔光雾面配色（更通透的灰蓝紫层次，避免纯黑死板） */
    Screen {
        background: #24273a;
        color: #cad3f5;
        scrollbar-background: #24273a;
        scrollbar-background-hover: #24273a;
        scrollbar-background-active: #24273a;
        scrollbar-color: #494d64;
        scrollbar-color-hover: #6e738d;
        scrollbar-color-active: #b7bdf8;
        scrollbar-corner-color: #24273a;
    }

    * {
        scrollbar-background: #24273a;
        scrollbar-background-hover: #24273a;
        scrollbar-background-active: #24273a;
        scrollbar-color: #494d64;
        scrollbar-color-hover: #6e738d;
        scrollbar-color-active: #b7bdf8;
        scrollbar-corner-color: #24273a;
    }

    /* 全局输入与下拉控件 */
    Input {
        background: transparent;
        color: #cad3f5;
        border: none;
        padding: 0 1;
    }

    Input:focus {
        background: #363a4f;
        color: #cad3f5;
    }

    Input > .input--placeholder {
        color: #6e738d;
    }

    Select {
        background: transparent;
        border: none;
    }

    Select > SelectCurrent {
        background: transparent;
        color: #cad3f5;
        border: none;
        padding: 0 1;
    }

    Select:focus > SelectCurrent {
        background: #363a4f;
        color: #b7bdf8;
    }

    Select > SelectOverlay {
        background: #24273a;
        border: round #6e738d;
        color: #cad3f5;
    }

    /* 复选框：使用实心底色渲染左右半块，消除 Textual ansi_default 导致的白竖条 */
    Checkbox {
        background: transparent;
        color: #cad3f5;
        border: none;
        padding: 0 1 0 0;
    }

    Checkbox:focus {
        background: #363a4f;
        color: #b7bdf8;
    }

    Checkbox > .toggle--button {
        background: #363a4f;
        color: #6e738d;
    }

    Checkbox.-on > .toggle--button {
        background: #363a4f;
        color: #a6da95;
        text-style: bold;
    }

    Checkbox.-on {
        color: #a6da95;
    }

    Button {
        border: none;
        background: #363a4f;
        color: #cad3f5;
    }

    Button:hover {
        background: #494d64;
        color: #cad3f5;
    }

    Button:focus {
        text-style: bold;
    }

    Button:disabled {
        background: #2e3248;
        color: #5b6078;
        opacity: 1;
    }

    #top-bar {
        height: 2;
        background: #1e2030;
        border-bottom: solid #363a4f;
        padding: 0 1;
        align: left middle;
    }

    #brand-title {
        width: auto;
        color: #eed49f;
        text-style: bold;
        margin-right: 2;
    }

    #btn-run-toggle {
        min-width: 12;
        height: 1;
        margin-right: 1;
        background: #274038;
        color: #a6da95;
        text-style: bold;
    }

    #btn-run-toggle:hover {
        background: #315247;
        color: #a6da95;
    }

    #btn-run-toggle.-error {
        background: #442733;
        color: #ed8796;
    }

    #btn-run-toggle.-error:hover {
        background: #573141;
        color: #ed8796;
    }

    #btn-pause {
        min-width: 8;
        height: 1;
        margin-right: 1;
        background: #423929;
        color: #eed49f;
    }

    #btn-pause:hover {
        background: #544934;
        color: #eed49f;
    }

    #btn-pause:disabled {
        background: #2e3248;
        color: #5b6078;
    }

    #select-schedule-profile {
        width: 15;
        margin-right: 1;
    }

    #top-spacer {
        width: 1fr;
    }

    #top-state-pill {
        width: auto;
        text-style: bold;
        color: #939ab7;
    }

    TabbedContent {
        height: 1fr;
        background: #24273a;
    }

    Tabs {
        height: 2;
        background: #1e2030;
        border-bottom: solid #363a4f;
    }

    Tab {
        height: 1;
        padding: 0 2;
        background: #1e2030;
        color: #939ab7;
    }

    Tab:hover {
        color: #cad3f5;
    }

    Tab.-active {
        color: #b7bdf8;
        text-style: bold;
    }

    Underline > .underline--bar {
        color: #b7bdf8;
        background: #363a4f;
    }

    ContentSwitcher {
        height: 1fr;
        background: #24273a;
    }

    TabPane {
        height: 1fr;
        background: #24273a;
        padding: 1 1 0 1;
    }

    /* 默认精简状态卡片（3 行紧凑展示：基础状态 / 资源战绩 / 独占整行实时进度） */
    #status-card {
        height: auto;
        background: #2b2f45;
        border: round #494d64;
        padding: 0 1;
        margin-bottom: 1;
    }

    .status-row {
        height: 1;
        align: left middle;
    }

    .metric {
        width: 1fr;
        color: #cad3f5;
        margin-right: 1;
        overflow: hidden;
        text-wrap: nowrap;
    }

    .metric-last {
        width: 1fr;
        color: #cad3f5;
        overflow: hidden;
        text-wrap: nowrap;
    }

    #metric-progress {
        width: 1fr;
        color: #8bd5ca;
        margin-right: 1;
        overflow: hidden;
        text-wrap: nowrap;
    }

    #metric-eta {
        width: auto;
        color: #939ab7;
        text-wrap: nowrap;
    }

    /* 主体双栏：左侧配置 + 右侧执行顺序 */
    #workspace {
        height: 1fr;
        background: #24273a;
    }

    #config-card {
        width: 1.25fr;
        height: 1fr;
        background: #2b2f45;
        border: round #494d64;
        padding: 0 1;
        margin-right: 1;
    }

    #config-card:focus-within {
        border: round #b7bdf8;
    }

    #queue-card {
        width: 1fr;
        height: 1fr;
        background: #2b2f45;
        border: round #494d64;
        padding: 0 1;
    }

    #queue-card:focus-within {
        border: round #b7bdf8;
    }

    .card-header {
        height: 1;
        align: left middle;
        margin-bottom: 1;
    }

    .card-title {
        width: auto;
        color: #eed49f;
        text-style: bold;
        margin-right: 1;
    }

    #select-task-type {
        width: 1fr;
    }

    /* 禁止横向滚动条溢出，所有表单字段自适应宽度 */
    #config-scroll {
        height: 1fr;
        min-height: 3;
        background: #2b2f45;
        overflow-y: auto;
        overflow-x: hidden;
        scrollbar-size: 1 1;
        padding-right: 1;
    }

    #form-explore, #form-realm, #form-soul-zone, #form-awakening-zone,
    #form-wanted-quests, #form-secret-zone, #form-shikigami-challenge,
    #form-equip-souls, #form-script {
        height: auto;
        width: 100%;
    }

    .form-row {
        height: 1;
        width: 100%;
        margin-bottom: 0;
        align: left middle;
    }

    .field-label {
        width: 10;
        color: #939ab7;
        text-wrap: nowrap;
    }

    .field-input {
        width: 1fr;
        min-width: 10;
    }

    .buff-row {
        height: 1;
        width: 100%;
        margin-bottom: 0;
        align: left middle;
    }

    .buff-row Checkbox {
        width: auto;
        margin-right: 0;
        padding: 0 1 0 0;
    }

    .section-divider {
        height: 1;
        color: #eed49f;
        text-style: bold;
        margin-top: 1;
    }

    #script-preview {
        height: auto;
        background: #24273a;
        border: round #494d64;
        padding: 0 1;
        color: #cad3f5;
        margin-bottom: 1;
    }

    #btn-edit-current-script {
        width: auto;
        height: 1;
        background: #363a4f;
        color: #b7bdf8;
    }

    #btn-add-task {
        width: 100%;
        height: 1;
        margin-top: 1;
        background: #363a4f;
        color: #b7bdf8;
        text-style: bold;
    }

    #btn-add-task:hover {
        background: #494d64;
        color: #cad3f5;
    }

    #chk-return-courtyard {
        width: auto;
    }

    #queue-header-spacer {
        width: 1fr;
    }

    #queue-empty-hint {
        height: auto;
        color: #939ab7;
        padding: 0 1;
    }

    #queue-list {
        height: 1fr;
        min-height: 2;
        overflow-y: auto;
        overflow-x: hidden;
        scrollbar-size: 1 1;
        background: #24273a;
        border: round #494d64;
        padding: 0;
    }

    #queue-list > ListItem {
        padding: 0 1;
        height: auto;
        background: transparent;
        color: #cad3f5;
    }

    #queue-list > ListItem.-hovered {
        background: #30344b;
    }

    #queue-list > ListItem.-highlight {
        background: #3b405d;
        color: #f4dbd6;
        border-left: thick #b7bdf8;
    }

    #queue-list:focus > ListItem.-highlight {
        background: #454b6e;
        color: #ffffff;
        border-left: thick #eed49f;
    }

    #queue-actions {
        height: 1;
        margin-top: 1;
        align: left middle;
    }

    #queue-actions Button {
        min-width: 7;
        height: 1;
        margin-right: 1;
        background: #363a4f;
        color: #cad3f5;
    }

    #queue-actions Button:hover {
        background: #494d64;
    }

    #btn-remove {
        background: #442733;
        color: #ed8796;
    }

    #btn-remove:hover {
        background: #573141;
        color: #ed8796;
    }

    /* 独立单行提示条 */
    #app-notice-bar {
        height: 1;
        width: 100%;
        padding: 0 1;
        background: #2b2f45;
        color: #cad3f5;
        border-left: thick #b7bdf8;
    }

    #app-notice-bar.-information {
        border-left: thick #a6da95;
        color: #a6da95;
    }

    #app-notice-bar.-warning {
        border-left: thick #eed49f;
        color: #eed49f;
    }

    #app-notice-bar.-error {
        border-left: thick #ed8796;
        color: #ed8796;
    }

    /* 日志页签（默认隐藏） */
    #log-toolbar {
        height: 1;
        margin-bottom: 1;
        align: left middle;
    }

    #select-log-level {
        width: 18;
        margin-right: 1;
    }

    #btn-clear-log {
        min-width: 8;
        height: 1;
        margin-right: 2;
    }

    #log-file-hint {
        color: #9399b2;
    }

    #log-view {
        height: 1fr;
        background: #24273a;
        border: round #494d64;
        padding: 0 1;
    }

    Footer {
        background: #1e2030;
        color: #939ab7;
    }

    Footer > .footer--key {
        background: #1e2030;
        color: #b7bdf8;
        text-style: bold;
    }

    Footer > .footer--description {
        background: #1e2030;
        color: #939ab7;
    }

    FooterKey {
        background: #1e2030;
    }

    FooterKey > .footer-key--key {
        background: #1e2030;
        color: #b7bdf8;
        text-style: bold;
    }

    FooterKey > .footer-key--description {
        background: #1e2030;
        color: #939ab7;
    }

    .hidden {
        display: none;
    }
    """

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
