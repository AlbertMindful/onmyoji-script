"""Tests for purely local Chinese natural-language to `.oas` translator."""

from onmyoji.dsl import validate_script
from onmyoji.dsl_nl_translator import translate_natural_language


def test_complete_colloquial_explore_raid_sentence():
    text = (
        "循环刷困难探索2章，用默认/探索队，"
        "突破券满了切默认/突破清完，"
        "最多2小时或消耗1500体力，"
        "保留300体力，结束后回庭院关模拟器"
    )
    res = translate_natural_language(text)
    assert res["ok"] is True
    assert res["ready"] is True
    assert res["code_valid"] is True
    assert res["output_style"] == "en"
    assert res["suggested_name"] == "困难探索+结界突破"
    assert not any(q["severity"] == "required" for q in res["questions"])
    assert "elapsed >= 2h" in res["code"]
    assert "spent >= 1500 stamina" in res["code"]
    assert "keep 300 stamina" in res["code"]
    assert "return courtyard" in res["code"]
    assert "shutdown" in res["code"]
    validate_script(res["code"])


def test_missing_explore_stop_asks_required_question_and_resolves():
    text = "刷困难探索，结束后回庭院"
    res1 = translate_natural_language(text)
    assert res1["ok"] is True
    assert res1["ready"] is False
    req = [q for q in res1["questions"] if q["severity"] == "required"]
    assert len(req) == 1
    assert req[0]["id"] == "explore_0_stop"
    assert "探索" in req[0]["highlight"]
    assert req[0]["suggestion"] == {"value": "2_chapters", "label": "每次刷 2 章"}

    res2 = translate_natural_language(text, answers={"explore_0_stop": req[0]["suggestion"]["value"]})
    assert res2["ok"] is True
    assert res2["ready"] is True
    assert res2["code_valid"] is True
    assert "for 2 chapters" in res2["code"]
    validate_script(res2["code"])


def test_spoken_clock_time_and_negation_buffs():
    text = "循环刷困难探索1章，别打金币怪，到晚上11点半停，别关模拟器，结束后回庭院"
    res = translate_natural_language(text)
    assert res["ok"] is True
    assert res["ready"] is True
    assert "23:30" in res["code"]
    assert "(exp, drop)" in res["code"]
    assert "coin" not in res["code"]
    assert "shutdown" not in res["code"]
    assert "return courtyard" in res["code"]
    validate_script(res["code"])


def test_bare_soul_zone_asks_stage_and_provides_single_suggestion():
    text = "用常用/魂土开御魂加成刷20场御魂，仅执行1轮，结束后回庭院"
    res1 = translate_natural_language(text)
    soul_qs = [q for q in res1["questions"] if q["id"] == "soul_0_stage"]
    assert len(soul_qs) == 1
    assert soul_qs[0]["suggestion"]["value"] == "orochi_悲鸣"

    res = translate_natural_language(text, answers={"soul_0_stage": "orochi_神罚"})
    assert res["ok"] is True
    assert res["ready"] is True
    assert res["code_valid"] is True
    assert 'orochi "神罚"' in res["code"]
    assert 'with "常用/魂土"' in res["code"]
    assert "bonus soul" in res["code"]
    assert "for 20 battles" in res["code"]
    validate_script(res["code"])


def test_unrecognized_fragment_is_highlighted_not_silently_dropped():
    text = "刷20场魂土，顺便抽十张蓝票，结束后回庭院"
    res = translate_natural_language(text)
    assert res["ok"] is True
    assert any("蓝票" in frag for frag in res["unrecognized"])
    unrec_qs = [q for q in res["questions"] if "蓝票" in q["highlight"]]
    assert len(unrec_qs) == 1
    assert unrec_qs[0]["severity"] == "required"
    assert unrec_qs[0]["suggestion"]["value"] == "keep_note"
    assert res["ready"] is False
    res_kept = translate_natural_language(text, answers={unrec_qs[0]["id"]: "keep_note"})
    assert res_kept["ready"] is True
    assert "# 未自动执行的要求:" in res_kept["code"]


def test_concise_duration_explore_infers_loop_and_asks_anti_detection_time():
    res = translate_natural_language("刷两个小时困28")
    assert res["ok"] is True
    assert res["ready"] is True
    assert res["code_valid"] is True
    # Should NOT ask for explore count or loop mode when duration bounds it
    q_ids = [q["id"] for q in res["questions"]]
    assert "explore_0_stop" not in q_ids
    assert "execution_mode" not in q_ids
    assert q_ids == ["duration_mode"]
    q = res["questions"][0]
    assert "防封控" in q["title"]
    assert "墙上时间" not in q["title"] and "实际时间" not in q["title"]
    assert "elapsed >= 2h" in res["code"]
    assert "repeat:" in res["code"]
    assert "explore hard for 1 chapters" in res["code"]
    validate_script(res["code"])

    res_wall = translate_natural_language("刷两个小时困28", answers={"duration_mode": "wall"})
    assert "wall_elapsed >= 2h" in res_wall["code"]
    validate_script(res_wall["code"])

    res_net = translate_natural_language("刷两个小时困28，净时长")
    assert res_net["questions"] == []
    assert "elapsed >= 2h" in res_net["code"]
    assert "wall_elapsed" not in res_net["code"]
    validate_script(res_net["code"])

    res_explicit_wall = translate_natural_language("刷两个小时困28，含防封控")
    assert res_explicit_wall["questions"] == []
    assert "wall_elapsed >= 2h" in res_explicit_wall["code"]
    validate_script(res_explicit_wall["code"])


def test_repeat_count_colloquial_shortcuts_and_resource_stops():
    res1 = translate_natural_language("重复3轮，挖土15场")
    assert res1["ok"] is True
    assert res1["ready"] is True
    assert res1["questions"] == []
    assert "repeat 3:" in res1["code"]
    assert 'orochi "悲鸣" for 15 battles' in res1["code"]
    validate_script(res1["code"])

    res2 = translate_natural_language("循环刷魂12，打够50场，紫蛇皮满停")
    assert res2["ok"] is True
    assert res2["ready"] is True
    assert res2["questions"] == []
    assert "battles >= 50" in res2["code"]
    assert "orochi_scales >= orochi_scales_cap" in res2["code"]
    assert 'orochi "神罚"' in res2["code"]
    validate_script(res2["code"])

    res3 = translate_natural_language("刷秘闻第10层")
    assert res3["ok"] is True
    assert res3["ready"] is True
    assert 'secret "第10层"' in res3["code"]
    validate_script(res3["code"])


def test_polite_fuzzy_guess_for_colloquial_unrecognized_fragment():
    res1 = translate_natural_language("刷20场魂土，打完下线睡觉")
    assert res1["ok"] is True
    assert len(res1["questions"]) == 1
    q = res1["questions"][0]
    assert "是指「结束后关闭模拟器」吗" in q["title"]
    assert q["suggestion"]["value"] == "shutdown"

    res2 = translate_natural_language("刷20场魂土，打完下线睡觉", answers={q["id"]: "shutdown"})
    assert "shutdown" in res2["code"]
    validate_script(res2["code"])
def test_space_delimited_telegraphic_shorthands():
    cases = [
        ("困28 2h", ["elapsed >= 2h", "explore hard for 1 chapters"]),
        ("2h困28", ["elapsed >= 2h", "explore hard for 1 chapters"]),
        ("魂土 20次 完事回庭院", ['orochi "悲鸣" for 20 battles', "return courtyard"]),
        ("困28 满券清突 2小时 关模拟器", ["elapsed >= 2h", "whenever tickets full:", "raid until tickets empty", "shutdown"]),
        ("挖土1000体 留300体", ["spent >= 1000 stamina", "keep 300 stamina", 'orochi "悲鸣"']),
        ("困28 只打经验 23:30停", ["after 23:30", "explore hard (exp) for 1 chapters"]),
        ("困28 2h 留500体 回庭院 关模拟器", ["elapsed >= 2h", "keep 500 stamina", "return courtyard", "shutdown"]),
        ("困28 1h 保守", ["elapsed >= 1h", "schedule light", "explore hard for 1 chapters"]),
        ("清突", ["raid until tickets empty"]),
    ]
    for text, expected_parts in cases:
        res = translate_natural_language(text)
        assert res["ok"] is True, text
        assert res["code_valid"] is True, text
        assert res["unrecognized"] == [], (text, res["unrecognized"])
        for part in expected_parts:
            assert part in res["code"], (text, part, res["code"])
        validate_script(res["code"])
def test_natural_hierarchy_team_phrases_bind_without_duplicate_action():
    cases = [
        ("刷两小时探索，用默认里的探索阵容", 'explore hard with "默认/探索" for 1 chapters'),
        ("刷十小时困28，阵容用默认分组里中的探索", 'explore hard with "默认/探索" for 1 chapters'),
        ("刷20场魂土，阵容选常用里的魂土", 'orochi "悲鸣" with "常用/魂土" for 20 battles'),
        ("刷两小时探索，用默认分组里面的探索队", 'explore hard with "默认/探索" for 1 chapters'),
        ("刷20场魂土，用常用中的魂土阵容", 'orochi "悲鸣" with "常用/魂土" for 20 battles'),
        ("刷20场魂土，用魂土队", 'orochi "悲鸣" with "魂土" for 20 battles'),
        ("困28 2h 用默认里的探索", 'explore hard with "默认/探索" for 1 chapters'),
        ("刷两小时探索，用默认下的探索阵容，结束后回庭院", 'explore hard with "默认/探索" for 1 chapters'),
    ]
    for text, expected_line in cases:
        res = translate_natural_language(text)
        assert res["ok"] is True, text
        assert res["code_valid"] is True, text
        assert expected_line in res["code"], (text, res["code"])
        assert res["code"].count("explore ") <= 1, (text, res["code"])
        validate_script(res["code"])
def test_no_intent_returns_playful_prompt():
    from onmyoji.dsl_nl_translator import _NO_INTENT_PROMPTS

    seen = set()
    for _ in range(24):
        res = translate_natural_language("今天天气真不错")
        assert res["ok"] is False
        assert res["ready"] is False
        assert res["questions"] == []
        assert res["validation_error"] in _NO_INTENT_PROMPTS
        seen.add(res["validation_error"])
    assert len(seen) >= 2
def test_discourse_self_correction_overrides_and_retractions():
    # Team replacement & cancellation
    r1 = translate_natural_language("刷两小时困28，用默认/探索队，算了不用它了，还是换成常用/快刷队")
    assert r1["ok"] is True and r1["unrecognized"] == []
    assert 'with "常用/快刷"' in r1["code"]
    assert "默认/探索" not in r1["code"]
    validate_script(r1["code"])

    r2 = translate_natural_language("刷两小时困28，用默认/探索队，算了不用这个阵容了")
    assert r2["ok"] is True and r2["unrecognized"] == []
    assert "with " not in r2["code"]
    validate_script(r2["code"])

    r3 = translate_natural_language("刷两小时探索，阵容用默认里的探索，不对，换成常用里的狗粮阵容")
    assert r3["ok"] is True and r3["unrecognized"] == []
    assert 'with "常用/狗粮"' in r3["code"]
    validate_script(r3["code"])

    # Dungeon & soul stage refinement / override (preserving battle count)
    r4 = translate_natural_language("刷20场魂土，不对，换成神罚")
    assert r4["ok"] is True and r4["unrecognized"] == [] and r4["questions"] == []
    assert 'orochi "神罚" for 20 battles' in r4["code"]
    validate_script(r4["code"])

    r5 = translate_natural_language("刷两小时御魂，神罚")
    assert r5["ok"] is True and r5["unrecognized"] == []
    assert 'orochi "神罚"' in r5["code"]
    assert not any(q["id"].startswith("soul_") for q in r5["questions"])
    validate_script(r5["code"])

    r6 = translate_natural_language("刷20场御魂，不是魂土，是日轮")
    assert r6["ok"] is True and r6["unrecognized"] == [] and r6["questions"] == []
    assert 'himiko "参层" for 20 battles' in r6["code"]
    validate_script(r6["code"])

    # Duration, count, bonus, keep_stamina, schedule overrides & cancellations
    r7 = translate_natural_language("刷两小时困28，算了改成3小时")
    assert "elapsed >= 3h" in r7["code"] and "2h" not in r7["code"]
    validate_script(r7["code"])

    r8 = translate_natural_language("刷两小时困28，算了不限时长了")
    assert "elapsed" not in r8["code"]
    assert any(q["id"] == "explore_0_stop" for q in r8["questions"])

    r9 = translate_natural_language("刷20场魂土，不对改成50场")
    assert 'orochi "悲鸣" for 50 battles' in r9["code"]
    validate_script(r9["code"])

    r10 = translate_natural_language("刷20场魂土开御魂加成，算了不开加成了")
    assert "bonus" not in r10["code"]
    validate_script(r10["code"])

    r11 = translate_natural_language("刷两小时困28，留500体力，算了改成留300体力")
    assert "keep 300 stamina" in r11["code"] and "500" not in r11["code"]
    validate_script(r11["code"])

    r12 = translate_natural_language("刷两小时困28，留500体力，算了不留体力了")
    assert "keep " not in r12["code"]
    validate_script(r12["code"])

    r13 = translate_natural_language("刷两小时困28，保守节奏，算了改成高强")
    assert "schedule heavy" in r13["code"]
    validate_script(r13["code"])

    # Finally cancellation, targeted task cancellation, single-step undo, total abort
    r14 = translate_natural_language("刷两小时困28，结束后回庭院关模拟器，算了不关模拟器了")
    assert "return courtyard" in r14["code"] and "shutdown" not in r14["code"]
    validate_script(r14["code"])

    r15 = translate_natural_language("刷两小时困28，结束后关模拟器，算了没事了")
    assert "shutdown" not in r15["code"] and "explore hard" in r15["code"]
    validate_script(r15["code"])

    r16 = translate_natural_language("困28 2h，满券清突破，算了不用了")
    assert "whenever" not in r16["code"] and "raid" not in r16["code"] and "explore hard" in r16["code"]
    validate_script(r16["code"])

    r17 = translate_natural_language("先刷20场魂土，再清突破，算了突破不要了")
    assert "raid" not in r17["code"] and 'orochi "悲鸣" for 20 battles' in r17["code"]
    validate_script(r17["code"])

    r18 = translate_natural_language("刷两小时困28，算了没事了")
    assert r18["ok"] is False and r18["code"] == ""

    r19 = translate_natural_language("刷两小时困28，满券清突破，算了全不要了")
    assert r19["ok"] is False and r19["code"] == ""

    # Multi-step chained self-correction + bare count supplement
    r20 = translate_natural_language("刷困难探索，3章")
    assert r20["ok"] is True and r20["ready"] is True and "explore hard for 3 chapters" in r20["code"]
    validate_script(r20["code"])

    r21 = translate_natural_language("刷10场魂十，不对改成魂土，算了还是打神罚，不对改成30场")
    assert r21["ok"] is True and r21["questions"] == []
    assert 'orochi "神罚" for 30 battles' in r21["code"]
    validate_script(r21["code"])


def test_inline_residual_text_never_silently_dropped():
    """Glued-on unparsed requirements inside matched clauses must trigger required popups."""
    glued_cases = [
        ("刷20场魂土如果翻车就停", "如果翻车就停"),
        ("刷两小时困28遇到宝箱就点", "遇到宝箱就点"),
        ("刷20场神罚记得帮我截个图", "记得帮我截个图"),
        ("刷20场魂土顺便把蓝票抽了", "顺便把蓝票抽了"),
        ("结束后回庭院顺便领一下邮件", "顺便领一下邮件"),
        ("刷困28，满券就清突破顺便领个奖励", "顺便领个奖励"),
        ("刷困28，挂2小时或者遇到宝箱就停", "遇到宝箱就停"),
        ("刷困28，留500体力记得帮我截个图", "记得帮我截个图"),
        ("刷困28直到满券顺便领奖励", "顺便领奖励"),
    ]
    for text, expected_residual in glued_cases:
        res = translate_natural_language(text)
        assert res["ok"] is True, f"Failed to parse main intent for: {text}"
        assert res["ready"] is False, f"Must block ready until residual confirmed: {text}"
        assert expected_residual in res["unrecognized"], f"Expected {expected_residual!r} in {res['unrecognized']!r}"
        req_qs = [q for q in res["questions"] if q["id"].startswith("unrecognized_") and q["severity"] == "required"]
        assert req_qs, f"Expected required popup for residual in: {text}"
        # Confirming 'Yes' on all popups keeps residual as a comment and unblocks ready
        ans = {q["id"]: q["options"][0]["value"] for q in res["questions"]}
        confirmed = translate_natural_language(text, answers=ans)
        assert confirmed["ready"] is True
        assert f"# 未自动执行的要求: {expected_residual}" in confirmed["code"]
        validate_script(confirmed["code"])


def test_inline_residual_zero_false_positives_on_clean_phrases():
    """Normal colloquial and shorthand phrases must not trigger spurious residual popups."""
    clean_cases = [
        "业原火痴30把",
        "业原火贪20把",
        "火觉醒10层 20把",
        "困28 只打经验 23:30停",
        "困28 2h 留500体 回庭院 关模拟器",
        "用默认里的探索阵容，刷两小时困28",
        "阵容用默认分组里中的探索，刷十小时困28",
        "刷20场魂土，开御魂加成，结束后回庭院关模拟器",
        "把结界突破券全清完，留5张券，每个目标最多打3次",
        '打秘闻"第10层"，然后做悬赏封印',
        "刷20场魂土，算了不用魂土了，换成神罚",
    ]
    for text in clean_cases:
        res = translate_natural_language(text)
        assert res["ok"] is True, f"Should parse cleanly: {text}"
        assert res["unrecognized"] == [], f"Unexpected residual {res['unrecognized']!r} for: {text}"
        validate_script(res["code"])

    # Also verify standalone raid modifiers actually bound onto the raid action
    r_raid = translate_natural_language("把结界突破券全清完，留5张券，每个目标最多打3次")
    assert "leave 5" in r_raid["code"] and "attempts 3" in r_raid["code"]


def test_secret_wanted_challenge_until_promoted_and_stamina_empty_not_tickets():
    """secret/wanted/challenge do not support inline until/while; NL translator promotes them to stop when."""
    cases = [
        ("刷秘闻直到满券", "stop when tickets full", "secret"),
        ("刷悬赏直到体力用完", "stop when stamina is empty", "wanted"),
        ('刷式神挑战"童女"直到紫蛇皮满', "stop when orochi_scales >= orochi_scales_cap", 'challenge "童女"'),
        ("刷秘闻直到紫蛇皮满", "stop when orochi_scales >= orochi_scales_cap", "secret"),
    ]
    for text, expected_stop, expected_cmd in cases:
        res = translate_natural_language(text)
        assert res["ok"] is True, f"Failed: {text}"
        assert expected_stop in res["code"], f"Expected {expected_stop!r} in:\n{res['code']}"
        assert expected_cmd in res["code"]
        assert "until " not in res["code"]
        validate_script(res["code"])


