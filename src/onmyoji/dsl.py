"""Public façade for the Onmyoji automation DSL runtime.

All implementation modules live under `onmyoji.dsl_runtime`:
- `state.py`       — exceptions, signals, `TaskRunResult`, `ScriptState`, option validators
- `task_apis.py`   — script-facing task API wrappers (`explore`, `raid`, `soul_zone`, ...)
- `validator.py`   — AST sandbox whitelist & `validate_script`
- `interpreter.py` — `ScriptInterpreter`
- `store.py`       — `CustomScript`, `ScriptStore`, `config_to_dsl_call`, built-in loaders
- `completion.py`  — `CompletionItem`, `get_completions`, `get_code_hint`, `SCRIPT_API_DOCS`
"""

from __future__ import annotations

from onmyoji.dsl_runtime.state import (  # noqa: F401
    DEFAULT_BUILTIN_SCRIPTS_DIR,
    DEFAULT_SCRIPTS_DIR,
    DEFAULT_SCRIPTS_FILE,
    DEFAULT_SCRIPT_TEMPLATE,
    SCRIPT_FILE_SUFFIXES,
    ScriptError,
    ScriptRuntimeError,
    ScriptState,
    ScriptSyntaxError,
    TaskRunResult,
    _AWAKENING_ZONE_OPTION_KEYS,
    _BreakSignal,
    _ContinueSignal,
    _EQUIP_SOULS_OPTION_KEYS,
    _EXPLORE_OPTION_KEYS,
    _FARM_CYCLE_OPTION_KEYS,
    _REALM_OPTION_KEYS,
    _ReturnSignal,
    _SECRET_ZONE_OPTION_KEYS,
    _SHIKIGAMI_CHALLENGE_OPTION_KEYS,
    _SOUL_ZONE_OPTION_KEYS,
    _StopSignal,
    _WANTED_QUESTS_OPTION_KEYS,
    _parse_buffs,
    _parse_difficulty,
    _validate_option_keys,
    logger,
)
from onmyoji.dsl_runtime.task_apis import (  # noqa: F401
    _AwakeningZoneTaskAPI,
    _EquipSoulsTaskAPI,
    _ExploreTaskAPI,
    _RealmRaidTaskAPI,
    _SecretZoneTaskAPI,
    _ShikigamiChallengeTaskAPI,
    _SoulZoneTaskAPI,
    _UserFunction,
    _WantedQuestsTaskAPI,
)
from onmyoji.dsl_runtime.validator import (  # noqa: F401
    _ALLOWED_AST_NODES,
    _StaticFuncSig,
    _StaticPresetBinding,
    _check_builtin_call,
    _check_task_method_call,
    _check_user_func_call,
    _validate_script_calls,
    validate_script,
)
from onmyoji.dsl_runtime.interpreter import ScriptInterpreter  # noqa: F401
from onmyoji.dsl_runtime.store import (  # noqa: F401
    CustomScript,
    ScriptStore,
    config_to_dsl_call,
    list_builtin_scripts,
    load_builtin_script,
)
from onmyoji.dsl_runtime.completion import (  # noqa: F401
    CompletionItem,
    SCRIPT_API_DOCS,
    _CALL_SIGNATURES,
    _HL_CLAUSE_HINTS,
    _PARAM_HINTS,
    _SYMBOL_HINTS,
    _find_enclosing_call,
    _get_high_level_completions,
    _get_string_context,
    _infer_preset_types,
    _params_for_callee,
    _resolve_callee,
    get_code_hint,
    get_completions,
)
from onmyoji.dsl_runtime import (
    completion as _completion,
    interpreter as _interpreter,
    state as _state,
    store as _store,
    task_apis as _task_apis,
    validator as _validator,
)


def __getattr__(name: str):
    """Forward legacy private symbol lookups (e.g. from `dsl_lsp`) to `dsl_runtime` submodules."""
    for mod in (_completion, _state, _task_apis, _validator, _interpreter, _store):
        if hasattr(mod, name):
            return getattr(mod, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")

