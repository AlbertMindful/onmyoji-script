"""Onmyoji Auto Script DSL Language Server (LSP 3.17 over stdio).

提供给 Neovim 等支持 LSP 的编辑器使用，复用 `onmyoji.dsl` 的静态校验、代码补全与签名引擎：
- 实时语法与参数静态诊断 (`textDocument/publishDiagnostics`)
- 上下文智能补全 (`textDocument/completion`)
- 函数与方法签名提示 (`textDocument/signatureHelp`)
- 悬停文档 (`textDocument/hover`)

启动方式：
    .venv/bin/python -m onmyoji.dsl_lsp
"""

from __future__ import annotations

import json
import re
import sys
from typing import Any, BinaryIO, Optional

from onmyoji import dsl
from onmyoji.dsl import (
    CompletionItem,
    ScriptSyntaxError,
    get_completions,
    validate_script,
)

# LSP CompletionItemKind 映射
_LSP_KIND_MAP: dict[str, int] = {
    "task": 9,       # Module
    "method": 2,     # Method
    "param": 5,      # Field
    "func": 3,       # Function
    "keyword": 14,   # Keyword
    "var": 6,        # Variable
    "attr": 10,      # Property
    "value": 12,     # Value
    "preset": 6,     # Variable
    "state": 21,     # Constant
    "unit": 11,      # Unit
    "event": 23,     # Event
}

_LINE_NUM_RE = re.compile(r"(?:Line\s+|第\s*)(\d+)", re.IGNORECASE)
_WORD_CHARS_RE = re.compile(r"[A-Za-z0-9_.]")


def _extract_error_line(message: str, total_lines: int) -> int:
    """从 ScriptSyntaxError 消息中提取 0-indexed 行号。"""
    m = _LINE_NUM_RE.search(message)
    if m:
        line_idx = max(0, int(m.group(1)) - 1)
        if total_lines > 0:
            return min(line_idx, total_lines - 1)
        return 0
    return 0


def compute_diagnostics(code: str) -> list[dict[str, Any]]:
    """运行 DSL 静态校验并返回 LSP Diagnostic 列表。"""
    if not code or not code.strip():
        return []
    lines = code.splitlines()
    try:
        validate_script(code)
    except ScriptSyntaxError as exc:
        msg = str(exc)
        line_idx = _extract_error_line(msg, len(lines))
        line_text = lines[line_idx] if 0 <= line_idx < len(lines) else ""
        start_col = len(line_text) - len(line_text.lstrip()) if line_text.strip() else 0
        end_col = len(line_text.rstrip()) if line_text.strip() else len(line_text)
        if end_col <= start_col:
            end_col = start_col + 1
        return [
            {
                "range": {
                    "start": {"line": line_idx, "character": start_col},
                    "end": {"line": line_idx, "character": end_col},
                },
                "severity": 1,  # Error
                "source": "onmyoji-dsl",
                "message": msg,
            }
        ]
    return []


def compute_completions(code: str, row: int, col: int) -> list[dict[str, Any]]:
    """调用 DSL 补全引擎并转换为 LSP CompletionItem 列表。"""
    _, items = get_completions(code, row, col, explicit=True)
    lsp_items: list[dict[str, Any]] = []
    for idx, item in enumerate(items):
        lsp_item = _to_lsp_completion(item, sort_idx=idx)
        lsp_items.append(lsp_item)
    return lsp_items


def _to_lsp_completion(item: CompletionItem, *, sort_idx: int) -> dict[str, Any]:
    kind = _LSP_KIND_MAP.get(item.kind, 1)
    doc_parts: list[str] = []
    if item.detail:
        doc_parts.append(f"`{item.detail}`")
    if item.doc:
        doc_parts.append(item.doc)
    documentation: Optional[dict[str, str]] = None
    if doc_parts:
        documentation = {"kind": "markdown", "value": "\n\n".join(doc_parts)}

    payload: dict[str, Any] = {
        "label": item.label,
        "kind": kind,
        "insertText": item.insert_text,
        "detail": item.detail,
        "sortText": f"{sort_idx:04d}",
    }
    if documentation is not None:
        payload["documentation"] = documentation
    return payload


def _count_active_param(args_text: str) -> int:
    """统计调用参数文本中顶层逗号数量，确定当前激活参数索引。"""
    depth = 0
    in_quote: Optional[str] = None
    commas = 0
    for idx, ch in enumerate(args_text):
        if in_quote is not None:
            if ch == in_quote and (idx == 0 or args_text[idx - 1] != "\\"):
                in_quote = None
            continue
        if ch in ("'", '"'):
            in_quote = ch
            continue
        if ch in "([{":
            depth += 1
        elif ch in ")]}":
            depth = max(0, depth - 1)
        elif ch == "," and depth == 0:
            commas += 1
    return commas


def _split_signature_params(signature: str) -> list[str]:
    """从签名字符串 `fn(a=1, b=2)` 中拆出参数段列表。"""
    open_idx = signature.find("(")
    close_idx = signature.rfind(")")
    if open_idx < 0 or close_idx <= open_idx:
        return []
    inner = signature[open_idx + 1 : close_idx].strip()
    if not inner:
        return []
    parts: list[str] = []
    cur: list[str] = []
    depth = 0
    in_quote: Optional[str] = None
    for idx, ch in enumerate(inner):
        if in_quote is not None:
            cur.append(ch)
            if ch == in_quote and (idx == 0 or inner[idx - 1] != "\\"):
                in_quote = None
            continue
        if ch in ("'", '"'):
            in_quote = ch
            cur.append(ch)
            continue
        if ch in "([{":
            depth += 1
        elif ch in ")]}":
            depth = max(0, depth - 1)
        if ch == "," and depth == 0:
            parts.append("".join(cur).strip())
            cur = []
        else:
            cur.append(ch)
    if cur:
        parts.append("".join(cur).strip())
    return parts


def compute_signature_help(code: str, row: int, col: int) -> Optional[dict[str, Any]]:
    """计算光标所在函数/方法调用的 LSP SignatureHelp。"""
    lines = code.splitlines()
    if row < 0 or row >= len(lines):
        return None
    before_lines = lines[:row]
    cur_prefix = lines[row][: max(0, col)]
    text_before = "\n".join(before_lines + [cur_prefix])
    enclosing = dsl._find_enclosing_call(text_before)
    if enclosing is None:
        return None
    raw_callee, args_text = enclosing
    preset_types = dsl._infer_preset_types(code)
    resolved = dsl._resolve_callee(raw_callee, preset_types)
    sig_label = getattr(dsl, "_CALL_SIGNATURES", {}).get(resolved)
    if not sig_label:
        return None

    params = _split_signature_params(sig_label)
    active_param = _count_active_param(args_text)
    if params:
        active_param = min(active_param, len(params) - 1)
    else:
        active_param = 0

    return {
        "signatures": [
            {
                "label": sig_label,
                "parameters": [{"label": p} for p in params],
            }
        ],
        "activeSignature": 0,
        "activeParameter": active_param,
    }


def _extract_symbol_at(line: str, col: int) -> str:
    """提取光标位置的标识符或点分路径（如 `explore.run` 或 `preset_team`）。"""
    if not line:
        return ""
    idx = min(max(0, col), len(line) - 1)
    if not _WORD_CHARS_RE.match(line[idx]):
        if idx > 0 and _WORD_CHARS_RE.match(line[idx - 1]):
            idx -= 1
        else:
            return ""
    left = idx
    while left > 0 and _WORD_CHARS_RE.match(line[left - 1]):
        left -= 1
    right = idx + 1
    while right < len(line) and _WORD_CHARS_RE.match(line[right]):
        right += 1
    return line[left:right].strip(".")


_HL_EXTRA_HOVER: dict[str, str] = {
    "with": "**`with`** — 指定任务使用的预设御魂阵容，例如 `with \"默认/探索\"`。",
    "until": "**`until`** — 循环执行当前动作直到条件成立，例如 `until tickets == 0` 或 `until tickets full`。",
    "attempts": "**`attempts`** — 结界突破单个目标最多重试次数，例如 `raid attempts 2`。",
    "leave": "**`leave`** — 结界突破保留指定数量的突破券不打，例如 `raid leave 5 tickets`。",
    "stamina": "**`stamina`** — 当前剩余体力，也可作数值单位（如 `1200 stamina`）。",
    "battles": "**`battles`** — 累计战斗场数，也可作 `for N battles` 数量单位。",
    "chapters": "**`chapters`** — 探索章节轮数单位，用于 `explore ... for N chapters`。",
    "rounds": "**`rounds`** — 结界突破页数单位（每页 9 人），用于 `raid ... for N rounds`。",
    "hard": "**`hard`** — 探索困难难度（默认）。",
    "normal": "**`normal`** — 探索普通难度。",
}

_MULTIWORD_PHRASES: tuple[str, ...] = (
    "stop when",
    "tickets full",
    "tickets empty",
    "return courtyard",
    "shutdown emulator",
)


def _extract_phrase_at(line: str, col: int) -> str:
    """若光标落在高层多词短语（如 `stop when` / `tickets full`）上则返回该短语。"""
    if not line:
        return ""
    idx = min(max(0, col), len(line) - 1)
    for phrase in _MULTIWORD_PHRASES:
        start = 0
        while True:
            pos = line.find(phrase, start)
            if pos < 0:
                break
            end = pos + len(phrase)
            left_ok = pos == 0 or not (line[pos - 1].isalnum() or line[pos - 1] == "_")
            right_ok = end == len(line) or not (line[end].isalnum() or line[end] == "_")
            if left_ok and right_ok and pos <= idx < end:
                return phrase
            start = pos + 1
    return ""


def _build_hover_index() -> dict[str, str]:
    """从 onmyoji.dsl 动态汇总高层与底层所有内置符号、方法、属性与参数的 Markdown 文档。"""
    docs: dict[str, str] = {}

    call_sigs: dict[str, str] = getattr(dsl, "_CALL_SIGNATURES", {})
    for name, sig in call_sigs.items():
        docs[name] = f"```python\n{sig}\n```"

    def _merge_item(key: str, item: CompletionItem) -> None:
        parts: list[str] = []
        if key in call_sigs:
            parts.append(f"```python\n{call_sigs[key]}\n```")
        elif item.detail:
            parts.append(f"**`{key}`** — `{item.detail}`")
        else:
            parts.append(f"**`{key}`**")
        if item.doc:
            parts.append(item.doc)
        docs[key] = "\n\n".join(parts)

    for item in getattr(dsl, "_TOP_LEVEL_COMPLETIONS", ()):
        _merge_item(item.label.rstrip("():"), item)

    for item in getattr(dsl, "_STATE_COMPLETIONS", ()):
        _merge_item(item.label, item)

    for item in getattr(dsl, "_HL_CONDITION_COMPLETIONS", ()):
        _merge_item(item.label, item)

    for item in getattr(dsl, "_HL_EVENT_COMPLETIONS", ()):
        _merge_item(item.label, item)

    for obj_name, members in getattr(dsl, "_MEMBER_COMPLETIONS", {}).items():
        for item in members:
            mname = item.label.rstrip("()")
            _merge_item(f"{obj_name}.{mname}", item)

    for param_group_name in (
        "_EXPLORE_PARAMS",
        "_REALM_PARAMS",
        "_SOUL_ZONE_PARAMS",
        "_EQUIP_SOULS_PARAMS",
        "_FARM_CYCLE_PARAMS",
    ):
        for item in getattr(dsl, param_group_name, ()):
            pname = item.label.rstrip("=")
            if pname not in docs:
                _merge_item(pname, item)

    # 高层子句详细语法提示覆盖/补充
    for key, hint in getattr(dsl, "_HL_CLAUSE_HINTS", {}).items():
        docs[key] = f"**`{key}`**（高层 `.oas`）\n\n{hint}"

    for key, md in _HL_EXTRA_HOVER.items():
        docs.setdefault(key, md)

    return docs


_HOVER_INDEX: dict[str, str] = _build_hover_index()


def compute_hover(code: str, row: int, col: int) -> Optional[dict[str, Any]]:
    """返回光标位置符号或高层短语的 LSP Hover 文档。"""
    lines = code.splitlines()
    if row < 0 or row >= len(lines):
        return None
    line = lines[row]

    phrase = _extract_phrase_at(line, col)
    if phrase and phrase in _HOVER_INDEX:
        return {"contents": {"kind": "markdown", "value": _HOVER_INDEX[phrase]}}

    symbol = _extract_symbol_at(line, col)
    if not symbol:
        return None

    preset_types = dsl._infer_preset_types(code)
    resolved = dsl._resolve_callee(symbol, preset_types)

    doc = _HOVER_INDEX.get(resolved) or _HOVER_INDEX.get(symbol)
    if doc is None and "." in resolved:
        tail = resolved.rsplit(".", 1)[-1]
        doc = _HOVER_INDEX.get(tail)
    if doc is None:
        return None

    return {
        "contents": {
            "kind": "markdown",
            "value": doc,
        }
    }


class DSLLanguageServer:
    """基于 stdio JSON-RPC 2.0 的 Onmyoji DSL Language Server。"""

    def __init__(
        self,
        in_stream: Optional[BinaryIO] = None,
        out_stream: Optional[BinaryIO] = None,
    ) -> None:
        self._in = in_stream or sys.stdin.buffer
        self._out = out_stream or sys.stdout.buffer
        self._documents: dict[str, str] = {}
        self._shutdown_requested = False

    def _send(self, message: dict[str, Any]) -> None:
        body = json.dumps(message, ensure_ascii=False).encode("utf-8")
        header = f"Content-Length: {len(body)}\r\n\r\n".encode("ascii")
        self._out.write(header + body)
        self._out.flush()

    def _read_message(self) -> Optional[dict[str, Any]]:
        content_length: Optional[int] = None
        while True:
            line = self._in.readline()
            if not line:
                return None
            if line in (b"\r\n", b"\n"):
                break
            decoded = line.decode("ascii", errors="ignore").strip()
            if decoded.lower().startswith("content-length:"):
                try:
                    content_length = int(decoded.split(":", 1)[1].strip())
                except ValueError:
                    content_length = None
        if content_length is None or content_length < 0:
            return None
        payload = self._in.read(content_length)
        if not payload:
            return None
        return json.loads(payload.decode("utf-8"))

    def _publish_diagnostics(self, uri: str, text: str) -> None:
        self._send(
            {
                "jsonrpc": "2.0",
                "method": "textDocument/publishDiagnostics",
                "params": {
                    "uri": uri,
                    "diagnostics": compute_diagnostics(text),
                },
            }
        )

    def handle_message(self, msg: dict[str, Any]) -> bool:
        """处理单条 JSON-RPC 消息；返回 False 表示应退出主循环。"""
        method = msg.get("method")
        msg_id = msg.get("id")
        params = msg.get("params") or {}

        if method == "initialize":
            self._send(
                {
                    "jsonrpc": "2.0",
                    "id": msg_id,
                    "result": {
                        "capabilities": {
                            "textDocumentSync": 1,
                            "completionProvider": {
                                "triggerCharacters": [".", "(", ",", "=", "'", '"', " ", ">"],
                                "resolveProvider": False,
                            },
                            "signatureHelpProvider": {
                                "triggerCharacters": ["(", ","],
                            },
                            "hoverProvider": True,
                        },
                        "serverInfo": {
                            "name": "onmyoji-dsl-lsp",
                            "version": "1.0.0",
                        },
                    },
                }
            )
            return True

        if method == "initialized":
            return True

        if method == "shutdown":
            self._shutdown_requested = True
            self._send({"jsonrpc": "2.0", "id": msg_id, "result": None})
            return True

        if method == "exit":
            return False

        if method == "textDocument/didOpen":
            td = params.get("textDocument") or {}
            uri = str(td.get("uri", ""))
            text = str(td.get("text", ""))
            if uri:
                self._documents[uri] = text
                self._publish_diagnostics(uri, text)
            return True

        if method == "textDocument/didChange":
            td = params.get("textDocument") or {}
            uri = str(td.get("uri", ""))
            changes = params.get("contentChanges") or []
            if uri and changes:
                text = str(changes[-1].get("text", ""))
                self._documents[uri] = text
                self._publish_diagnostics(uri, text)
            return True

        if method == "textDocument/didSave":
            td = params.get("textDocument") or {}
            uri = str(td.get("uri", ""))
            if uri:
                text = str(params["text"]) if "text" in params else self._documents.get(uri, "")
                self._documents[uri] = text
                self._publish_diagnostics(uri, text)
            return True

        if method == "textDocument/didClose":
            td = params.get("textDocument") or {}
            uri = str(td.get("uri", ""))
            if uri:
                self._documents.pop(uri, None)
                self._send(
                    {
                        "jsonrpc": "2.0",
                        "method": "textDocument/publishDiagnostics",
                        "params": {"uri": uri, "diagnostics": []},
                    }
                )
            return True

        if method == "textDocument/completion":
            td = params.get("textDocument") or {}
            pos = params.get("position") or {}
            uri = str(td.get("uri", ""))
            row = int(pos.get("line", 0))
            col = int(pos.get("character", 0))
            text = self._documents.get(uri, "")
            items = compute_completions(text, row, col)
            self._send(
                {
                    "jsonrpc": "2.0",
                    "id": msg_id,
                    "result": {"isIncomplete": False, "items": items},
                }
            )
            return True

        if method == "textDocument/signatureHelp":
            td = params.get("textDocument") or {}
            pos = params.get("position") or {}
            uri = str(td.get("uri", ""))
            row = int(pos.get("line", 0))
            col = int(pos.get("character", 0))
            text = self._documents.get(uri, "")
            result = compute_signature_help(text, row, col)
            self._send({"jsonrpc": "2.0", "id": msg_id, "result": result})
            return True

        if method == "textDocument/hover":
            td = params.get("textDocument") or {}
            pos = params.get("position") or {}
            uri = str(td.get("uri", ""))
            row = int(pos.get("line", 0))
            col = int(pos.get("character", 0))
            text = self._documents.get(uri, "")
            result = compute_hover(text, row, col)
            self._send({"jsonrpc": "2.0", "id": msg_id, "result": result})
            return True

        # 未知请求返回 MethodNotFound，通知静默忽略
        if msg_id is not None:
            self._send(
                {
                    "jsonrpc": "2.0",
                    "id": msg_id,
                    "error": {
                        "code": -32601,
                        "message": f"Method not found: {method}",
                    },
                }
            )
        return True

    def serve_forever(self) -> int:
        while True:
            msg = self._read_message()
            if msg is None:
                break
            if not self.handle_message(msg):
                break
        return 0 if self._shutdown_requested else 1


def main() -> None:
    server = DSLLanguageServer()
    sys.exit(server.serve_forever())


if __name__ == "__main__":
    main()
