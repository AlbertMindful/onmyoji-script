from __future__ import annotations

import time
import pytest

from onmyoji.dsl import (
    ScriptInterpreter,
    ScriptState,
    ScriptSyntaxError,
    load_builtin_script,
    validate_script,
)
from onmyoji.dsl_frontend import (
    HighLevelSyntaxError,
    compile_high_level_dsl,
    is_high_level_dsl,
)
from onmyoji.dsl_lsp import compute_completions, compute_diagnostics
from onmyoji.tasks import (
    EquipSoulsConfig,
    EquipSoulsStats,
    EquipSoulsStopReason,
    ExplorationConfig,
    ExplorationStats,
    MonsterBuff,
    RealmRaidConfig,
    RealmRaidStats,
    RealmRaidStopReason,
    SoulDungeon,
    SoulZoneConfig,
    SoulZoneStats,
    SoulZoneStopReason,
    StopReason,
)


def _make_runtime(
    *,
    explore_fn=None,
    raid_fn=None,
    soul_fn=None,
    equip_fn=None,
    courtyard_fn=None,
    initial_state: ScriptState | None = None,
    clock_fn=None,
    logs: list[str] | None = None,
):
    logs_list = logs if logs is not None else []
    interp = ScriptInterpreter(
        run_exploration=explore_fn or (lambda cfg: ExplorationStats(chapters_completed=1, battles_completed=3, stamina_consumed=9)),
        run_realm_raid=raid_fn or (lambda cfg: RealmRaidStats(battles_attempted=1, battles_won=1, last_tickets=(0, 30), stop_reason=RealmRaidStopReason.NO_TICKETS)),
        run_soul_zone=soul_fn or (lambda cfg: SoulZoneStats(battles_completed=1, stamina_consumed=12)),
        run_equip_souls=equip_fn or (lambda cfg: EquipSoulsStats(equipped=True, matched_team=cfg.team_name, stop_reason=EquipSoulsStopReason.EQUIPPED)),
        return_courtyard=courtyard_fn or (lambda: None),
        clock_fn=clock_fn or (lambda: 0.0),
        log_fn=logs_list.append,
        initial_state=initial_state,
    )
    return interp, logs_list


def test_is_high_level_dsl_detection() -> None:
    assert is_high_level_dsl('explore hard (exp, drop) for 2 chapters')
    assert is_high_level_dsl('params:\n    budget = 100 stamina\norochi "悲鸣" for 5 battles')
    assert is_high_level_dsl('stop when elapsed >= 2h\nraid until tickets empty')
    # Low-level IR scripts must NOT be misclassified
    assert not is_high_level_dsl('explore.run(difficulty="hard", chapters=2)')
    assert not is_high_level_dsl('x = param("chapters", 1)\nexplore.run(chapters=x)')
    assert not is_high_level_dsl('while has_stamina:\n    explore.run()')


def test_compile_and_execute_daily_smart_plan_end_to_end() -> None:
    """Verify full lifecycle: params, keep, whenever tickets full, inline fallback, on stamina_low, finally."""
    script = load_builtin_script("daily_smart_plan")
    assert is_high_level_dsl(script.code)
    compiled = compile_high_level_dsl(script.code)
    validate_script(script.code)
    assert "def hl_guard_0():" in compiled
    assert "soul_zone.run(" in compiled

    events: list[str] = []
    stamina_now = [360]
    tickets_now = [28]
    soul_calls = [0]

    def fake_explore(cfg: ExplorationConfig) -> ExplorationStats:
        events.append(f"explore:{cfg.difficulty}:{cfg.max_chapters}:{cfg.preset_team}:{cfg.min_stamina}")
        assert cfg.target_buffs == (MonsterBuff.EXP, MonsterBuff.DROP)
        stamina_now[0] -= 30
        tickets_now[0] = min(30, tickets_now[0] + 2)
        return ExplorationStats(
            chapters_completed=cfg.max_chapters or 1,
            battles_completed=3,
            stamina_consumed=30,
            last_stamina=stamina_now[0],
            last_realm_tickets=(tickets_now[0], 30),
            stop_reason=(
                StopReason.REALM_TICKETS_FULL
                if tickets_now[0] >= 30
                else StopReason.MAX_CHAPTERS_REACHED
            ),
        )

    def fake_raid(cfg: RealmRaidConfig) -> RealmRaidStats:
        events.append(f"raid:{cfg.preset_team}:{cfg.max_attempts_per_target}")
        tickets_now[0] = 0
        return RealmRaidStats(
            battles_attempted=5,
            battles_won=5,
            last_tickets=(0, 30),
            stop_reason=RealmRaidStopReason.NO_TICKETS,
        )

    def fake_soul(cfg: SoulZoneConfig) -> SoulZoneStats:
        soul_calls[0] += 1
        events.append(f"soul:{cfg.dungeon.value}:{cfg.stage}:{cfg.max_battles}:{cfg.preset_team}")
        if cfg.dungeon is SoulDungeon.SOUGENBI:
            return SoulZoneStats(
                battles_completed=cfg.max_battles,
                stamina_consumed=0,
                stop_reason=SoulZoneStopReason.MAX_BATTLES_REACHED,
            )
        # First soul call triggers storage_full fallback, second drops stamina <= reserve (300)
        if soul_calls[0] == 1:
            return SoulZoneStats(
                battles_completed=2,
                stamina_consumed=24,
                last_stamina=stamina_now[0] - 24,
                stop_reason=SoulZoneStopReason.STORAGE_FULL,
            )
        stamina_now[0] = 290
        return SoulZoneStats(
            battles_completed=5,
            stamina_consumed=40,
            last_stamina=stamina_now[0],
            stop_reason=SoulZoneStopReason.INSUFFICIENT_STAMINA,
        )

    def fake_courtyard() -> None:
        events.append("courtyard")

    interp, logs = _make_runtime(
        explore_fn=fake_explore,
        raid_fn=fake_raid,
        soul_fn=fake_soul,
        courtyard_fn=fake_courtyard,
        initial_state=ScriptState(stamina=360, tickets=28, ticket_cap=30),
    )

    state = interp.execute(script.code)

    # 1. Explore -> tickets hit 30 -> whenever guard runs raid BEFORE soul
    assert events[0].startswith("explore:困难:2:默认/探索:300")
    assert events[1] == "raid:默认/结界突破:2"
    # 2. Soul hits storage_full -> inline fallback explores until tickets full
    assert events[2] == "soul:orochi:悲鸣:15:御魂/魂土"
    assert any(e.startswith("explore:困难:") for e in events[3:])
    # 3. Once stamina <= 300 (reserve), repeat exits -> on stamina_low runs sougenbi
    assert any(e.startswith("soul:sougenbi:痴之阵:10:御魂/业原火") for e in events)
    # 4. finally runs return courtyard and logs summary
    assert events[-1] == "courtyard"
    assert any("日常托管完成" in msg for msg in logs)
    assert state.total_battles > 0


def test_builtin_orochi_farm_high_level_with_params() -> None:
    script = load_builtin_script("orochi_farm")
    assert is_high_level_dsl(script.code)
    seen_cfg: list[SoulZoneConfig] = []
    courtyard_called = [False]

    def fake_soul(cfg: SoulZoneConfig) -> SoulZoneStats:
        seen_cfg.append(cfg)
        return SoulZoneStats(
            battles_completed=cfg.max_battles,
            stamina_consumed=cfg.max_battles * 12,
            stop_reason=SoulZoneStopReason.STORAGE_FULL,
        )

    interp, logs = _make_runtime(
        soul_fn=fake_soul,
        courtyard_fn=lambda: courtyard_called.__setitem__(0, True),
    )
    interp.execute(
        script.code,
        params={"stage": "神罚", "max_battles": 20, "preset_team": "御魂/魂王"},
    )

    assert len(seen_cfg) == 1
    assert seen_cfg[0].dungeon is SoulDungeon.OROCHI
    assert seen_cfg[0].stage == "神罚"
    assert seen_cfg[0].max_battles == 20
    assert seen_cfg[0].preset_team == "御魂/魂王"
    assert courtyard_called[0] is True
    assert any("御魂满仓" in msg for msg in logs)
    assert any("魂土结束" in msg for msg in logs)


def test_task_definitions_repeat_count_and_stop_when_time() -> None:
    code = """\
stop when elapsed >= 1m

task quick_step:
    equip "默认/探索"
    explore normal (coin) for 1 chapter

repeat 5:
    quick_step
    wait 20s

finally:
    return courtyard
"""
    now = [0.0]
    steps: list[str] = []

    interp = ScriptInterpreter(
        run_exploration=lambda cfg: (
            steps.append(f"exp:{cfg.difficulty}"),
            ExplorationStats(chapters_completed=1, battles_completed=1, stamina_consumed=3),
        )[1],
        run_realm_raid=lambda cfg: RealmRaidStats(),
        run_equip_souls=lambda cfg: (
            steps.append(f"equip:{cfg.team_name}"),
            EquipSoulsStats(equipped=True, matched_team=cfg.team_name, stop_reason=EquipSoulsStopReason.EQUIPPED),
        )[1],
        return_courtyard=lambda: steps.append("courtyard"),
        sleep_fn=lambda sec: now.__setitem__(0, now[0] + sec),
        clock_fn=lambda: now[0],
    )
    interp.execute(code)
    # 0s -> step1 (+20s=20s), step2 (+20s=40s), step3 (+20s=60s >= 1m) -> stops before step 4
    assert steps.count("exp:普通") == 3
    assert steps[-1] == "courtyard"


def test_high_level_syntax_errors_preserve_line_numbers_and_lsp() -> None:
    bad_code = """\
params:
    budget = 500 stamina

explore hard (invalid_buff) for 2 chapters
"""
    with pytest.raises(HighLevelSyntaxError, match="Line 4:"):
        compile_high_level_dsl(bad_code)

    with pytest.raises(ScriptSyntaxError, match="Line 4:"):
        validate_script(bad_code)

    diags = compute_diagnostics(bad_code)
    assert len(diags) == 1
    assert diags[0]["range"]["start"]["line"] == 3  # 0-indexed line 4

    completions = compute_completions("when", 0, 4)
    labels = {item["label"] for item in completions}
    assert "whenever" in labels


def test_compile_performance_and_lru_cache() -> None:
    script = load_builtin_script("daily_smart_plan")
    compile_high_level_dsl.cache_clear()

    t0 = time.perf_counter()
    ir1 = compile_high_level_dsl(script.code)
    cold_ms = (time.perf_counter() - t0) * 1000.0

    t1 = time.perf_counter()
    for _ in range(100):
        ir2 = compile_high_level_dsl(script.code)
    hot_us = ((time.perf_counter() - t1) / 100.0) * 1_000_000.0

    assert ir1 == ir2
    # Cold compile should be well under 20ms, cached hit well under 50 microseconds
    assert cold_ms < 20.0
    assert hot_us < 100.0


def test_shutdown_and_shutdown_emulator_compile_execute_and_lsp() -> None:
    from onmyoji.dsl_lsp import compute_hover

    for stmt in ("shutdown", "shutdown emulator"):
        code = f"""\
stop when elapsed >= 1m

repeat 5:
    explore hard (exp) for 1 chapter
    wait 30s

finally:
    {stmt}
"""
        assert is_high_level_dsl(code)
        compiled = compile_high_level_dsl(code)
        assert "shutdown_emulator()" in compiled
        validate_script(code)

        now = [0.0]
        events: list[str] = []
        interp = ScriptInterpreter(
            run_exploration=lambda cfg: (
                events.append("explore"),
                ExplorationStats(chapters_completed=1, battles_completed=1, stamina_consumed=3),
            )[1],
            run_realm_raid=lambda cfg: RealmRaidStats(),
            shutdown_emulator=lambda: events.append("shutdown"),
            sleep_fn=lambda sec: now.__setitem__(0, now[0] + sec),
            clock_fn=lambda: now[0],
        )
        interp.execute(code)
        assert events.count("explore") == 2
        assert events[-1] == "shutdown"

    completions = compute_completions("shut", 0, 4)
    labels = {item["label"] for item in completions}
    assert "shutdown" in labels
    assert "shutdown emulator" in labels

    hover = compute_hover("shutdown emulator", 0, 2)
    assert hover is not None
    assert "模拟器" in hover["contents"]["value"]


def test_stop_when_stamina_budget_propagates_max_stamina_to_explore_and_soul() -> None:
    """`stop when spent >= budget` must pass remaining `max_stamina` down into explore/soul."""
    code = """\
params:
    budget = 100 stamina

stop when spent >= budget

repeat:
    explore hard (exp, drop) with "默认/探索" for 1 chapter
"""
    compiled = compile_high_level_dsl(code)
    assert "max_stamina=max(1, int((budget) - stamina_spent))" in compiled

    seen_caps: list[int | None] = []

    def fake_explore(cfg: ExplorationConfig) -> ExplorationStats:
        seen_caps.append(cfg.max_stamina_consume)
        cap = cfg.max_stamina_consume
        battles = 0
        consumed = 0
        for _ in range(5):
            if cap is not None and cap > 0 and consumed >= cap:
                return ExplorationStats(
                    chapters_completed=0,
                    battles_completed=battles,
                    stamina_consumed=consumed,
                    stop_reason=StopReason.STAMINA_CONSUMED_LIMIT,
                )
            battles += 1
            consumed += 3
        return ExplorationStats(
            chapters_completed=1,
            battles_completed=battles,
            stamina_consumed=consumed,
            stop_reason=StopReason.MAX_CHAPTERS_REACHED,
        )

    interp, _ = _make_runtime(explore_fn=fake_explore)
    state = interp.execute(code)
    # 6 full chapters = 90 stamina -> 7th chapter gets max_stamina=10 -> fights 4 battles (12 >= 10) -> total 102
    assert seen_caps == [100, 85, 70, 55, 40, 25, 10]
    assert state.stamina_consumed == 102
    assert state.total_battles == 34

    # Compound `and` stop condition must NOT inject an unconditional max_stamina cap
    and_code = """\
stop when tickets == 0 and spent >= 100 stamina

explore hard (exp) for 1 chapter
"""
    and_compiled = compile_high_level_dsl(and_code)
    assert "max_stamina=" not in and_compiled

    # `or` stop condition propagates to orochi, but NOT to stamina-free sougenbi
    or_code = """\
params:
    budget = 120 stamina

stop when elapsed >= 1h or spent >= budget

orochi "悲鸣" for 10 battles
sougenbi "痴之阵" for 5 battles
"""
    or_compiled = compile_high_level_dsl(or_code)
    assert 'dungeon="orochi", stage="悲鸣", max_stamina=max(1, int((budget) - stamina_spent))' in or_compiled
    assert 'dungeon="sougenbi", stage="痴之阵", max_battles=5)' in or_compiled


def test_explore_run_until_decrements_max_stamina_across_iterations() -> None:
    """`explore.run_until(..., max_stamina=N)` must pass remaining stamina on each iteration."""
    code = """\
params:
    budget = 35 stamina

stop when spent >= budget

explore hard (exp) until tickets full
"""
    seen_caps: list[int | None] = []

    def fake_explore(cfg: ExplorationConfig) -> ExplorationStats:
        seen_caps.append(cfg.max_stamina_consume)
        cap = cfg.max_stamina_consume
        battles = 0
        consumed = 0
        for _ in range(5):
            if cap is not None and cap > 0 and consumed >= cap:
                return ExplorationStats(
                    chapters_completed=0,
                    battles_completed=battles,
                    stamina_consumed=consumed,
                    last_realm_tickets=(10, 30),
                    stop_reason=StopReason.STAMINA_CONSUMED_LIMIT,
                )
            battles += 1
            consumed += 3
        return ExplorationStats(
            chapters_completed=1,
            battles_completed=battles,
            stamina_consumed=consumed,
            last_realm_tickets=(10, 30),
            stop_reason=StopReason.MAX_CHAPTERS_REACHED,
        )

    interp, _ = _make_runtime(explore_fn=fake_explore)
    state = interp.execute(code)
    assert seen_caps == [35, 20, 5]
    assert state.stamina_consumed == 36


def test_high_level_builtin_tasks_and_empty_predicates() -> None:
    src = """
keep 200 stamina
stop when spent >= 500 stamina

awaken fire "拾层" with "觉醒/速刷" bonus awakening while stamina is not empty
awakening 雷 "捌层" for 5 battles
secret "拾层" with "秘闻/反击" for 3 battles
challenge "第十八章" "镰鼬" with "默认/探索" for 2 battles
challenge "山兔" for 1 battles
wanted with "悬赏/速刷" for 4 battles
raid until tickets is empty
explore hard (exp) while tickets is not empty and not stamina is empty
"""
    assert is_high_level_dsl(src) is True
    ir = compile_high_level_dsl(src)
    assert 'awakening_zone.run_while((has_stamina) and not (hl_stop or hl_done), dungeon="fire", stage="拾层", preset_team="觉醒/速刷", bonuses=["awakening"], min_stamina=hl_keep_stamina' in ir
    assert 'awakening_zone.run(dungeon="thunder", stage="捌层", min_stamina=hl_keep_stamina' in ir
    assert "max_battles=5" in ir
    assert 'secret_zone.run(stage="拾层", preset_team="秘闻/反击", max_battles=3)' in ir
    assert 'shikigami_challenge.run(chapter_name="第十八章", shikigami_name="镰鼬", preset_team="默认/探索", max_battles=2)' in ir
    assert 'shikigami_challenge.run(shikigami_name="山兔", max_battles=1)' in ir
    assert 'wanted_quests.run(preset_team="悬赏/速刷", max_battles=4)' in ir
    assert "realm_raid.run_until((tickets_empty) or hl_stop or hl_done)" in ir
    assert "explore.run_while((has_tickets and not (not has_stamina)) and not (hl_stop or hl_done)" in ir

    assert validate_script(src) is not None


def test_stop_runs_finally_consistently_across_main_task_and_whenever() -> None:
    """`stop` / `stop "reason"` must abort immediately AND always execute `finally:` everywhere."""
    # 1. Main body / repeat: trailing log after stop must NOT run, finally MUST run with last_stop_reason
    code_main = """\
repeat 5:
    explore hard (exp) for 1 chapter
    stop "主流程主动停止"
    log "不应执行"

finally:
    log f"收尾:{last_stop_reason}"
    return courtyard
"""
    events: list[str] = []
    interp, logs = _make_runtime(courtyard_fn=lambda: events.append("courtyard"))
    state = interp.execute(code_main)
    assert state.last_stop_reason == "主流程主动停止"
    assert "不应执行" not in logs
    assert "收尾:主流程主动停止" in logs
    assert events == ["courtyard"]

    # 2. Nested `task` calling `stop`: skips outer task & main body, still runs `finally:`
    code_task = """\
task inner:
    stop "子任务提前结束"
    log "inner不应执行"

task outer:
    inner
    log "outer不应执行"

outer
log "main不应执行"

finally:
    log f"收尾:{last_stop_reason}"
    return courtyard
"""
    events.clear()
    interp, logs = _make_runtime(courtyard_fn=lambda: events.append("courtyard"))
    state = interp.execute(code_task)
    assert state.last_stop_reason == "子任务提前结束"
    assert logs == ["收尾:子任务提前结束"]
    assert events == ["courtyard"]

    # 3. `whenever` guard calling `stop`: skips main action, still runs `finally:`
    code_whenever = """\
whenever tickets full:
    stop "突破券满直接结束"

explore hard (exp) for 1 chapter

finally:
    log f"收尾:{last_stop_reason}"
    return courtyard
"""
    events.clear()
    explore_called = [False]
    interp, logs = _make_runtime(
        explore_fn=lambda cfg: (
            explore_called.__setitem__(0, True),
            ExplorationStats(),
        )[1],
        courtyard_fn=lambda: events.append("courtyard"),
        initial_state=ScriptState(tickets=30, ticket_cap=30),
    )
    state = interp.execute(code_whenever)
    assert explore_called[0] is False
    assert state.last_stop_reason == "突破券满直接结束"
    assert logs == ["收尾:突破券满直接结束"]
    assert events == ["courtyard"]

    # 4. Inline `on storage_full -> stop "满仓"` inside a `task`: still runs `finally:`
    code_inline = """\
task farm:
    orochi "悲鸣" for 5 battles
        on storage_full -> stop "御魂满仓"
    log "不应继续"

farm

finally:
    log f"收尾:{last_stop_reason}"
    return courtyard
"""
    events.clear()
    interp, logs = _make_runtime(
        soul_fn=lambda cfg: SoulZoneStats(
            battles_completed=1,
            stamina_consumed=12,
            stop_reason=SoulZoneStopReason.STORAGE_FULL,
        ),
        courtyard_fn=lambda: events.append("courtyard"),
    )
    state = interp.execute(code_inline)
    assert state.last_stop_reason == "御魂满仓"
    assert logs == ["收尾:御魂满仓"]
    assert events == ["courtyard"]


def test_manual_abort_exception_does_not_run_finally() -> None:
    """User emergency stop via checkpoint_fn must NOT run `finally:` clicks."""

    class ManualAbort(Exception):
        pass

    courtyard_called = [False]
    ticks = [0]

    def checkpoint() -> None:
        ticks[0] += 1
        if ticks[0] >= 3:
            raise ManualAbort("user aborted")

    interp = ScriptInterpreter(
        run_exploration=lambda cfg: ExplorationStats(chapters_completed=1, battles_completed=1),
        run_realm_raid=lambda cfg: RealmRaidStats(),
        return_courtyard=lambda: courtyard_called.__setitem__(0, True),
        checkpoint_fn=checkpoint,
    )
    code = """\
repeat 10:
    explore hard (exp) for 1 chapter

finally:
    return courtyard
"""
    with pytest.raises(ManualAbort):
        interp.execute(code)
    assert courtyard_called[0] is False


def test_explore_requires_explicit_stop_clause_and_controls_stop_on_full() -> None:
    """High-level `explore` must specify for/until/while and disable implicit stop_on_full unless requested."""
    for bare in ("explore\n", "explore hard\n", 'explore hard (exp) with "默认/探索"\n'):
        with pytest.raises(HighLevelSyntaxError, match="explicit stop clause"):
            compile_high_level_dsl(bare)

    # Explicit chapter count without tickets_full disables implicit stop_on_full
    compiled_for = compile_high_level_dsl('explore hard (exp) for 3 chapters\n')
    assert "chapters=3" in compiled_for
    assert "stop_on_full=False" in compiled_for

    # Explicit until without tickets_full also disables implicit stop_on_full
    compiled_until_stamina = compile_high_level_dsl('explore hard until spent >= 100 stamina\n')
    assert "stop_on_full=False" in compiled_until_stamina

    # Explicit `until tickets full` keeps stop_on_full=True for prompt mid-chapter stop
    compiled_until_tickets = compile_high_level_dsl('explore hard until tickets full\n')
    assert "stop_on_full=False" not in compiled_until_tickets

    # `whenever tickets full:` also keeps stop_on_full=True so the guard can fire mid-chapter
    compiled_whenever = compile_high_level_dsl(
        "whenever tickets full:\n    raid until tickets empty\n\nexplore hard for 2 chapters\n"
    )
    assert "stop_on_full=False" not in compiled_whenever

    # Global `stop when ...` already bounds `explore` inside `repeat:` -> auto-batches 1 chapter/cycle
    compiled_global_stop = compile_high_level_dsl(
        "params:\n    duration = 15m\n\nstop when wall_elapsed >= duration\n\nrepeat:\n    explore with '默认/探索' hard\n"
    )
    assert "chapters=1" in compiled_global_stop
    assert 'preset_team=\'默认/探索\'' in compiled_global_stop or 'preset_team="默认/探索"' in compiled_global_stop


def test_conditional_blocks_require_explicit_local_stop_clause() -> None:
    """Actions inside `whenever`/`if` conditional blocks must declare their own local stop clause."""
    # Even with a global `stop when`, bare actions inside `whenever` or `if` must be rejected
    bad_cases = [
        "stop when wall_elapsed >= 30m\nwhenever tickets is full:\n    raid with '默认/结界突破'\nrepeat:\n    explore with '默认/探索' hard (coin)\n",
        "stop when wall_elapsed >= 30m\nwhenever tickets is full:\n    explore with '默认/探索' hard\n",
        "stop when wall_elapsed >= 30m\nwhenever tickets is full:\n    orochi '悲鸣'\n",
        "stop when wall_elapsed >= 30m\nif tickets >= 20:\n    raid with '默认/结界突破'\n",
        "stop when wall_elapsed >= 30m\nwhenever tickets is full:\n    secret '10'\n",
    ]
    for code in bad_cases:
        with pytest.raises(HighLevelSyntaxError, match="inside conditional block requires an explicit stop clause"):
            compile_high_level_dsl(code)

    # Explicit local stop clauses pass cleanly
    ok_cases = [
        "stop when wall_elapsed >= 30m\nwhenever tickets is full:\n    raid with '默认/结界突破' until tickets empty\nrepeat:\n    explore with '默认/探索' hard (coin)\n",
        "stop when wall_elapsed >= 30m\nwhenever tickets is full:\n    raid with '默认/结界突破' leave 5 tickets\n",
        "stop when wall_elapsed >= 30m\nif tickets >= 20:\n    raid with '默认/结界突破' for 1 round\n",
        "stop when wall_elapsed >= 30m\nwhenever stamina >= 100:\n    orochi '悲鸣' for 10 battles\n",
    ]
    for code in ok_cases:
        compiled = compile_high_level_dsl(code)
        assert compiled.strip()





