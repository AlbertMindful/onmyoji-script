"""DSL/Chinese rendering, summary cards, and top-level `translate_natural_language` entry point."""

from __future__ import annotations

import random
from typing import Any, Optional

from onmyoji.dsl import ScriptError, validate_script
from onmyoji.dsl_nl.clarifier import (
    _action_short_label,
    _build_questions_and_apply_answers,
)
from onmyoji.dsl_nl.models import (
    ActionIntent,
    ParsedIntent,
    _quote,
)
from onmyoji.dsl_nl.parser import _parse_freeform_chinese

_BONUS_ZH_LABEL: dict[str, str] = {
    "exp100": "经验100",
    "exp50": "经验50",
    "coin100": "金币100",
    "coin50": "金币50",
    "soul": "御魂加成",
    "awakening": "觉醒加成",
}

_BUFF_ZH_LABEL: dict[str, str] = {
    "exp": "经验怪",
    "drop": "掉落怪",
    "coin": "金币怪",
}

_ELEM_ZH_LABEL: dict[str, str] = {
    "fire": "火麒麟",
    "wind": "风麒麟",
    "water": "水麒麟",
    "thunder": "雷麒麟",
}


def _render_action_zh(act: ActionIntent) -> str:
    if act.kind == "return_courtyard":
        return "回庭院"
    if act.kind == "shutdown":
        return "关模拟器"
    if act.kind == "stop":
        return "停止"
    if act.kind == "wait":
        return f"等待 {act.wait_duration_zh or '1分钟'}"
    if act.kind == "equip":
        return f"换御魂 {act.team or ''}".strip()

    parts: list[str] = []
    if act.team:
        parts.append(f'用 "{act.team}"')
    if act.bonuses:
        b_str = " 和 ".join(_BONUS_ZH_LABEL.get(b, b) for b in act.bonuses)
        parts.append(f"开 {b_str}")

    if act.kind == "explore":
        diff_zh = "普通探索" if act.difficulty == "normal" else "困难探索"
        if act.count_num is not None:
            u_zh = "章" if act.count_unit == "chapters" else "场"
            parts.append(f"刷 {act.count_num}{u_zh} {diff_zh}")
        else:
            parts.append(f"刷 {diff_zh}")
        if act.buffs:
            parts.append("只打 " + " ".join(_BUFF_ZH_LABEL.get(b, b) for b in act.buffs))
        if act.until_cond_zh:
            parts.append(f"直到 {act.until_cond_zh}")
        elif act.count_num is None:
            # Fallback for preview before required answer is chosen
            parts.append("2章")
        return " ".join(parts)

    if act.kind == "raid":
        if act.clear_all_tickets or (act.count_num is None and act.until_cond_zh is None):
            parts.append("清完结界突破")
        else:
            parts.append("刷结界突破")
        if act.attempts is not None:
            parts.append(f"重试 {act.attempts}次")
        if act.leave_tickets is not None:
            parts.append(f"留 {act.leave_tickets}张券")
        if act.count_num is not None:
            u_zh = "轮" if act.count_unit == "rounds" else "场"
            parts.append(f"{act.count_num}{u_zh}")
        if act.until_cond_zh:
            parts.append(f"直到 {act.until_cond_zh}")
        return " ".join(parts)

    if act.kind == "orochi":
        if act.stage == "悲鸣":
            parts.append("刷 魂土")
        elif act.stage == "神罚":
            parts.append("刷 神罚")
        elif act.stage == "拾层":
            parts.append("刷 魂十")
        else:
            parts.append(f'刷 八岐大蛇 "{act.stage}"' if act.stage else "刷 八岐大蛇")
    elif act.kind == "himiko":
        parts.append(f'刷 日轮 "{act.stage}"' if act.stage else "刷 日轮")
    elif act.kind == "sea":
        parts.append(f'刷 永生之海 "{act.stage}"' if act.stage else "刷 永生之海")
    elif act.kind == "sougenbi":
        parts.append(f'刷 业原火 "{act.stage}"' if act.stage else "刷 业原火")
    elif act.kind == "awaken":
        el_zh = _ELEM_ZH_LABEL.get(act.dungeon_element or "fire", "火麒麟")
        parts.append(f'刷 {el_zh}觉醒 "{act.stage}"' if act.stage else f"刷 {el_zh}觉醒")
    elif act.kind == "secret":
        parts.append(f'刷 秘闻 "{act.stage}"' if act.stage else "刷 秘闻")
    elif act.kind == "wanted":
        parts.append("刷 悬赏")
    elif act.kind == "challenge":
        q_args = " ".join(_quote(a) for a in act.challenge_args)
        parts.append(f"刷 式神挑战 {q_args}".strip())

    if act.count_num is not None:
        parts.append(f"{act.count_num}场")
    if act.until_cond_zh:
        parts.append(f"直到 {act.until_cond_zh}")
    return " ".join(parts)


def _render_action_en(act: ActionIntent) -> str:
    if act.kind == "return_courtyard":
        return "return courtyard"
    if act.kind == "shutdown":
        return "shutdown"
    if act.kind == "stop":
        return 'stop "脚本停止"'
    if act.kind == "wait":
        return f"wait {act.wait_duration or '1m'}"
    if act.kind == "equip":
        return f"equip {_quote(act.team or '')}"

    parts: list[str] = []
    if act.kind == "explore":
        parts.append("explore")
        parts.append(act.difficulty)
        if act.buffs:
            parts.append(f"({', '.join(act.buffs)})")
    elif act.kind == "raid":
        parts.append("raid")
    elif act.kind in ("orochi", "himiko", "sea", "sougenbi"):
        parts.append(act.kind)
        if act.stage:
            parts.append(_quote(act.stage))
    elif act.kind == "awaken":
        parts.append("awaken")
        if act.dungeon_element:
            parts.append(act.dungeon_element)
        if act.stage:
            parts.append(_quote(act.stage))
    elif act.kind == "secret":
        parts.append("secret")
        if act.stage:
            parts.append(_quote(act.stage))
    elif act.kind == "wanted":
        parts.append("wanted")
    elif act.kind == "challenge":
        parts.append("challenge")
        for arg in act.challenge_args:
            parts.append(_quote(arg))

    if act.team:
        parts.append(f"with {_quote(act.team)}")
    if act.bonuses:
        if len(act.bonuses) == 1:
            parts.append(f"bonus {act.bonuses[0]}")
        else:
            parts.append(f"bonus ({', '.join(act.bonuses)})")
    if act.kind == "raid":
        if act.attempts is not None:
            parts.append(f"attempts {act.attempts}")
        if act.leave_tickets is not None:
            parts.append(f"leave {act.leave_tickets} tickets")

    if act.count_num is not None:
        unit = act.count_unit or "battles"
        if act.kind == "explore" and unit not in ("chapters", "battles"):
            unit = "chapters"
        elif act.kind == "raid" and unit not in ("rounds", "battles"):
            unit = "rounds"
        elif act.kind not in ("explore", "raid"):
            unit = "battles"
        parts.append(f"for {act.count_num} {unit}")

    if act.until_cond_en:
        parts.append(f"until {act.until_cond_en}")
    elif act.kind == "explore" and act.count_num is None:
        parts.append("for 2 chapters")
    elif act.kind == "raid" and act.count_num is None and act.clear_all_tickets:
        parts.append("until tickets empty")

    return " ".join(parts)


def _render_script(intent: ParsedIntent, should_loop: bool, output_style: str) -> str:
    lines: list[str] = []
    for note in intent.unrecognized_notes:
        lines.append(f"# 未自动执行的要求: {note}")
    if output_style == "en":
        if intent.stop_conditions_en:
            lines.append("stop when " + " or ".join(intent.stop_conditions_en))
        if intent.keep_stamina is not None:
            lines.append(f"keep {intent.keep_stamina} stamina")
        if intent.schedule_en:
            lines.append(f"schedule {intent.schedule_en}")
        if lines:
            lines.append("")

        for rule in intent.whenever_rules:
            lines.append(f"whenever {rule.trigger_en}:")
            lines.append(f"    {_render_action_en(rule.action)}")
            lines.append("")

        if intent.on_stamina_low:
            lines.append("on stamina_low:")
            for a in intent.on_stamina_low:
                lines.append(f"    {_render_action_en(a)}")
            lines.append("")

        if intent.main_actions:
            if should_loop:
                lines.append(f"repeat {intent.repeat_count}:" if intent.repeat_count else "repeat:")
                for a in intent.main_actions:
                    lines.append(f"    {_render_action_en(a)}")
                for sf in intent.on_storage_full:
                    lines.append(f"    on storage_full -> {_render_action_en(sf)}")
            else:
                for a in intent.main_actions:
                    lines.append(_render_action_en(a))
            lines.append("")

        if intent.finally_actions:
            lines.append("finally:")
            for a in intent.finally_actions:
                lines.append(f"    {_render_action_en(a)}")
    else:
        if intent.stop_conditions_zh:
            lines.append("，或者".join(intent.stop_conditions_zh) + "就停")
        if intent.keep_stamina is not None:
            lines.append(f"至少留 {intent.keep_stamina}体力")
        if intent.schedule_zh:
            lines.append(f"节奏 {intent.schedule_zh}")
        if lines:
            lines.append("")

        for rule in intent.whenever_rules:
            lines.append(f"{rule.trigger_zh}就：")
            lines.append(f"    {_render_action_zh(rule.action)}")
            lines.append("")

        if intent.on_stamina_low:
            lines.append("体力不足时：")
            for a in intent.on_stamina_low:
                lines.append(f"    {_render_action_zh(a)}")
            lines.append("")

        if intent.main_actions:
            if should_loop:
                lines.append(f"循环 {intent.repeat_count}次：" if intent.repeat_count else "循环：")
                for a in intent.main_actions:
                    lines.append(f"    {_render_action_zh(a)}")
                for sf in intent.on_storage_full:
                    lines.append(f"    御魂满了就 {_render_action_zh(sf)}")
            else:
                for a in intent.main_actions:
                    lines.append(_render_action_zh(a))
            lines.append("")

        if intent.finally_actions:
            lines.append("结束后：")
            for a in intent.finally_actions:
                lines.append(f"    {_render_action_zh(a)}")

    return "\n".join(lines).strip() + "\n" if lines else ""


def _build_summary_items(intent: ParsedIntent, should_loop: bool) -> list[dict[str, str]]:
    items: list[dict[str, str]] = []
    if intent.main_actions:
        acts_str = "、".join(_render_action_zh(a) for a in intent.main_actions)
        if should_loop:
            suffix = f"（循环 {intent.repeat_count} 轮）" if intent.repeat_count else "（循环执行）"
        else:
            suffix = "（执行 1 次）"
        items.append({"label": "执行任务", "value": f"{acts_str}{suffix}"})
    if intent.whenever_rules:
        rules_str = "；".join(
            f"{r.trigger_zh}时{_render_action_zh(r.action)}" for r in intent.whenever_rules
        )
        items.append({"label": "条件插队", "value": rules_str})
    if intent.stop_conditions_zh:
        items.append({"label": "停止条件", "value": " 或 ".join(intent.stop_conditions_zh)})
    meta_parts: list[str] = []
    if intent.keep_stamina is not None:
        meta_parts.append(f"保留 {intent.keep_stamina} 体力")
    if intent.schedule_zh:
        meta_parts.append(f"{intent.schedule_zh}节奏")
    if meta_parts:
        items.append({"label": "体力 / 节奏", "value": " · ".join(meta_parts)})
    if intent.on_stamina_low:
        low_str = "、".join(_render_action_zh(a) for a in intent.on_stamina_low)
        items.append({"label": "体力不足", "value": low_str})
    if intent.on_storage_full:
        sf_str = "、".join(_render_action_zh(a) for a in intent.on_storage_full)
        items.append({"label": "御魂已满", "value": sf_str})
    if intent.finally_actions:
        fin_str = "、".join(_render_action_zh(a) for a in intent.finally_actions)
        items.append({"label": "结束后", "value": fin_str})
    return items


def _suggest_script_name(intent: ParsedIntent) -> str:
    parts: list[str] = []
    seen: set[str] = set()
    for a in intent.main_actions:
        lbl = _action_short_label(a)
        if lbl not in seen:
            seen.add(lbl)
            parts.append(lbl)
        if len(parts) >= 2:
            break
    for r in intent.whenever_rules:
        lbl = _action_short_label(r.action)
        if lbl not in seen and len(parts) < 2:
            seen.add(lbl)
            parts.append(lbl)
    if not parts:
        return "自动托管任务"
    return "+".join(parts)


_NO_INTENT_PROMPTS: tuple[str, ...] = (
    "没听懂你的意思呢，要不要换个说法试试？",
    "这段话我还在琢磨，能告诉我具体想刷哪个本吗？",
    "嗯……好像没抓到重点，比如试试「刷两小时困28」？",
    "小脑袋瓜转晕了，写个副本名或动作我就能干活啦",
    "这话听着挺亲切，但不知道该点哪里，再说具体一点吧",
    "我先打个问号，你想刷探索、魂土还是清突破呀？",
    "没找到能执行的指令呢，换个简短点的说法试试看？",
    "好像是在聊天呀，告诉我今天要挂什么副本吧",
)


def translate_natural_language(
    text: str,
    *,
    answers: Optional[dict[str, Any]] = None,
    output_style: str = "en",
) -> dict[str, Any]:
    """Translate free-form Chinese text into an intent preview, clarification questions, and validated `.oas`."""
    style = "zh" if output_style == "zh" else "en"
    raw_text = (text or "").strip()
    if not raw_text:
        return {
            "ok": False,
            "ready": False,
            "suggested_name": "",
            "summary": [],
            "questions": [],
            "unrecognized": [],
            "code": "",
            "code_valid": False,
            "validation_error": "请输入任务指令",
            "output_style": style,
        }
    ans_map = dict(answers or {})

    intent = _parse_freeform_chinese(raw_text)
    questions, should_loop = _build_questions_and_apply_answers(intent, ans_map)

    has_any_intent = bool(
        intent.main_actions
        or intent.whenever_rules
        or intent.on_stamina_low
        or intent.finally_actions
    )
    if not has_any_intent:
        return {
            "ok": False,
            "ready": False,
            "suggested_name": "",
            "summary": [],
            "questions": [],
            "unrecognized": intent.unrecognized_clauses,
            "code": "",
            "code_valid": False,
            "validation_error": random.choice(_NO_INTENT_PROMPTS),
            "output_style": style,
        }

    code = _render_script(intent, should_loop, style)
    code_valid = False
    validation_error: Optional[str] = None
    if code.strip():
        try:
            validate_script(code)
            code_valid = True
        except ScriptError as exc:
            validation_error = str(exc)

    unanswered_required = any(
        q["severity"] == "required" and not q.get("selected") for q in questions
    )
    ready = bool(code_valid and not unanswered_required)

    return {
        "ok": True,
        "ready": ready,
        "suggested_name": _suggest_script_name(intent),
        "summary": _build_summary_items(intent, should_loop),
        "questions": questions,
        "unrecognized": intent.unrecognized_clauses,
        "code": code,
        "code_valid": code_valid,
        "validation_error": validation_error,
        "output_style": style,
    }
