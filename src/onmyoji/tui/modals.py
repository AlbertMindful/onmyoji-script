"""TUI modal screens: ScriptEditorModal and RemoteControlModal."""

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

from onmyoji.tui.code_editor import CodeEditorArea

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
            yield Static("◈ 手机远程遥控", id="remote-title")
            yield Static("", id="remote-status-line")
            yield Static("", id="remote-urls-box")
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


