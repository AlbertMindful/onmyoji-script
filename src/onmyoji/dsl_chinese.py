"""Zero-barrier Chinese natural-language frontend for `.oas` scripts.

Lowers idiomatic Chinese scripts into the standard high-level `.oas` DSL
(`dsl_frontend.py`) while keeping exact source line numbers for diagnostics
and inheriting 100% of the runtime semantics (stamina budgets, `whenever`
guards, `keep` reserve, `on stamina_low`, `on storage_full`, `finally`,
and explicit stop clauses on `explore`).
"""

from __future__ import annotations

import re
from typing import Optional

from onmyoji.dsl_frontend import HighLevelSyntaxError

_CJK_RE = re.compile(r"[\u4e00-\u9fff]")

_CHINESE_LINE_PREFIXES: tuple[str, ...] = (
    "节奏",
    "采用",
    "标准节奏",
    "保守节奏",
    "高强节奏",
    "最多跑",
    "最多花",
    "最多打",
    "跑满",
    "花满",
    "花掉",
    "耗体满",
    "超过",
    "到 ",
    "停止",
    "停于",
    "至少留",
    "至少保留",
    "保留",
    "留体",
    "循环",
    "一直循环",
    "重复",
    "每当",
    "一旦",
    "如果",
    "要是",
    "突破券满",
    "券满",
    "满券",
    "体力不足",
    "体力不够",
    "没体力",
    "御魂满",
    "结束后",
    "结束时",
    "最后",
    "完事后",
    "完了",
    "用 ",
    '用"',
    "用'",
    "用“",
    "用「",
    "使用",
    "先用",
    "改用",
    "开 ",
    "开启",
    "刷",
    "去刷",
    "先刷",
    "探索",
    "困难探索",
    "普通探索",
    "突破",
    "结界突破",
    "清突破",
    "清完突破",
    "清完结界突破",
    "八岐大蛇",
    "魂土",
    "神罚",
    "魂王",
    "魂十",
    "日轮",
    "永生之海",
    "业原火",
    "觉醒",
    "秘闻",
    "式神挑战",
    "悬赏",
    "换御魂",
    "装备御魂",
    "回庭院",
    "返回庭院",
    "关模拟器",
    "关闭模拟器",
    "等待",
    "等 ",
    "提示",
    "记录",
    "打印",
)

_SCHEDULE_MAP: dict[str, str] = {
    "保守": "light",
    "轻度": "light",
    "标准": "medium",
    "中度": "medium",
    "自动": "medium",
    "高强": "heavy",
    "重度": "heavy",
    "活动": "heavy",
}

_BONUS_MAP: dict[str, str] = {
    "经验100": "exp100",
    "100经验": "exp100",
    "经验50": "exp50",
    "50经验": "exp50",
    "金币100": "coin100",
    "100金币": "coin100",
    "金币50": "coin50",
    "50金币": "coin50",
    "御魂": "soul",
    "御魂加成": "soul",
    "觉醒": "awakening",
    "觉醒加成": "awakening",
}

_BUFF_MAP: dict[str, str] = {
    "经验": "exp",
    "经验怪": "exp",
    "掉落": "drop",
    "掉落怪": "drop",
    "掉宝": "drop",
    "金币": "coin",
    "金币怪": "coin",
}

_ELEMENT_MAP: dict[str, str] = {
    "火": "fire",
    "火麒麟": "fire",
    "风": "wind",
    "风麒麟": "wind",
    "水": "water",
    "水麒麟": "water",
    "雷": "thunder",
    "雷麒麟": "thunder",
}


def _strip_comment(line: str) -> str:
    in_quote: Optional[str] = None
    escaped = False
    for i, ch in enumerate(line):
        if escaped:
            escaped = False
            continue
        if ch == "\\" and in_quote:
            escaped = True
            continue
        if in_quote:
            if ch == in_quote:
                in_quote = None
            continue
        if ch in ("'", '"', "“", "「", "『"):
            in_quote = {"“": "”", "「": "」", "『": "』"}.get(ch, ch)
            continue
        if ch == "#":
            return line[:i]
    return line


def _normalize_punct(text: str) -> str:
    """Normalize Chinese punctuation to ASCII equivalents."""
    repl = {
        "：": ":",
        "，": ",",
        "、": ",",
        "；": ";",
        "（": "(",
        "）": ")",
        "“": '"',
        "”": '"',
        "‘": "'",
        "’": "'",
        "「": '"',
        "」": '"',
        "『": '"',
        "』": '"',
        "　": " ",
    }
    return "".join(repl.get(ch, ch) for ch in text)


def _quote(val: str) -> str:
    clean = val.strip().strip('"').strip("'")
    escaped = clean.replace("\\", "\\\\").replace('"', '\\"')
    return f'"{escaped}"'


def _parse_duration_token(raw_num: str, raw_unit: str) -> str:
    unit = raw_unit.strip()
    if unit in ("小时", "时", "h", "H"):
        return f"{raw_num}h"
    if unit in ("分钟", "分", "m", "min"):
        return f"{raw_num}m"
    if unit in ("秒钟", "秒", "s"):
        return f"{raw_num}s"
    return f"{raw_num}m"


def _lower_chinese_condition(raw: str, lineno: int) -> str:
    """Lower a Chinese natural condition into high-level `.oas` condition syntax."""
    text = _normalize_punct(raw).strip()
    text = re.sub(r"(?:就停(?:止)?|停止|就结束|结束)$", "", text).strip()
    if not text:
        raise HighLevelSyntaxError(f"第 {lineno} 行：条件不能为空")

    # Split compound OR clauses: `或者` / `或` / `,`
    parts = [p.strip() for p in re.split(r"(?:\s*(?:,|或者|或)\s*)+", text) if p.strip()]
    if len(parts) > 1:
        lowered_parts = [_lower_single_condition(p, lineno) for p in parts]
        return " or ".join(lowered_parts)

    # Split compound AND clauses: `并且` / `而且` / `且`
    and_parts = [p.strip() for p in re.split(r"\s*(?:并且|而且|且)\s*", text) if p.strip()]
    if len(and_parts) > 1:
        lowered_parts = [_lower_single_condition(p, lineno) for p in and_parts]
        return " and ".join(lowered_parts)

    return _lower_single_condition(text, lineno)


def _lower_single_condition(part: str, lineno: int) -> str:
    s = part.strip()
    s = re.sub(r"^(?:如果|要是|一旦|每当|当)\s*", "", s).strip()
    s = re.sub(r"(?:了|(?<!小)时|的时候)$", "", s).strip()

    if s in ("突破券满", "券满", "满券", "突破券已满", "券已满"):
        return "tickets full"
    if s in ("突破券空", "券空", "券清零", "突破券清零", "突破券用完", "券用完", "打完", "清完"):
        return "tickets empty"
    if s in ("有突破券", "还有券", "突破券不为空"):
        return "has_tickets"
    if s in ("体力不足", "体力不够", "没体力", "体力空", "体力耗尽"):
        return "stamina_low"
    if s in ("御魂满", "御魂已满", "御魂上限"):
        return "storage_full"

    m_between = re.match(
        r"^(?:在\s*)?(\d{1,2}:\d{2})\s*(?:-|~|到|至)\s*(\d{1,2}:\d{2})(?:\s*之间)?$",
        s,
    )
    if m_between:
        return f"between {m_between.group(1)} and {m_between.group(2)}"

    m_after = re.match(r"^(?:到|超过|晚于)\s*(\d{1,2}:\d{2})$", s) or re.match(
        r"^(\d{1,2}:\d{2})\s*(?:后|之后|以后)$", s
    )
    if m_after:
        return f"after {m_after.group(1)}"

    m_before = re.match(r"^(?:早于|不到)\s*(\d{1,2}:\d{2})$", s) or re.match(
        r"^(\d{1,2}:\d{2})\s*(?:前|之前|以前)$", s
    )
    if m_before:
        return f"before {m_before.group(1)}"

    m_wall = re.match(
        r"^(?:真实(?:耗时|跑满|运行)|总(?:共跑|时长满?))\s*(?:>=|满|超过)?\s*(\d+(?:\.\d+)?)\s*(小时|时|分钟|分|秒钟|秒|h|m|s|min)$",
        s,
    )
    if m_wall:
        return f"wall_elapsed >= {_parse_duration_token(m_wall.group(1), m_wall.group(2))}"

    m_dur = re.match(
        r"^(?:最多跑|跑满|运行满?|耗时|活跃耗时)\s*(?:>=|超过|满)?\s*(\d+(?:\.\d+)?)\s*(小时|时|分钟|分|秒钟|秒|h|m|s|min)$",
        s,
    )
    if m_dur:
        return f"elapsed >= {_parse_duration_token(m_dur.group(1), m_dur.group(2))}"

    m_spent = re.match(
        r"^(?:最多花|花掉|花满|消耗|耗体满?|已耗体力)\s*(?:>=|超过|满)?\s*(\d+)\s*(?:体力|体)?$",
        s,
    )
    if m_spent:
        return f"spent >= {m_spent.group(1)} stamina"

    m_stam_lt = re.match(r"^(?:体力|剩余体力)\s*(?:少于|低于|<)\s*(\d+)\s*(?:体力|体)?$", s)
    if m_stam_lt:
        return f"stamina < {m_stam_lt.group(1)}"

    m_stam_le = re.match(r"^(?:体力|剩余体力)\s*(?:不超过|<=)\s*(\d+)\s*(?:体力|体)?$", s)
    if m_stam_le:
        return f"stamina <= {m_stam_le.group(1)}"

    m_tkt = re.match(r"^(?:突破券|券)\s*(>=|<=|==|!=|>|<|满|超过|少于|低于)\s*(\d+)\s*(?:张)?$", s)
    if m_tkt:
        op_map = {"满": ">=", "超过": ">=", "少于": "<", "低于": "<"}
        op = op_map.get(m_tkt.group(1), m_tkt.group(1))
        return f"tickets {op} {m_tkt.group(2)}"

    raise HighLevelSyntaxError(
        f"第 {lineno} 行：没看懂条件「{part}」，可以写成例如「最多跑 2小时」「花掉 1200体力」「突破券满了」或「到 23:30」"
    )


def _extract_team(text: str) -> tuple[str, Optional[str]]:
    """Extract `用/使用/带 <team>` from an action phrase."""
    m_q = re.search(r'(?:先|改)?(?:用|使用|带)\s*(["\'])(.+?)\1', text)
    if m_q:
        team = m_q.group(2).strip()
        rest = (text[: m_q.start()] + " " + text[m_q.end() :]).strip()
        return rest, team

    m_u = re.search(r"(?:先|改)?(?:用|使用|带)\s*([^\s,，、]+)", text)
    if m_u:
        candidate = m_u.group(1).strip()
        if candidate and candidate not in ("开", "开启", "刷", "去", "打", "探索", "突破"):
            rest = (text[: m_u.start()] + " " + text[m_u.end() :]).strip()
            return rest, candidate
    return text, None


def _extract_bonuses(text: str) -> tuple[str, list[str]]:
    """Extract `开/开启/加成 ...` bonus items."""
    bonuses: list[str] = []
    bonus_keys = sorted(_BONUS_MAP.keys(), key=len, reverse=True)
    bonus_alt = "|".join(re.escape(k) for k in bonus_keys)
    pattern = re.compile(
        rf"(?:开|开启|加成)\s*\(?\s*((?:(?:{bonus_alt})(?:\s*(?:和|与|,|\s)\s*)?)+)\s*\)?"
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


def _extract_until_or_while(text: str, lineno: int) -> tuple[str, Optional[tuple[str, str]]]:
    m_until = re.search(r"(?:直到|刷到|打到)\s*(.+)$", text)
    if m_until:
        cond = _lower_chinese_condition(m_until.group(1), lineno)
        return text[: m_until.start()].strip(), ("until", cond)
    return text, None


def _extract_count(text: str) -> tuple[str, Optional[tuple[int, str]]]:
    m = re.search(r"(\d+)\s*(章|轮|场|次)", text)
    if not m:
        return text, None
    num = int(m.group(1))
    unit_zh = m.group(2)
    unit_map = {"章": "chapters", "轮": "rounds", "场": "battles", "次": "battles"}
    rest = (text[: m.start()] + " " + text[m.end() :]).strip()
    return rest, (num, unit_map[unit_zh])


def _extract_explore_buffs(text: str) -> tuple[str, list[str]]:
    buffs: list[str] = []
    buff_keys = sorted(_BUFF_MAP.keys(), key=len, reverse=True)
    buff_alt = "|".join(re.escape(k) for k in buff_keys)
    m = re.search(
        rf"(?:只打|仅打|仅|打)\s*\(?\s*((?:(?:{buff_alt})(?:\s*(?:和|与|,|\s)\s*)?)+)\s*\)?",
        text,
    )
    if m:
        for tok in re.findall(buff_alt, m.group(1)):
            mapped = _BUFF_MAP[tok]
            if mapped not in buffs:
                buffs.append(mapped)
        rest = (text[: m.start()] + " " + text[m.end() :]).strip()
        return rest, buffs
    for tok in re.findall(buff_alt, text):
        mapped = _BUFF_MAP[tok]
        if mapped not in buffs:
            buffs.append(mapped)
    if buffs:
        text = re.sub(buff_alt, " ", text)
    return text, buffs


def _lower_chinese_action(raw: str, lineno: int) -> str:
    """Lower a single Chinese natural-language action phrase into high-level `.oas`."""
    text = _normalize_punct(raw).strip()
    text = text.strip(",").strip()
    if not text:
        return ""

    if text in ("回庭院", "返回庭院", "回到庭院"):
        return "return courtyard"
    if text in ("关模拟器", "关闭模拟器", "退出模拟器"):
        return "shutdown"

    m_wait = re.match(r"^(?:等待|等)\s*(\d+(?:\.\d+)?)\s*(小时|时|分钟|分|秒钟|秒|h|m|s|min)$", text)
    if m_wait:
        return f"wait {_parse_duration_token(m_wait.group(1), m_wait.group(2))}"

    m_log = re.match(r"^(?:提示|记录|打印)\s+(.+)$", text)
    if m_log:
        msg = m_log.group(1).strip()
        if msg.startswith(('"', "'", 'f"', "f'", 'F"', "F'")):
            return f"log {msg}"
        return f"log {_quote(msg)}"

    m_stop = re.match(r"^停止(?:\s+(.+))?$", text)
    if m_stop:
        reason = (m_stop.group(1) or "").strip()
        return f"stop {_quote(reason)}" if reason else 'stop "脚本停止"'

    m_equip = re.match(r"^(?:换御魂|装备御魂|切换阵容|换阵容)\s+(.+)$", text)
    if m_equip:
        return f"equip {_quote(m_equip.group(1))}"

    work = text
    work, cond_clause = _extract_until_or_while(work, lineno)
    work, bonuses = _extract_bonuses(work)
    work, team = _extract_team(work)

    leave_tickets: Optional[int] = None
    attempts: Optional[int] = None
    m_leave = re.search(r"(?:留|保留)\s*(\d+)\s*张?(?:突破)?券", work)
    if m_leave:
        leave_tickets = int(m_leave.group(1))
        work = (work[: m_leave.start()] + " " + work[m_leave.end() :]).strip()
    m_att = re.search(r"(?:重试|最多打|尝试)\s*(\d+)\s*次", work)
    if m_att:
        attempts = int(m_att.group(1))
        work = (work[: m_att.start()] + " " + work[m_att.end() :]).strip()

    work, count_clause = _extract_count(work)

    def _suffix_parts(*, allow_unit: Optional[tuple[str, ...]] = None) -> list[str]:
        parts: list[str] = []
        if team:
            parts.append(f"with {_quote(team)}")
        if bonuses:
            if len(bonuses) == 1:
                parts.append(f"bonus {bonuses[0]}")
            else:
                parts.append(f"bonus ({', '.join(bonuses)})")
        if count_clause is not None:
            num, unit = count_clause
            if allow_unit and unit not in allow_unit:
                unit = allow_unit[0]
            parts.append(f"for {num} {unit}")
        if cond_clause is not None:
            kw, expr = cond_clause
            parts.append(f"{kw} {expr}")
        return parts

    if "探索" in work:
        if count_clause is None and cond_clause is None:
            raise HighLevelSyntaxError(
                f"第 {lineno} 行：「探索」还没写刷多少，请在后面加上例如「2章」「10场」或「直到突破券满」"
            )
        diff = "normal" if "普通" in work else "hard"
        _, buffs = _extract_explore_buffs(work)
        parts = ["explore", diff]
        if buffs:
            parts.append(f"({', '.join(buffs)})")
        parts.extend(_suffix_parts(allow_unit=("chapters", "battles")))
        return " ".join(parts)

    if "突破" in work:
        parts = ["raid"]
        if team:
            parts.append(f"with {_quote(team)}")
        if bonuses:
            if len(bonuses) == 1:
                parts.append(f"bonus {bonuses[0]}")
            else:
                parts.append(f"bonus ({', '.join(bonuses)})")
        if attempts is not None:
            parts.append(f"attempts {attempts}")
        if leave_tickets is not None:
            parts.append(f"leave {leave_tickets} tickets")
        if count_clause is not None:
            num, unit = count_clause
            if unit not in ("rounds", "battles"):
                unit = "rounds"
            parts.append(f"for {num} {unit}")
        if cond_clause is not None:
            kw, expr = cond_clause
            parts.append(f"{kw} {expr}")
        elif count_clause is None and ("清完" in work or "清光" in work or "清" in work):
            parts.append("until tickets empty")
        return " ".join(parts)

    soul_shortcuts: list[tuple[str, str, Optional[str]]] = [
        ("魂土", "orochi", "悲鸣"),
        ("神罚", "orochi", "神罚"),
        ("魂王", "orochi", "神罚"),
        ("魂十", "orochi", "拾层"),
        ("八岐大蛇", "orochi", None),
        ("日轮之陨", "himiko", None),
        ("日轮", "himiko", None),
        ("永生之海", "sea", None),
        ("业原火", "sougenbi", None),
    ]
    for zh_name, cmd, fixed_stage in soul_shortcuts:
        if zh_name in work:
            stage = fixed_stage
            if stage is None:
                after = work.split(zh_name, 1)[1]
                m_st = re.search(r'(["\'])(.+?)\1', after)
                if m_st:
                    stage = m_st.group(2).strip()
                else:
                    cleaned = re.sub(r"[,()\s]+", " ", after).strip()
                    cleaned = re.sub(r"^(?:的|之)\s*", "", cleaned).strip()
                    if cleaned:
                        stage = cleaned.split()[0]
            parts = [cmd]
            if stage:
                parts.append(_quote(stage))
            parts.extend(_suffix_parts(allow_unit=("battles",)))
            return " ".join(parts)

    if "觉醒" in work:
        elem = None
        for zh_el, en_el in _ELEMENT_MAP.items():
            if zh_el in work:
                elem = en_el
                work = work.replace(zh_el, " ", 1)
                break
        after = work.split("觉醒", 1)[1]
        stage = None
        m_st = re.search(r'(["\'])(.+?)\1', after)
        if m_st:
            stage = m_st.group(2).strip()
        else:
            m_layer = re.search(r"([壹贰叁肆伍陆柒捌玖拾一二三四五六七八九十\d]+层)", after)
            if m_layer:
                stage = m_layer.group(1)
        parts = ["awaken"]
        if elem:
            parts.append(elem)
        if stage:
            parts.append(_quote(stage))
        parts.extend(_suffix_parts(allow_unit=("battles",)))
        return " ".join(parts)

    if "秘闻" in work:
        after = work.split("秘闻", 1)[1]
        stage = None
        m_st = re.search(r'(["\'])(.+?)\1', after)
        if m_st:
            stage = m_st.group(2).strip()
        else:
            cleaned = re.sub(r"[,()\s]+", " ", after).strip()
            if cleaned:
                stage = cleaned.split()[0]
        parts = ["secret"]
        if stage:
            parts.append(_quote(stage))
        parts.extend(_suffix_parts(allow_unit=("battles",)))
        return " ".join(parts)

    if "式神挑战" in work:
        after = work.split("式神挑战", 1)[1]
        quoted = [m.group(2) for m in re.finditer(r'(["\'])(.+?)\1', after)]
        parts = ["challenge"]
        for q in quoted[:2]:
            parts.append(_quote(q))
        parts.extend(_suffix_parts(allow_unit=("battles",)))
        return " ".join(parts)

    if "悬赏" in work:
        parts = ["wanted"]
        parts.extend(_suffix_parts(allow_unit=("battles",)))
        return " ".join(parts)

    raise HighLevelSyntaxError(
        f"第 {lineno} 行：没看懂这句「{raw.strip()}」，常见写法如「用 默认/探索 刷 2章 困难探索」「清完结界突破」「回庭院」"
    )


def _split_top_level_actions(text: str) -> list[str]:
    norm = _normalize_punct(text)
    parts = [p.strip() for p in re.split(r"\s*[,;]\s*", norm) if p.strip()]
    if len(parts) <= 1:
        return [text.strip()]
    standalone_markers = ("回庭院", "返回庭院", "关模拟器", "关闭模拟器", "等待", "提示", "记录", "打印")
    if all(any(p.startswith(m) for m in standalone_markers) for p in parts):
        return parts
    return [text.strip()]


def is_chinese_dsl(code: str) -> bool:
    """Detect whether `code` is written in the Chinese natural-language DSL."""
    if not code or not code.strip():
        return False
    for raw in code.splitlines():
        stripped = _strip_comment(raw).strip()
        if not stripped:
            continue
        if not _CJK_RE.search(stripped):
            continue
        if re.match(r"^[A-Za-z_]", stripped):
            continue
        if stripped.startswith(_CHINESE_LINE_PREFIXES):
            return True
        norm = _normalize_punct(stripped)
        if norm.startswith(_CHINESE_LINE_PREFIXES):
            return True
    return False


def transpile_chinese_dsl(code: str) -> str:
    """Transpile Chinese natural-language `.oas` source into standard high-level `.oas`."""
    out_lines: list[str] = []

    for lineno, raw in enumerate(code.splitlines(), start=1):
        expanded = raw.replace("\t", "    ")
        stripped_no_comment = _strip_comment(expanded).rstrip()
        if not stripped_no_comment.strip():
            out_lines.append("")
            continue

        indent_len = len(stripped_no_comment) - len(stripped_no_comment.lstrip(" "))
        indent = " " * indent_len
        body = stripped_no_comment.strip()
        norm = _normalize_punct(body)

        if re.match(r"^[A-Za-z_]", norm):
            out_lines.append(indent + body)
            continue

        m_sched = (
            re.match(r"^(?:节奏|托管节奏)\s*(保守|标准|高强|轻度|中度|重度|自动|活动)$", norm)
            or re.match(r"^(?:采用)?(保守|标准|高强|轻度|中度|重度|自动|活动)节奏$", norm)
        )
        if m_sched:
            out_lines.append(f"{indent}schedule {_SCHEDULE_MAP[m_sched.group(1)]}")
            continue

        m_keep = re.match(
            r"^(?:至少留|至少保留|保留|留体)\s*(\d+)\s*(?:体力|体)?(?:\s*,\s*(?:采用)?(保守|标准|高强|轻度|中度|重度|自动|活动)节奏?)?$",
            norm,
        )
        if m_keep:
            out_lines.append(f"{indent}keep {m_keep.group(1)} stamina")
            if m_keep.group(2):
                out_lines.append(f"{indent}schedule {_SCHEDULE_MAP[m_keep.group(2)]}")
            continue

        m_stop_prefix = re.match(r"^(?:停止条件\s*:|停于|停止当)\s*(.+)$", norm)
        if m_stop_prefix and not norm.endswith(":"):
            cond = _lower_chinese_condition(m_stop_prefix.group(1), lineno)
            out_lines.append(f"{indent}stop when {cond}")
            continue

        if (
            indent_len == 0
            and (
                norm.startswith(("最多跑", "最多花", "跑满", "花掉", "耗体满", "超过 ", "到 "))
                or norm.endswith(("就停", "就停止"))
            )
            and not norm.endswith(":")
        ):
            cond = _lower_chinese_condition(norm, lineno)
            out_lines.append(f"{indent}stop when {cond}")
            continue

        m_rep = re.match(r"^(?:一直)?(?:循环|重复)(?:\s*(\d+)\s*次?)?\s*:$", norm)
        if m_rep:
            if m_rep.group(1):
                out_lines.append(f"{indent}repeat {m_rep.group(1)}:")
            else:
                out_lines.append(f"{indent}repeat:")
            continue

        m_fin_block = re.match(r"^(?:结束后|结束时|最后|完事后|完了)\s*:$", norm)
        if m_fin_block:
            out_lines.append(f"{indent}finally:")
            continue

        m_fin_inline = re.match(r"^(?:结束后|结束时|最后|完事后|完了)\s*[, ]*\s*(.+)$", norm)
        if m_fin_inline and indent_len == 0:
            actions = _split_top_level_actions(m_fin_inline.group(1))
            out_lines.append("finally:")
            for act in actions:
                out_lines.append(f"    {_lower_chinese_action(act, lineno)}")
            continue

        if indent_len > 0:
            m_inline_fb = re.match(
                r"^(?:如果|要是)?(御魂满|御魂已满|体力不足|体力不够)(?:了)?\s*(?:就|时\s*->|->)\s*(.+)$",
                norm,
            )
            if m_inline_fb:
                ev_key = "storage_full" if "御魂" in m_inline_fb.group(1) else "stamina_low"
                act_text = re.sub(r"^(?:改去|改|去|先)\s*", "", m_inline_fb.group(2)).strip()
                out_lines.append(f"{indent}on {ev_key} -> {_lower_chinese_action(act_text, lineno)}")
                continue

        m_block_cond = re.match(r"^(.+?)(?:就|时)?\s*:$", norm)
        if m_block_cond and indent_len == 0:
            raw_cond = m_block_cond.group(1).strip()
            lowered_cond = _lower_chinese_condition(raw_cond, lineno)
            if lowered_cond == "stamina_low":
                out_lines.append("on stamina_low:")
            else:
                out_lines.append(f"whenever {lowered_cond}:")
            continue

        m_inline_when = re.match(
            r"^(?:如果|要是|一旦|每当)?(突破券满了|券满了|满券|突破券满|体力不足|体力不够了|体力不够)\s*就\s*(.+)$",
            norm,
        )
        if m_inline_when and indent_len == 0:
            lowered_cond = _lower_chinese_condition(m_inline_when.group(1), lineno)
            act_text = re.sub(r"^(?:去|先)\s*", "", m_inline_when.group(2)).strip()
            header = "on stamina_low:" if lowered_cond == "stamina_low" else f"whenever {lowered_cond}:"
            out_lines.append(header)
            out_lines.append(f"    {_lower_chinese_action(act_text, lineno)}")
            continue

        out_lines.append(f"{indent}{_lower_chinese_action(body, lineno)}")

    return "\n".join(out_lines) + "\n"
