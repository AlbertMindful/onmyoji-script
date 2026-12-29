"""Static AST whitelist, call/signature validator, and `validate_script` entry point."""

from __future__ import annotations

import ast
from dataclasses import dataclass
from typing import Any, Optional

from onmyoji.dsl_frontend import (
    HighLevelSyntaxError,
    compile_high_level_dsl,
    is_high_level_dsl,
)
from onmyoji.dsl_runtime.state import (
    ScriptSyntaxError,
    _AWAKENING_ZONE_OPTION_KEYS,
    _EQUIP_SOULS_OPTION_KEYS,
    _EXPLORE_OPTION_KEYS,
    _FARM_CYCLE_OPTION_KEYS,
    _REALM_OPTION_KEYS,
    _SECRET_ZONE_OPTION_KEYS,
    _SHIKIGAMI_CHALLENGE_OPTION_KEYS,
    _SOUL_ZONE_OPTION_KEYS,
    _WANTED_QUESTS_OPTION_KEYS,
)

_ALLOWED_AST_NODES = (
    ast.Module,
    ast.Expr,
    ast.Assign,
    ast.AugAssign,
    ast.If,
    ast.While,
    ast.For,
    ast.Break,
    ast.Continue,
    ast.Pass,
    ast.Try,
    ast.FunctionDef,
    ast.arguments,
    ast.arg,
    ast.Return,
    ast.Name,
    ast.Load,
    ast.Store,
    ast.Constant,
    ast.JoinedStr,
    ast.FormattedValue,
    ast.List,
    ast.Tuple,
    ast.Dict,
    ast.Set,
    ast.ListComp,
    ast.SetComp,
    ast.DictComp,
    ast.comprehension,
    ast.BinOp,
    ast.UnaryOp,
    ast.BoolOp,
    ast.Compare,
    ast.Call,
    ast.Attribute,
    ast.Subscript,
    ast.Slice,
    ast.keyword,
    ast.IfExp,
    # Math operators
    ast.Add,
    ast.Sub,
    ast.Mult,
    ast.Div,
    ast.FloorDiv,
    ast.Mod,
    ast.UAdd,
    ast.USub,
    # English logical operators (and / or / not)
    ast.And,
    ast.Or,
    ast.Not,
    # Comparisons
    ast.Eq,
    ast.NotEq,
    ast.Lt,
    ast.LtE,
    ast.Gt,
    ast.GtE,
    ast.In,
    ast.NotIn,
    ast.Is,
    ast.IsNot,
)


@dataclass(frozen=True)
class _StaticFuncSig:
    params: tuple[str, ...]
    required_count: int


@dataclass(frozen=True)
class _StaticPresetBinding:
    task_type: str  # "explore" | "realm_raid" | "equip_souls"
    bound_team: bool = False


# Built-in top-level callable specs: (min_pos, max_pos, allowed_kwargs, positional_param_names)
_BUILTIN_CALL_SPECS: dict[
    str, tuple[int, Optional[int], frozenset[str], tuple[str, ...]]
] = {
    "param": (1, 2, frozenset({"name", "default"}), ("name", "default")),
    "return_courtyard": (0, 0, frozenset(), ()),
    "shutdown_emulator": (0, 0, frozenset(), ()),
    "set_schedule": (1, 1, frozenset({"profile"}), ("profile",)),
    "schedule": (1, 1, frozenset({"profile"}), ("profile",)),
    "after": (1, 1, frozenset({"time"}), ("time",)),
    "before": (1, 1, frozenset({"time"}), ("time",)),
    "between": (2, 2, frozenset({"start", "end"}), ("start", "end")),
    "refresh": (0, 1, frozenset({"target"}), ("target",)),
    "wait": (0, 1, frozenset({"seconds"}), ("seconds",)),
    "stop": (0, 1, frozenset({"reason"}), ("reason",)),
    "log": (0, None, frozenset(), ()),
    "range": (1, 3, frozenset(), ("start_or_stop", "stop", "step")),
    "len": (1, 1, frozenset(), ("obj",)),
    "abs": (1, 1, frozenset(), ("x",)),
    "round": (1, 2, frozenset({"ndigits"}), ("number", "ndigits")),
    "sum": (1, 2, frozenset({"start"}), ("iterable", "start")),
    "any": (1, 1, frozenset(), ("iterable",)),
    "all": (1, 1, frozenset(), ("iterable",)),
    "min": (1, None, frozenset(), ("value",)),
    "max": (1, None, frozenset(), ("value",)),
    "enumerate": (1, 2, frozenset({"start"}), ("iterable", "start")),
    "zip": (0, None, frozenset(), ()),
    "sorted": (1, 1, frozenset({"reverse"}), ("iterable",)),
    "int": (0, 2, frozenset(), ("x", "base")),
    "float": (0, 1, frozenset(), ("x",)),
    "str": (0, 1, frozenset(), ("x",)),
    "bool": (0, 1, frozenset(), ("x",)),
}


def _line_prefix(node: ast.AST) -> str:
    lineno = getattr(node, "lineno", None)
    return f"Line {lineno}: " if lineno else ""


def _check_keywords_no_star(call: ast.Call) -> dict[str, ast.expr]:
    prefix = _line_prefix(call)
    kw_map: dict[str, ast.expr] = {}
    for kw in call.keywords:
        if kw.arg is None:
            raise ScriptSyntaxError(f"{prefix}**kwargs unpacking is not supported")
        if kw.arg in kw_map:
            raise ScriptSyntaxError(f"{prefix}Duplicate keyword argument: {kw.arg!r}")
        kw_map[kw.arg] = kw.value
    return kw_map


def _is_empty_str_literal(expr: ast.expr) -> bool:
    return isinstance(expr, ast.Constant) and isinstance(expr.value, str) and not expr.value.strip()


def _check_task_method_call(
    call: ast.Call,
    display_obj: str,
    task_type: str,
    bound_team: bool,
    method: str,
    kw_map: dict[str, ast.expr],
) -> None:
    prefix = _line_prefix(call)
    callee = f"{display_obj}.{method}()"
    n_pos = len(call.args)

    if task_type in (
        "explore",
        "realm_raid",
        "soul_zone",
        "awakening_zone",
        "secret_zone",
        "shikigami_challenge",
        "wanted_quests",
    ):
        if task_type == "explore":
            opt_keys = _EXPLORE_OPTION_KEYS
        elif task_type == "realm_raid":
            opt_keys = _REALM_OPTION_KEYS
        elif task_type == "soul_zone":
            opt_keys = _SOUL_ZONE_OPTION_KEYS
        elif task_type == "awakening_zone":
            opt_keys = _AWAKENING_ZONE_OPTION_KEYS
        elif task_type == "secret_zone":
            opt_keys = _SECRET_ZONE_OPTION_KEYS
        elif task_type == "shikigami_challenge":
            opt_keys = _SHIKIGAMI_CHALLENGE_OPTION_KEYS
        else:
            opt_keys = _WANTED_QUESTS_OPTION_KEYS
        if method in ("run", "preset"):
            if n_pos > 0:
                raise ScriptSyntaxError(
                    f"{prefix}{callee} does not accept positional arguments (use keyword arguments)"
                )
            unknown = [k for k in kw_map if k not in opt_keys]
            if unknown:
                raise ScriptSyntaxError(
                    f"{prefix}{callee} got unexpected keyword argument(s): {', '.join(unknown)}"
                )
            return
        if method in ("run_when", "run_until", "run_while"):
            if n_pos > 1:
                raise ScriptSyntaxError(
                    f"{prefix}{callee} accepts at most 1 positional condition argument ({n_pos} given)"
                )
            if n_pos == 1 and "condition" in kw_map:
                raise ScriptSyntaxError(
                    f"{prefix}{callee} received duplicate 'condition' argument"
                )
            allowed = opt_keys | {"condition"}
            if method in ("run_until", "run_while"):
                allowed = allowed | {"max_iterations"}
            unknown = [k for k in kw_map if k not in allowed]
            if unknown:
                raise ScriptSyntaxError(
                    f"{prefix}{callee} got unexpected keyword argument(s): {', '.join(unknown)}"
                )
            return
        raise ScriptSyntaxError(f"{prefix}{display_obj} has no method {method!r}")

    if task_type == "equip_souls":
        if method in ("run", "use", "ensure", "preset"):
            if n_pos > 1:
                raise ScriptSyntaxError(
                    f"{prefix}{callee} accepts at most 1 positional argument 'team' ({n_pos} given)"
                )
            if n_pos == 1 and "team" in kw_map:
                raise ScriptSyntaxError(
                    f"{prefix}{callee} received duplicate 'team' argument"
                )
            unknown = [k for k in kw_map if k not in _EQUIP_SOULS_OPTION_KEYS]
            if unknown:
                raise ScriptSyntaxError(
                    f"{prefix}{callee} got unexpected keyword argument(s): {', '.join(unknown)}"
                )
            team_expr = call.args[0] if n_pos == 1 else kw_map.get("team")
            if method != "preset":
                if team_expr is None and not bound_team:
                    raise ScriptSyntaxError(
                        f"{prefix}{callee} missing required argument: 'team'"
                    )
                if team_expr is not None and _is_empty_str_literal(team_expr):
                    raise ScriptSyntaxError(
                        f"{prefix}{callee} requires a non-empty 'team' argument"
                    )
            return
        if method == "run_when":
            if n_pos > 2:
                raise ScriptSyntaxError(
                    f"{prefix}{callee} accepts at most 2 positional arguments (condition, team)"
                )
            if n_pos >= 1 and "condition" in kw_map:
                raise ScriptSyntaxError(
                    f"{prefix}{callee} received duplicate 'condition' argument"
                )
            if n_pos >= 2 and "team" in kw_map:
                raise ScriptSyntaxError(
                    f"{prefix}{callee} received duplicate 'team' argument"
                )
            allowed = _EQUIP_SOULS_OPTION_KEYS | {"condition"}
            unknown = [k for k in kw_map if k not in allowed]
            if unknown:
                raise ScriptSyntaxError(
                    f"{prefix}{callee} got unexpected keyword argument(s): {', '.join(unknown)}"
                )
            team_expr = call.args[1] if n_pos >= 2 else kw_map.get("team")
            if team_expr is None and not bound_team:
                raise ScriptSyntaxError(
                    f"{prefix}{callee} missing required argument: 'team'"
                )
            if team_expr is not None and _is_empty_str_literal(team_expr):
                raise ScriptSyntaxError(
                    f"{prefix}{callee} requires a non-empty 'team' argument"
                )
            return
        raise ScriptSyntaxError(f"{prefix}{display_obj} has no method {method!r}")


def _check_user_func_call(
    call: ast.Call, name: str, sig: _StaticFuncSig, kw_map: dict[str, ast.expr]
) -> None:
    prefix = _line_prefix(call)
    n_pos = len(call.args)
    if n_pos > len(sig.params):
        raise ScriptSyntaxError(
            f"{prefix}{name}() takes at most {len(sig.params)} positional argument(s) ({n_pos} given)"
        )
    bound = set(sig.params[:n_pos])
    for k in kw_map:
        if k not in sig.params:
            raise ScriptSyntaxError(
                f"{prefix}{name}() got unexpected keyword argument: {k!r}"
            )
        if k in bound:
            raise ScriptSyntaxError(
                f"{prefix}{name}() got multiple values for argument: {k!r}"
            )
        bound.add(k)
    missing = [p for p in sig.params[: sig.required_count] if p not in bound]
    if missing:
        missing_str = ", ".join(repr(p) for p in missing)
        raise ScriptSyntaxError(
            f"{prefix}{name}() missing required argument(s): {missing_str}"
        )


def _check_builtin_call(
    call: ast.Call, name: str, kw_map: dict[str, ast.expr]
) -> None:
    prefix = _line_prefix(call)
    n_pos = len(call.args)
    if name == "farm_cycle":
        if n_pos > 1:
            raise ScriptSyntaxError(
                f"{prefix}farm_cycle() accepts at most 1 positional condition argument ({n_pos} given)"
            )
        if n_pos == 1 and "until" in kw_map:
            raise ScriptSyntaxError(
                f"{prefix}farm_cycle() received duplicate 'until' argument"
            )
        unknown = [k for k in kw_map if k not in _FARM_CYCLE_OPTION_KEYS]
        if unknown:
            raise ScriptSyntaxError(
                f"{prefix}farm_cycle() got unexpected keyword argument(s): {', '.join(unknown)}"
            )
        return

    if name == "run_script":
        if n_pos > 1:
            raise ScriptSyntaxError(
                f"{prefix}run_script() takes at most 1 positional argument (name)"
            )
        if n_pos == 0 and "name" not in kw_map:
            raise ScriptSyntaxError(
                f"{prefix}run_script() missing required argument: 'name'"
            )
        if n_pos == 1 and "name" in kw_map:
            raise ScriptSyntaxError(
                f"{prefix}run_script() got multiple values for argument: 'name'"
            )
        return

    spec = _BUILTIN_CALL_SPECS.get(name)
    if spec is None:
        return
    min_pos, max_pos, allowed_kwargs, pos_names = spec
    unknown = [k for k in kw_map if k not in allowed_kwargs]
    if unknown:
        raise ScriptSyntaxError(
            f"{prefix}{name}() got unexpected keyword argument(s): {', '.join(unknown)}"
        )
    if max_pos is not None and n_pos > max_pos:
        raise ScriptSyntaxError(
            f"{prefix}{name}() takes at most {max_pos} positional argument(s) ({n_pos} given)"
        )
    bound_pos = set(pos_names[:n_pos])
    for k in kw_map:
        if k in bound_pos:
            raise ScriptSyntaxError(
                f"{prefix}{name}() got multiple values for argument: {k!r}"
            )
    if n_pos < min_pos:
        missing = [p for p in pos_names[n_pos:min_pos] if p not in kw_map]
        if missing:
            missing_str = ", ".join(repr(p) for p in missing)
            raise ScriptSyntaxError(
                f"{prefix}{name}() missing required argument(s): {missing_str}"
            )


def _validate_script_calls(tree: ast.Module) -> None:
    """Statically check function/method call arity, missing required args, and unknown kwargs."""
    # Each scope maps symbol name -> _StaticFuncSig | _StaticPresetBinding | None (shadowed value)
    scopes: list[dict[str, Optional[Any]]] = [
        {
            "explore": _StaticPresetBinding("explore"),
            "realm_raid": _StaticPresetBinding("realm_raid"),
            "soul_zone": _StaticPresetBinding("soul_zone"),
            "awakening_zone": _StaticPresetBinding("awakening_zone"),
            "secret_zone": _StaticPresetBinding("secret_zone"),
            "shikigami_challenge": _StaticPresetBinding("shikigami_challenge"),
            "wanted_quests": _StaticPresetBinding("wanted_quests"),
            "equip_souls": _StaticPresetBinding("equip_souls"),
        }
    ]

    def _lookup(name: str) -> tuple[bool, Optional[Any]]:
        for frame in reversed(scopes):
            if name in frame:
                return True, frame[name]
        return False, None

    def _infer_preset(expr: ast.expr) -> Optional[_StaticPresetBinding]:
        if (
            isinstance(expr, ast.Call)
            and isinstance(expr.func, ast.Attribute)
            and expr.func.attr == "preset"
            and isinstance(expr.func.value, ast.Name)
        ):
            found, binding = _lookup(expr.func.value.id)
            if found and isinstance(binding, _StaticPresetBinding):
                bound_team = binding.bound_team
                if binding.task_type == "equip_souls":
                    team_expr = expr.args[0] if len(expr.args) >= 1 else None
                    if team_expr is None:
                        for kw in expr.keywords:
                            if kw.arg == "team":
                                team_expr = kw.value
                                break
                    if team_expr is not None and not _is_empty_str_literal(team_expr):
                        bound_team = True
                return _StaticPresetBinding(binding.task_type, bound_team=bound_team)
        return None

    def _walk_expr(expr: ast.expr) -> None:
        if isinstance(expr, ast.Call):
            kw_map = _check_keywords_no_star(expr)
            if isinstance(expr.func, ast.Attribute) and isinstance(expr.func.value, ast.Name):
                found, binding = _lookup(expr.func.value.id)
                if found and isinstance(binding, _StaticPresetBinding):
                    _check_task_method_call(
                        expr,
                        expr.func.value.id,
                        binding.task_type,
                        binding.bound_team,
                        expr.func.attr,
                        kw_map,
                    )
            elif isinstance(expr.func, ast.Name):
                fn_name = expr.func.id
                found, binding = _lookup(fn_name)
                if found:
                    if isinstance(binding, _StaticFuncSig):
                        _check_user_func_call(expr, fn_name, binding, kw_map)
                else:
                    _check_builtin_call(expr, fn_name, kw_map)
        for child in ast.iter_child_nodes(expr):
            if isinstance(child, ast.expr):
                _walk_expr(child)

    def _register_target(target: ast.expr, binding: Optional[Any]) -> None:
        if isinstance(target, ast.Name):
            scopes[-1][target.id] = binding
        elif isinstance(target, (ast.Tuple, ast.List)):
            for elt in target.elts:
                _register_target(elt, None)

    def _walk_block(stmts: list[ast.stmt]) -> None:
        # Pre-register FunctionDefs in the current block so forward calls validate too
        for stmt in stmts:
            if isinstance(stmt, ast.FunctionDef):
                params = tuple(a.arg for a in stmt.args.args)
                req_count = len(params) - len(stmt.args.defaults)
                scopes[-1][stmt.name] = _StaticFuncSig(params, req_count)

        for stmt in stmts:
            if isinstance(stmt, ast.FunctionDef):
                for def_expr in stmt.args.defaults:
                    _walk_expr(def_expr)
                fn_frame: dict[str, Optional[Any]] = {a.arg: None for a in stmt.args.args}
                scopes.append(fn_frame)
                try:
                    _walk_block(stmt.body)
                finally:
                    scopes.pop()
            elif isinstance(stmt, ast.Assign):
                _walk_expr(stmt.value)
                preset_binding = _infer_preset(stmt.value)
                for target in stmt.targets:
                    _register_target(target, preset_binding)
            elif isinstance(stmt, ast.AugAssign):
                _walk_expr(stmt.value)
                _register_target(stmt.target, None)
            elif isinstance(stmt, ast.Expr):
                _walk_expr(stmt.value)
            elif isinstance(stmt, ast.Return):
                if stmt.value is not None:
                    _walk_expr(stmt.value)
            elif isinstance(stmt, ast.If):
                _walk_expr(stmt.test)
                _walk_block(stmt.body)
                _walk_block(stmt.orelse)
            elif isinstance(stmt, ast.While):
                _walk_expr(stmt.test)
                _walk_block(stmt.body)
            elif isinstance(stmt, ast.For):
                _walk_expr(stmt.iter)
                _register_target(stmt.target, None)
                _walk_block(stmt.body)
            elif isinstance(stmt, ast.Try):
                _walk_block(stmt.body)
                _walk_block(stmt.finalbody)

    _walk_block(tree.body)


def validate_script(code: str) -> ast.Module:
    """Parse and validate a custom script (high-level declarative or low-level IR)."""
    if not code or not code.strip():
        raise ScriptSyntaxError("Script cannot be empty")
    if is_high_level_dsl(code):
        try:
            code = compile_high_level_dsl(code)
        except HighLevelSyntaxError as exc:
            raise ScriptSyntaxError(str(exc)) from exc
    try:
        tree = ast.parse(code, mode="exec")
    except SyntaxError as exc:
        line_info = f"Line {exc.lineno} " if exc.lineno else ""
        raise ScriptSyntaxError(f"{line_info}syntax error: {exc.msg}") from exc

    for node in ast.walk(tree):
        if not isinstance(node, _ALLOWED_AST_NODES):
            lineno = getattr(node, "lineno", None)
            prefix = f"Line {lineno}: " if lineno else ""
            if isinstance(node, (ast.BitAnd, ast.BitOr, ast.Invert)):
                raise ScriptSyntaxError(
                    f"{prefix}Use English logical operators (and / or / not) instead of bitwise operators"
                )
            raise ScriptSyntaxError(
                f"{prefix}Disallowed syntax: {type(node).__name__}"
            )
        if isinstance(node, ast.Try):
            if node.handlers or node.orelse or not node.finalbody:
                raise ScriptSyntaxError(
                    f"Line {node.lineno}: Only 'try: ... finally: ...' blocks are supported"
                )
        if isinstance(node, ast.FunctionDef):
            if node.decorator_list:
                raise ScriptSyntaxError(
                    f"Line {node.lineno}: Function decorators are not allowed"
                )
            if node.name.startswith("_"):
                raise ScriptSyntaxError(
                    f"Line {node.lineno}: Function name cannot start with '_': {node.name}"
                )
            if node.args.vararg or node.args.kwarg or node.args.posonlyargs or node.args.kwonlyargs:
                raise ScriptSyntaxError(
                    f"Line {node.lineno}: Only standard positional/default parameters are supported in def"
                )
        if isinstance(node, ast.arg) and node.arg.startswith("_"):
            raise ScriptSyntaxError(f"Reserved parameter name is forbidden: {node.arg}")
        if isinstance(node, ast.Attribute) and node.attr.startswith("_"):
            raise ScriptSyntaxError(f"Private attribute access is forbidden: {node.attr}")
        if isinstance(node, ast.Name) and node.id.startswith("__"):
            raise ScriptSyntaxError(f"Reserved identifier is forbidden: {node.id}")

    _validate_script_calls(tree)
    return tree

