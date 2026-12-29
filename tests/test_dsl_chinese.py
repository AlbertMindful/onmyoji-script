"""Tests for the zero-barrier Chinese natural-language `.oas` DSL."""

from __future__ import annotations

import pytest

from onmyoji.dsl import (
    CHINESE_SCRIPT_TEMPLATE,
    ScriptInterpreter,
    ScriptSyntaxError,
    get_completions,
    validate_script,
)
from onmyoji.dsl_chinese import is_chinese_dsl, transpile_chinese_dsl
from onmyoji.dsl_frontend import compile_high_level_dsl, is_high_level_dsl
from onmyoji.tasks.exploration import ExplorationConfig, ExplorationStats
from onmyoji.tasks.realm_raid import RealmRaidConfig, RealmRaidStats


def test_chinese_template_validates_and_compiles() -> None:
    assert is_chinese_dsl(CHINESE_SCRIPT_TEMPLATE)
    assert is_high_level_dsl(CHINESE_SCRIPT_TEMPLATE)
    validate_script(CHINESE_SCRIPT_TEMPLATE)
    compiled = compile_high_level_dsl(CHINESE_SCRIPT_TEMPLATE)
    assert "explore.run(" in compiled
    assert "realm_raid.run_until(" in compiled
    assert "soul_zone.run(" in compiled
    assert "return_courtyard()" in compiled
    assert "shutdown_emulator()" in compiled


def test_minimal_five_line_chinese_script_executes() -> None:
    code = """\
最多跑 30分钟

循环：
    用 默认/探索 刷 1章 困难探索

结束后回庭院，关模拟器
"""
    validate_script(code)
    transpiled = transpile_chinese_dsl(code)
    assert "stop when elapsed >= 30m" in transpiled
    assert 'explore hard with "默认/探索" for 1 chapters' in transpiled
    assert "finally:" in transpiled
    assert "return courtyard" in transpiled
    assert "shutdown" in transpiled

    events: list[str] = []
    calls = [0]

    def fake_explore(cfg: ExplorationConfig) -> ExplorationStats:
        calls[0] += 1
        events.append(f"explore:{cfg.preset_team}:{cfg.max_chapters}:{cfg.stop_on_realm_tickets_full}")
        return ExplorationStats(chapters_completed=1, battles_completed=3, stamina_consumed=9)

    interp = ScriptInterpreter(
        run_exploration=fake_explore,
        run_realm_raid=lambda cfg: RealmRaidStats(),
        return_courtyard=lambda: events.append("courtyard"),
        shutdown_emulator=lambda: events.append("shutdown"),
        clock_fn=lambda: 2000.0 if calls[0] >= 1 else 0.0,
    )
    interp.execute(code)
    assert events == ["explore:默认/探索:1:False", "courtyard", "shutdown"]


def test_flexible_chinese_word_order_and_inline_triggers() -> None:
    code = """\
至少留 300体力，标准节奏
突破券满了就用 默认/结界突破 清完结界突破
体力不足就用 御魂/业原火 刷 10场 业原火 痴之阵

循环：
    刷 2章 困难探索 用 "默认/探索" 开 经验100 金币100 只打 经验和掉落
    用 御魂/魂土 刷 5场 魂土
"""
    validate_script(code)
    transpiled = transpile_chinese_dsl(code)
    assert "keep 300 stamina" in transpiled
    assert "schedule medium" in transpiled
    assert "whenever tickets full:" in transpiled
    assert 'raid with "默认/结界突破" until tickets empty' in transpiled
    assert "on stamina_low:" in transpiled
    assert 'sougenbi "痴之阵" with "御魂/业原火" for 10 battles' in transpiled
    assert 'explore hard (exp, drop) with "默认/探索" bonus (exp100, coin100) for 2 chapters' in transpiled
    assert 'orochi "悲鸣" with "御魂/魂土" for 5 battles' in transpiled


def test_chinese_explore_requires_explicit_stop_with_friendly_error() -> None:
    bad_code = """\
循环：
    用 默认/探索 刷 困难探索
"""
    with pytest.raises(ScriptSyntaxError, match="第 2 行.*探索"):
        validate_script(bad_code)


def test_chinese_completions_return_natural_phrases() -> None:
    code = "最多"
    _, items = get_completions(code, 0, len(code), explicit=True)
    labels = [it.label for it in items]
    assert any("最多跑" in lbl for lbl in labels)
    assert any("最多花" in lbl for lbl in labels)

    code2 = "刷"
    _, items2 = get_completions(code2, 0, len(code2), explicit=True)
    labels2 = [it.label for it in items2]
    assert any("困难探索" in lbl for lbl in labels2)
