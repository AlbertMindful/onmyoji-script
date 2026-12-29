"""Ambiguity detection, mandatory confirmation popups, and answer application."""

from __future__ import annotations

import re
from typing import Any, Optional

from onmyoji.dsl_nl.models import (
    ActionIntent,
    ParsedIntent,
)

def _guess_unrecognized_intent(frag: str) -> Optional[tuple[str, str]]:
    """Offer a polite, concrete intent guess for colloquial/unclear fragments."""
    s = frag.strip()
    if not s:
        return None
    if re.search(r"(?:下线|睡觉|关游戏|关电脑|退游戏|退出|收工|撤了|关掉)", s):
        return ("shutdown", "结束后关闭模拟器")
    if re.search(r"(?:回主页|回大厅|回主界面|回去|歇会|停在庭院)", s):
        return ("return_courtyard", "结束后返回庭院")
    if re.search(r"(?:刷图|经验|带狗粮|升级|刷章|刷本)", s):
        return ("explore_hard", "刷困难探索（每次 2 章）")
    if re.search(r"(?:刷魂|刷蛇|刷御魂|大蛇|御魂)", s):
        return ("orochi_悲鸣", "刷八岐大蛇 · 悲鸣（魂土 20 场）")
    if re.search(r"(?:打券|清票|打突破|打结界|清突破)", s):
        return ("raid_clear", "清完结界突破券")
    return None


def _build_questions_and_apply_answers(
    intent: ParsedIntent, answers: dict[str, Any]
) -> tuple[list[dict[str, Any]], bool]:
    """Collect ambiguities/missing slots, apply user answers, and decide loop mode."""
    questions: list[dict[str, Any]] = []

    has_global_stop = bool(
        intent.stop_conditions_en or intent.whenever_rules or intent.repeat_count
    )

    # 1. `explore` stop clause: auto-batch to 1 chapter per cycle when already bounded by a global stop
    for idx, act in enumerate(intent.main_actions):
        if act.kind == "explore" and act.count_num is None and act.until_cond_en is None:
            if has_global_stop:
                act.count_num, act.count_unit = 1, "chapters"
                continue
            qid = f"explore_{idx}_stop"
            sel = answers.get(qid)
            questions.append(
                {
                    "id": qid,
                    "severity": "required",
                    "highlight": act.raw_clause,
                    "title": "探索按每次刷 2 章执行吗？",
                    "reason": "可以指定章数、场数，或直接写刷多久",
                    "suggestion": {"value": "2_chapters", "label": "每次刷 2 章"},
                    "no_action": "supplement",
                    "options": [
                        {"value": "2_chapters", "label": "每次刷 2 章"},
                        {"value": "1_chapter", "label": "每次刷 1 章"},
                        {"value": "until_tickets_full", "label": "刷至突破券满"},
                        {"value": "10_battles", "label": "每次打 10 场"},
                    ],
                    "selected": sel,
                }
            )
            if sel == "2_chapters":
                act.count_num, act.count_unit = 2, "chapters"
            elif sel == "1_chapter":
                act.count_num, act.count_unit = 1, "chapters"
            elif sel == "until_tickets_full":
                act.until_cond_en, act.until_cond_zh = "tickets full", "突破券满了"
            elif sel == "10_battles":
                act.count_num, act.count_unit = 10, "battles"

    # 2. Duration stop condition: politely ask if duration includes anti-detection breaks
    dur_indices = [
        i for i, cond in enumerate(intent.stop_conditions_en) if cond.startswith("elapsed >= ")
    ]
    if dur_indices:
        first_zh = intent.stop_conditions_zh[dur_indices[0]].replace("最多跑 ", "").strip()
        if intent.duration_mode_explicit == "wall":
            dur_sel = "wall"
        elif intent.duration_mode_explicit == "net":
            dur_sel = "net"
        else:
            qid = "duration_mode"
            dur_sel = answers.get(qid)
            questions.append(
                {
                    "id": qid,
                    "severity": "recommended",
                    "highlight": first_zh,
                    "title": f"「{first_zh}」需要算上防封控休息吗？",
                    "reason": "算上休息会按总时长到点停，不算则只计实际刷本时长",
                    "suggestion": {"value": "wall", "label": "算上防封控休息，到点即停"},
                    "options": [
                        {"value": "wall", "label": "算上防封控休息，到点即停"},
                        {"value": "net", "label": "只算净刷本时长（不含休息）"},
                    ],
                    "no_value": "net",
                    "selected": dur_sel,
                }
            )
        if dur_sel == "wall":
            for i in dur_indices:
                intent.stop_conditions_en[i] = intent.stop_conditions_en[i].replace(
                    "elapsed >= ", "wall_elapsed >= ", 1
                )
                base_zh = intent.stop_conditions_zh[i].replace("最多跑 ", "").strip()
                if "含休息" not in base_zh:
                    intent.stop_conditions_zh[i] = f"{base_zh}（含防封控休息）"
        elif dur_sel == "net":
            for i in dur_indices:
                base_zh = intent.stop_conditions_zh[i].replace("最多跑 ", "").strip()
                if "净时长" not in base_zh:
                    intent.stop_conditions_zh[i] = f"{base_zh}（净时长）"

    # 3. Ambiguous bare "御魂" dungeon choice
    for idx, act in enumerate(intent.main_actions):
        if act.needs_soul_choice:
            qid = f"soul_{idx}_stage"
            sel = answers.get(qid)
            questions.append(
                {
                    "id": qid,
                    "severity": "required",
                    "highlight": act.raw_clause,
                    "title": "「御魂」指的是八岐大蛇 · 悲鸣（魂土）吗？",
                    "reason": "如果不是魂土，点 No 直接输入具体副本和层数",
                    "suggestion": {"value": "orochi_悲鸣", "label": "八岐大蛇 · 悲鸣（魂土）"},
                    "no_action": "supplement",
                    "options": [
                        {"value": "orochi_悲鸣", "label": "八岐大蛇 · 悲鸣（魂土）"},
                        {"value": "orochi_神罚", "label": "八岐大蛇 · 神罚（魂王）"},
                        {"value": "orochi_拾层", "label": "八岐大蛇 · 拾层（魂十）"},
                        {"value": "himiko_参层", "label": "日轮之陨 · 参层"},
                    ],
                    "selected": sel,
                }
            )
            if isinstance(sel, str) and "_" in sel:
                k, st = sel.split("_", 1)
                act.kind = k
                act.stage = st

    # 4. Orphan team ownership when multiple actions exist
    all_actions: list[tuple[str, ActionIntent]] = [
        (f"main_{i}", a) for i, a in enumerate(intent.main_actions)
    ] + [(f"when_{i}", r.action) for i, r in enumerate(intent.whenever_rules)]

    for t_idx, (team_name, raw_clause) in enumerate(intent.orphan_teams):
        if len(all_actions) >= 2:
            qid = f"team_owner_{t_idx}"
            options = [
                {"value": "all", "label": f"所有任务都用「{team_name}」"},
            ]
            for key, a in all_actions[:3]:
                options.append({"value": key, "label": f"仅给「{_action_short_label(a)}」使用"})
            sel = answers.get(qid)
            questions.append(
                {
                    "id": qid,
                    "severity": "recommended",
                    "highlight": raw_clause,
                    "title": f"阵容「{team_name}」给所有任务一起用吗？",
                    "reason": "如果只给某个副本用，可以补充说明",
                    "suggestion": {"value": "all", "label": f"全部使用「{team_name}」"},
                    "no_action": "supplement",
                    "options": options,
                    "selected": sel,
                }
            )
            if sel == "all":
                for _, a in all_actions:
                    if not a.team:
                        a.team = team_name
            elif sel:
                for key, a in all_actions:
                    if key == sel:
                        a.team = team_name

    # 5. Loop vs single pass
    should_loop = False
    if intent.loop_explicit is not None:
        should_loop = intent.loop_explicit
    elif intent.main_actions:
        if has_global_stop:
            # Global stop conditions / whenever rules / repeat N naturally imply looping
            should_loop = True
        elif len(intent.main_actions) >= 2:
            qid = "execution_mode"
            sel = answers.get(qid, "once")
            questions.append(
                {
                    "id": qid,
                    "severity": "recommended",
                    "highlight": "、".join(_action_short_label(a) for a in intent.main_actions[:2]),
                    "title": "这些任务需要循环执行吗？",
                    "reason": "默认按顺序执行 1 轮，也可以一直循环",
                    "suggestion": {
                        "value": "loop",
                        "label": "循环执行",
                    },
                    "no_value": "once",
                    "options": [
                        {"value": "loop", "label": "循环执行"},
                        {"value": "once", "label": "按顺序执行 1 轮"},
                    ],
                    "selected": sel,
                }
            )
            should_loop = sel == "loop"

    # 6. Looping without a global stop condition -> recommend adding one
    if should_loop and not intent.stop_conditions_en and not intent.repeat_count:
        qid = "global_stop"
        sel = answers.get(qid, "2h")
        questions.append(
            {
                "id": qid,
                "severity": "recommended",
                "highlight": "循环执行",
                "title": "循环任务加上「最多运行 2 小时」的上限吗？",
                "reason": "建议设置时长或体力上限，避免无限挂机",
                "suggestion": {"value": "2h", "label": "最多运行 2 小时"},
                "no_value": "none",
                "options": [
                    {"value": "2h", "label": "最多运行 2 小时"},
                    {"value": "1500_stamina", "label": "最多消耗 1500 体力"},
                    {"value": "23_30", "label": "23:30 停止"},
                    {"value": "none", "label": "不设总上限"},
                ],
                "selected": sel,
            }
        )
        if sel == "2h":
            intent.stop_conditions_en.append("elapsed >= 2h")
            intent.stop_conditions_zh.append("最多跑 2小时")
        elif sel == "1500_stamina":
            intent.stop_conditions_en.append("spent >= 1500 stamina")
            intent.stop_conditions_zh.append("花掉 1500体力")
        elif sel == "23_30":
            intent.stop_conditions_en.append("after 23:30")
            intent.stop_conditions_zh.append("到 23:30")

    # 7. Unrecognized fragments -> ALWAYS require explicit confirmation, never silently drop
    for u_idx, frag in enumerate(intent.unrecognized_clauses):
        qid = f"unrecognized_{u_idx}"
        sel = answers.get(qid)
        guess = _guess_unrecognized_intent(frag)
        if guess:
            g_val, g_label = guess
            title = f"「{frag}」是指「{g_label}」吗？"
            suggestion = {"value": g_val, "label": g_label}
            options = [
                {"value": g_val, "label": g_label},
                {"value": "keep_note", "label": "暂不执行，保留为备注"},
            ]
        else:
            title = f"暂未识别「{frag}」，先记为备注继续吗？"
            suggestion = {"value": "keep_note", "label": "暂不执行，保留为备注"}
            options = [
                {"value": "keep_note", "label": "暂不执行，保留为备注"},
                {"value": "return_courtyard", "label": "视为「结束后返回庭院」"},
                {"value": "shutdown", "label": "视为「结束后关闭模拟器」"},
            ]
        questions.append(
            {
                "id": qid,
                "severity": "required",
                "highlight": frag,
                "title": title,
                "reason": "未确认的要求不会被静默忽略",
                "suggestion": suggestion,
                "no_action": "supplement",
                "options": options,
                "selected": sel,
            }
        )
        if sel in ("keep_note", "ignore"):
            if frag not in intent.unrecognized_notes:
                intent.unrecognized_notes.append(frag)
        elif sel == "return_courtyard":
            if not any(a.kind == "return_courtyard" for a in intent.finally_actions):
                intent.finally_actions.append(ActionIntent(kind="return_courtyard", raw_clause=frag))
        elif sel == "shutdown":
            if not any(a.kind == "shutdown" for a in intent.finally_actions):
                intent.finally_actions.append(ActionIntent(kind="shutdown", raw_clause=frag))
        elif sel == "explore_hard":
            intent.main_actions.append(
                ActionIntent(kind="explore", difficulty="hard", count_num=2, count_unit="chapters", raw_clause=frag)
            )
        elif sel == "orochi_悲鸣":
            intent.main_actions.append(
                ActionIntent(kind="orochi", stage="悲鸣", count_num=20, count_unit="battles", raw_clause=frag)
            )
        elif sel == "raid_clear":
            intent.main_actions.append(
                ActionIntent(kind="raid", clear_all_tickets=True, raw_clause=frag)
            )

    return questions, should_loop

def _action_short_label(act: ActionIntent) -> str:
    labels = {
        "explore": "普通探索" if act.difficulty == "normal" else "困难探索",
        "raid": "结界突破",
        "orochi": f"八岐大蛇({act.stage})" if act.stage else "八岐大蛇",
        "himiko": f"日轮之陨({act.stage})" if act.stage else "日轮之陨",
        "sea": f"永生之海({act.stage})" if act.stage else "永生之海",
        "sougenbi": f"业原火({act.stage})" if act.stage else "业原火",
        "awaken": "觉醒副本",
        "secret": "秘闻副本",
        "challenge": "式神挑战",
        "wanted": "悬赏封印",
        "equip": f"换御魂({act.team or ''})",
        "wait": f"等待 {act.wait_duration_zh or ''}",
        "return_courtyard": "回庭院",
        "shutdown": "关模拟器",
        "stop": "停止脚本",
    }
    return labels.get(act.kind, act.kind)

