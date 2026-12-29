"""TUI .oas syntax highlighter and Vim-enabled CodeEditorArea widget."""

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



def _is_script_editor_modal(screen: Any) -> bool:
    from onmyoji.tui.modals import ScriptEditorModal
    return isinstance(screen, ScriptEditorModal)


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
            if _is_script_editor_modal(screen):
                screen.run_live_check()

    def _notify_mode_change(self) -> None:
        screen = self.screen
        if _is_script_editor_modal(screen):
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
        if _is_script_editor_modal(screen):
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


