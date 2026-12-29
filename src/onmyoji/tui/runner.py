"""TUI 任务编排、暂停/恢复控制与实时状态快照引擎公共入口（实现拆分为 runner_parts/）。"""

from __future__ import annotations

from onmyoji.tui.runner_parts import defaults as _defaults
from onmyoji.tui.runner_parts import executor as _executor
from onmyoji.tui.runner_parts import models as _models
from onmyoji.tui.runner_parts import proxies as _proxies

from onmyoji.tui.runner_parts.models import (format_scene_name, format_stop_reason, format_stamina_display, StaminaRateEstimator, _detect_workload_overhead_flags, format_stamina_eta, TaskType, CustomScriptConfig, ConfigMode, TaskStatus, RunState, ExecutionStopped, QueuedTask, RuntimeSnapshot, ExecutionController, TUILogHandler)
from onmyoji.tui.runner_parts.proxies import (_LiveControllerProxy, _LiveBotProxy, _navigate_with_control, _supports_kwarg)
from onmyoji.tui.runner_parts.executor import (QueueExecutor)
from onmyoji.tui.runner_parts.defaults import (build_default_exploration_config, build_default_realm_config, build_default_equip_souls_config, build_default_soul_zone_config, build_default_awakening_zone_config, build_default_secret_zone_config, build_default_shikigami_challenge_config, build_default_wanted_quests_config)

__all__ = ['ConfigMode', 'CustomScriptConfig', 'ExecutionController', 'ExecutionStopped', 'QueueExecutor', 'QueuedTask', 'RunState', 'RuntimeSnapshot', 'StaminaRateEstimator', 'TUILogHandler', 'TaskStatus', 'TaskType', 'build_default_awakening_zone_config', 'build_default_equip_souls_config', 'build_default_exploration_config', 'build_default_realm_config', 'build_default_secret_zone_config', 'build_default_shikigami_challenge_config', 'build_default_soul_zone_config', 'build_default_wanted_quests_config', 'format_scene_name', 'format_stamina_display', 'format_stamina_eta', 'format_stop_reason']


def __getattr__(name: str):
    for mod in (_executor, _proxies, _models, _defaults):
        if hasattr(mod, name):
            return getattr(mod, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
