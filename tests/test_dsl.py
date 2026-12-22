from __future__ import annotations

from pathlib import Path

import pytest

from onmyoji.dsl import (
    DEFAULT_BUILTIN_SCRIPTS_DIR,
    DEFAULT_SCRIPT_TEMPLATE,
    ScriptInterpreter,
    ScriptRuntimeError,
    ScriptState,
    ScriptStore,
    ScriptSyntaxError,
    config_to_dsl_call,
    list_builtin_scripts,
    load_builtin_script,
    validate_script,
)
from onmyoji.tasks import (
    ExplorationConfig,
    ExplorationStats,
    MonsterBuff,
    RealmRaidConfig,
    RealmRaidStats,
    RealmRaidStopReason,
    StopReason,
)


def test_dsl_default_template_is_valid_pure_english() -> None:
    validate_script(DEFAULT_SCRIPT_TEMPLATE)


def test_dsl_run_when_and_run_until_with_natural_english_logic() -> None:
    """验证纯英文脚本：run_when / run_until + and/or/not + 数学运算符 + 动态状态求值。"""
    events: list[str] = []
    explore_calls = {"n": 0}

    def fake_explore(cfg: ExplorationConfig) -> ExplorationStats:
        explore_calls["n"] += 1
        events.append(f"explore:{cfg.difficulty}:{cfg.chapters}:{cfg.target_buffs}" if hasattr(cfg, "chapters") else f"explore:{cfg.difficulty}:{cfg.max_chapters}:{cfg.target_buffs}")
        if explore_calls["n"] == 1:
            return ExplorationStats(
                chapters_completed=1,
                battles_completed=3,
                stamina_consumed=9,
                last_stamina=111,
                last_realm_tickets=(20, 30),
                stop_reason=StopReason.MAX_CHAPTERS_REACHED,
            )
        if explore_calls["n"] == 2:
            return ExplorationStats(
                chapters_completed=1,
                battles_completed=3,
                stamina_consumed=9,
                last_stamina=102,
                last_realm_tickets=(30, 30),
                stop_reason=StopReason.REALM_TICKETS_FULL,
            )
        return ExplorationStats(
            chapters_completed=0,
            battles_completed=0,
            stamina_consumed=0,
            last_stamina=2,
            last_realm_tickets=(0, 30),
            stop_reason=StopReason.INSUFFICIENT_STAMINA,
        )

    def fake_realm(cfg: RealmRaidConfig) -> RealmRaidStats:
        events.append(f"realm:{cfg.max_rounds}:{cfg.max_attempts_per_target}")
        return RealmRaidStats(
            battles_attempted=9,
            battles_won=9,
            battles_lost=0,
            refreshes=1,
            last_tickets=(0, 30),
            stop_reason=RealmRaidStopReason.NO_TICKETS,
        )

    returned = {"courtyard": False}
    waited: list[float] = []

    code = """
cycle = 0
while True:
    cycle += 1
    explore.run_until(
        tickets_full or not has_stamina,
        difficulty="hard",
        chapters=1,
        buffs=["exp", "drop"],
    )
    realm_raid.run_when(
        has_tickets and cycle <= 10,
        rounds=0,
        max_attempts=2,
        refresh_on_fail=True,
    )
    if not has_stamina and tickets_empty:
        wait(0.5)
        return_courtyard()
        log("done cycles=", cycle)
        break
"""
    interp = ScriptInterpreter(
        run_exploration=fake_explore,
        run_realm_raid=fake_realm,
        return_courtyard=lambda: returned.__setitem__("courtyard", True),
        sleep_fn=waited.append,
        initial_state=ScriptState(tickets=10, ticket_cap=30, stamina=120),
    )
    state = interp.execute(code)

    assert events == [
        f"explore:困难:1:{(MonsterBuff.EXP, MonsterBuff.DROP)}",
        f"explore:困难:1:{(MonsterBuff.EXP, MonsterBuff.DROP)}",
        "realm:0:2",
        f"explore:困难:1:{(MonsterBuff.EXP, MonsterBuff.DROP)}",
    ]
    assert returned["courtyard"] is True
    assert waited == [0.5]
    assert state.total_battles == 15
    assert state.total_wins == 9
    assert state.stamina_consumed == 18


def test_dsl_run_until_stops_immediately_when_condition_already_met() -> None:
    calls: list[str] = []

    def fake_explore(cfg: ExplorationConfig) -> ExplorationStats:
        calls.append("explore")
        return ExplorationStats(battles_completed=1, last_realm_tickets=(30, 30))

    def fake_realm(cfg: RealmRaidConfig) -> RealmRaidStats:
        calls.append("realm")
        return RealmRaidStats(battles_attempted=1, battles_won=1, last_tickets=(0, 30))

    code = """
for i in range(2):
    explore.run_until(tickets_full)
    realm_raid.run_until(tickets_empty)
"""
    # Initial 30/30: iter 1 skips explore (already tickets_full), runs realm -> 0/30;
    # iter 2 runs explore -> 30/30, runs realm -> 0/30.
    interp = ScriptInterpreter(
        run_exploration=fake_explore,
        run_realm_raid=fake_realm,
        initial_state=ScriptState(tickets=30, ticket_cap=30),
    )
    interp.execute(code)
    assert calls == ["realm", "explore", "realm"]


def test_dsl_math_and_comparison_operators() -> None:
    calls: list[int] = []

    def fake_explore(cfg: ExplorationConfig) -> ExplorationStats:
        calls.append(cfg.max_chapters)
        return ExplorationStats(battles_completed=2, last_stamina=50, last_realm_tickets=(15, 30))

    code = """
target = (2 + 1) * 2 - 4
if tickets < ticket_cap and stamina >= 30 and (target % 2 == 0):
    explore.run(chapters=target)
"""
    interp = ScriptInterpreter(
        run_exploration=fake_explore,
        run_realm_raid=lambda _: RealmRaidStats(),
        initial_state=ScriptState(tickets=10, ticket_cap=30, stamina=60),
    )
    interp.execute(code)
    assert calls == [2]


def test_dsl_rejects_bitwise_operators_and_unsafe_syntax() -> None:
    # Bitwise operators should be rejected in favor of and / or / not
    with pytest.raises(ScriptSyntaxError):
        validate_script("explore.run_when(has_stamina & has_tickets)")
    with pytest.raises(ScriptSyntaxError):
        validate_script("explore.run_until(tickets_full | tickets_empty)")
    with pytest.raises(ScriptSyntaxError):
        validate_script("explore.run_when(~tickets_full)")

    # Unsafe Python features
    with pytest.raises(ScriptSyntaxError):
        validate_script("import os\nos.system('echo hi')")
    with pytest.raises(ScriptSyntaxError):
        validate_script("explore.__class__")
    with pytest.raises(ScriptSyntaxError):
        validate_script("   ")
    with pytest.raises(ScriptRuntimeError):
        interp = ScriptInterpreter(
            run_exploration=lambda _: ExplorationStats(),
            run_realm_raid=lambda _: RealmRaidStats(),
        )
        interp.execute("open('/etc/passwd')")


def test_script_store_persists_and_deletes(tmp_path: Path) -> None:
    store_path = tmp_path / "custom_scripts.json"
    store = ScriptStore(store_path)
    assert store.list_all() == []

    saved = store.save("daily_loop", "explore.run(chapters=1)\nrealm_raid.run()")
    assert saved.name == "daily_loop"
    assert store_path.exists()

    reloaded = ScriptStore(store_path)
    assert [s.name for s in reloaded.list_all()] == ["daily_loop"]
    assert reloaded.delete("daily_loop") is True
    assert ScriptStore(store_path).list_all() == []


def test_dsl_zero_argument_defaults_for_tasks_and_helpers() -> None:
    """验证所有核心方法与辅助函数在零参数调用时均使用合理默认值。"""
    calls: list[str] = []
    waited: list[float] = []

    def fake_explore(cfg: ExplorationConfig) -> ExplorationStats:
        calls.append(f"explore:{cfg.difficulty}:{cfg.max_chapters}:{cfg.stop_on_realm_tickets_full}")
        return ExplorationStats(
            chapters_completed=1,
            battles_completed=2,
            stamina_consumed=6,
            last_stamina=50,
            last_realm_tickets=(30, 30),
            stop_reason=StopReason.REALM_TICKETS_FULL,
        )

    def fake_realm(cfg: RealmRaidConfig) -> RealmRaidStats:
        calls.append(f"realm:{cfg.max_rounds}:{cfg.max_attempts_per_target}:{cfg.refresh_on_target_failed}")
        return RealmRaidStats(
            battles_attempted=5,
            battles_won=5,
            last_tickets=(0, 30),
            stop_reason=RealmRaidStopReason.NO_TICKETS,
        )

    code = """
explore.run_until()
realm_raid.run_until()
explore.run_when()
realm_raid.run_when()
wait()
log()
"""
    interp = ScriptInterpreter(
        run_exploration=fake_explore,
        run_realm_raid=fake_realm,
        sleep_fn=waited.append,
        initial_state=ScriptState(tickets=10, ticket_cap=30, stamina=60),
    )
    state = interp.execute(code)

    # 1) explore.run_until() runs until tickets_full -> 30/30
    # 2) realm_raid.run_until() runs until tickets_empty -> 0/30 (1 round per step)
    # 3) explore.run_when() default cond (not tickets_full and has_stamina) is True -> runs -> 30/30
    # 4) realm_raid.run_when() default cond (has_tickets) is True -> runs (rounds=0) -> 0/30
    assert calls == [
        "explore:困难:1:True",
        "realm:1:2:True",
        "explore:困难:1:True",
        "realm:0:2:True",
    ]
    assert waited == [1.0]
    assert state.total_battles == 14
    assert state.total_wins == 10


def test_dsl_keyword_condition_and_unknown_argument_error() -> None:
    calls: list[str] = []

    def fake_explore(cfg: ExplorationConfig) -> ExplorationStats:
        calls.append("explore")
        return ExplorationStats(battles_completed=1, last_realm_tickets=(30, 30))

    interp = ScriptInterpreter(
        run_exploration=fake_explore,
        run_realm_raid=lambda _: RealmRaidStats(),
        initial_state=ScriptState(tickets=10, ticket_cap=30, stamina=60),
    )
    interp.execute("explore.run_when(condition=not tickets_full)")
    assert calls == ["explore"]

    with pytest.raises(ScriptSyntaxError):
        interp.execute("explore.run(nonexistent_param=1)")


def test_dsl_code_completion_and_live_hints() -> None:
    from onmyoji.dsl import SCRIPT_API_DOCS, get_code_hint, get_completions

    assert "stop when" in SCRIPT_API_DOCS
    assert "whenever tickets full" in SCRIPT_API_DOCS
    assert "explore hard" in SCRIPT_API_DOCS
    assert "explore.run_until" not in SCRIPT_API_DOCS
    assert "realm_raid.run_until" not in SCRIPT_API_DOCS

    # 1. Member completion after `explore.`
    start, items = get_completions("explore.", 0, 8)
    assert start == 8
    assert [it.label for it in items] == ["run", "run_when", "run_until", "run_while", "preset"]

    # 2. Keyword param completion inside call (excluding already used params)
    code = "explore.run_until(difficulty='hard', bu"
    start, items = get_completions(code, 0, len(code))
    labels = [it.label for it in items]
    assert "buffs=" in labels
    assert "buff_mode=" in labels
    assert "difficulty=" not in labels

    # 3. Value completion after `difficulty=`
    code = "explore.run(difficulty="
    _, items = get_completions(code, 0, len(code))
    assert [it.label for it in items] == ["'hard'", "'normal'"]

    # 4. Top-level state & local variable completion
    code = "my_limit = 5\nmy_"
    _, items = get_completions(code, 1, 3)
    assert any(it.label == "my_limit" for it in items)

    # 5. Live signature & parameter hints
    sig_hint = get_code_hint("explore.run_until(", 0, 18)
    assert "explore.run_until(" in sig_hint
    param_hint = get_code_hint("explore.run(buffs=", 0, 18)
    assert "buffs=" in param_hint
    sym_hint = get_code_hint("tickets_full", 0, 6)
    assert "tickets_full" in sym_hint


def test_dsl_named_condition_variables_reevaluate_live() -> None:
    """验证 `A = ...; explore.run_until(A)` 与 `while A:` 会按最新状态动态重新求值，而数值快照保持静态。"""
    explore_runs = {"n": 0}
    realm_runs = {"n": 0}

    def fake_explore(cfg: ExplorationConfig) -> ExplorationStats:
        explore_runs["n"] += 1
        if explore_runs["n"] == 1:
            return ExplorationStats(
                chapters_completed=1,
                battles_completed=2,
                stamina_consumed=6,
                last_stamina=54,
                last_realm_tickets=(20, 30),
            )
        return ExplorationStats(
            chapters_completed=1,
            battles_completed=2,
            stamina_consumed=6,
            last_stamina=48,
            last_realm_tickets=(30, 30),
            stop_reason=StopReason.REALM_TICKETS_FULL,
        )

    def fake_realm(cfg: RealmRaidConfig) -> RealmRaidStats:
        realm_runs["n"] += 1
        return RealmRaidStats(
            battles_attempted=5,
            battles_won=5,
            last_tickets=(0, 30),
            stop_reason=RealmRaidStopReason.NO_TICKETS,
        )

    code = """
start_battles = battles
stop_explore = tickets_full or stamina_spent >= 12
still_active = has_tickets or (battles < start_battles + 4)

while still_active:
    explore.run_until(stop_explore)
    realm_raid.run_until(tickets_empty)
"""
    interp = ScriptInterpreter(
        run_exploration=fake_explore,
        run_realm_raid=fake_realm,
        initial_state=ScriptState(tickets=10, ticket_cap=30, stamina=60),
    )
    state = interp.execute(code)
    assert explore_runs["n"] == 2
    assert realm_runs["n"] == 1
    assert state.total_battles == 9
    assert state.stamina_consumed == 12


def test_dsl_self_referential_flag_toggle_works_normally() -> None:
    calls: list[str] = []

    def fake_explore(cfg: ExplorationConfig) -> ExplorationStats:
        calls.append("explore")
        return ExplorationStats(battles_completed=1)

    code = """
flag = True
while flag:
    explore.run()
    flag = not flag
"""
    interp = ScriptInterpreter(
        run_exploration=fake_explore,
        run_realm_raid=lambda _: RealmRaidStats(),
    )
    interp.execute(code)
    assert calls == ["explore"]


def test_dsl_def_functions_fstrings_unpacking_and_slicing() -> None:
    logs: list[str] = []
    chapters_seen: list[int] = []

    def fake_explore(cfg: ExplorationConfig) -> ExplorationStats:
        chapters_seen.append(cfg.max_chapters)
        return ExplorationStats(battles_completed=2, stamina_consumed=6, last_stamina=100)

    code = """
def calc_step(base, bonus=1):
    return base + bonus

pairs = [("a", 1), ("b", 2), ("c", 3)]
top_two = pairs[:2]
total = 0
for name, val in top_two:
    step = calc_step(val)
    total += step
    log(f"{name}:{step:02d}")

explore.run(chapters=total)
"""
    interp = ScriptInterpreter(
        run_exploration=fake_explore,
        run_realm_raid=lambda _: RealmRaidStats(),
        log_fn=logs.append,
    )
    interp.execute(code)
    assert logs == ["a:02", "b:03"]
    assert chapters_seen == [5]


def test_dsl_equip_souls_ensure_and_preset() -> None:
    from onmyoji.tasks.equip_souls import EquipSoulsConfig, EquipSoulsStats

    equipped_calls: list[tuple[str, str]] = []

    def fake_equip(cfg: EquipSoulsConfig) -> EquipSoulsStats:
        equipped_calls.append((cfg.group_name, cfg.team_name))
        return EquipSoulsStats(equipped=True, matched_group=cfg.group_name, matched_team=cfg.team_name)

    code = """
huntu = equip_souls.preset(group="御魂", team="魂土")
huntu.ensure()
huntu.ensure()
equip_souls.use("斗技/突破队")
equip_souls.ensure("突破队", group="斗技")
"""
    interp = ScriptInterpreter(
        run_exploration=lambda _: ExplorationStats(),
        run_realm_raid=lambda _: RealmRaidStats(),
        run_equip_souls=fake_equip,
    )
    state = interp.execute(code)
    assert equipped_calls == [("御魂", "魂土"), ("斗技", "突破队")]
    assert state.current_group == "斗技"
    assert state.current_team == "突破队"


def test_dsl_explore_preset_run_while_and_farm_cycle_with_stop() -> None:
    from onmyoji.tasks.equip_souls import EquipSoulsConfig, EquipSoulsStats

    events: list[str] = []
    exp_n = {"n": 0}

    def fake_explore(cfg: ExplorationConfig) -> ExplorationStats:
        exp_n["n"] += 1
        events.append(f"explore:{cfg.difficulty}:{cfg.max_chapters}")
        return ExplorationStats(
            chapters_completed=1,
            battles_completed=3,
            stamina_consumed=10,
            last_stamina=100 - exp_n["n"] * 10,
            last_realm_tickets=(30, 30),
            stop_reason=StopReason.REALM_TICKETS_FULL,
        )

    def fake_realm(cfg: RealmRaidConfig) -> RealmRaidStats:
        events.append(f"realm:{cfg.max_rounds}")
        return RealmRaidStats(
            battles_attempted=5,
            battles_won=5,
            last_tickets=(0, 30),
            stop_reason=RealmRaidStopReason.NO_TICKETS,
        )

    def fake_equip(cfg: EquipSoulsConfig) -> EquipSoulsStats:
        events.append(f"equip:{cfg.group_name}/{cfg.team_name}")
        return EquipSoulsStats(equipped=True, matched_group=cfg.group_name, matched_team=cfg.team_name)

    code = """
fast_exp = explore.preset(difficulty="hard", chapters=1)
fast_exp.run_while(stamina_spent < 10)

farm_cycle(
    target_stamina=20,
    explore_team="御魂/魂土",
    raid_team="常用/突破队",
)
stop("all done")
explore.run(chapters=99)
"""
    interp = ScriptInterpreter(
        run_exploration=fake_explore,
        run_realm_raid=fake_realm,
        run_equip_souls=fake_equip,
        initial_state=ScriptState(tickets=0, ticket_cap=30, stamina=100),
    )
    state = interp.execute(code)
    assert "explore:困难:99" not in events
    assert events[0] == "explore:困难:1"
    assert "equip:御魂/魂土" in events or "equip:常用/突破队" in events
    assert state.stamina_consumed >= 20


def test_dsl_time_rate_metrics_and_preset_completions() -> None:
    from onmyoji.dsl import get_completions

    now = {"t": 0.0}

    def fake_explore(cfg: ExplorationConfig) -> ExplorationStats:
        now["t"] += 1800.0
        return ExplorationStats(battles_completed=10, stamina_consumed=250)

    logs: list[str] = []
    code = """
explore.run()
log(f"{elapsed_minutes:.0f}m|{stamina_per_hour:.0f}/h")
"""
    interp = ScriptInterpreter(
        run_exploration=fake_explore,
        run_realm_raid=lambda _: RealmRaidStats(),
        log_fn=logs.append,
        clock_fn=lambda: now["t"],
    )
    interp.execute(code)
    assert logs == ["30m|500/h"]

    snippet = "def my_helper(x):\n    return x\nfast = explore.preset(difficulty='hard')\nfast."
    _, items = get_completions(snippet, 3, 5)
    assert "run_until" in [it.label for it in items]
    assert "run_while" in [it.label for it in items]
    _, top_items = get_completions(snippet + "\nmy_h", 4, 4)
    assert any(it.label == "my_helper" for it in top_items)


def test_dsl_static_validation_catches_missing_and_invalid_arguments() -> None:
    # 1. 自定义 def 函数缺少必填参数 / 多传参数 / 未知关键字 / 重复传参
    with pytest.raises(ScriptSyntaxError, match="missing required argument.*'b'"):
        validate_script("def run_step(a, b, c=1):\n    return a + b + c\nrun_step(1)")
    with pytest.raises(ScriptSyntaxError, match="takes at most 2"):
        validate_script("def f(a, b=1):\n    return a\nf(1, 2, 3)")
    with pytest.raises(ScriptSyntaxError, match="unexpected keyword argument"):
        validate_script("def f(a):\n    return a\nf(1, bad=2)")
    with pytest.raises(ScriptSyntaxError, match="multiple values"):
        validate_script("def f(a):\n    return a\nf(1, a=2)")

    # 2. equip_souls 缺少必填 team 参数或空字符串
    for bad_code in (
        "equip_souls.run()",
        "equip_souls.use()",
        "equip_souls.ensure()",
        "equip_souls.run_when(has_tickets)",
        "equip_souls.use('')",
        "p = equip_souls.preset(group='御魂')\np.ensure()",
    ):
        with pytest.raises(ScriptSyntaxError):
            validate_script(bad_code)

    # preset 已绑定 team 时允许无参调用
    validate_script("p = equip_souls.preset(group='御魂', team='魂土')\np.ensure()")

    # 3. 内置函数缺少必填参数或多余参数
    for bad_code in (
        "range()",
        "len()",
        "abs()",
        "min()",
        "round()",
        "enumerate()",
        "sorted()",
        "return_courtyard(1)",
        "wait(1, 2)",
        "explore.fly()",
        "farm_cycle(unknown_opt=1)",
    ):
        with pytest.raises(ScriptSyntaxError):
            validate_script(bad_code)

    # 4. 合法调用（含默认参数、关键字参数与前向调用）通过静态检查
    validate_script(
        "def outer():\n"
        "    return inner(1, b=2)\n"
        "def inner(a, b, c=3):\n"
        "    return a + b + c\n"
        "outer()\n"
    )


def test_builtin_dsl_scripts_all_valid_and_loadable() -> None:
    """所有内置配置都以 .oas DSL 源码存放在 builtin_scripts 目录并通过静态校验。"""
    scripts = list_builtin_scripts(DEFAULT_BUILTIN_SCRIPTS_DIR)
    names = {s.name for s in scripts}
    assert {"explore", "realm_raid", "soul_zone", "equip_souls"}.issubset(names)
    assert "explore_and_raid" in names
    assert "orochi_farm" in names
    for script in scripts:
        assert script.is_builtin is True
        assert script.source_path is not None and script.source_path.is_file()
        validate_script(script.code)


def test_dsl_param_run_script_comprehensions_and_is_operator() -> None:
    """验证 param()、run_script()、推导式与 is/is not 运算符协同工作。"""
    explore_cfgs: list[ExplorationConfig] = []
    realm_cfgs: list[RealmRaidConfig] = []
    logs: list[str] = []

    def fake_explore(cfg: ExplorationConfig) -> ExplorationStats:
        explore_cfgs.append(cfg)
        return ExplorationStats(
            chapters_completed=1,
            battles_completed=3,
            stamina_consumed=9,
            last_stamina=100,
            last_realm_tickets=(5, 30),
            stop_reason=StopReason.MAX_CHAPTERS_REACHED,
        )

    def fake_realm(cfg: RealmRaidConfig) -> RealmRaidStats:
        realm_cfgs.append(cfg)
        return RealmRaidStats(
            battles_attempted=2,
            battles_won=2,
            battles_lost=0,
            last_tickets=(3, 30),
            stop_reason=RealmRaidStopReason.MAX_BATTLES_REACHED,
        )

    interp = ScriptInterpreter(
        run_exploration=fake_explore,
        run_realm_raid=fake_realm,
        log_fn=logs.append,
    )

    code = """
raw_buffs = param("buffs", ["exp", "coin", "drop"])
filtered = [b for b in raw_buffs if b != "coin"]
unique_set = {b for b in filtered}
mapping = {b: len(b) for b in filtered}
team_opt = param("team", None)

if team_opt is None:
    team_opt = "默认/探索"
if team_opt is not None:
    run_script("explore", difficulty="hard", chapters=1, buffs=filtered, preset_team=team_opt)
    run_script("realm_raid", max_battles=2, preset_team="默认/突破")

log(f"filtered={len(filtered)}, set={len(unique_set)}, exp_len={mapping['exp']}")
"""
    state = interp.execute(code, params={"buffs": ["exp", "coin", "drop"]})
    assert state.total_battles == 5
    assert len(explore_cfgs) == 1
    assert explore_cfgs[0].target_buffs == (MonsterBuff.EXP, MonsterBuff.DROP)
    assert explore_cfgs[0].preset_team == "默认/探索"
    assert len(realm_cfgs) == 1
    assert realm_cfgs[0].max_battles == 2
    assert realm_cfgs[0].preset_team == "默认/突破"
    assert logs == ["filtered=2, set=2, exp_len=3"]


def test_builtin_explore_script_executes_config_params_identically() -> None:
    """验证内部配置通过 config_to_dsl_call + 内置 explore.oas 执行时参数完全一致。"""
    captured: list[ExplorationConfig] = []

    def fake_explore(cfg: ExplorationConfig) -> ExplorationStats:
        captured.append(cfg)
        return ExplorationStats(
            chapters_completed=1,
            battles_completed=2,
            stamina_consumed=6,
            stop_reason=StopReason.MAX_CHAPTERS_REACHED,
        )

    orig = ExplorationConfig(
        difficulty="普通",
        max_chapters=3,
        max_battles=10,
        max_stamina_consume=120,
        min_stamina=6,
        stop_on_realm_tickets_full=False,
        target_buffs=(MonsterBuff.EXP, MonsterBuff.DROP),
        buff_match_mode="all",
        exit_when_no_target_monsters=False,
        action_retries=5,
        enter_timeout=18.0,
        scene_wait_timeout=22.0,
        preset_team="默认/探索",
    )
    script_name, params = config_to_dsl_call(orig)
    assert script_name == "explore"
    builtin = load_builtin_script(script_name)

    interp = ScriptInterpreter(
        run_exploration=fake_explore,
        run_realm_raid=lambda _: RealmRaidStats(),
    )
    interp.execute(builtin.code, params=params)
    assert len(captured) == 1
    got = captured[0]
    assert got.difficulty == "普通"
    assert got.max_chapters == 3
    assert got.max_battles == 10
    assert got.max_stamina_consume == 120
    assert got.min_stamina == 6
    assert got.stop_on_realm_tickets_full is False
    assert got.target_buffs == (MonsterBuff.EXP, MonsterBuff.DROP)
    assert got.buff_match_mode == "all"
    assert got.exit_when_no_target_monsters is False
    assert got.action_retries == 5
    assert got.enter_timeout == 18.0
    assert got.scene_wait_timeout == 22.0
    assert got.preset_team == "默认/探索"


def test_high_level_dsl_completions_and_live_hints() -> None:
    from onmyoji.dsl import get_code_hint, get_completions

    # 1. High-level explore modifiers
    _, items = get_completions("explore ", 0, len("explore "), explicit=True)
    labels = [it.label for it in items]
    assert "hard" in labels
    assert "normal" in labels

    # 2. High-level raid modifiers
    _, items = get_completions("raid ", 0, len("raid "), explicit=True)
    labels = [it.label for it in items]
    assert "all" in labels or "until" in labels

    # 3. High-level orochi stage completions
    _, items = get_completions("orochi ", 0, len("orochi "), explicit=True)
    labels = [it.label for it in items]
    assert '"悲鸣"' in labels
    assert '"神罚"' in labels

    # 4. Unit completions after `explore hard for 15 `
    _, items = get_completions("explore hard for 15 ", 0, len("explore hard for 15 "), explicit=True)
    labels = [it.label for it in items]
    assert "chapters" in labels
    assert "battles" in labels

    # 5. Event completions after `on `
    _, items = get_completions("on ", 0, len("on "), explicit=True)
    labels = [it.label for it in items]
    assert "storage_full" in labels

    # 6. Condition completions after `stop when `
    _, items = get_completions("stop when ", 0, len("stop when "), explicit=True)
    labels = [it.label for it in items]
    assert any("stamina" in lbl or "tickets" in lbl for lbl in labels)

    # 7. Task name completion after `run `
    code = "task clear_tickets:\n    raid\nrun "
    _, items = get_completions(code, 2, len("run "), explicit=True)
    labels = [it.label for it in items]
    assert "clear_tickets" in labels

    # 8. Live hints on high-level clauses
    assert "explore" in get_code_hint("explore hard (exp, drop)", 0, 10)
    assert "stop when" in get_code_hint("stop when stamina < 30", 0, 10)
    assert "whenever" in get_code_hint("whenever tickets full:", 0, 10)
    assert "orochi" in get_code_hint("orochi 11 solo", 0, 8)


def test_dsl_caches_preset_team_and_inherits_battle_duration() -> None:
    seen_explore: list[ExplorationConfig] = []
    seen_raid: list[RealmRaidConfig] = []

    def fake_explore(cfg: ExplorationConfig) -> ExplorationStats:
        seen_explore.append(cfg)
        return ExplorationStats(
            chapters_entered=1,
            chapters_completed=1,
            battles_completed=5,
            stamina_consumed=15,
            final_expected_battle_duration=11.4,
            stop_reason=StopReason.MAX_CHAPTERS_REACHED,
        )

    def fake_raid(cfg: RealmRaidConfig) -> RealmRaidStats:
        seen_raid.append(cfg)
        return RealmRaidStats(
            battles_attempted=3,
            battles_won=3,
            stop_reason=RealmRaidStopReason.NO_TICKETS,
        )

    interp = ScriptInterpreter(
        run_exploration=fake_explore,
        run_realm_raid=fake_raid,
    )
    interp.execute(
        'explore.run(chapters=1, preset_team="默认/探索")\n'
        'explore.run(chapters=1, preset_team="默认/探索")\n'
        'realm_raid.run(rounds=1, preset_team="结界突破/速攻")\n'
        'explore.run(chapters=1, preset_team="默认/探索")\n'
    )

    # 第 1 次探索切「默认/探索」，第 2 次跳过重复切队，突破切「结界突破/速攻」，第 3 次探索重新切回「默认/探索」
    assert [c.preset_team for c in seen_explore] == ["默认/探索", "", "默认/探索"]
    assert [c.preset_team for c in seen_raid] == ["结界突破/速攻"]
    # 第 2、3 次探索自动继承上次学习到的 11.4s 预期战斗时长
    assert seen_explore[0].expected_battle_duration == pytest.approx(8.0)
    assert seen_explore[1].expected_battle_duration == pytest.approx(11.4)
    assert seen_explore[2].expected_battle_duration == pytest.approx(11.4)



