"""High-level declarative & reactive DSL frontend that lowers to the core Onmyoji DSL IR.

Design goals:
- Natural, zero-surprise domain syntax:
    params:
        budget   = 1200 stamina
        reserve  = 300 stamina
        duration = 2h
        soul     = orochi "悲鸣"

    stop when elapsed >= duration or spent >= budget
    keep reserve

    whenever tickets full:
        raid with "默认/结界突破" until tickets == 0

    repeat:
        explore hard (exp, drop) with "默认/探索" for 2 chapters
        run soul with "御魂/魂土" for 15 battles
            on storage_full -> explore hard (exp, drop) with "默认/探索" until tickets full

    on stamina_low:
        raid with "默认/结界突破" until tickets == 0
        sougenbi "痴" with "御魂/业原火" for 10 battles

    finally:
        return courtyard

- Zero runtime overhead: compiles once (LRU-cached) into clean low-level DSL code
  executed directly by `ScriptInterpreter`.
"""

from __future__ import annotations

import ast
from dataclasses import dataclass
from functools import lru_cache
import re
from typing import Optional

from onmyoji.tasks.bonus import normalize_bonus

_SOUL_DUNGEONS: frozenset[str] = frozenset({"orochi", "himiko", "sea", "sougenbi"})
_AWAKENING_DUNGEONS: dict[str, str] = {
    "fire": "fire",
    "wind": "wind",
    "water": "water",
    "thunder": "thunder",
    "火": "fire",
    "风": "wind",
    "水": "water",
    "雷": "thunder",
}
_BUFF_NAMES: frozenset[str] = frozenset({"exp", "coin", "drop"})
_SCHEDULE_PROFILES: dict[str, str] = {
    "light": "light",
    "medium": "auto",
    "heavy": "event",
    "auto": "auto",
    "event": "event",
    "保守": "light",
    "标准": "auto",
    "高强": "event",
    "轻度": "light",
    "中度": "auto",
    "重度": "event",
    "自动": "auto",
    "活动": "event",
}

_HIGH_LEVEL_TOP_PREFIXES: tuple[str, ...] = (
    "params:",
    "stop when ",
    "keep ",
    "whenever ",
    "repeat:",
    "repeat ",
    "finally:",
    "task ",
    "on ",
    "explore ",
    "raid ",
    "orochi ",
    "himiko ",
    "sea ",
    "sougenbi ",
    "awaken ",
    "awakening ",
    "secret ",
    "challenge ",
    "wanted ",
    "equip ",
    "run ",
    "refresh ",
    "schedule ",
    "return courtyard",
    "shutdown",
)
_HIGH_LEVEL_EXACT_LINES: frozenset[str] = frozenset(
    {
        "explore",
        "raid",
        "orochi",
        "himiko",
        "sea",
        "sougenbi",
        "awaken",
        "awakening",
        "secret",
        "challenge",
        "wanted",
        "refresh",
        "return courtyard",
        "shutdown",
        "shutdown emulator",
    }
)

_TIME_LITERAL_RE = re.compile(r"\b(\d+(?:\.\d+)?)(ms|h|m|s)\b")
_UNIT_LITERAL_RE = re.compile(
    r"\b(\d+(?:\.\d+)?)\s+(?:stamina|battles?|chapters?|rounds?|tickets?)\b",
    re.IGNORECASE,
)
_SOUL_SPEC_RE = re.compile(
    r'^(orochi|himiko|sea|sougenbi)(?:\s+("[^"]*"|\'[^\']*\'))?$'
)


class HighLevelSyntaxError(Exception):
    """Raised when high-level `.oas` syntax is invalid (carries 1-indexed line number)."""


@dataclass
class _Line:
    lineno: int
    indent: int
    text: str


@dataclass
class _Node:
    lineno: int
    text: str
    children: list[_Node]


def _strip_comment(line: str) -> str:
    """Strip `# ...` comments outside single/double quoted strings."""
    in_quote: Optional[str] = None
    for idx, ch in enumerate(line):
        if in_quote is not None:
            if ch == in_quote and (idx == 0 or line[idx - 1] != "\\"):
                in_quote = None
            continue
        if ch in ("'", '"'):
            in_quote = ch
        elif ch == "#":
            return line[:idx]
    return line


_ASSIGNMENT_LINE_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*\s*(?:[+\-*/%]?=)(?!=)")


def is_high_level_dsl(code: str) -> bool:
    """Fast O(N) check whether `code` uses the high-level declarative DSL frontend."""
    if not code or not code.strip():
        return False
    from onmyoji.dsl_chinese import is_chinese_dsl

    if is_chinese_dsl(code):
        return True
    for raw in code.splitlines():
        if not raw or raw[0] in (" ", "\t"):
            continue
        stripped = _strip_comment(raw).strip()
        if not stripped:
            continue
        if _ASSIGNMENT_LINE_RE.match(stripped):
            continue
        if stripped in _HIGH_LEVEL_EXACT_LINES:
            return True
        if stripped.startswith(_HIGH_LEVEL_TOP_PREFIXES):
            return True
    return False


def _parse_indented_tree(code: str) -> list[_Node]:
    """Parse indentation-structured lines into a tree preserving exact source line numbers."""
    lines: list[_Line] = []
    for idx, raw in enumerate(code.splitlines(), start=1):
        expanded = raw.replace("\t", "    ")
        cleaned = _strip_comment(expanded).rstrip()
        if not cleaned.strip():
            continue
        indent = len(cleaned) - len(cleaned.lstrip(" "))
        lines.append(_Line(lineno=idx, indent=indent, text=cleaned.strip()))

    root: list[_Node] = []
    stack: list[tuple[int, list[_Node]]] = [(0, root)]

    for ln in lines:
        popped = False
        while len(stack) > 1 and ln.indent < stack[-1][0]:
            stack.pop()
            popped = True
        if popped and ln.indent != stack[-1][0]:
            raise HighLevelSyntaxError(
                f"Line {ln.lineno}: Inconsistent indentation"
            )
        if ln.indent > stack[-1][0]:
            if not stack[-1][1]:
                raise HighLevelSyntaxError(
                    f"Line {ln.lineno}: Unexpected indentation at top level"
                )
            parent = stack[-1][1][-1]
            node = _Node(lineno=ln.lineno, text=ln.text, children=[])
            parent.children.append(node)
            stack.append((ln.indent, parent.children))
        else:
            node = _Node(lineno=ln.lineno, text=ln.text, children=[])
            stack[-1][1].append(node)

    return root


def _replace_outside_quotes(text: str, transform) -> str:
    """Apply `transform(segment)` only to unquoted parts of `text`."""
    parts: list[str] = []
    buf: list[str] = []
    in_quote: Optional[str] = None
    for idx, ch in enumerate(text):
        if in_quote is not None:
            buf.append(ch)
            if ch == in_quote and (idx == 0 or text[idx - 1] != "\\"):
                parts.append("".join(buf))
                buf = []
                in_quote = None
            continue
        if ch in ("'", '"'):
            if buf:
                parts.append(transform("".join(buf)))
                buf = []
            in_quote = ch
            buf.append(ch)
        else:
            buf.append(ch)
    if buf:
        if in_quote is not None:
            parts.append("".join(buf))
        else:
            parts.append(transform("".join(buf)))
    return "".join(parts)


def _convert_time_match(m: re.Match[str]) -> str:
    val = float(m.group(1))
    unit = m.group(2)
    if unit == "h":
        sec = val * 3600.0
    elif unit == "m":
        sec = val * 60.0
    elif unit == "ms":
        sec = val / 1000.0
    else:
        sec = val
    return f"{sec:g}"


def _lower_expr_segment(seg: str) -> str:
    seg = re.sub(r"\btickets\s+is\s+not\s+empty\b", "has_tickets", seg)
    seg = re.sub(r"\btickets\s+not\s+empty\b", "has_tickets", seg)
    seg = re.sub(r"\btickets\s+is\s+empty\b", "tickets_empty", seg)
    seg = re.sub(r"\btickets\s+empty\b", "tickets_empty", seg)
    seg = re.sub(r"\btickets\s+is\s+full\b", "tickets_full", seg)
    seg = re.sub(r"\btickets\s+full\b", "tickets_full", seg)
    seg = re.sub(r"\bstamina\s+is\s+not\s+empty\b", "has_stamina", seg)
    seg = re.sub(r"\bstamina\s+not\s+empty\b", "has_stamina", seg)
    seg = re.sub(r"\bstamina\s+is\s+empty\b", "(not has_stamina)", seg)
    seg = re.sub(r"\bstamina\s+empty\b", "(not has_stamina)", seg)
    _res_names = (
        "challenge_tickets|orochi_scales|golden_scales"
        "|awakening_high|awakening_mid|awakening_low"
        "|fire_high|fire_mid|fire_low"
        "|wind_high|wind_mid|wind_low"
        "|water_high|water_mid|water_low"
        "|thunder_high|thunder_mid|thunder_low"
    )
    seg = re.sub(
        rf"\b({_res_names})\s+(?:is\s+)?not\s+empty\b",
        r"(\1 is not None and \1 > 0)",
        seg,
    )
    seg = re.sub(
        rf"\b({_res_names})\s+(?:is\s+)?empty\b",
        r"(\1 is not None and \1 <= 0)",
        seg,
    )
    seg = re.sub(r"\bspent\b", "stamina_spent", seg)
    seg = re.sub(r"\bwall_elapsed\b", "wall_elapsed_seconds", seg)
    seg = re.sub(r"\belapsed\b", "elapsed_seconds", seg)
    seg = _UNIT_LITERAL_RE.sub(r"\1", seg)
    seg = _TIME_LITERAL_RE.sub(_convert_time_match, seg)
    return seg


_CLOCK_PHRASE_RE = re.compile(
    r"""
    (?P<str>"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*')
    | (?P<between>\bbetween\s+(?:(?P<bq1>["'])(?P<bt1q>\d{1,2}:\d{2})(?P=bq1)|(?P<bt1>\d{1,2}:\d{2})\b)\s+and\s+(?:(?P<bq2>["'])(?P<bt2q>\d{1,2}:\d{2})(?P=bq2)|(?P<bt2>\d{1,2}:\d{2})\b))
    | (?P<ab>\b(?P<ab_kw>after|before)\s+(?:(?P<abq>["'])(?P<abtq>\d{1,2}:\d{2})(?P=abq)|(?P<abt>\d{1,2}:\d{2})\b))
    | (?P<cmp>\bclock\s*(?P<op>>=|<=|==|!=|>|<)\s*(?:(?P<cq>["'])(?P<ctq>\d{1,2}:\d{2})(?P=cq)|(?P<ct>\d{1,2}:\d{2})\b))
    """,
    re.VERBOSE,
)


def _normalize_hhmm_literal(raw: str) -> str:
    h_str, m_str = raw.split(":", 1)
    h, m = int(h_str), int(m_str)
    if not (0 <= h <= 23 and 0 <= m <= 59):
        raise HighLevelSyntaxError(
            f"Invalid clock literal {raw!r}; expected 24-hour HH:MM (00:00 ~ 23:59)"
        )
    return f"{h:02d}:{m:02d}"


def _lower_clock_phrases(expr: str) -> str:
    def _repl(match: re.Match[str]) -> str:
        if match.group("str") is not None:
            return match.group("str")
        if match.group("between") is not None:
            t1 = _normalize_hhmm_literal(match.group("bt1q") or match.group("bt1"))
            t2 = _normalize_hhmm_literal(match.group("bt2q") or match.group("bt2"))
            return f'between("{t1}", "{t2}")'
        if match.group("ab") is not None:
            kw = match.group("ab_kw")
            t = _normalize_hhmm_literal(match.group("abtq") or match.group("abt"))
            return f'{kw}("{t}")'
        if match.group("cmp") is not None:
            op = match.group("op")
            t = _normalize_hhmm_literal(match.group("ctq") or match.group("ct"))
            return f'clock {op} "{t}"'
        return match.group(0)

    return _CLOCK_PHRASE_RE.sub(_repl, expr)


def _lower_expr(expr: str) -> str:
    lowered = _lower_clock_phrases(expr.strip())
    return _replace_outside_quotes(lowered, _lower_expr_segment)


def _extract_stamina_budget_exprs(lowered_cond: str) -> list[str]:
    """Extract unconditional upper-bound expressions on `stamina_spent` from `stop when`.

    Only top-level `or` disjuncts are inspected so compound `and`/`not` guards are
    never misinterpreted as unconditional stamina caps.
    """
    try:
        expr = ast.parse(lowered_cond, mode="eval").body
    except SyntaxError:
        return []

    bounds: list[str] = []

    def _visit(node: ast.expr) -> None:
        if isinstance(node, ast.BoolOp) and isinstance(node.op, ast.Or):
            for val in node.values:
                _visit(val)
            return
        if isinstance(node, ast.Compare) and len(node.ops) == 1:
            left = node.left
            op = node.ops[0]
            right = node.comparators[0]
            if isinstance(left, ast.Name) and left.id == "stamina_spent":
                if isinstance(op, ast.GtE):
                    bounds.append(ast.unparse(right))
                elif isinstance(op, ast.Gt):
                    bounds.append(f"({ast.unparse(right)}) + 1")
            elif isinstance(right, ast.Name) and right.id == "stamina_spent":
                if isinstance(op, ast.LtE):
                    bounds.append(ast.unparse(left))
                elif isinstance(op, ast.Lt):
                    bounds.append(f"({ast.unparse(left)}) + 1")

    _visit(expr)
    return bounds


def _lower_param_default(raw: str, lineno: int) -> tuple[str, bool]:
    """Lower a param default value; returns `(lowered_expr, is_soul_spec)`."""
    text = raw.strip()
    m = _SOUL_SPEC_RE.match(text)
    if m:
        dungeon = m.group(1)
        stage = m.group(2) if m.group(2) else '""'
        return f'{{"dungeon": "{dungeon}", "stage": {stage}}}', True
    if not text:
        raise HighLevelSyntaxError(f"Line {lineno}: Parameter default value cannot be empty")
    return _lower_expr(text), False


def _tokenize_clause(text: str, lineno: int) -> list[str]:
    """Tokenize an action line preserving quoted strings and parenthesized groups."""
    tokens: list[str] = []
    i = 0
    n = len(text)
    while i < n:
        while i < n and text[i].isspace():
            i += 1
        if i >= n:
            break
        ch = text[i]
        if ch in ("'", '"'):
            quote = ch
            j = i + 1
            while j < n:
                if text[j] == quote and text[j - 1] != "\\":
                    j += 1
                    break
                j += 1
            else:
                raise HighLevelSyntaxError(f"Line {lineno}: Unterminated string literal")
            tokens.append(text[i:j])
            i = j
        elif ch == "(":
            depth = 1
            j = i + 1
            in_q: Optional[str] = None
            while j < n and depth > 0:
                c = text[j]
                if in_q is not None:
                    if c == in_q and text[j - 1] != "\\":
                        in_q = None
                elif c in ("'", '"'):
                    in_q = c
                elif c == "(":
                    depth += 1
                elif c == ")":
                    depth -= 1
                j += 1
            if depth != 0:
                raise HighLevelSyntaxError(f"Line {lineno}: Unclosed '('")
            tokens.append(text[i:j])
            i = j
        else:
            j = i
            while j < n and not text[j].isspace() and text[j] not in ("(",):
                j += 1
            tokens.append(text[i:j])
            i = j
    return tokens


def _split_top_keyword(text: str, keyword: str) -> tuple[str, Optional[str]]:
    """Split `text` at the first top-level occurrence of ` keyword ` (outside quotes/parens)."""
    pattern = re.compile(rf"\b{re.escape(keyword)}\b")
    depth = 0
    in_q: Optional[str] = None
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        if in_q is not None:
            if ch == in_q and (i == 0 or text[i - 1] != "\\"):
                in_q = None
            i += 1
            continue
        if ch in ("'", '"'):
            in_q = ch
            i += 1
            continue
        if ch in "([{":
            depth += 1
            i += 1
            continue
        if ch in ")]}":
            depth = max(0, depth - 1)
            i += 1
            continue
        if depth == 0 and (i == 0 or text[i - 1].isspace()):
            m = pattern.match(text, i)
            if m and (m.end() == n or text[m.end()].isspace()):
                return text[:i].strip(), text[m.end() :].strip()
        i += 1
    return text.strip(), None


class _Compiler:
    def __init__(self) -> None:
        self.params_lines: list[str] = []
        self.soul_param_names: set[str] = set()
        self.task_names: set[str] = set()
        self.stop_conds: list[str] = []
        self.budget_exprs: list[str] = []
        self.keep_expr: Optional[str] = None
        self.whenever_blocks: list[tuple[str, list[_Node]]] = []
        self.task_blocks: list[tuple[str, list[_Node]]] = []
        self.on_handlers: dict[str, list[_Node]] = {}
        self.finally_nodes: list[_Node] = []
        self.main_nodes: list[_Node] = []

    def compile(self, code: str) -> str:
        nodes = _parse_indented_tree(code)
        if not nodes:
            raise HighLevelSyntaxError("Script cannot be empty")

        # Pass 1: collect declarations & top-level blocks
        for node in nodes:
            txt = node.text
            if txt == "params:":
                if not node.children:
                    raise HighLevelSyntaxError(f"Line {node.lineno}: Empty 'params:' block")
                for child in node.children:
                    if child.children:
                        raise HighLevelSyntaxError(
                            f"Line {child.lineno}: Nested block not allowed inside 'params:'"
                        )
                    if "=" not in child.text:
                        raise HighLevelSyntaxError(
                            f"Line {child.lineno}: Expected 'name = default' in params block"
                        )
                    pname, raw_val = child.text.split("=", 1)
                    pname = pname.strip()
                    if not re.match(r"^[A-Za-z][A-Za-z0-9_]*$", pname):
                        raise HighLevelSyntaxError(
                            f"Line {child.lineno}: Invalid parameter name: {pname!r}"
                        )
                    lowered_val, is_soul = _lower_param_default(raw_val, child.lineno)
                    if is_soul:
                        self.soul_param_names.add(pname)
                    self.params_lines.append(f'{pname} = param("{pname}", {lowered_val})')
            elif txt.startswith("stop when "):
                cond = txt[len("stop when ") :].strip()
                if not cond:
                    raise HighLevelSyntaxError(f"Line {node.lineno}: Missing condition after 'stop when'")
                lowered_cond = _lower_expr(cond)
                self.stop_conds.append(f"({lowered_cond})")
                self.budget_exprs.extend(_extract_stamina_budget_exprs(lowered_cond))
            elif txt.startswith("keep "):
                expr = txt[len("keep ") :].strip()
                if not expr:
                    raise HighLevelSyntaxError(f"Line {node.lineno}: Missing value after 'keep'")
                self.keep_expr = _lower_expr(expr)
            elif txt.startswith("whenever ") and txt.endswith(":"):
                cond = txt[len("whenever ") : -1].strip()
                if not cond:
                    raise HighLevelSyntaxError(f"Line {node.lineno}: Missing condition in 'whenever'")
                if not node.children:
                    raise HighLevelSyntaxError(f"Line {node.lineno}: Empty 'whenever' block")
                self.whenever_blocks.append((_lower_expr(cond), node.children))
            elif txt.startswith("task ") and txt.endswith(":"):
                tname = txt[len("task ") : -1].strip()
                if not re.match(r"^[A-Za-z][A-Za-z0-9_]*$", tname):
                    raise HighLevelSyntaxError(f"Line {node.lineno}: Invalid task name: {tname!r}")
                if not node.children:
                    raise HighLevelSyntaxError(f"Line {node.lineno}: Empty 'task {tname}:' block")
                self.task_names.add(tname)
                self.task_blocks.append((tname, node.children))
            elif txt.startswith("on ") and txt.endswith(":"):
                event = txt[len("on ") : -1].strip()
                if not re.match(r"^[A-Za-z][A-Za-z0-9_]*$", event):
                    raise HighLevelSyntaxError(f"Line {node.lineno}: Invalid event name: {event!r}")
                if not node.children:
                    raise HighLevelSyntaxError(f"Line {node.lineno}: Empty 'on {event}:' block")
                self.on_handlers[event] = node.children
            elif txt == "finally:":
                if not node.children:
                    raise HighLevelSyntaxError(f"Line {node.lineno}: Empty 'finally:' block")
                self.finally_nodes.extend(node.children)
            else:
                self.main_nodes.append(node)

        # Pass 2: emit clean low-level DSL IR
        out: list[str] = ["# Compiled from high-level Onmyoji DSL"]
        out.extend(self.params_lines)

        if self.keep_expr is not None:
            out.append(f"hl_keep_stamina = {self.keep_expr}")
            out.append(
                "stamina_low = (stamina is not None and stamina <= hl_keep_stamina) or not has_stamina"
            )
        else:
            out.append("stamina_low = not has_stamina")

        if self.stop_conds:
            out.append(f"hl_stop = {' or '.join(self.stop_conds)}")
        else:
            out.append("hl_stop = False")

        out.append("hl_done = False")

        # Emit whenever guard helpers
        for idx, (cond, body_nodes) in enumerate(self.whenever_blocks):
            out.append(f"def hl_guard_{idx}():")
            out.append(f"    if ({cond}) and not hl_stop and not hl_done:")
            self._emit_block(
                body_nodes,
                out,
                indent=8,
                run_guards=False,
                in_func=True,
                require_local_stop=True,
            )

        if self.whenever_blocks:
            out.append("def hl_run_guards():")
            for idx in range(len(self.whenever_blocks)):
                out.append(f"    hl_guard_{idx}()")

        # Emit user-defined `task <name>:` helpers
        for tname, body_nodes in self.task_blocks:
            out.append(f"def {tname}():")
            self._emit_block(
                body_nodes,
                out,
                indent=4,
                run_guards=bool(self.whenever_blocks),
                in_func=True,
            )

        has_body = bool(self.main_nodes or self.on_handlers)
        body_indent = 4 if (self.finally_nodes and has_body) else 0
        body_pad = " " * body_indent

        if self.finally_nodes and has_body:
            out.append("try:")

        # Emit main execution body
        if self.main_nodes:
            self._emit_block(
                self.main_nodes,
                out,
                indent=body_indent,
                run_guards=bool(self.whenever_blocks),
                in_func=False,
            )

        # Emit top-level `on <event>:` handlers
        for event, body_nodes in self.on_handlers.items():
            if event == "stamina_low":
                out.append(f"{body_pad}if stamina_low and not hl_stop and not hl_done:")
            else:
                out.append(
                    f'{body_pad}if last_stop_reason == "{event}" and not hl_stop and not hl_done:'
                )
            self._emit_block(
                body_nodes, out, indent=body_indent + 4, run_guards=False, in_func=False
            )

        # Emit `finally:` block
        if self.finally_nodes:
            if has_body:
                out.append("finally:")
                self._emit_block(
                    self.finally_nodes, out, indent=4, run_guards=False, in_func=False
                )
            else:
                self._emit_block(
                    self.finally_nodes, out, indent=0, run_guards=False, in_func=False
                )

        return "\n".join(out) + "\n"

    def _emit_block(
        self,
        nodes: list[_Node],
        out: list[str],
        *,
        indent: int,
        run_guards: bool,
        in_func: bool = False,
        require_local_stop: bool = False,
    ) -> None:
        pad = " " * indent
        for node in nodes:
            txt = node.text
            if txt == "repeat:" or txt.startswith("repeat "):
                self._emit_repeat(
                    node,
                    out,
                    indent=indent,
                    run_guards=run_guards,
                    in_func=in_func,
                    require_local_stop=require_local_stop,
                )
                continue
            if txt.startswith("if ") and txt.endswith(":"):
                cond = _lower_expr(txt[3:-1])
                out.append(f"{pad}if {cond}:")
                self._emit_block(
                    node.children,
                    out,
                    indent=indent + 4,
                    run_guards=run_guards,
                    in_func=in_func,
                    require_local_stop=True,
                )
                continue
            if txt.startswith("elif ") and txt.endswith(":"):
                cond = _lower_expr(txt[5:-1])
                out.append(f"{pad}elif {cond}:")
                self._emit_block(
                    node.children,
                    out,
                    indent=indent + 4,
                    run_guards=run_guards,
                    in_func=in_func,
                    require_local_stop=True,
                )
                continue
            if txt == "else:":
                out.append(f"{pad}else:")
                self._emit_block(
                    node.children,
                    out,
                    indent=indent + 4,
                    run_guards=run_guards,
                    in_func=in_func,
                    require_local_stop=True,
                )
                continue

            if run_guards:
                out.append(f"{pad}hl_run_guards()")
            self._emit_statement(
                node,
                out,
                indent=indent,
                in_func=in_func,
                require_local_stop=require_local_stop,
            )

    def _emit_repeat(
        self,
        node: _Node,
        out: list[str],
        *,
        indent: int,
        run_guards: bool,
        in_func: bool = False,
        require_local_stop: bool = False,
    ) -> None:
        if not node.children:
            raise HighLevelSyntaxError(f"Line {node.lineno}: Empty 'repeat' block")
        pad = " " * indent
        txt = node.text
        if not txt.endswith(":"):
            raise HighLevelSyntaxError(f"Line {node.lineno}: Expected ':' at end of repeat statement")
        header = txt[:-1].strip()
        rest = header[len("repeat") :].strip()

        break_cond = "hl_stop or hl_done"
        if "stamina_low" in self.on_handlers:
            break_cond = f"{break_cond} or stamina_low"

        if not rest:
            out.append(f"{pad}while not ({break_cond}):")
            self._emit_block(
                node.children,
                out,
                indent=indent + 4,
                run_guards=run_guards,
                in_func=in_func,
                require_local_stop=require_local_stop,
            )
        elif rest.startswith("until "):
            cond = _lower_expr(rest[len("until ") :])
            out.append(f"{pad}while not (({cond}) or {break_cond}):")
            self._emit_block(
                node.children,
                out,
                indent=indent + 4,
                run_guards=run_guards,
                in_func=in_func,
                require_local_stop=require_local_stop,
            )
        elif rest.startswith("while "):
            cond = _lower_expr(rest[len("while ") :])
            out.append(f"{pad}while ({cond}) and not ({break_cond}):")
            self._emit_block(
                node.children,
                out,
                indent=indent + 4,
                run_guards=run_guards,
                in_func=in_func,
                require_local_stop=require_local_stop,
            )
        else:
            count_expr = _lower_expr(rest)
            out.append(f"{pad}for hl_iter in range(int({count_expr})):")
            out.append(f"{pad}    if {break_cond}:")
            out.append(f"{pad}        break")
            self._emit_block(
                node.children,
                out,
                indent=indent + 4,
                run_guards=run_guards,
                in_func=in_func,
                require_local_stop=require_local_stop,
            )

    def _compile_simple_or_action(
        self, text: str, lineno: int, *, in_func: bool, require_local_stop: bool = False
    ) -> tuple[list[str], bool]:
        """Compile a simple control statement or domain action into IR line(s).

        Returns `(lines, returns_task_result)`.
        """
        if text == "return courtyard":
            return ["return_courtyard()"], False
        if text in ("shutdown", "shutdown emulator"):
            return ["shutdown_emulator()"], False
        if text == "stop":
            return ["stop()"], False
        if text.startswith("stop("):
            return [text], False
        if text.startswith("stop "):
            reason = text[len("stop ") :].strip()
            return [f"stop({reason})"], False
        if text.startswith("wait("):
            return [_lower_expr(text)], False
        if text.startswith("wait "):
            dur = _lower_expr(text[len("wait ") :])
            return [f"wait({dur})"], False
        if text.startswith("log("):
            return [text], False
        if text.startswith("log "):
            msg = text[len("log ") :].strip()
            return [f"log({msg})"], False
        if text == "refresh":
            return ["refresh()"], False
        if text.startswith("refresh("):
            return [text], False
        if text.startswith("refresh "):
            tgt = text[len("refresh ") :].strip()
            if tgt and tgt[0] not in ("'", '"'):
                tgt = f'"{tgt}"'
            return [f"refresh({tgt})"], False
        if text.startswith("equip "):
            team = text[len("equip ") :].strip()
            return [f"equip_souls.ensure({team})"], True
        if text.startswith(("schedule(", "set_schedule(")):
            return [text], False
        if text.startswith("schedule "):
            raw_profile = text[len("schedule ") :].strip()
            if len(raw_profile) >= 2 and raw_profile[0] == raw_profile[-1] and raw_profile[0] in ("'", '"'):
                raw_profile = raw_profile[1:-1].strip()
            norm_profile = _SCHEDULE_PROFILES.get(raw_profile.lower())
            if norm_profile is None:
                raise HighLevelSyntaxError(
                    f"Line {lineno}: Unknown schedule profile {raw_profile!r}; expected light/medium/heavy (or 保守/标准/高强)"
                )
            return [f'set_schedule("{norm_profile}")'], False
        call_expr, returns_task_result = self._compile_action(
            text, lineno, require_local_stop=require_local_stop
        )
        return [call_expr], returns_task_result

    def _emit_statement(
        self,
        node: _Node,
        out: list[str],
        *,
        indent: int,
        in_func: bool = False,
        require_local_stop: bool = False,
    ) -> None:
        pad = " " * indent
        txt = node.text

        # Simple control / helper statements without inline fallbacks
        if (
            txt in ("return courtyard", "shutdown", "shutdown emulator", "stop", "refresh")
            or txt.startswith(
                (
                    "stop ",
                    "stop(",
                    "wait ",
                    "wait(",
                    "log ",
                    "log(",
                    "equip ",
                    "refresh ",
                    "refresh(",
                    "schedule ",
                    "schedule(",
                    "set_schedule(",
                )
            )
        ):
            if node.children:
                raise HighLevelSyntaxError(
                    f"Line {node.lineno}: Unexpected nested block under {txt!r}"
                )
            lines, _ = self._compile_simple_or_action(txt, node.lineno, in_func=in_func)
            for ln in lines:
                out.append(f"{pad}{ln}")
            return

        # Domain task action (possibly with inline `on <reason> -> <action>` fallbacks)
        call_expr, returns_task_result = self._compile_action(
            txt, node.lineno, require_local_stop=require_local_stop
        )
        fallbacks: list[tuple[str, list[str]]] = []
        for child in node.children:
            if child.children:
                raise HighLevelSyntaxError(
                    f"Line {child.lineno}: Nested blocks inside inline 'on ... -> ...' are not supported"
                )
            m = re.match(r"^on\s+([A-Za-z][A-Za-z0-9_]*)\s*->\s*(.+)$", child.text)
            if not m:
                raise HighLevelSyntaxError(
                    f"Line {child.lineno}: Expected 'on <event> -> <action>' fallback clause"
                )
            ev, fb_action = m.group(1), m.group(2).strip()
            fb_lines, _ = self._compile_simple_or_action(
                fb_action, child.lineno, in_func=in_func, require_local_stop=True
            )
            fallbacks.append((ev, fb_lines))

        out.append(f"{pad}if not hl_stop and not hl_done:")
        if fallbacks:
            if returns_task_result:
                out.append(f"{pad}    hl_res = {call_expr}")
                reason_expr = "hl_res.stop_reason"
            else:
                out.append(f"{pad}    {call_expr}")
                reason_expr = "last_stop_reason"
            for idx, (ev, fb_lines) in enumerate(fallbacks):
                kw = "if" if idx == 0 else "elif"
                out.append(f'{pad}    {kw} {reason_expr} == "{ev}":')
                for fb_ln in fb_lines:
                    out.append(f"{pad}        {fb_ln}")
        else:
            out.append(f"{pad}    {call_expr}")

    def _compile_action(
        self, text: str, lineno: int, *, require_local_stop: bool = False
    ) -> tuple[str, bool]:
        """Compile a domain action into `(call_expr, returns_task_result)`."""
        # Split trailing `until <cond>` or `while <cond>` first so conditions can contain spaces/operators
        base, until_cond = _split_top_keyword(text, "until")
        while_cond: Optional[str] = None
        if until_cond is None:
            base, while_cond = _split_top_keyword(text, "while")

        tokens = _tokenize_clause(base, lineno)
        if not tokens:
            raise HighLevelSyntaxError(f"Line {lineno}: Empty action statement")

        head = tokens[0]
        rest = tokens[1:]

        # Parse shared modifiers: `with <team>`, `bonus <bonuses>`, `for <N> <unit>`, `attempts <N>`, `leave <N> tickets`
        team_expr: Optional[str] = None
        bonus_expr: Optional[str] = None
        for_count: Optional[str] = None
        for_unit: Optional[str] = None
        attempts_expr: Optional[str] = None
        leave_expr: Optional[str] = None
        positional: list[str] = []

        i = 0
        while i < len(rest):
            tok = rest[i]
            if tok == "with":
                if i + 1 >= len(rest):
                    raise HighLevelSyntaxError(f"Line {lineno}: Expected team name after 'with'")
                team_expr = rest[i + 1]
                i += 2
            elif tok == "bonus":
                if i + 1 >= len(rest):
                    raise HighLevelSyntaxError(
                        f"Line {lineno}: Expected bonus name(s) after 'bonus' (e.g. 'bonus (exp100, coin100)' or 'bonus soul')"
                    )
                raw_bonus = rest[i + 1]
                if raw_bonus.startswith("(") and raw_bonus.endswith(")"):
                    parts = [x.strip() for x in raw_bonus[1:-1].split(",") if x.strip()]
                else:
                    parts = [raw_bonus.strip().strip("'\"")]
                if not parts:
                    raise HighLevelSyntaxError(f"Line {lineno}: Empty bonus list after 'bonus'")
                normalized_bonuses: list[str] = []
                for part in parts:
                    cleaned = part.strip().strip("'\"")
                    try:
                        normalized_bonuses.append(normalize_bonus(cleaned).value)
                    except ValueError as exc:
                        raise HighLevelSyntaxError(f"Line {lineno}: {exc}") from exc
                bonus_lit = ", ".join(f'"{b}"' for b in normalized_bonuses)
                bonus_expr = f"[{bonus_lit}]"
                i += 2
            elif tok == "for":
                if i + 2 >= len(rest):
                    raise HighLevelSyntaxError(
                        f"Line {lineno}: Expected '<count> <unit>' after 'for' (e.g. 'for 15 battles')"
                    )
                for_count = _lower_expr(rest[i + 1])
                for_unit = rest[i + 2].lower().rstrip("s")
                i += 3
            elif tok == "attempts":
                if i + 1 >= len(rest):
                    raise HighLevelSyntaxError(f"Line {lineno}: Expected number after 'attempts'")
                attempts_expr = _lower_expr(rest[i + 1])
                i += 2
            elif tok == "leave":
                if i + 1 >= len(rest):
                    raise HighLevelSyntaxError(f"Line {lineno}: Expected number after 'leave'")
                leave_expr = _lower_expr(rest[i + 1])
                i += 2
                if i < len(rest) and rest[i].lower() in ("ticket", "tickets"):
                    i += 1
            else:
                positional.append(tok)
                i += 1

        # Build effective stop condition for run_until / run_while
        def _wrap_until(raw_cond: str) -> str:
            lowered = _lower_expr(raw_cond)
            extra = ["hl_stop", "hl_done"]
            if "stamina_low" in self.on_handlers:
                extra.append("stamina_low")
            return f"({lowered}) or {' or '.join(extra)}"

        def _wrap_while(raw_cond: str) -> str:
            lowered = _lower_expr(raw_cond)
            extra = ["hl_stop", "hl_done"]
            if "stamina_low" in self.on_handlers:
                extra.append("stamina_low")
            return f"({lowered}) and not ({' or '.join(extra)})"

        # 1. `explore [hard|normal] [(exp, drop)] [with ...] [bonus ...] <for N chapters|battles | until ... | while ...>`
        if head == "explore":
            if for_count is None and until_cond is None and while_cond is None:
                if self.stop_conds and not require_local_stop:
                    for_count = "1"
                    for_unit = "chapter"
                else:
                    scope = " inside conditional block" if require_local_stop else ""
                    raise HighLevelSyntaxError(
                        f"Line {lineno}: 'explore'{scope} requires an explicit stop clause "
                        "(use 'for N chapters|battles', 'until <cond>', or 'while <cond>')"
                    )
            kwargs: list[str] = []
            for p in positional:
                if p in ("hard", "normal"):
                    kwargs.append(f'difficulty="{p}"')
                elif p.startswith("(") and p.endswith(")"):
                    inner = [x.strip() for x in p[1:-1].split(",") if x.strip()]
                    for b in inner:
                        if b not in _BUFF_NAMES:
                            raise HighLevelSyntaxError(
                                f"Line {lineno}: Unknown explore buff {b!r} (expected exp, coin, or drop)"
                            )
                    buffs_lit = ", ".join(f'"{b}"' for b in inner)
                    kwargs.append(f"buffs=[{buffs_lit}]")
                else:
                    raise HighLevelSyntaxError(
                        f"Line {lineno}: Unexpected token {p!r} in explore statement"
                    )
            if team_expr is not None:
                kwargs.append(f"preset_team={team_expr}")
            if bonus_expr is not None:
                kwargs.append(f"bonuses={bonus_expr}")
            if self.keep_expr is not None:
                kwargs.append("min_stamina=hl_keep_stamina")
            max_stamina_expr = self._remaining_stamina_expr()
            if max_stamina_expr is not None:
                kwargs.append(f"max_stamina={max_stamina_expr}")
            if for_count is not None:
                if for_unit == "chapter":
                    kwargs.append(f"chapters={for_count}")
                elif for_unit == "battle":
                    kwargs.append(f"max_battles={for_count}")
                    kwargs.append("chapters=0")
                else:
                    raise HighLevelSyntaxError(
                        f"Line {lineno}: Unsupported unit '{for_unit}' for explore (use chapters or battles)"
                    )
            lowered_until = _lower_expr(until_cond) if until_cond is not None else ""
            lowered_while = _lower_expr(while_cond) if while_cond is not None else ""
            wants_ticket_full_stop = (
                "tickets_full" in lowered_until
                or "tickets_full" in lowered_while
                or any("tickets_full" in cond for cond, _ in self.whenever_blocks)
            )
            if not wants_ticket_full_stop:
                kwargs.append("stop_on_full=False")
            if until_cond is not None:
                args_str = ", ".join([_wrap_until(until_cond), *kwargs])
                return f"explore.run_until({args_str})", True
            if while_cond is not None:
                args_str = ", ".join([_wrap_while(while_cond), *kwargs])
                return f"explore.run_while({args_str})", True
            return f"explore.run({', '.join(kwargs)})", True

        # 2. `raid [with ...] [bonus ...] [attempts N] [leave N tickets] [for N rounds|battles | until ... | while ...]`
        if head == "raid":
            if positional:
                raise HighLevelSyntaxError(
                    f"Line {lineno}: Unexpected token {positional[0]!r} in raid statement"
                )
            if (
                require_local_stop
                and for_count is None
                and until_cond is None
                and while_cond is None
                and leave_expr is None
            ):
                raise HighLevelSyntaxError(
                    f"Line {lineno}: 'raid' inside conditional block requires an explicit stop clause "
                    "(use 'for N rounds|battles', 'until <cond>', 'while <cond>', or 'leave N tickets')"
                )
            kwargs = []
            if team_expr is not None:
                kwargs.append(f"preset_team={team_expr}")
            if bonus_expr is not None:
                kwargs.append(f"bonuses={bonus_expr}")
            if attempts_expr is not None:
                kwargs.append(f"max_attempts={attempts_expr}")
            if leave_expr is not None:
                kwargs.append(f"min_tickets=int({leave_expr}) + 1")
            if for_count is not None:
                if for_unit == "round":
                    kwargs.append(f"rounds={for_count}")
                elif for_unit == "battle":
                    kwargs.append(f"max_battles={for_count}")
                else:
                    raise HighLevelSyntaxError(
                        f"Line {lineno}: Unsupported unit '{for_unit}' for raid (use rounds or battles)"
                    )
            if until_cond is not None:
                args_str = ", ".join([_wrap_until(until_cond), *kwargs])
                return f"realm_raid.run_until({args_str})", True
            if while_cond is not None:
                args_str = ", ".join([_wrap_while(while_cond), *kwargs])
                return f"realm_raid.run_while({args_str})", True
            return f"realm_raid.run({', '.join(kwargs)})", True

        # 3. Soul zone shortcuts: `orochi/himiko/sea/sougenbi ["stage"] [with ...] [bonus ...] [for N battles | until ... | while ...]`
        if head in _SOUL_DUNGEONS:
            if (
                require_local_stop
                and for_count is None
                and until_cond is None
                and while_cond is None
            ):
                raise HighLevelSyntaxError(
                    f"Line {lineno}: '{head}' inside conditional block requires an explicit stop clause "
                    "(use 'for N battles', 'until <cond>', or 'while <cond>')"
                )
            kwargs = [f'dungeon="{head}"']
            if len(positional) > 1:
                raise HighLevelSyntaxError(
                    f"Line {lineno}: Unexpected token {positional[1]!r} in {head} statement"
                )
            if len(positional) == 1:
                kwargs.append(f"stage={positional[0]}")
            if team_expr is not None:
                kwargs.append(f"preset_team={team_expr}")
            if bonus_expr is not None:
                kwargs.append(f"bonuses={bonus_expr}")
            if self.keep_expr is not None and head != "sougenbi":
                kwargs.append("min_stamina=hl_keep_stamina")
            if head != "sougenbi":
                max_stamina_expr = self._remaining_stamina_expr()
                if max_stamina_expr is not None:
                    kwargs.append(f"max_stamina={max_stamina_expr}")
            if for_count is not None:
                if for_unit == "battle":
                    kwargs.append(f"max_battles={for_count}")
                else:
                    raise HighLevelSyntaxError(
                        f"Line {lineno}: Unsupported unit '{for_unit}' for {head} (use battles)"
                    )
            if until_cond is not None:
                args_str = ", ".join([_wrap_until(until_cond), *kwargs])
                return f"soul_zone.run_until({args_str})", True
            if while_cond is not None:
                args_str = ", ".join([_wrap_while(while_cond), *kwargs])
                return f"soul_zone.run_while({args_str})", True
            return f"soul_zone.run({', '.join(kwargs)})", True

        # 3b. Awakening zone: `awaken [fire|wind|water|thunder] ["拾层"] [with ...] [bonus ...] [for N battles | until ... | while ...]`
        if head in ("awaken", "awakening"):
            if (
                require_local_stop
                and for_count is None
                and until_cond is None
                and while_cond is None
            ):
                raise HighLevelSyntaxError(
                    f"Line {lineno}: '{head}' inside conditional block requires an explicit stop clause "
                    "(use 'for N battles', 'until <cond>', or 'while <cond>')"
                )
            kwargs = []
            dungeon_val: Optional[str] = None
            stage_val: Optional[str] = None
            for p in positional:
                cleaned_p = p.strip().strip("'\"").lower()
                if dungeon_val is None and cleaned_p in _AWAKENING_DUNGEONS:
                    dungeon_val = _AWAKENING_DUNGEONS[cleaned_p]
                elif stage_val is None:
                    stage_val = p
                else:
                    raise HighLevelSyntaxError(
                        f"Line {lineno}: Unexpected token {p!r} in {head} statement"
                    )
            if dungeon_val is not None:
                kwargs.append(f'dungeon="{dungeon_val}"')
            if stage_val is not None:
                kwargs.append(f"stage={stage_val}")
            if team_expr is not None:
                kwargs.append(f"preset_team={team_expr}")
            if bonus_expr is not None:
                kwargs.append(f"bonuses={bonus_expr}")
            if self.keep_expr is not None:
                kwargs.append("min_stamina=hl_keep_stamina")
            max_stamina_expr = self._remaining_stamina_expr()
            if max_stamina_expr is not None:
                kwargs.append(f"max_stamina={max_stamina_expr}")
            if for_count is not None:
                if for_unit == "battle":
                    kwargs.append(f"max_battles={for_count}")
                else:
                    raise HighLevelSyntaxError(
                        f"Line {lineno}: Unsupported unit '{for_unit}' for {head} (use battles)"
                    )
            if until_cond is not None:
                args_str = ", ".join([_wrap_until(until_cond), *kwargs])
                return f"awakening_zone.run_until({args_str})", True
            if while_cond is not None:
                args_str = ", ".join([_wrap_while(while_cond), *kwargs])
                return f"awakening_zone.run_while({args_str})", True
            return f"awakening_zone.run({', '.join(kwargs)})", True

        # 3c. Secret zone: `secret ["层数"] [with ...] [for N battles]`
        if head == "secret":
            if until_cond is not None or while_cond is not None:
                raise HighLevelSyntaxError(
                    f"Line {lineno}: 'secret' does not support until/while (use 'for N battles')"
                )
            if require_local_stop and for_count is None:
                raise HighLevelSyntaxError(
                    f"Line {lineno}: 'secret' inside conditional block requires an explicit stop clause "
                    "(use 'for N battles')"
                )
            kwargs = []
            if len(positional) > 1:
                raise HighLevelSyntaxError(
                    f"Line {lineno}: Unexpected token {positional[1]!r} in secret statement"
                )
            if len(positional) == 1:
                kwargs.append(f"stage={positional[0]}")
            if team_expr is not None:
                kwargs.append(f"preset_team={team_expr}")
            if for_count is not None:
                if for_unit == "battle":
                    kwargs.append(f"max_battles={for_count}")
                else:
                    raise HighLevelSyntaxError(
                        f"Line {lineno}: Unsupported unit '{for_unit}' for secret (use battles)"
                    )
            return f"secret_zone.run({', '.join(kwargs)})", True

        # 3d. Shikigami challenge: `challenge ["章节"] ["式神"] [with ...] [for N battles]`
        if head == "challenge":
            if until_cond is not None or while_cond is not None:
                raise HighLevelSyntaxError(
                    f"Line {lineno}: 'challenge' does not support until/while (use 'for N battles')"
                )
            if require_local_stop and for_count is None:
                raise HighLevelSyntaxError(
                    f"Line {lineno}: 'challenge' inside conditional block requires an explicit stop clause "
                    "(use 'for N battles')"
                )
            kwargs = []
            if len(positional) > 2:
                raise HighLevelSyntaxError(
                    f"Line {lineno}: Unexpected token {positional[2]!r} in challenge statement"
                )
            if len(positional) == 2:
                kwargs.append(f"chapter_name={positional[0]}")
                kwargs.append(f"shikigami_name={positional[1]}")
            elif len(positional) == 1:
                raw_one = positional[0].strip().strip("'\"")
                if raw_one.startswith("第") and "章" in raw_one:
                    kwargs.append(f"chapter_name={positional[0]}")
                else:
                    kwargs.append(f"shikigami_name={positional[0]}")
            if team_expr is not None:
                kwargs.append(f"preset_team={team_expr}")
            if for_count is not None:
                if for_unit == "battle":
                    kwargs.append(f"max_battles={for_count}")
                else:
                    raise HighLevelSyntaxError(
                        f"Line {lineno}: Unsupported unit '{for_unit}' for challenge (use battles)"
                    )
            return f"shikigami_challenge.run({', '.join(kwargs)})", True

        # 3e. Wanted quests: `wanted [with ...] [for N battles]`
        if head == "wanted":
            if until_cond is not None or while_cond is not None:
                raise HighLevelSyntaxError(
                    f"Line {lineno}: 'wanted' does not support until/while (use 'for N battles')"
                )
            if require_local_stop and for_count is None:
                raise HighLevelSyntaxError(
                    f"Line {lineno}: 'wanted' inside conditional block requires an explicit stop clause "
                    "(use 'for N battles')"
                )
            if positional:
                raise HighLevelSyntaxError(
                    f"Line {lineno}: Unexpected token {positional[0]!r} in wanted statement"
                )
            kwargs = []
            if team_expr is not None:
                kwargs.append(f"preset_team={team_expr}")
            if for_count is not None:
                if for_unit == "battle":
                    kwargs.append(f"max_battles={for_count}")
                else:
                    raise HighLevelSyntaxError(
                        f"Line {lineno}: Unsupported unit '{for_unit}' for wanted (use battles)"
                    )
            return f"wanted_quests.run({', '.join(kwargs)})", True

        # 4. `run <target> ...`
        if head == "run":
            if not positional:
                raise HighLevelSyntaxError(f"Line {lineno}: Expected target name after 'run'")
            target = positional[0]
            # 4a. Soul spec parameter (e.g. `soul = orochi "悲鸣"` -> `run soul with ... for 15 battles`)
            if target in self.soul_param_names:
                if (
                    require_local_stop
                    and for_count is None
                    and until_cond is None
                    and while_cond is None
                ):
                    raise HighLevelSyntaxError(
                        f"Line {lineno}: 'run {target}' inside conditional block requires an explicit stop clause "
                        "(use 'for N battles', 'until <cond>', or 'while <cond>')"
                    )
                kw_pairs = [
                    f'dungeon={target}["dungeon"]',
                    f'stage={target}["stage"]',
                ]
                if team_expr is not None:
                    kw_pairs.append(f"preset_team={team_expr}")
                if bonus_expr is not None:
                    kw_pairs.append(f"bonuses={bonus_expr}")
                if self.keep_expr is not None:
                    kw_pairs.append("min_stamina=hl_keep_stamina")
                max_stamina_expr = self._remaining_stamina_expr()
                if max_stamina_expr is not None:
                    kw_pairs.append(f"max_stamina={max_stamina_expr}")
                if for_count is not None:
                    if for_unit == "battle":
                        kw_pairs.append(f"max_battles={for_count}")
                    else:
                        raise HighLevelSyntaxError(
                            f"Line {lineno}: Unsupported unit '{for_unit}' for soul target (use battles)"
                        )
                if until_cond is not None:
                    args_str = ", ".join([_wrap_until(until_cond), *kw_pairs])
                    return f"soul_zone.run_until({args_str})", True
                if while_cond is not None:
                    args_str = ", ".join([_wrap_while(while_cond), *kw_pairs])
                    return f"soul_zone.run_while({args_str})", True
                return f"soul_zone.run({', '.join(kw_pairs)})", True

            # 4b. Local `task <name>:`
            if target in self.task_names:
                return f"{target}()", False

            # 4c. External or built-in `.oas` script
            script_lit = target if (target[0] in ("'", '"')) else f'"{target}"'
            extra_kw: list[str] = []
            if team_expr is not None:
                extra_kw.append(f"preset_team={team_expr}")
            if bonus_expr is not None:
                extra_kw.append(f"bonuses={bonus_expr}")
            if for_count is not None:
                if for_unit == "battle":
                    extra_kw.append(f"max_battles={for_count}")
                elif for_unit == "chapter":
                    extra_kw.append(f"chapters={for_count}")
                elif for_unit == "round":
                    extra_kw.append(f"rounds={for_count}")
            args_str = ", ".join([script_lit, *extra_kw])
            return f"run_script({args_str})", False

        # 5. Direct call to a local `task <name>:`
        if head in self.task_names and not positional:
            return f"{head}()", False

        raise HighLevelSyntaxError(f"Line {lineno}: Unknown high-level statement: {text!r}")

    def _remaining_stamina_expr(self) -> Optional[str]:
        if not self.budget_exprs:
            return None
        if len(self.budget_exprs) == 1:
            cap_expr = f"({self.budget_exprs[0]})"
        else:
            cap_expr = f"min({', '.join(self.budget_exprs)})"
        return f"max(1, int({cap_expr} - stamina_spent))"


@lru_cache(maxsize=128)
def compile_high_level_dsl(code: str) -> str:
    """Compile high-level declarative `.oas` source into low-level DSL IR (LRU-cached)."""
    from onmyoji.dsl_chinese import is_chinese_dsl, transpile_chinese_dsl

    if is_chinese_dsl(code):
        code = transpile_chinese_dsl(code)
    return _Compiler().compile(code)
