"""Purely local, zero-config Chinese natural-language to `.oas` translator.

Follows a conservative 3-stage pipeline:
1. Extract high-confidence slots from free-form Chinese paragraphs
   (guardrails, stamina reserve, schedule, triggers, main actions, finally).
2. Surface missing required parameters, ambiguities, and unrecognized fragments
   with exact highlighted source snippets and clickable clarification options.
3. Produce a plain-Chinese intent preview checklist and validated `.oas` code
   (in either Chinese `.oas` or standard English `.oas` syntax).
"""

from __future__ import annotations

from dataclasses import dataclass, field
import random
import re
from typing import Any, Optional

from onmyoji.dsl import ScriptError, validate_script
from onmyoji.dsl_chinese import _BONUS_MAP, _BUFF_MAP, _ELEMENT_MAP, _SCHEDULE_MAP

_CN_DIGITS: dict[str, int] = {
    "零": 0,
    "〇": 0,
    "一": 1,
    "二": 2,
    "两": 2,
    "三": 3,
    "四": 4,
    "五": 5,
    "六": 6,
    "七": 7,
    "八": 8,
    "九": 9,
}

_CN_UNITS: dict[str, int] = {
    "十": 10,
    "百": 100,
    "千": 1000,
    "万": 10000,
}

_FILLER_ONLY_RE = re.compile(
    r"^(?:帮我|请帮我|麻烦帮我|麻烦|请|我想|我要|打算|准备|计划|然后|接着|之后|随后|顺便|另外|还有|并且|而且|记得|注意|谢谢|感谢|就行了?|就可以了?|吧|啊|呢|呀|哦|嗯|哈|好的|可以|挂机|自动)+$"
)

_LOOP_HINT_RE = re.compile(r"(?:一直|循环|反复|不断|不停|来回|交替|挂着|挂机刷|挂一[整晚夜天])")
_ONCE_HINT_RE = re.compile(r"(?:只跑一次|只刷一次|跑一次|刷一次|只打一次|打完就停|刷完就停|跑完就停|一轮就行|一遍就行)")


def _cn_to_int(raw: str) -> Optional[int]:
    s = raw.strip()
    if not s:
        return None
    if s.isdigit():
        return int(s)
    # Handle colloquial "一千五" / "1千5" / "两百五"
    m_col = re.match(r"^([0-9一二两三四五六七八九]+)(千|百)([0-9一二两三四五六七八九])$", s)
    if m_col:
        lead = _cn_to_int(m_col.group(1))
        unit = _CN_UNITS[m_col.group(2)]
        tail = _cn_to_int(m_col.group(3))
        if lead is not None and tail is not None:
            return lead * unit + tail * (unit // 10)
    total = 0
    num = 0
    seen = False
    for ch in s:
        if ch in _CN_DIGITS:
            num = _CN_DIGITS[ch]
            seen = True
        elif ch in _CN_UNITS:
            unit = _CN_UNITS[ch]
            if num == 0 and unit == 10:
                num = 1
            total += num * unit
            num = 0
            seen = True
        else:
            return None
    if not seen:
        return None
    return total + num


def _normalize_colloquial_chinese(text: str) -> str:
    """Normalize punctuation, spoken times, and Chinese numerals for parsing."""
    s = text.replace("\r\n", "\n").replace("\r", "\n")
    repl = {
        "：": ":",
        "“": '"',
        "”": '"',
        "‘": "'",
        "’": "'",
        "「": '"',
        "」": '"',
        "『": '"',
        "』": '"',
        "（": "(",
        "）": ")",
        "　": " ",
    }
    s = "".join(repl.get(ch, ch) for ch in s)

    # Spoken half-hour durations: "一个半小时" / "1个半小时" / "两个半小时" / "半小时"
    def _rep_half_hour(m: re.Match[str]) -> str:
        lead = _cn_to_int(m.group(1)) if m.group(1) else 0
        val = (lead or 0) + 0.5
        return f"{val:g}小时"

    s = re.sub(r"([0-9一二两三四五六七八九十]+)\s*个?半\s*(?:小时|钟头)", _rep_half_hour, s)
    s = re.sub(r"(?<![0-9一二两三四五六七八九十个])半\s*(?:小时|钟头)", "30分钟", s)
    s = s.replace("钟头", "小时")

    # Spoken clock times: "晚上11点半" -> "23:30", "凌晨2点" -> "02:00", "23点30" -> "23:30"
    def _rep_clock(m: re.Match[str]) -> str:
        period = m.group(1) or ""
        h_raw = m.group(2)
        m_half = m.group(3)
        m_min = m.group(4)
        hour = _cn_to_int(h_raw)
        if hour is None:
            return m.group(0)
        if period in ("晚上", "夜里", "夜间", "傍晚", "下午") and 1 <= hour <= 11:
            hour += 12
        elif period in ("凌晨", "半夜") and hour == 12:
            hour = 0
        if not (0 <= hour <= 23):
            return m.group(0)
        minute = 30 if m_half else (_cn_to_int(m_min) if m_min else 0)
        if minute is None or not (0 <= minute <= 59):
            minute = 0
        return f"{hour:02d}:{minute:02d}"

    s = re.sub(
        r"(晚上|夜里|夜间|傍晚|下午|早上|上午|中午|凌晨|半夜)?\s*([0-9]{1,2}|[一二两三四五六七八九十]{1,3})\s*点(?:(半)|([0-9]{1,2}|[一二三四五六七八九十]{1,3})\s*分?)?",
        _rep_clock,
        s,
    )

    # Handle "一个半小时" / "两个半小时" / "半小时" / "半个小时"
    def _rep_half_hour(m: re.Match[str]) -> str:
        raw_num = m.group(1)
        val = int(raw_num) if raw_num.isdigit() else _cn_to_int(raw_num)
        if val is None:
            return m.group(0)
        return f"{val}.5小时"

    s = re.sub(r"([零〇一二两三四五六七八九十0-9]+)\s*个?半\s*小时", _rep_half_hour, s)
    s = re.sub(r"半\s*个?\s*小时", "30分钟", s)

    # Convert Chinese numbers directly before domain units (hours, mins, stamina, chapters, battles, tickets)
    unit_re = re.compile(
        r"([零〇一二两三四五六七八九十百千万0-9]+)\s*(?:个\s*)?(小时|分钟|分|秒钟|秒|体力|体|章|轮|波|场|次|把|局|张)"
    )

    def _rep_num_unit(m: re.Match[str]) -> str:
        raw_num, unit = m.group(1), m.group(2)
        if raw_num.isdigit():
            return f"{raw_num}{unit}"
        val = _cn_to_int(raw_num)
        if val is None:
            return m.group(0)
        return f"{val}{unit}"

    s = unit_re.sub(_rep_num_unit, s)
    # Also handle "一两千体力" / "一千五" already handled above; handle "体力留三百"
    s = re.sub(
        r"(留|保留|少于|低于|超过|满|花掉?|消耗)\s*([零〇一二两三四五六七八九十百千万]+)",
        lambda m: f"{m.group(1)}{_cn_to_int(m.group(2))}" if _cn_to_int(m.group(2)) is not None else m.group(0),
        s,
    )
    return s


def _quote(val: str) -> str:
    clean = val.strip().strip('"').strip("'")
    escaped = clean.replace("\\", "\\\\").replace('"', '\\"')
    return f'"{escaped}"'


@dataclass
class ActionIntent:
    kind: str  # explore, raid, orochi, himiko, sea, sougenbi, awaken, secret, challenge, wanted, equip, wait, log, return_courtyard, shutdown
    raw_clause: str
    difficulty: str = "hard"
    buffs: list[str] = field(default_factory=list)
    dungeon_element: Optional[str] = None
    stage: Optional[str] = None
    challenge_args: list[str] = field(default_factory=list)
    team: Optional[str] = None
    bonuses: list[str] = field(default_factory=list)
    count_num: Optional[int] = None
    count_unit: Optional[str] = None  # chapters, rounds, battles
    until_cond_en: Optional[str] = None
    until_cond_zh: Optional[str] = None
    leave_tickets: Optional[int] = None
    attempts: Optional[int] = None
    wait_duration: Optional[str] = None
    wait_duration_zh: Optional[str] = None
    log_message: Optional[str] = None
    clear_all_tickets: bool = False
    needs_soul_choice: bool = False
    residual_text: str = ""


@dataclass
class RuleIntent:
    trigger_en: str  # e.g. "tickets full", "stamina_low", "storage_full"
    trigger_zh: str  # e.g. "突破券满了", "体力不足", "御魂满了"
    is_event_handler: bool  # True for stamina_low / storage_full (`on ...`)
    action: ActionIntent
    raw_clause: str


@dataclass
class ParsedIntent:
    stop_conditions_en: list[str] = field(default_factory=list)
    stop_conditions_zh: list[str] = field(default_factory=list)
    keep_stamina: Optional[int] = None
    schedule_en: Optional[str] = None
    schedule_zh: Optional[str] = None
    loop_explicit: Optional[bool] = None  # True / False / None (ambiguous)
    repeat_count: Optional[int] = None
    duration_mode_explicit: Optional[str] = None  # "wall" | "net" | None
    main_actions: list[ActionIntent] = field(default_factory=list)
    whenever_rules: list[RuleIntent] = field(default_factory=list)
    on_stamina_low: list[ActionIntent] = field(default_factory=list)
    on_storage_full: list[ActionIntent] = field(default_factory=list)
    finally_actions: list[ActionIntent] = field(default_factory=list)
    forbid_return_courtyard: bool = False
    forbid_shutdown: bool = False
    orphan_teams: list[tuple[str, str]] = field(default_factory=list)  # (team_name, raw_clause)
    unrecognized_clauses: list[str] = field(default_factory=list)
    unrecognized_notes: list[str] = field(default_factory=list)


def _split_clauses(text: str) -> list[str]:
    """Split free-form Chinese text into logical clauses while preserving quotes."""
    raw_segments: list[str] = []
    buf: list[str] = []
    in_quote: Optional[str] = None
    for ch in text:
        if in_quote:
            buf.append(ch)
            if ch == in_quote:
                in_quote = None
            continue
        if ch in ('"', "'"):
            in_quote = ch
            buf.append(ch)
            continue
        if ch in ("\n", "。", "！", "？", "；", ";", "，", ","):
            seg = "".join(buf).strip()
            if seg:
                raw_segments.append(seg)
            buf = []
            continue
        buf.append(ch)
    tail = "".join(buf).strip()
    if tail:
        raw_segments.append(tail)

    # Merge conditional lead-in clauses like ["如果突破券满了", "就去清突破"]
    merged: list[str] = []
    i = 0
    while i < len(raw_segments):
        cur = raw_segments[i]
        if (
            i + 1 < len(raw_segments)
            and re.match(
                r"^(?:如果|要是|一旦|每当|当)?(?:突破券满|券满|满券|体力不足|体力不够|没体力|御魂满|御魂上限|满仓)(?:了|时|的时候)?$",
                cur,
            )
            and re.match(r"^(?:就|直接|去|切|改|先|停)", raw_segments[i + 1])
        ):
            merged.append(f"{cur}，{raw_segments[i + 1]}")
            i += 2
            continue
        # Merge standalone "结束后" / "完事后" / "最后" with next clause
        if (
            i + 1 < len(raw_segments)
            and re.match(r"^(?:结束后|结束时|最后|完事后|完了|打完后|刷完后|停了以后|停止后)$", cur)
        ):
            merged.append(f"{cur}{raw_segments[i + 1]}")
            i += 2
            continue
        merged.append(cur)
        i += 1

    # Also split space-delimited telegraphic clauses before clear independent clause anchors
    # (never splitting inside quotes or between an action and its inline count/buff/bonus)
    space_anchor_re = re.compile(
        r"\s+(?=(?:"
        r"(?:体力)?(?:至少|最少)?(?:保留|留着|留)\s*\d+\s*(?:点)?(?:体力|体)"
        r"|满券|突破券满|券满|体力不足|体力不够|御魂满|御魂上限|紫蛇皮满|蛇皮满"
        r"|完事|结束后|结束时|打完后|刷完后|最后|回庭院|返回庭院|回到庭院|回主页"
        r"|关模拟器|关闭模拟器|退模拟器|退出模拟器|关掉模拟器|别关|不要关|不用关|别回|不要回"
        r"|(?:保守|轻度|标准|中度|高强|重度)(?:节奏|模式)?(?:\s|$)"
        r"))"
    )
    final_clauses: list[str] = []
    for seg in merged:
        if '"' in seg or "'" in seg:
            final_clauses.append(seg)
            continue
        parts = [pt.strip() for pt in space_anchor_re.split(seg) if pt.strip()]
        final_clauses.extend(parts)
    return final_clauses

