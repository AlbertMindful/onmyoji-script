"""Tests for purely local Chinese natural-language to `.oas` translator."""

from onmyoji.dsl import validate_script
from onmyoji.dsl_nl_translator import translate_natural_language


def test_complete_colloquial_explore_raid_sentence():
    text = (
        "帮我循环刷困难探索2章，用默认/探索队，"
        "突破券满了就切默认/突破把券清完，"
        "最多跑两小时或者花掉一千五体力就停，"
        "体力至少留300，完事回庭院关模拟器"
    )
    res = translate_natural_language(text)
    assert res["ok"] is True
    assert res["ready"] is True
    assert res["code_valid"] is True
    assert res["suggested_name"] == "困难探索+结界突破"
    assert not any(q["severity"] == "required" for q in res["questions"])
    assert "2小时" in res["code"]
    assert "1500体力" in res["code"]
    assert "至少留 300体力" in res["code"]
    assert "回庭院" in res["code"]
    assert "关模拟器" in res["code"]
    validate_script(res["code"])


def test_missing_explore_stop_asks_required_question_and_resolves():
    text = "一直刷困难探索，满券就清突破，最多挂两小时，完事回庭院"
    res1 = translate_natural_language(text)
    assert res1["ok"] is True
    assert res1["ready"] is False
    req = [q for q in res1["questions"] if q["severity"] == "required"]
    assert len(req) == 1
    assert req[0]["id"] == "explore_0_stop"
    assert "探索" in req[0]["highlight"]

    res2 = translate_natural_language(text, answers={"explore_0_stop": "2_chapters"})
    assert res2["ok"] is True
    assert res2["ready"] is True
    assert res2["code_valid"] is True
    assert "2章" in res2["code"]
    validate_script(res2["code"])


def test_spoken_clock_time_and_negation_buffs():
    text = "一直刷困难探索1章，别打金币怪，到晚上11点半停，别关模拟器，完事回庭院"
    res = translate_natural_language(text)
    assert res["ok"] is True
    assert res["ready"] is True
    assert "23:30" in res["code"]
    assert "经验怪" in res["code"]
    assert "掉落怪" in res["code"]
    assert "金币怪" not in res["code"]
    assert "关模拟器" not in res["code"]
    assert "回庭院" in res["code"]
    validate_script(res["code"])


def test_bare_soul_zone_asks_stage_and_supports_en_output():
    text = "先用常用/魂土开御魂加成刷20把御魂，只跑一次，刷完回庭院"
    res = translate_natural_language(text, answers={"soul_0_stage": "orochi_神罚"}, output_style="en")
    assert res["ok"] is True
    assert res["ready"] is True
    assert res["code_valid"] is True
    assert 'orochi "神罚"' in res["code"]
    assert 'with "常用/魂土"' in res["code"]
    assert "bonus soul" in res["code"]
    assert "for 20 battles" in res["code"]
    validate_script(res["code"])


def test_unrecognized_fragment_is_highlighted_not_silently_dropped():
    text = "刷20把魂土，顺便帮我抽十张蓝票，刷完回庭院"
    res = translate_natural_language(text)
    assert res["ok"] is True
    assert any("蓝票" in frag for frag in res["unrecognized"])
    assert any("蓝票" in q["highlight"] for q in res["questions"])
