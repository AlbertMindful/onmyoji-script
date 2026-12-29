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


def _extract_team(text: str) -> tuple[str, Optional[str]]:
    lead = r"(?:(?:阵容|队伍|御魂预设|御魂|预设)\s*)?(?:先|改|再)?(?:用|使用|选|选择|带|切|换成?|上|是|为|设为)"

    # Quoted team name: 用"默认/探索" / 阵容用'魂土队'
    m_q = re.search(rf'{lead}\s*(["\'])(.+?)\1(?:阵容|队伍|队|预设)?', text)
    if m_q:
        team = m_q.group(2).strip()
        rest = (text[: m_q.start()] + " " + text[m_q.end() :]).strip()
        return rest, team

    # Unquoted slash-formatted preset name: 默认/探索, 常用/魂土, 阵容用默认/探索
    m_slash = re.search(rf"(?:{lead})?\s*([^\s,，、。;；]+/[^\s,，、。;；去开把将给]+?(?:阵容|队伍|队|预设)?)(?=\s|$|[，,。；;去开把将给]|(?:刷|打|清)(?!队|阵容|队伍|预设))", text)
    if m_slash:
        team = m_slash.group(1).strip()
        team = re.sub(r"(?:阵容|队伍|队|预设|去|来)?$", "", team).strip() or m_slash.group(1).strip()
        rest = (text[: m_slash.start()] + " " + text[m_slash.end() :]).strip()
        return rest, team

    # Natural hierarchy phrasing: "阵容用默认分组里中的探索" / "用默认里的探索阵容" / "用常用中的魂土队"
    m_hier = re.search(
        rf"{lead}\s*"
        r"([^\s,，、。;；里中下的]{1,12}?)(?:分组|分类|组)?(?:里中的|里面的|里的|之中的|中的|下面的|下的|里中|里面|里|之中|中|下面|下|的)\s*"
        r"([^\s,，、。;；]{1,12}?)(?:阵容|队伍|队|御魂预设|预设)?(?:\s|$|[，,。；;])",
        text,
    )
    if m_hier:
        grp = m_hier.group(1).strip()
        name = re.sub(r"^的", "", re.sub(r"(?:阵容|队伍|队|御魂预设|预设)$", "", m_hier.group(2).strip()).strip()).strip()
        if grp and name and not re.search(r"(?:这里|那里|剩下|剩余|多余)", grp) and not re.search(r"(?:体力|券|加成)", name):
            if re.search(r"(?:阵容|队伍|队|预设)$", m_hier.group(0).strip()) or re.search(
                r"(?:默认|常用|分组|探索|突破|魂土|挖土|神罚|魂王|魂十|御魂|觉醒|秘闻|悬赏|日轮|永生|业原火|挑战)",
                m_hier.group(0),
            ):
                team = f"{grp}/{name}"
                rest = (text[: m_hier.start()] + " " + text[m_hier.end() :]).strip()
                return rest, team

    # Explicit "用 XXX 阵容/队"
    m_named = re.search(rf"{lead}\s*([^\s,，、。;；]{{1,16}}?)(?:阵容|队伍|队|预设)", text)
    if m_named:
        candidate = m_named.group(1).strip()
        if candidate and not re.search(r"(?:加成|体力)", candidate):
            rest = (text[: m_named.start()] + " " + text[m_named.end() :]).strip()
            return rest, candidate

    return text, None

def _extract_bonuses(text: str) -> tuple[str, list[str]]:
    bonuses: list[str] = []
    # Respect explicit negation like "不开御魂加成"
    if re.search(r"(?:不开|别开|不要开|关掉|不用开)", text):
        return text, bonuses
    bonus_keys = sorted(_BONUS_MAP.keys(), key=len, reverse=True)
    bonus_alt = "|".join(re.escape(k) for k in bonus_keys)
    pattern = re.compile(
        rf"(?:开|开启|打开|带上?|加)\s*\(?\s*((?:(?:{bonus_alt})(?:加成)?(?:\s*(?:和|与|跟|、|,|\s)\s*)?)+)\s*\)?"
    )
    m = pattern.search(text)
    if not m:
        return text, bonuses
    raw_block = m.group(1)
    for tok in re.findall(bonus_alt, raw_block):
        mapped = _BONUS_MAP.get(tok)
        if mapped and mapped not in bonuses:
            bonuses.append(mapped)
    rest = (text[: m.start()] + " " + text[m.end() :]).strip()
    return rest, bonuses


def _extract_count(text: str) -> tuple[str, Optional[tuple[int, str]]]:
    m = re.search(r"(\d+)\s*(章|轮|波|场|次|把|局)", text)
    if not m:
        return text, None
    num = int(m.group(1))
    u = m.group(2)
    unit_map = {
        "章": "chapters",
        "轮": "rounds",
        "波": "rounds",
        "场": "battles",
        "次": "battles",
        "把": "battles",
        "局": "battles",
    }
    rest = (text[: m.start()] + " " + text[m.end() :]).strip()
    return rest, (num, unit_map[u])


def _extract_explore_buffs(text: str) -> tuple[str, list[str]]:
    # Handle explicit negation first: "别打金币怪" / "不要打经验怪" / "跳过掉落怪"
    neg_buffs: set[str] = set()
    for m_neg in re.finditer(r"(?:别打|不要打|不打|跳过|忽略)\s*(经验怪?|掉落怪?|掉宝|金币怪?)", text):
        tok = m_neg.group(1)
        mapped = _BUFF_MAP.get(tok)
        if mapped:
            neg_buffs.add(mapped)
    if neg_buffs:
        keep = [b for b in ("exp", "drop", "coin") if b not in neg_buffs]
        cleaned = re.sub(r"(?:别打|不要打|不打|跳过|忽略)\s*(?:经验怪?|掉落怪?|掉宝|金币怪?)", " ", text)
        return cleaned.strip(), keep

    buffs: list[str] = []
    buff_keys = sorted(_BUFF_MAP.keys(), key=len, reverse=True)
    buff_alt = "|".join(re.escape(k) for k in buff_keys)
    m = re.search(
        rf"(?:只打|仅打|只要|仅|优先打|专门打|打)\s*\(?\s*((?:(?:{buff_alt})(?:\s*(?:和|与|跟|、|,|\s)\s*)?)+)\s*\)?",
        text,
    )
    if m:
        for tok in re.findall(buff_alt, m.group(1)):
            mapped = _BUFF_MAP[tok]
            if mapped not in buffs:
                buffs.append(mapped)
        rest = (text[: m.start()] + " " + text[m.end() :]).strip()
        return rest, buffs
    return text, buffs


def _parse_stop_conditions_with_residual(clause: str) -> tuple[list[tuple[str, str]], list[str]]:
    """Extract global stop conditions and any unmatched sub-clauses from a stop clause."""
    results: list[tuple[str, str]] = []
    unmatched: list[str] = []
    # Split internal "或者/或"
    subparts = [p.strip() for p in re.split(r"\s*(?:或者|或是|或)\s*", clause) if p.strip()]
    for sub in subparts:
        s = re.sub(
            r"^(?:停止条件:?|停于|(?:最多|总共|一共)?\s*(?:挂机|挂|跑|刷|打)|最多|总共|一共|一直到|直到|到)\s*",
            "",
            sub,
        ).strip()
        s = re.sub(r"(?:就停(?:止)?|停止|停下来|就结束|结束|收工|为止|停)$", "", s).strip()

        # Duration: "2小时" / "90分钟"
        m_dur = re.match(
            r"^(?:最多跑|最多挂|跑满|挂满|运行满?|耗时|活跃耗时|跑|挂|刷|打)?\s*(\d+(?:\.\d+)?)\s*(小时|分钟|分|秒钟|秒|h|m|s|min)$",
            s,
        )
        if m_dur:
            num, unit = m_dur.group(1), m_dur.group(2)
            if unit in ("小时", "h"):
                results.append((f"elapsed >= {num}h", f"最多跑 {num}小时"))
            elif unit in ("分钟", "分", "m", "min"):
                results.append((f"elapsed >= {num}m", f"最多跑 {num}分钟"))
            else:
                results.append((f"elapsed >= {num}s", f"最多跑 {num}秒"))
            continue

        # Stamina spent: "花完1500体力" / "1200体力"
        m_spent = re.match(
            r"^(?:最多花|花完|花掉|花满|消耗完?|耗体满?|用完|用掉|刷完)?\s*(\d+)\s*(?:体力|体)$",
            s,
        )
        if m_spent and any(k in sub for k in ("花", "耗", "消耗", "用完", "用掉", "刷完", "停", "上限", "最多")):
            val = m_spent.group(1)
            results.append((f"spent >= {val} stamina", f"花掉 {val}体力"))
            continue

        # Clock time: "23:30"
        m_clock = re.match(r"^(?:到|超过|晚于)?\s*(\d{1,2}:\d{2})(?:\s*(?:后|之后|以后))?$", s)
        if m_clock:
            t_str = m_clock.group(1)
            results.append((f"after {t_str}", f"到 {t_str}"))
            continue

        # Between clock: "08:00-12:00"
        m_bet = re.match(r"^(?:在\s*)?(\d{1,2}:\d{2})\s*(?:-|~|到|至)\s*(\d{1,2}:\d{2})(?:\s*之间)?$", s)
        if m_bet:
            results.append(
                (f"between {m_bet.group(1)} and {m_bet.group(2)}", f"在 {m_bet.group(1)} 到 {m_bet.group(2)}")
            )
            continue

        # Battle / win count stop: "打够50场" / "赢够30场"
        m_bat = re.match(r"^(?:打够|刷满|打满|够|满|累计打|总共打|一共打)\s*(\d+)\s*(?:场|把|局|次)$", s)
        if m_bat:
            val = m_bat.group(1)
            results.append((f"battles >= {val}", f"打满 {val}场"))
            continue
        m_win = re.match(r"^(?:赢够|胜满|胜利|赢满)\s*(\d+)\s*(?:场|把|局|次)$", s)
        if m_win:
            val = m_win.group(1)
            results.append((f"wins >= {val}", f"赢满 {val}场"))
            continue

        # Resource state stops: 紫蛇皮满 / 挑战券用完 / 体力用完
        if re.search(r"(?:紫蛇皮满|蛇皮满|御魂满仓|御魂上限)", s):
            results.append(("orochi_scales >= orochi_scales_cap", "紫蛇皮满"))
            res = _compute_action_residual(s, [r"(?:紫蛇皮满|蛇皮满|御魂满仓|御魂上限)了?"])
            if res:
                unmatched.append(res)
            continue
        if re.search(r"(?:挑战券用完|挑战券空|没挑战券|无挑战券)", s):
            results.append(("challenge_tickets is empty", "挑战券用完"))
            res = _compute_action_residual(s, [r"(?:挑战券用完|挑战券空|没挑战券|无挑战券)了?"])
            if res:
                unmatched.append(res)
            continue
        if re.search(r"(?:体力用完|体力耗尽|体力空|没体力)", s):
            results.append(("stamina is empty", "体力用完"))
            res = _compute_action_residual(s, [r"(?:体力用完|体力耗尽|体力空|没体力)了?"])
            if res:
                unmatched.append(res)
            continue

        unmatched.append(sub)

    return results, unmatched


def _parse_stop_conditions(clause: str) -> list[tuple[str, str]]:
    """Extract global stop conditions from a clause -> list of (en_expr, zh_expr)."""
    results, _ = _parse_stop_conditions_with_residual(clause)
    return results


def _extract_inline_stop_conditions(clause: str) -> tuple[str, list[tuple[str, str]]]:
    """Extract stop conditions embedded inside an action clause like '刷两个小时困28' or '挂到23:30探索'."""
    work = clause
    stops: list[tuple[str, str]] = []

    # Avoid stealing duration from "等5秒 / 暂停30秒"
    if re.search(r"(?:等|等待|暂停|休息)\s*\d+(?:\.\d+)?\s*(?:小时|分钟|分|秒钟|秒|h|m|s|min)", work):
        return work, stops

    # Inline clock cutoff: "刷到23:30困28" / "挂到23:30探索" / "23:30停 困28"
    m_clk = re.search(
        r"(?:(?:一直)?(?:刷到|挂到|打到|跑到|到)\s*(\d{1,2}:\d{2})(?:停(?:止)?|为止)?|(\d{1,2}:\d{2})\s*(?:停(?:止)?|为止|结束|收工))",
        work,
    )
    if m_clk:
        t_str = m_clk.group(1) or m_clk.group(2)
        stops.append((f"after {t_str}", f"到 {t_str}"))
        work = (work[: m_clk.start()] + " " + work[m_clk.end() :]).strip()

    # Inline duration: "刷2小时困28" / "困28刷2小时" / "挂30分钟探索"
    m_dur = re.search(
        r"(?:最多|总共|一共)?\s*(\d+(?:\.\d+)?)\s*(?:个)?\s*(小时|分钟|分|h|m|min)(?:的)?",
        work,
    )
    if m_dur:
        num, unit = m_dur.group(1), m_dur.group(2)
        if unit in ("小时", "h"):
            stops.append((f"elapsed >= {num}h", f"{num}小时"))
        else:
            stops.append((f"elapsed >= {num}m", f"{num}分钟"))
        work = (work[: m_dur.start()] + " " + work[m_dur.end() :]).strip()

    # Inline stamina budget: "刷1000体力困28" / "消耗500体力魂土"
    m_stam = re.search(r"(?:最多|消耗|花掉|花完|用完|刷|打)?\s*(\d+)\s*(?:点)?(?:体力|体)", work)
    if m_stam and not re.search(r"(?:留|保留|保底)\s*\d+\s*(?:点)?(?:体力|体)", work):
        val = m_stam.group(1)
        stops.append((f"spent >= {val} stamina", f"消耗 {val}体力"))
        work = (work[: m_stam.start()] + " " + work[m_stam.end() :]).strip()

    return work.strip(), stops


_ACTION_GLUE_RE = re.compile(
    r"(?:"
    r"帮我|麻烦|顺便|自动|一直|循环|反复|持续|不断|每次|每轮|每遍|每天"
    r"|先去|再去|就去|然后|接着|之后|随后|最后|并且|而且|还有|以及|另外"
    r"|刷满|打满|清完|清光|清掉|打完|打光|全打|全清|挂机|来点|刷点|打点|刷下|打下|挂下"
    r"|困难|普通|副本|模式|关卡|御魂|结界|突破|任务|封印|挑战|章节|一下|一会儿|一会|一轮|一遍|一次"
    r"|而已|就行|即可|就好|好了"
    r"|[请去来再先就并且和与跟刷打挂跑清做开用带切换上搞整全券张怪层阵之章场把次轮遍局把将给的地得了着过吧呀啊呢嘛哦哈啦呐]"
    r"|[，,。\.；;：:！!？\?、\(\)（）「」『』\"'~\-\s]+"
    r")"
)


def _compute_action_residual(work: str, consumed_patterns: list[str]) -> str:
    """Return meaningful unconsumed text left in an action clause, or '' if fully covered."""
    rem = work
    for pat in consumed_patterns:
        rem = re.sub(pat, " ", rem)
    kept_chunks: list[str] = []
    for raw_chunk in re.split(r"\s+", rem):
        chunk = raw_chunk.strip(" ，,。；;：:！!？?、()（）\"'")
        if not chunk:
            continue
        probe = _ACTION_GLUE_RE.sub("", chunk)
        if len(re.findall(r"[\u4e00-\u9fffA-Za-z0-9]", probe)) >= 2:
            kept_chunks.append(chunk)
    return " ".join(kept_chunks).strip()


def _parse_action_from_clause(clause: str) -> Optional[ActionIntent]:
    """Conservatively parse a single gameplay action from a clause."""
    work = clause.strip()
    work = re.sub(r"^(?:然后|接着|之后|随后|再|先|去|再去|先去|就去|就|帮我|麻烦|顺便|自动|一直|循环|反复)\s*", "", work).strip()
    if not work:
        return None

    # Simple utility actions
    if re.search(r"(?:回庭院|返回庭院|回到庭院|回主页)", work):
        res = _compute_action_residual(work, [r"(?:回庭院|返回庭院|回到庭院|回主页)"])
        return ActionIntent(kind="return_courtyard", raw_clause=clause, residual_text=res)
    if re.search(r"(?:关模拟器|关闭模拟器|退模拟器|退出模拟器|关掉模拟器)", work):
        res = _compute_action_residual(work, [r"(?:关模拟器|关闭模拟器|退模拟器|退出模拟器|关掉模拟器)"])
        return ActionIntent(kind="shutdown", raw_clause=clause, residual_text=res)

    m_wait = re.match(r"^(?:等待|等|休息|暂停)\s*(\d+(?:\.\d+)?)\s*(小时|分钟|分|秒钟|秒|h|m|s|min)$", work)
    if m_wait:
        num, unit = m_wait.group(1), m_wait.group(2)
        en_u = "h" if unit in ("小时", "h") else ("s" if unit in ("秒钟", "秒", "s") else "m")
        zh_u = "小时" if en_u == "h" else ("秒" if en_u == "s" else "分钟")
        return ActionIntent(
            kind="wait",
            raw_clause=clause,
            wait_duration=f"{num}{en_u}",
            wait_duration_zh=f"{num}{zh_u}",
        )

    # Extract modifiers first
    until_en: Optional[str] = None
    until_zh: Optional[str] = None
    until_residuals: list[str] = []
    m_until = re.search(r"(?:直到|刷到|打到)\s*(.+)$", work)
    if m_until:
        u_raw = m_until.group(1).strip()
        if re.search(r"(?:突破券满|券满|满券|30张券)", u_raw):
            until_en, until_zh = "tickets full", "突破券满了"
            u_res = _compute_action_residual(u_raw, [r"(?:突破券满|券满|满券|30张券)了?"])
            if u_res:
                until_residuals.append(u_res)
            work = work[: m_until.start()].strip()
        elif re.search(r"(?:突破券空|券空|清完|清光|用完|打完)", u_raw) and not re.search(r"(?:体力|挑战券)", u_raw):
            until_en, until_zh = "tickets empty", "突破券清零"
            u_res = _compute_action_residual(u_raw, [r"(?:突破券空|券空|清完|清光|用完|打完)了?"])
            if u_res:
                until_residuals.append(u_res)
            work = work[: m_until.start()].strip()
        else:
            stops, stop_unmatched = _parse_stop_conditions_with_residual(u_raw)
            if stops:
                until_en = " or ".join(en for en, _ in stops)
                until_zh = "或者".join(zh for _, zh in stops)
                until_residuals.extend(stop_unmatched)
                work = work[: m_until.start()].strip()

    def _join_residual(main_res: str) -> str:
        parts = [p for p in [main_res, *until_residuals] if p]
        return " ".join(parts).strip()

    work, bonuses = _extract_bonuses(work)
    work, team = _extract_team(work)

    leave_tickets: Optional[int] = None
    attempts: Optional[int] = None
    m_leave = re.search(r"(?:留|保留)\s*(\d+)\s*张?(?:突破)?券", work)
    if m_leave:
        leave_tickets = int(m_leave.group(1))
        work = (work[: m_leave.start()] + " " + work[m_leave.end() :]).strip()
    m_att = re.search(r"(?:每个(?:目标)?(?:最多)?(?:打|重试|尝试)|重试|最多打|尝试)\s*(\d+)\s*次", work)
    if m_att:
        attempts = int(m_att.group(1))
        work = (work[: m_att.start()] + " " + work[m_att.end() :]).strip()

    work, count_clause = _extract_count(work)
    c_num = count_clause[0] if count_clause else None
    c_unit = count_clause[1] if count_clause else None

    # 1. Exploration
    if re.search(r"(?:探索|狗粮|困28|困难28|普通28|困二十八)", work):
        diff = "normal" if "普通" in work else "hard"
        work_after_buffs, buffs = _extract_explore_buffs(work)
        res = _join_residual(
            _compute_action_residual(
                work_after_buffs,
                [r"(?:探索|狗粮|困难?28|普通28|困二十八|(?:28|二十八)章?)"],
            )
        )
        return ActionIntent(
            kind="explore",
            raw_clause=clause,
            difficulty=diff,
            buffs=buffs,
            team=team,
            bonuses=bonuses,
            count_num=c_num,
            count_unit="chapters" if c_unit == "rounds" else c_unit,
            until_cond_en=until_en,
            until_cond_zh=until_zh,
            residual_text=res,
        )

    # 2. Realm Raid
    if re.search(r"(?:突破|个突|清突|结界|清券|清光券|清完券|把券清|把券打|券清完|券打完)", work):
        clear_all = bool(
            c_num is None
            and until_en is None
            and re.search(r"(?:清完|清光|清掉|清|打完|全打|打光)", work)
        )
        res = _join_residual(
            _compute_action_residual(
                work,
                [r"(?:结界突破|清突破|打突破|刷突破|突破券|突破|个突|清突|结界|清光券|清完券|清券|把券清|把券打|券清完|券打完)"],
            )
        )
        return ActionIntent(
            kind="raid",
            raw_clause=clause,
            team=team,
            bonuses=bonuses,
            count_num=c_num,
            count_unit="rounds" if c_unit == "chapters" else c_unit,
            until_cond_en=until_en,
            until_cond_zh=until_zh,
            leave_tickets=leave_tickets,
            attempts=attempts,
            clear_all_tickets=clear_all,
            residual_text=res,
        )

    # 3. Soul zones
    soul_shortcuts: list[tuple[str, str, Optional[str]]] = [
        ("魂土", "orochi", "悲鸣"),
        ("挖土", "orochi", "悲鸣"),
        ("刷土", "orochi", "悲鸣"),
        ("魂十一", "orochi", "悲鸣"),
        ("魂11", "orochi", "悲鸣"),
        ("悲鸣", "orochi", "悲鸣"),
        ("神罚", "orochi", "神罚"),
        ("魂王", "orochi", "神罚"),
        ("魂十二", "orochi", "神罚"),
        ("魂12", "orochi", "神罚"),
        ("魂十", "orochi", "拾层"),
        ("魂10", "orochi", "拾层"),
        ("八岐大蛇", "orochi", None),
        ("大蛇", "orochi", None),
        ("日轮之陨", "himiko", "参层"),
        ("卑弥呼", "himiko", "参层"),
        ("日蚀", "himiko", "日蚀"),
        ("日轮", "himiko", "参层"),
        ("永生之海", "sea", "肆层"),
        ("业原火", "sougenbi", "痴之阵"),
        ("贪之阵", "sougenbi", "贪之阵"),
        ("嗔之阵", "sougenbi", "嗔之阵"),
        ("痴之阵", "sougenbi", "痴之阵"),
    ]
    for zh_name, cmd, default_stage in soul_shortcuts:
        if zh_name in work:
            stage = default_stage
            consumed = [
                re.escape(zh_name),
                r"(?:八岐大蛇|大蛇|魂土|挖土|刷土|神罚|魂王|魂十[一二]?|魂1[012]|日轮之陨|卑弥呼|日蚀|日轮|永生之海|业原火|贪之阵|嗔之阵|痴之阵)",
            ]
            m_layer = re.search(r"([壹贰叁肆伍陆柒捌玖拾一二三四五六七八九十\d]+层|悲鸣|神罚|贪之阵|嗔之阵|痴之阵)", work)
            if m_layer:
                stage = m_layer.group(1)
                consumed.append(re.escape(m_layer.group(0)))
            elif cmd == "sougenbi":
                m_short_s = re.search(r"([贪嗔痴])(?:之阵)?", work)
                if m_short_s:
                    stage = f"{m_short_s.group(1)}之阵"
                    consumed.append(re.escape(m_short_s.group(0)))
            res = _join_residual(_compute_action_residual(work, consumed))
            return ActionIntent(
                kind=cmd,
                raw_clause=clause,
                stage=stage,
                team=team,
                bonuses=bonuses,
                count_num=c_num,
                count_unit="battles" if c_num is not None else None,
                until_cond_en=until_en,
                until_cond_zh=until_zh,
                residual_text=res,
            )

    # Bare "御魂" (ambiguous dungeon/stage -> flag for clarification!)
    if "御魂" in work and not re.search(r"(?:换御魂|装备御魂|御魂满|御魂加成)", work):
        res = _join_residual(_compute_action_residual(work, [r"御魂"]))
        return ActionIntent(
            kind="orochi",
            raw_clause=clause,
            stage="悲鸣",
            team=team,
            bonuses=bonuses,
            count_num=c_num,
            count_unit="battles" if c_num is not None else None,
            until_cond_en=until_en,
            until_cond_zh=until_zh,
            needs_soul_choice=True,
            residual_text=res,
        )

    # 4. Awakening
    if re.search(r"(?:觉醒|火麒麟|风麒麟|水麒麟|雷麒麟)", work):
        elem = None
        consumed = [r"(?:觉醒|火麒麟|风麒麟|水麒麟|雷麒麟)"]
        for zh_el, en_el in _ELEMENT_MAP.items():
            if zh_el in work:
                elem = en_el
                consumed.append(re.escape(zh_el))
                break
        stage = None
        m_layer = re.search(r"([壹贰叁肆伍陆柒捌玖拾一二三四五六七八九十\d]+层)", work)
        if m_layer:
            stage = m_layer.group(1)
            consumed.append(re.escape(m_layer.group(0)))
        res = _join_residual(_compute_action_residual(work, consumed))
        return ActionIntent(
            kind="awaken",
            raw_clause=clause,
            dungeon_element=elem or "fire",
            stage=stage or "拾层",
            team=team,
            bonuses=bonuses,
            count_num=c_num,
            count_unit="battles" if c_num is not None else None,
            until_cond_en=until_en,
            until_cond_zh=until_zh,
            residual_text=res,
        )

    # 5. Secret zone
    if "秘闻" in work:
        consumed = [r"秘闻"]
        m_q = re.search(r'(["\'])(.+?)\1', work)
        stage = m_q.group(2).strip() if m_q else None
        if m_q:
            consumed.append(re.escape(m_q.group(0)))
        if not stage:
            m_layer = re.search(r"(第?[壹贰叁肆伍陆柒捌玖拾一二三四五六七八九十\d]+层)", work)
            if m_layer:
                stage = m_layer.group(1)
                consumed.append(re.escape(m_layer.group(0)))
        res = _join_residual(_compute_action_residual(work, consumed))
        return ActionIntent(
            kind="secret",
            raw_clause=clause,
            stage=stage,
            team=team,
            bonuses=bonuses,
            count_num=c_num,
            count_unit="battles" if c_num is not None else None,
            until_cond_en=until_en,
            until_cond_zh=until_zh,
            residual_text=res,
        )

    # 6. Wanted quests
    if "悬赏" in work:
        res = _join_residual(_compute_action_residual(work, [r"悬赏(?:封印)?"]))
        return ActionIntent(
            kind="wanted",
            raw_clause=clause,
            team=team,
            bonuses=bonuses,
            count_num=c_num,
            count_unit="battles" if c_num is not None else None,
            until_cond_en=until_en,
            until_cond_zh=until_zh,
            residual_text=res,
        )

    # 7. Shikigami challenge
    if "式神挑战" in work:
        quoted = [m.group(2).strip() for m in re.finditer(r'(["\'])(.+?)\1', work)]
        res = _join_residual(_compute_action_residual(work, [r"式神挑战", r'(["\'])(.+?)\1']))
        return ActionIntent(
            kind="challenge",
            raw_clause=clause,
            challenge_args=quoted[:2],
            team=team,
            bonuses=bonuses,
            count_num=c_num,
            count_unit="battles" if c_num is not None else None,
            until_cond_en=until_en,
            until_cond_zh=until_zh,
            residual_text=res,
        )

    # 8. Equip souls / switch team explicitly
    if re.search(r"(?:换御魂|装备御魂|切换阵容|换阵容)", work) and team:
        res = _join_residual(_compute_action_residual(work, [r"(?:换御魂|装备御魂|切换阵容|换阵容)"]))
        return ActionIntent(kind="equip", raw_clause=clause, team=team, residual_text=res)

    return None


_NET_DURATION_RE = re.compile(
    r"(?:净时长|净挂机|净刷|纯刷|不含休息|不算休息|不含防封控(?:休息)?|不算防封控(?:休息)?|不计休息|实际挂机|有效时长)"
)
_WALL_DURATION_RE = re.compile(
    r"(?:总时长|含休息|包含休息|算上休息|含防封控(?:休息)?|算上防封控(?:休息)?|包含防封控(?:休息)?|加上防封控(?:休息)?|到点即停)"
)
_REPEAT_COUNT_RE = re.compile(r"(?:重复|循环|跑)\s*(\d+)\s*(?:轮|遍)")


_TOTAL_ABORT_RE = re.compile(
    r"^(?:算了|行了|好吧)?[，,]?\s*(?:全不要了|全部取消|都不刷了|都不打了|全部撤回|全撤销|算了不刷了|算了不打了|不刷了|不打了|全算了)$"
)
_UNDO_LAST_RE = re.compile(
    r"^(?:算了|行了|好吧)?[，,]?\s*(?:没事了|不用了|不要了|算了|撤销(?:上一句|刚才那个|上一个)?|撤回(?:上一句|刚才那个|上一个)?|当我没说|前面(?:那个|那句)?(?:算了|不要了|不用了)|刚才(?:那个|那句)?(?:算了|不要了|不用了)|上一句(?:算了|不要了|不用了))$"
)
_CORRECTION_LEAD_RE = re.compile(
    r"^(?:(?:不对|不是|算了|不行|其实|等等|哎呀)[，,]?\s*)*"
    r"(?:还是换成|还是改成|还是用|还是刷|还是打|改成用|改成刷|改成打|换成刷|换成打|其实用|其实是|改为|改成|换成|用回|改用|改刷|改打|还是|改|换|是)\s*"
)
_CORRECTION_BRIDGE_RE = re.compile(r"^(?:不对|不行|等等|哎呀|其实|不好意思|说错了|写错了)[啊呀吧呢]?$")


def _stop_category(en_cond: str) -> str:
    if en_cond.startswith(("elapsed ", "wall_elapsed ")):
        return "duration"
    if en_cond.startswith(("after ", "before ", "between ")):
        return "clock"
    if en_cond.startswith("spent "):
        return "spent"
    if en_cond.startswith(("battles ", "wins ")):
        return "count"
    return "other"


def _upsert_stop(intent: ParsedIntent, en_c: str, zh_c: str, replace_same_cat: bool) -> None:
    if replace_same_cat:
        cat = _stop_category(en_c)
        if cat != "other":
            for i in range(len(intent.stop_conditions_en) - 1, -1, -1):
                if _stop_category(intent.stop_conditions_en[i]) == cat:
                    intent.stop_conditions_en[i] = en_c
                    intent.stop_conditions_zh[i] = zh_c
                    return
    if en_c not in intent.stop_conditions_en:
        intent.stop_conditions_en.append(en_c)
        intent.stop_conditions_zh.append(zh_c)


def _undo_last_mutation(intent: ParsedIntent, mutations: list[tuple[str, Any]]) -> bool:
    if not mutations:
        return False
    kind, payload = mutations.pop()
    if kind == "main_action":
        if payload in intent.main_actions:
            intent.main_actions.remove(payload)
        return True
    if kind == "whenever":
        if payload in intent.whenever_rules:
            intent.whenever_rules.remove(payload)
        return True
    if kind == "on_stamina_low":
        if payload in intent.on_stamina_low:
            intent.on_stamina_low.remove(payload)
        return True
    if kind == "on_storage_full":
        if payload in intent.on_storage_full:
            intent.on_storage_full.remove(payload)
        return True
    if kind == "finally":
        for fa in payload:
            if fa in intent.finally_actions:
                intent.finally_actions.remove(fa)
        return True
    if kind == "stop":
        for en_c in payload:
            if en_c in intent.stop_conditions_en:
                idx = intent.stop_conditions_en.index(en_c)
                intent.stop_conditions_en.pop(idx)
                intent.stop_conditions_zh.pop(idx)
        return True
    if kind == "keep_stamina":
        intent.keep_stamina = payload
        return True
    if kind == "schedule":
        intent.schedule_en, intent.schedule_zh = payload
        return True
    if kind == "team_orphan":
        if payload in intent.orphan_teams:
            intent.orphan_teams.remove(payload)
        return True
    if kind == "team_bound":
        act, prev_team = payload
        act.team = prev_team
        return True
    if kind == "bonuses":
        act, prev_bonuses = payload
        act.bonuses = prev_bonuses
        return True
    if kind == "buffs":
        act, prev_buffs = payload
        act.buffs = prev_buffs
        return True
    if kind == "repeat_count":
        intent.repeat_count, intent.loop_explicit = payload
        return True
    return False


def _parse_freeform_chinese(text: str) -> ParsedIntent:
    norm = _normalize_colloquial_chinese(text)
    intent = ParsedIntent()

    if _LOOP_HINT_RE.search(norm):
        intent.loop_explicit = True
    if _ONCE_HINT_RE.search(norm):
        intent.loop_explicit = False

    clauses = _split_clauses(norm)
    in_finally_tail = False
    pending_correction = False
    mutations: list[tuple[str, Any]] = []

    for clause in clauses:
        c = clause.strip()
        if not c or _FILLER_ONLY_RE.match(c):
            continue

        # 0a. Total abort ("算了全不要了" / "算了不刷了")
        if _TOTAL_ABORT_RE.match(c):
            intent.main_actions.clear()
            intent.whenever_rules.clear()
            intent.on_stamina_low.clear()
            intent.on_storage_full.clear()
            intent.finally_actions.clear()
            intent.stop_conditions_en.clear()
            intent.stop_conditions_zh.clear()
            intent.orphan_teams.clear()
            intent.keep_stamina = None
            intent.repeat_count = None
            mutations.clear()
            continue

        # 0b. Single-step retraction / undo ("算了没事了" / "算了不用了" / "撤销上一句" / "前面那个不要了")
        if _UNDO_LAST_RE.match(c):
            _undo_last_mutation(intent, mutations)
            continue

        # 0c. Explicit negative / cancellation clauses (remove earlier state too!)
        if re.search(r"(?:别关|不要关|不用关|不关|取消关)\s*(?:模拟器|游戏)", c):
            intent.forbid_shutdown = True
            intent.finally_actions = [a for a in intent.finally_actions if a.kind != "shutdown"]
            continue
        if re.search(r"(?:别回|不要回|不用回|不回|取消回)\s*庭院", c):
            intent.forbid_return_courtyard = True
            intent.finally_actions = [a for a in intent.finally_actions if a.kind != "return_courtyard"]
            continue

        # Cancel team ("算了不用它了" / "不用这个阵容了" / "不换阵容了" / "取消阵容" / "不用默认/探索了")
        if re.search(
            r"^(?:算了|还是)?[，,]?\s*(?:不用|不要|别用|不换|取消|去掉)\s*(?:它|这个|那个|刚才那个|上面那个|前面那个|该)?\s*(?:阵容|队伍|队|御魂预设|预设)?了?$",
            c,
        ) or re.search(r"^(?:算了|还是)?[，,]?\s*(?:阵容|队伍)(?:不用|不要|取消)了?$", c):
            if intent.orphan_teams:
                intent.orphan_teams.pop()
            elif intent.main_actions and intent.main_actions[-1].team:
                prev_t = intent.main_actions[-1].team
                intent.main_actions[-1].team = None
                mutations.append(("team_bound", (intent.main_actions[-1], prev_t)))
            continue

        # Cancel specific named team ("不用默认/探索了" / "别用默认里的探索阵容了")
        if re.match(r"^(?:算了|还是)?[，,]?\s*(?:不用|不要|别用)\s*.+", c):
            neg_inner = re.sub(r"^(?:算了|还是)?[，,]?\s*(?:不用|不要|别用)\s*", "", c).rstrip("了啦吧")
            _, neg_team = _extract_team("用" + neg_inner)
            if neg_team:
                intent.orphan_teams = [ot for ot in intent.orphan_teams if ot[0] != neg_team]
                for a in intent.main_actions:
                    if a.team == neg_team:
                        a.team = None
                continue

        # Cancel bonuses ("算了不开加成了" / "不开御魂加成" / "取消加成")
        if re.search(r"(?:不开|不用|不要|别开|取消|关掉)\s*(?:御魂|经验|金币|觉醒)?加成", c):
            if intent.main_actions:
                prev_b = list(intent.main_actions[-1].bonuses)
                intent.main_actions[-1].bonuses = []
                mutations.append(("bonuses", (intent.main_actions[-1], prev_b)))
            continue

        # Cancel keep stamina ("算了不留体力了" / "不用留体力了" / "取消保留体力")
        if re.search(r"(?:不留|不用留|不要留|别留|取消保留)\s*(?:体力|体)", c):
            prev_k = intent.keep_stamina
            intent.keep_stamina = None
            mutations.append(("keep_stamina", prev_k))
            continue

        # Cancel duration / stop limits ("算了不限时长了" / "取消时长限制" / "不设上限了")
        if re.search(r"(?:不限时长|不限时间|取消时长|取消时间限制|不设上限|取消上限|不用停)", c):
            if "上限" in c or "不用停" in c:
                intent.stop_conditions_en.clear()
                intent.stop_conditions_zh.clear()
            else:
                kept = [
                    (en, zh)
                    for en, zh in zip(intent.stop_conditions_en, intent.stop_conditions_zh)
                    if _stop_category(en) != "duration"
                ]
                intent.stop_conditions_en = [x[0] for x in kept]
                intent.stop_conditions_zh = [x[1] for x in kept]
            continue

        # Cancel a specific task ("算了不用清突破了" / "突破不要了" / "别刷探索了" / "不是魂土")
        m_neg_task = re.match(
            r"^(?:算了|还是|其实)?[，,]?\s*(?:不是|不要|不用|别|不打|不刷|不清|取消|去掉)\s*(?:去|清|打|刷)?\s*(突破|个突|清突|结界突破|探索|困28|魂土|挖土|神罚|魂王|魂十|御魂|觉醒|秘闻|悬赏)了?$",
            c,
        ) or re.match(
            r"^(?:算了|还是|其实)?[，,]?\s*(突破|个突|结界突破|探索|困28|魂土|神罚|魂王|魂十|御魂|觉醒|秘闻|悬赏)\s*(?:不要了|不用了|不打了|不刷了|不清了|取消|算了)$",
            c,
        )
        if m_neg_task:
            tok = m_neg_task.group(1)
            if tok in ("突破", "个突", "清突", "结界突破"):
                intent.main_actions = [a for a in intent.main_actions if a.kind != "raid"]
                intent.whenever_rules = [r for r in intent.whenever_rules if r.action.kind != "raid"]
            elif tok in ("探索", "困28"):
                intent.main_actions = [a for a in intent.main_actions if a.kind != "explore"]
            elif tok in ("魂土", "挖土", "神罚", "魂王", "魂十", "御魂"):
                # If rejecting bare default 魂土 during clarification ("不是魂土"), mark pending soul choice cleanly
                if tok == "魂土" and any(a.needs_soul_choice for a in intent.main_actions):
                    pass
                else:
                    intent.main_actions = [
                        a for a in intent.main_actions if a.kind not in ("orochi", "himiko", "sea", "sougenbi")
                    ]
            elif tok == "觉醒":
                intent.main_actions = [a for a in intent.main_actions if a.kind != "awaken"]
            elif tok == "秘闻":
                intent.main_actions = [a for a in intent.main_actions if a.kind != "secret"]
            elif tok == "悬赏":
                intent.main_actions = [a for a in intent.main_actions if a.kind != "wanted"]
            continue

        # Pure execution-mode hints already captured globally (e.g. "仅执行1轮", "只跑一次", "一直循环")
        if (
            re.fullmatch(r"(?:仅|只)?(?:执行|跑|刷|打)?\s*(?:1|一)\s*(?:轮|次|遍)(?:即可|就行)?", c)
            or _ONCE_HINT_RE.fullmatch(c)
            or _LOOP_HINT_RE.fullmatch(c)
        ):
            continue

        # Standalone correction bridge ("不对" / "说错了" -> next clause is a correction)
        if _CORRECTION_BRIDGE_RE.match(c) and (intent.main_actions or intent.orphan_teams or intent.stop_conditions_en):
            pending_correction = True
            continue

        # Detect self-correction prefix ("算了还是换成...", "不对改成...", "换成...")
        is_correction = pending_correction
        pending_correction = False
        c_core = c
        m_corr = _CORRECTION_LEAD_RE.match(c)
        if m_corr and (intent.main_actions or intent.orphan_teams or intent.stop_conditions_en or intent.keep_stamina is not None or intent.schedule_en):
            cand_core = c[m_corr.end() :].strip()
            if cand_core:
                is_correction = True
                c_core = cand_core

        # Explicit duration mode preference: net active time vs total time with anti-detection breaks
        if _NET_DURATION_RE.search(c_core):
            intent.duration_mode_explicit = "net"
            c_core = _NET_DURATION_RE.sub(" ", c_core).strip(" ，,。")
            if not c_core or _FILLER_ONLY_RE.match(c_core):
                continue
        elif _WALL_DURATION_RE.search(c_core):
            intent.duration_mode_explicit = "wall"
            c_core = _WALL_DURATION_RE.sub(" ", c_core).strip(" ，,。")
            if not c_core or _FILLER_ONLY_RE.match(c_core):
                continue

        # Explicit fixed repeat count: "重复3轮" / "循环5遍"
        m_rep = _REPEAT_COUNT_RE.search(c_core)
        if m_rep:
            mutations.append(("repeat_count", (intent.repeat_count, intent.loop_explicit)))
            intent.repeat_count = int(m_rep.group(1))
            intent.loop_explicit = True
            c_core = (c_core[: m_rep.start()] + " " + c_core[m_rep.end() :]).strip(" ，,。")
            if not c_core or _FILLER_ONLY_RE.match(c_core):
                continue

        # Schedule profile
        m_sched = re.search(r"(保守|轻度|标准|中度|高强|重度|活动)\s*(?:节奏|模式)?", c_core)
        if m_sched and len(c_core) <= 12 and not re.search(
            r"(?:探索|困28|狗粮|突破|个突|清突|魂土|挖土|魂11|魂12|魂10|神罚|觉醒|御魂|秘闻|悬赏)", c_core
        ):
            mutations.append(("schedule", (intent.schedule_en, intent.schedule_zh)))
            key = m_sched.group(1)
            intent.schedule_en = _SCHEDULE_MAP[key]
            intent.schedule_zh = {"light": "保守", "medium": "标准", "heavy": "高强"}[intent.schedule_en]
            continue

        # Keep stamina reserve: "体力至少留300" / "留300体力" / "保留500体"
        m_keep = re.search(r"(?:体力)?(?:至少|最少|记得|要)?(?:保留|留着|留)\s*(\d+)\s*(?:体力|体)?", c_core)
        if m_keep and (
            "体力" in c_core
            or "留体" in c_core
            or re.search(r"(?:保留|留着|留)\s*\d+\s*体", c_core)
            or re.search(r"(?:至少留|最少留|保留)\s*\d+$", c_core)
        ):
            if "券" not in c_core:
                mutations.append(("keep_stamina", intent.keep_stamina))
                intent.keep_stamina = int(m_keep.group(1))
                rem = (c_core[: m_keep.start()] + " " + c_core[m_keep.end() :]).strip(" ，,。")
                if not rem or _FILLER_ONLY_RE.match(rem):
                    continue
                c_core = rem

        # Whenever / event-triggered rules: "突破券满了就去清突破" / "体力不够就停" / "御魂满了就回庭院"
        m_when = re.match(
            r"^(?:如果|要是|一旦|每当|当)?\s*(突破券满|券满|满券|突破券已满|30张券|体力不足|体力不够|没体力|御魂满|御魂已满|御魂上限|满仓)(?:了|时|的时候)?\s*[，,]?\s*(?:就|直接|自动)?\s*(.+)$",
            c_core,
        )
        if m_when:
            trig_raw = m_when.group(1)
            body_raw = m_when.group(2).strip()
            body_clean, when_stops = _extract_inline_stop_conditions(body_raw)
            act = _parse_action_from_clause(body_clean if when_stops else body_raw)
            if act is None and when_stops:
                act = _parse_action_from_clause(body_raw)
                when_stops = []
            added_stops: list[str] = []
            for en_c, zh_c in when_stops:
                if en_c not in intent.stop_conditions_en:
                    intent.stop_conditions_en.append(en_c)
                    intent.stop_conditions_zh.append(zh_c)
                    added_stops.append(en_c)
            if added_stops:
                mutations.append(("stop", added_stops))
            if act is None and "券" in trig_raw and re.search(r"(?:清完|清光|清掉|打完|全打|打光)", body_raw):
                raid_rest, raid_team = _extract_team(body_raw)
                raid_res = _compute_action_residual(raid_rest, [r"(?:清完|清光|清掉|打完|全打|打光)"])
                act = ActionIntent(
                    kind="raid",
                    team=raid_team,
                    until_cond_en="tickets empty",
                    until_cond_zh="券空",
                    raw_clause=c,
                    residual_text=raid_res,
                )
            if act is None and re.search(r"(?:停|停止|结束|收工)", body_raw):
                stop_res = _compute_action_residual(body_raw, [r"(?:停止|停下来|结束|收工|停)"])
                act = ActionIntent(kind="stop", raw_clause=c, residual_text=stop_res)
            if act is not None:
                if act.residual_text and act.residual_text not in intent.unrecognized_clauses:
                    intent.unrecognized_clauses.append(act.residual_text)
                if "券" in trig_raw:
                    rule = RuleIntent(
                        trigger_en="tickets full",
                        trigger_zh="突破券满了",
                        is_event_handler=False,
                        action=act,
                        raw_clause=c,
                    )
                    intent.whenever_rules.append(rule)
                    mutations.append(("whenever", rule))
                elif "体力" in trig_raw:
                    intent.on_stamina_low.append(act)
                    mutations.append(("on_stamina_low", act))
                else:
                    intent.on_storage_full.append(act)
                    mutations.append(("on_storage_full", act))
                continue

        # Finally / cleanup clauses: "结束后回庭院关模拟器" / "完事关模拟器" / "最后回庭院"
        m_fin = re.match(
            r"^(?:结束后|结束时|最后|完事后|完事|完了|打完后|刷完后|停了以后|停止后)\s*(.+)$",
            c_core,
        )
        if m_fin:
            in_finally_tail = True
            tail = m_fin.group(1).strip()
            added_fin: list[ActionIntent] = []
            matched_util = False
            if re.search(r"(?:回庭院|返回庭院|回到庭院|回主页)", tail) and not intent.forbid_return_courtyard:
                fa = ActionIntent(kind="return_courtyard", raw_clause=c)
                intent.finally_actions.append(fa)
                added_fin.append(fa)
                matched_util = True
            if re.search(r"(?:关模拟器|关闭模拟器|退模拟器|退出模拟器|关掉模拟器)", tail) and not intent.forbid_shutdown:
                fa = ActionIntent(kind="shutdown", raw_clause=c)
                intent.finally_actions.append(fa)
                added_fin.append(fa)
                matched_util = True
            if matched_util:
                fin_res = _compute_action_residual(
                    tail,
                    [r"(?:回庭院|返回庭院|回到庭院|回主页|关模拟器|关闭模拟器|退模拟器|退出模拟器|关掉模拟器)"],
                )
                if fin_res and fin_res not in intent.unrecognized_clauses:
                    intent.unrecognized_clauses.append(fin_res)
            if not added_fin:
                act = _parse_action_from_clause(tail)
                if act is not None:
                    if act.residual_text and act.residual_text not in intent.unrecognized_clauses:
                        intent.unrecognized_clauses.append(act.residual_text)
                    intent.finally_actions.append(act)
                    added_fin.append(act)
            if added_fin:
                mutations.append(("finally", added_fin))
                continue

        # Standalone return_courtyard / shutdown (always goes to finally)
        if re.search(r"(?:回庭院|返回庭院|回到庭院|回主页|关模拟器|关闭模拟器|退模拟器|退出模拟器|关掉模拟器)", c_core):
            added_fin = []
            if re.search(r"(?:回庭院|返回庭院|回到庭院|回主页)", c_core) and not intent.forbid_return_courtyard:
                fa = ActionIntent(kind="return_courtyard", raw_clause=c)
                intent.finally_actions.append(fa)
                added_fin.append(fa)
            if re.search(r"(?:关模拟器|关闭模拟器|退模拟器|退出模拟器|关掉模拟器)", c_core) and not intent.forbid_shutdown:
                fa = ActionIntent(kind="shutdown", raw_clause=c)
                intent.finally_actions.append(fa)
                added_fin.append(fa)
            if added_fin:
                fin_res = _compute_action_residual(
                    c_core,
                    [r"(?:回庭院|返回庭院|回到庭院|回主页|关模拟器|关闭模拟器|退模拟器|退出模拟器|关掉模拟器)"],
                )
                if fin_res and fin_res not in intent.unrecognized_clauses:
                    intent.unrecognized_clauses.append(fin_res)
                mutations.append(("finally", added_fin))
                continue

        # Correction-only count update: "不对改成50场" / "改成3章" / bare supplement "3章"
        m_cnt_only = re.fullmatch(r"(?:每次|刷|打)?\s*(\d+)\s*(章|轮|波|场|次|把|局)(?:吧)?", c_core)
        if m_cnt_only and intent.main_actions:
            target_act = intent.main_actions[-1]
            if is_correction or target_act.count_num is None:
                unit_map = {
                    "章": "chapters",
                    "轮": "rounds",
                    "波": "rounds",
                    "场": "battles",
                    "次": "battles",
                    "把": "battles",
                    "局": "battles",
                }
                target_act.count_num = int(m_cnt_only.group(1))
                target_act.count_unit = unit_map[m_cnt_only.group(2)]
                continue

        # Stop conditions (when not attached to a specific action)
        if not re.search(
            r"(?:探索|狗粮|困28|困难28|普通28|困二十八|突破|个突|清突|结界|魂土|挖土|刷土|魂11|魂十一|神罚|魂王|魂12|魂十二|魂十|魂10|八岐大蛇|大蛇|日轮|卑弥呼|日蚀|永生之海|业原火|觉醒|秘闻|悬赏|式神挑战)",
            c_core,
        ):
            stops, unmatched_stops = _parse_stop_conditions_with_residual(c_core)
            if stops:
                added_stops = []
                for en_c, zh_c in stops:
                    _upsert_stop(intent, en_c, zh_c, replace_same_cat=is_correction)
                    added_stops.append(en_c)
                if added_stops:
                    mutations.append(("stop", added_stops))
                for u_stop in unmatched_stops:
                    if u_stop and u_stop not in intent.unrecognized_clauses:
                        intent.unrecognized_clauses.append(u_stop)
                continue

        # Standalone team clause FIRST (handles both original and correction like "算了还是换成常用/快刷队")
        team_probe = c if not is_correction else ("用" + c_core if not re.match(r"^(?:用|使用|选|带|切|换|上|阵容|队伍)", c_core) else c_core)
        team_rest, early_team = _extract_team(team_probe)
        if early_team and (
            not team_rest.strip(" ，,。吧啦呀")
            or _FILLER_ONLY_RE.match(team_rest.strip(" ，,。吧啦呀"))
        ):
            if is_correction and intent.main_actions:
                # Overwrite latest team cleanly
                if intent.orphan_teams:
                    intent.orphan_teams[-1] = (early_team, c)
                else:
                    prev_t = intent.main_actions[-1].team
                    intent.main_actions[-1].team = early_team
                    mutations.append(("team_bound", (intent.main_actions[-1], prev_t)))
            else:
                ot = (early_team, c)
                intent.orphan_teams.append(ot)
                mutations.append(("team_orphan", ot))
            continue

        # Action clause (also extract inline stop conditions like "刷两个小时困28" / "挂到23:30探索")
        c_action, inline_stops = _extract_inline_stop_conditions(c_core)
        act = _parse_action_from_clause(c_action if inline_stops else c_core)
        if act is None and inline_stops:
            act = _parse_action_from_clause(c_core)
            inline_stops = []
        if act is not None:
            if act.residual_text and act.residual_text not in intent.unrecognized_clauses:
                intent.unrecognized_clauses.append(act.residual_text)
            # secret / challenge / wanted do not accept inline `until`/`while`; promote to global `stop when`
            if act.kind in ("secret", "challenge", "wanted") and act.until_cond_en:
                _upsert_stop(intent, act.until_cond_en, act.until_cond_zh or act.until_cond_en, replace_same_cat=is_correction)
                mutations.append(("stop", [act.until_cond_en]))
                act.until_cond_en = None
                act.until_cond_zh = None
            added_stops = []
            for en_c, zh_c in inline_stops:
                _upsert_stop(intent, en_c, zh_c, replace_same_cat=is_correction)
                added_stops.append(en_c)
            if added_stops:
                mutations.append(("stop", added_stops))

            # Case A: Refine an earlier ambiguous bare "御魂" when user supplements a concrete soul stage ("神罚"/"日轮")
            ambig_soul = next((a for a in reversed(intent.main_actions) if a.needs_soul_choice), None)
            if ambig_soul is not None and act.kind in ("orochi", "himiko", "sea", "sougenbi") and not act.needs_soul_choice:
                ambig_soul.kind = act.kind
                ambig_soul.stage = act.stage
                ambig_soul.needs_soul_choice = False
                if act.team:
                    ambig_soul.team = act.team
                if act.bonuses:
                    ambig_soul.bonuses = act.bonuses
                if act.count_num is not None:
                    ambig_soul.count_num = act.count_num
                    ambig_soul.count_unit = act.count_unit
                continue

            # Case B: Explicit self-correction replaces the latest main action in place (inheriting unspecified modifiers)
            if is_correction and intent.main_actions and not in_finally_tail:
                prev_act = intent.main_actions[-1]
                if act.team is None and prev_act.team:
                    act.team = prev_act.team
                if not act.bonuses and prev_act.bonuses and act.kind == prev_act.kind:
                    act.bonuses = list(prev_act.bonuses)
                if act.count_num is None and prev_act.count_num is not None and act.kind in ("orochi", "himiko", "sea", "sougenbi", prev_act.kind):
                    act.count_num = prev_act.count_num
                    act.count_unit = prev_act.count_unit
                intent.main_actions[-1] = act
                mutations.append(("main_action", act))
                continue

            if in_finally_tail and act.kind in ("return_courtyard", "shutdown", "wait", "log"):
                intent.finally_actions.append(act)
                mutations.append(("finally", [act]))
            else:
                intent.main_actions.append(act)
                mutations.append(("main_action", act))
            continue

        # Standalone team clause fallback
        team_rem, orphan_team = _extract_team(c_core)
        if orphan_team:
            ot = (orphan_team, c)
            intent.orphan_teams.append(ot)
            mutations.append(("team_orphan", ot))
            team_res = _compute_action_residual(team_rem, [])
            if team_res and team_res not in intent.unrecognized_clauses:
                intent.unrecognized_clauses.append(team_res)
            continue

        # Standalone bonus clause attached to previous action if unambiguous
        bonus_rem, orphan_bonuses = _extract_bonuses(c_core)
        if orphan_bonuses and len(intent.main_actions) >= 1:
            target = intent.main_actions[-1]
            prev_b = list(target.bonuses)
            for b in orphan_bonuses:
                if b not in target.bonuses:
                    target.bonuses.append(b)
            mutations.append(("bonuses", (target, prev_b)))
            bonus_res = _compute_action_residual(bonus_rem, [])
            if bonus_res and bonus_res not in intent.unrecognized_clauses:
                intent.unrecognized_clauses.append(bonus_res)
            continue

        # Standalone explore buff filter attached to single explore action
        buff_rem, orphan_buffs = _extract_explore_buffs(c_core)
        if orphan_buffs:
            explore_acts = [a for a in intent.main_actions if a.kind == "explore"]
            if len(explore_acts) == 1:
                prev_bf = list(explore_acts[0].buffs)
                explore_acts[0].buffs = orphan_buffs
                mutations.append(("buffs", (explore_acts[0], prev_bf)))
                buff_res = _compute_action_residual(buff_rem, [])
                if buff_res and buff_res not in intent.unrecognized_clauses:
                    intent.unrecognized_clauses.append(buff_res)
                continue

        # Standalone raid modifiers ("留5张券" / "每个目标最多打3次") attached to latest raid action
        m_leave_only = re.search(r"(?:留|保留)\s*(\d+)\s*张?(?:突破)?券", c_core)
        m_att_only = re.search(r"(?:每个(?:目标)?(?:最多)?(?:打|重试|尝试)|重试|最多打|尝试)\s*(\d+)\s*次", c_core)
        if m_leave_only or m_att_only:
            raid_acts = [a for a in intent.main_actions if a.kind == "raid"] + [
                r.action for r in intent.whenever_rules if r.action.kind == "raid"
            ]
            if raid_acts:
                target_raid = raid_acts[-1]
                raid_mod_rem = c_core
                if m_leave_only:
                    target_raid.leave_tickets = int(m_leave_only.group(1))
                    raid_mod_rem = re.sub(r"(?:留|保留)\s*\d+\s*张?(?:突破)?券", " ", raid_mod_rem)
                if m_att_only:
                    target_raid.attempts = int(m_att_only.group(1))
                    raid_mod_rem = re.sub(
                        r"(?:每个(?:目标)?(?:最多)?(?:打|重试|尝试)|重试|最多打|尝试)\s*\d+\s*次",
                        " ",
                        raid_mod_rem,
                    )
                mod_res = _compute_action_residual(raid_mod_rem, [])
                if mod_res and mod_res not in intent.unrecognized_clauses:
                    intent.unrecognized_clauses.append(mod_res)
                continue

        # Anything else: keep conservatively as unrecognized fragment!
        unrec_frag = c_core.strip(" ，,。；;：:") or c
        if unrec_frag not in intent.unrecognized_clauses:
            intent.unrecognized_clauses.append(unrec_frag)

    # Deduplicate finally actions preserving order
    seen_fin: set[str] = set()
    dedup_fin: list[ActionIntent] = []
    for fa in intent.finally_actions:
        key = f"{fa.kind}:{fa.team or ''}:{fa.wait_duration or ''}"
        if key not in seen_fin:
            seen_fin.add(key)
            dedup_fin.append(fa)
    intent.finally_actions = dedup_fin

    # If there is 1+ orphan teams and 1 main action, bind the latest orphan team cleanly
    if intent.orphan_teams and len(intent.main_actions) == 1:
        latest_team = intent.orphan_teams[-1][0]
        intent.orphan_teams.clear()
        intent.main_actions[0].team = latest_team

    return intent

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
