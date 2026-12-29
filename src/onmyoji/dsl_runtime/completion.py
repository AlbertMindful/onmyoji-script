"""Code completion, live parameter hints, and built-in DSL API documentation."""

from __future__ import annotations

import ast
from dataclasses import dataclass
import re
from typing import Optional

# ---------------------------------------------------------------------------
# Code completion & live hint engine for the built-in script editor
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class CompletionItem:
    """Single code-completion candidate for the TUI script editor."""

    label: str
    insert_text: str
    kind: str  # task | method | param | state | func | keyword | value | var
    detail: str = ""
    doc: str = ""


_EXPLORE_PARAMS: tuple[CompletionItem, ...] = (
    CompletionItem("difficulty=", "difficulty=", "param", "'hard'", "Chapter difficulty: 'hard' or 'normal'"),
    CompletionItem("chapters=", "chapters=", "param", "1", "Max chapters per call (0 = unlimited)"),
    CompletionItem("buffs=", "buffs=", "param", "None", "Target buffs: 'exp', 'coin', 'drop' or list"),
    CompletionItem("buff_mode=", "buff_mode=", "param", "'any'", "Buff match mode: 'any' or 'all'"),
    CompletionItem("preset_team=", "preset_team=", "param", "''", "Optional in-battle preset team: 'group/team' or 'team' (empty = no switch)"),
    CompletionItem("bonuses=", "bonuses=", "param", "None", "Smart auto-managed bonuses: ['exp_100', 'coin_100', 'coin_50', 'exp_50']"),
    CompletionItem("stop_on_full=", "stop_on_full=", "param", "True", "Stop when realm tickets reach cap"),
    CompletionItem("max_battles=", "max_battles=", "param", "0", "Max battles per call (0 = unlimited)"),
    CompletionItem("max_stamina=", "max_stamina=", "param", "None", "Max stamina to spend (None = unlimited)"),
    CompletionItem("min_stamina=", "min_stamina=", "param", "3", "Minimum stamina threshold to stop"),
    CompletionItem("repeat=", "repeat=", "param", "True", "Re-enter chapter automatically"),
    CompletionItem("entry=", "entry=", "param", "(1450, 635)", "Chapter entry coordinates (x, y)"),
)

_REALM_PARAMS: tuple[CompletionItem, ...] = (
    CompletionItem("rounds=", "rounds=", "param", "0 / 1", "Max 9-target pages (0 = drain all tickets)"),
    CompletionItem("max_attempts=", "max_attempts=", "param", "2", "Max retries on the same target before refresh"),
    CompletionItem("refresh_on_fail=", "refresh_on_fail=", "param", "True", "Refresh page when target hits max_attempts"),
    CompletionItem("auto_refresh=", "auto_refresh=", "param", "True", "Allow refreshing realm raid board"),
    CompletionItem("min_tickets=", "min_tickets=", "param", "1", "Minimum realm tickets to keep"),
    CompletionItem("max_battles=", "max_battles=", "param", "0", "Max battles per call (0 = unlimited)"),
    CompletionItem("preset_team=", "preset_team=", "param", "''", "Optional in-battle preset team: 'group/team' or 'team' (empty = no switch)"),
    CompletionItem("bonuses=", "bonuses=", "param", "None", "Smart auto-managed bonuses (switched in Courtyard): ['coin_50', 'coin_100', 'exp_100', 'exp_50']"),
)

_SOUL_ZONE_PARAMS: tuple[CompletionItem, ...] = (
    CompletionItem("dungeon=", "dungeon=", "param", "'orochi'", "Dungeon: 'orochi'/八岐大蛇, 'sougenbi'/业原火, 'himiko'/日轮之陨, 'sea'/永生之海"),
    CompletionItem("stage=", "stage=", "param", "'悲鸣'", "Target stage (e.g. '悲鸣', '神罚', '拾层', '痴之阵', '日蚀', '肆层')"),
    CompletionItem("max_battles=", "max_battles=", "param", "1", "Max battles per call (0 = unlimited)"),
    CompletionItem("max_stamina=", "max_stamina=", "param", "None", "Max stamina to spend (None = unlimited)"),
    CompletionItem("min_stamina=", "min_stamina=", "param", "12", "Minimum stamina threshold to stop"),
    CompletionItem("preset_team=", "preset_team=", "param", "''", "Optional in-battle preset team: 'group/team' or 'team' (empty = no switch)"),
    CompletionItem("bonuses=", "bonuses=", "param", "None", "Smart auto-managed bonuses: ['soul', 'coin_50', 'coin_100', 'exp_100', 'exp_50']"),
    CompletionItem("stop_on_storage_full=", "stop_on_storage_full=", "param", "True", "Stop when soul storage reaches cap"),
    CompletionItem("lock_team=", "lock_team=", "param", "True", "Ensure team lock icon is locked before challenge"),
    CompletionItem("auto_battle=", "auto_battle=", "param", "True", "Switch manual battle to auto"),
    CompletionItem("max_stage_scrolls=", "max_stage_scrolls=", "param", "5", "Max stage list swipes"),
)

_AWAKENING_ZONE_PARAMS: tuple[CompletionItem, ...] = (
    CompletionItem("dungeon=", "dungeon=", "param", "'fire'", "Kirin: 'fire'/火麒麟, 'wind'/风麒麟, 'water'/水麒麟, 'thunder'/雷麒麟"),
    CompletionItem("stage=", "stage=", "param", "'拾层'", "Target stage ('壹层'~'拾层')"),
    CompletionItem("max_battles=", "max_battles=", "param", "1", "Max battles per call (0 = unlimited)"),
    CompletionItem("max_stamina=", "max_stamina=", "param", "None", "Max stamina to spend (None = unlimited)"),
    CompletionItem("min_stamina=", "min_stamina=", "param", "6", "Minimum stamina threshold to stop"),
    CompletionItem("preset_team=", "preset_team=", "param", "''", "Optional in-battle preset team: 'group/team' or 'team'"),
    CompletionItem("bonuses=", "bonuses=", "param", "None", "Smart auto-managed bonuses: ['awakening', 'coin_50', 'coin_100', 'exp_100', 'exp_50']"),
    CompletionItem("lock_team=", "lock_team=", "param", "True", "Ensure team lock icon is locked before challenge"),
    CompletionItem("auto_battle=", "auto_battle=", "param", "True", "Switch manual battle to auto"),
    CompletionItem("max_stage_scrolls=", "max_stage_scrolls=", "param", "4", "Max stage list swipes"),
)

_EQUIP_SOULS_PARAMS: tuple[CompletionItem, ...] = (
    CompletionItem("team=", "team=", "param", "str", "Preset team name to equip"),
    CompletionItem("group=", "group=", "param", "''", "Optional preset group name"),
    CompletionItem("return_after=", "return_after=", "param", "True", "Return to previous scene after equipping"),
    CompletionItem("skip_if_same=", "skip_if_same=", "param", "False", "Skip if team is already equipped"),
    CompletionItem("max_group_scrolls=", "max_group_scrolls=", "param", "4", "Max group list swipes"),
    CompletionItem("max_team_scrolls=", "max_team_scrolls=", "param", "6", "Max team list swipes"),
)

_FARM_CYCLE_PARAMS: tuple[CompletionItem, ...] = (
    CompletionItem("until=", "until=", "param", "optional", "Live stop condition expression"),
    CompletionItem("target_stamina=", "target_stamina=", "param", "None", "Stop once stamina_spent reaches target"),
    CompletionItem("max_minutes=", "max_minutes=", "param", "None", "Stop once elapsed_minutes reaches limit"),
    CompletionItem("max_cycles=", "max_cycles=", "param", "0", "Max explore+raid cycles (0 = unlimited)"),
    CompletionItem("explore_team=", "explore_team=", "param", "None", "Soul preset team for exploration"),
    CompletionItem("explore_group=", "explore_group=", "param", "''", "Soul preset group for exploration"),
    CompletionItem("raid_team=", "raid_team=", "param", "None", "Soul preset team for realm raid"),
    CompletionItem("raid_group=", "raid_group=", "param", "''", "Soul preset group for realm raid"),
    CompletionItem("difficulty=", "difficulty=", "param", "'hard'", "Exploration difficulty"),
    CompletionItem("buffs=", "buffs=", "param", "None", "Exploration target buffs"),
    CompletionItem("buff_mode=", "buff_mode=", "param", "'any'", "Exploration buff match mode"),
    CompletionItem("chapters=", "chapters=", "param", "1", "Exploration chapters per step"),
    CompletionItem("max_attempts=", "max_attempts=", "param", "2", "Realm raid retries per target"),
    CompletionItem("refresh_on_fail=", "refresh_on_fail=", "param", "True", "Realm raid refresh on fail"),
    CompletionItem("leave_tickets=", "leave_tickets=", "param", "0", "Stop raiding when tickets <= leave_tickets"),
)

_CONDITION_PARAM = CompletionItem(
    "condition=", "condition=", "param", "optional", "Live boolean condition expression"
)
_MAX_ITER_PARAM = CompletionItem(
    "max_iterations=", "max_iterations=", "param", "200", "Safety cap on loop iterations"
)

_MEMBER_COMPLETIONS: dict[str, tuple[CompletionItem, ...]] = {
    "explore": (
        CompletionItem("run", "run(", "method", "(difficulty='hard', chapters=1, ...)", "Run exploration once"),
        CompletionItem("run_when", "run_when(", "method", "(cond=not tickets_full and has_stamina, ...)", "Run exploration if condition is True"),
        CompletionItem("run_until", "run_until(", "method", "(cond=tickets_full or not has_stamina, ...)", "Loop exploration until condition is True"),
        CompletionItem("run_while", "run_while(", "method", "(cond=has_stamina and not tickets_full, ...)", "Loop exploration while condition is True"),
        CompletionItem("preset", "preset(", "method", "(difficulty='hard', buffs=..., ...)", "Create reusable configured explore preset"),
    ),
    "realm_raid": (
        CompletionItem("run", "run(", "method", "(rounds=0, max_attempts=2, ...)", "Run realm raid (default drains all tickets)"),
        CompletionItem("run_when", "run_when(", "method", "(cond=has_tickets, ...)", "Run realm raid if condition is True"),
        CompletionItem("run_until", "run_until(", "method", "(cond=tickets_empty, ...)", "Loop realm raid until condition is True"),
        CompletionItem("run_while", "run_while(", "method", "(cond=has_tickets, ...)", "Loop realm raid while condition is True"),
        CompletionItem("preset", "preset(", "method", "(max_attempts=2, refresh_on_fail=True, ...)", "Create reusable configured realm_raid preset"),
    ),
    "soul_zone": (
        CompletionItem("run", "run(", "method", "(dungeon='orochi', stage='悲鸣', max_battles=1, ...)", "Run soul zone battles"),
        CompletionItem("run_when", "run_when(", "method", "(cond=has_stamina, dungeon='orochi', ...)", "Run soul zone if condition is True"),
        CompletionItem("run_until", "run_until(", "method", "(cond=not has_stamina, dungeon='orochi', ...)", "Loop soul zone until condition is True"),
        CompletionItem("run_while", "run_while(", "method", "(cond=has_stamina, dungeon='orochi', ...)", "Loop soul zone while condition is True"),
        CompletionItem("preset", "preset(", "method", "(dungeon='orochi', stage='悲鸣', ...)", "Create reusable configured soul_zone preset"),
    ),
    "awakening_zone": (
        CompletionItem("run", "run(", "method", "(dungeon='fire', stage='拾层', max_battles=1, ...)", "Run awakening zone battles"),
        CompletionItem("run_when", "run_when(", "method", "(cond=has_stamina, dungeon='fire', ...)", "Run awakening zone if condition is True"),
        CompletionItem("run_until", "run_until(", "method", "(cond=not has_stamina, dungeon='fire', ...)", "Loop awakening zone until condition is True"),
        CompletionItem("run_while", "run_while(", "method", "(cond=has_stamina, dungeon='fire', ...)", "Loop awakening zone while condition is True"),
        CompletionItem("preset", "preset(", "method", "(dungeon='fire', stage='拾层', ...)", "Create reusable configured awakening_zone preset"),
    ),
    "equip_souls": (
        CompletionItem("run", "run(", "method", "(team, group='', return_after=True)", "Equip preset soul team"),
        CompletionItem("use", "use(", "method", "(team, group='')", "Alias for run() to equip preset team"),
        CompletionItem("ensure", "ensure(", "method", "(team, group='')", "Equip team only if not already active"),
        CompletionItem("run_when", "run_when(", "method", "(cond, team, group='')", "Equip team if condition is True"),
        CompletionItem("preset", "preset(", "method", "(team=..., group=...)", "Create reusable configured equip_souls preset"),
    ),
    "state": (
        CompletionItem("tickets", "tickets", "state", "int | None", "Current realm tickets"),
        CompletionItem("ticket_cap", "ticket_cap", "state", "int", "Realm ticket cap (usually 30)"),
        CompletionItem("tickets_full", "tickets_full", "state", "bool", "True when tickets >= ticket_cap"),
        CompletionItem("tickets_empty", "tickets_empty", "state", "bool", "True when tickets <= 0"),
        CompletionItem("has_tickets", "has_tickets", "state", "bool", "True when tickets > 0 or unknown"),
        CompletionItem("challenge_tickets", "challenge_tickets", "state", "int | None", "Shikigami challenge tickets (auto-probed in Exploration Map)"),
        CompletionItem("orochi_scales", "orochi_scales", "state", "int | None", "Purple Orochi scales / soul storage count (auto-probed in Soul Zone)"),
        CompletionItem("orochi_scales_cap", "orochi_scales_cap", "state", "int", "Soul storage cap (usually 8000)"),
        CompletionItem("golden_scales", "golden_scales", "state", "int | None", "Golden scales / Orochi reverse scales (auto-probed in Soul Zone)"),
        CompletionItem("awakening_high", "awakening_high", "state", "int | None", "Current/last Kirin high-tier awakening materials"),
        CompletionItem("awakening_mid", "awakening_mid", "state", "int | None", "Current/last Kirin mid-tier awakening materials"),
        CompletionItem("awakening_low", "awakening_low", "state", "int | None", "Current/last Kirin low-tier awakening materials"),
        CompletionItem("fire_high", "fire_high", "state", "int | None", "Fire Kirin high-tier awakening materials"),
        CompletionItem("fire_mid", "fire_mid", "state", "int | None", "Fire Kirin mid-tier awakening materials"),
        CompletionItem("fire_low", "fire_low", "state", "int | None", "Fire Kirin low-tier awakening materials"),
        CompletionItem("wind_high", "wind_high", "state", "int | None", "Wind Kirin high-tier awakening materials"),
        CompletionItem("wind_mid", "wind_mid", "state", "int | None", "Wind Kirin mid-tier awakening materials"),
        CompletionItem("wind_low", "wind_low", "state", "int | None", "Wind Kirin low-tier awakening materials"),
        CompletionItem("water_high", "water_high", "state", "int | None", "Water Kirin high-tier awakening materials"),
        CompletionItem("water_mid", "water_mid", "state", "int | None", "Water Kirin mid-tier awakening materials"),
        CompletionItem("water_low", "water_low", "state", "int | None", "Water Kirin low-tier awakening materials"),
        CompletionItem("thunder_high", "thunder_high", "state", "int | None", "Thunder Kirin high-tier awakening materials"),
        CompletionItem("thunder_mid", "thunder_mid", "state", "int | None", "Thunder Kirin mid-tier awakening materials"),
        CompletionItem("thunder_low", "thunder_low", "state", "int | None", "Thunder Kirin low-tier awakening materials"),
        CompletionItem("stamina", "stamina", "state", "int | None", "Last observed stamina"),
        CompletionItem("stamina_consumed", "stamina_consumed", "state", "int", "Total stamina consumed"),
        CompletionItem("has_stamina", "has_stamina", "state", "bool", "True when stamina is sufficient"),
        CompletionItem("total_battles", "total_battles", "state", "int", "Total battles fought"),
        CompletionItem("total_wins", "total_wins", "state", "int", "Total battles won"),
        CompletionItem("total_losses", "total_losses", "state", "int", "Total battles lost"),
        CompletionItem("win_rate", "win_rate", "state", "float", "Realm raid win rate percentage"),
        CompletionItem("elapsed_seconds", "elapsed_seconds", "state", "float", "Active script runtime in seconds (excludes offline/sleep/pause)"),
        CompletionItem("elapsed_minutes", "elapsed_minutes", "state", "float", "Active script runtime in minutes"),
        CompletionItem("elapsed_hours", "elapsed_hours", "state", "float", "Active script runtime in hours"),
        CompletionItem("wall_elapsed_seconds", "wall_elapsed_seconds", "state", "float", "Wall-clock elapsed seconds (includes offline/sleep)"),
        CompletionItem("wall_elapsed_minutes", "wall_elapsed_minutes", "state", "float", "Wall-clock elapsed minutes"),
        CompletionItem("wall_elapsed_hours", "wall_elapsed_hours", "state", "float", "Wall-clock elapsed hours"),
        CompletionItem("clock", "clock", "state", "str", "Current 24h local time as HH:MM"),
        CompletionItem("stamina_per_hour", "stamina_per_hour", "state", "float", "Current stamina consumption rate / hour"),
        CompletionItem("current_team", "current_team", "state", "str", "Last equipped preset team name"),
        CompletionItem("current_group", "current_group", "state", "str", "Last equipped preset group name"),
        CompletionItem("schedule_profile", "schedule_profile", "state", "str", "Current auto-schedule rhythm profile (light/medium/heavy)"),
        CompletionItem("last_stop_reason", "last_stop_reason", "state", "str", "Last task stop reason"),
    ),
}

_STATE_COMPLETIONS: tuple[CompletionItem, ...] = (
    CompletionItem("schedule_profile", "schedule_profile", "state", "str", "当前托管模式（light / medium / heavy）"),
    CompletionItem("tickets", "tickets", "state", "int | None", "Current realm tickets"),
    CompletionItem("ticket_cap", "ticket_cap", "state", "int", "Realm ticket cap (usually 30)"),
    CompletionItem("tickets_full", "tickets_full", "state", "bool", "True when realm tickets are full"),
    CompletionItem("tickets_empty", "tickets_empty", "state", "bool", "True when realm tickets are 0"),
    CompletionItem("has_tickets", "has_tickets", "state", "bool", "True when realm tickets > 0"),
    CompletionItem("challenge_tickets", "challenge_tickets", "state", "int | None", "式神挑战券（未知时自动跳转探索地图读取）"),
    CompletionItem("orochi_scales", "orochi_scales", "state", "int | None", "御魂上限/紫蛇皮（未知时自动跳转八岐大蛇读取）"),
    CompletionItem("orochi_scales_cap", "orochi_scales_cap", "state", "int", "御魂上限（通常 8000）"),
    CompletionItem("golden_scales", "golden_scales", "state", "int | None", "金蛇皮/大蛇的逆鳞（未知时自动跳转八岐大蛇读取）"),
    CompletionItem("awakening_high", "awakening_high", "state", "int | None", "当前/最近麒麟高级觉醒材料"),
    CompletionItem("awakening_mid", "awakening_mid", "state", "int | None", "当前/最近麒麟中级觉醒材料"),
    CompletionItem("awakening_low", "awakening_low", "state", "int | None", "当前/最近麒麟低级觉醒材料"),
    CompletionItem("fire_high", "fire_high", "state", "int | None", "火麒麟·高级业火轮"),
    CompletionItem("fire_mid", "fire_mid", "state", "int | None", "火麒麟·中级业火轮"),
    CompletionItem("fire_low", "fire_low", "state", "int | None", "火麒麟·低级业火轮"),
    CompletionItem("wind_high", "wind_high", "state", "int | None", "风麒麟·高级风转符"),
    CompletionItem("wind_mid", "wind_mid", "state", "int | None", "风麒麟·中级风转符"),
    CompletionItem("wind_low", "wind_low", "state", "int | None", "风麒麟·低级风转符"),
    CompletionItem("water_high", "water_high", "state", "int | None", "水麒麟·高级水灵鲤"),
    CompletionItem("water_mid", "water_mid", "state", "int | None", "水麒麟·中级水灵鲤"),
    CompletionItem("water_low", "water_low", "state", "int | None", "水麒麟·低级水灵鲤"),
    CompletionItem("thunder_high", "thunder_high", "state", "int | None", "雷麒麟·高级天雷鼓"),
    CompletionItem("thunder_mid", "thunder_mid", "state", "int | None", "雷麒麟·中级天雷鼓"),
    CompletionItem("thunder_low", "thunder_low", "state", "int | None", "雷麒麟·低级天雷鼓"),
    CompletionItem("stamina", "stamina", "state", "int | None", "Current stamina"),
    CompletionItem("stamina_spent", "stamina_spent", "state", "int", "Total stamina consumed"),
    CompletionItem("has_stamina", "has_stamina", "state", "bool", "True when stamina is sufficient"),
    CompletionItem("battles", "battles", "state", "int", "Total battles fought"),
    CompletionItem("wins", "wins", "state", "int", "Total wins"),
    CompletionItem("losses", "losses", "state", "int", "Total losses"),
    CompletionItem("win_rate", "win_rate", "state", "float", "Win rate percentage (0-100)"),
    CompletionItem("elapsed_seconds", "elapsed_seconds", "state", "float", "有效活跃秒数（自动扣除离线/休眠/暂停）"),
    CompletionItem("elapsed_minutes", "elapsed_minutes", "state", "float", "有效活跃分钟数"),
    CompletionItem("elapsed_hours", "elapsed_hours", "state", "float", "有效活跃小时数"),
    CompletionItem("wall_elapsed_seconds", "wall_elapsed_seconds", "state", "float", "真实墙上耗时秒数（含离线与休眠）"),
    CompletionItem("wall_elapsed_minutes", "wall_elapsed_minutes", "state", "float", "真实墙上耗时分钟数"),
    CompletionItem("wall_elapsed_hours", "wall_elapsed_hours", "state", "float", "真实墙上耗时小时数"),
    CompletionItem("clock", "clock", "state", "str", "当前 24 小时制本地时间（HH:MM）"),
    CompletionItem("stamina_per_hour", "stamina_per_hour", "state", "float", "Stamina spent per hour"),
    CompletionItem("current_team", "current_team", "state", "str", "Last equipped preset team"),
    CompletionItem("current_group", "current_group", "state", "str", "Last equipped preset group"),
    CompletionItem("last_stop_reason", "last_stop_reason", "state", "str", "Last stop reason"),
)

_HIGH_LEVEL_TOP_COMPLETIONS: tuple[CompletionItem, ...] = (
    CompletionItem("params:", "params:", "keyword", "block", "声明脚本可配置参数（支持单位如 1200 stamina / 2h / orochi '悲鸣'）"),
    CompletionItem("stop when", "stop when ", "keyword", "guard", "全局停止条件，如 stop when elapsed >= 2h or spent >= budget"),
    CompletionItem("keep", "keep ", "keyword", "guard", "全局保底体力，如 keep 300 stamina 或 keep reserve"),
    CompletionItem("whenever", "whenever ", "keyword", "guard", "响应式守护规则，如 whenever tickets full:"),
    CompletionItem("repeat:", "repeat:", "keyword", "loop", "循环块（repeat: / repeat N: / repeat until 条件: / repeat while 条件:）"),
    CompletionItem("task", "task ", "keyword", "block", "定义可复用高层子任务，如 task farm_souls:"),
    CompletionItem("on", "on ", "keyword", "event", "事件处理块或行内兜底（on stamina_low: / on storage_full -> ...）"),
    CompletionItem("finally:", "finally:", "keyword", "block", "脚本结束前始终执行的收尾块（如 return courtyard）"),
    CompletionItem("explore", "explore ", "task", "action", "探索副本（需显式写终止条件）：explore [hard|normal] [(exp, drop)] [with '阵容'] <for N chapters|battles | until ... | while ...>"),
    CompletionItem("raid", "raid ", "task", "action", "结界突破：raid [with '阵容'] [attempts N] [leave N tickets] [for N rounds|battles | until ...]"),
    CompletionItem("orochi", "orochi ", "task", "action", "八岐大蛇：orochi '悲鸣' [with '阵容'] [for N battles | until ...]"),
    CompletionItem("himiko", "himiko ", "task", "action", "日轮之陨：himiko '日蚀' [with '阵容'] [for N battles | until ...]"),
    CompletionItem("sea", "sea ", "task", "action", "永生之海：sea '肆层' [with '阵容'] [for N battles | until ...]"),
    CompletionItem("sougenbi", "sougenbi ", "task", "action", "业原火：sougenbi '痴之阵' [with '阵容'] [for N battles | until ...]"),
    CompletionItem("awaken", "awaken ", "task", "action", "觉醒副本：awaken [fire|wind|water|thunder] '拾层' [with '阵容'] [bonus awakening] [for N battles | until ...]"),
    CompletionItem("secret", "secret ", "task", "action", "秘闻副本：secret ['层数'] [with '阵容'] [for N battles]"),
    CompletionItem("challenge", "challenge ", "task", "action", "式神挑战：challenge ['章节'] ['式神'] [with '阵容'] [for N battles]"),
    CompletionItem("wanted", "wanted", "task", "action", "悬赏封印：wanted [with '阵容'] [for N battles]"),
    CompletionItem("equip", "equip ", "task", "action", "切换御魂预设：equip '分组/阵容'"),
    CompletionItem("run", "run ", "task", "action", "执行已定义 task、soul 参数或外部 .oas 脚本"),
    CompletionItem("schedule", "schedule ", "func", "action", "切换托管模式：schedule light | medium | heavy（或 保守/标准/高强）"),
    CompletionItem("return courtyard", "return courtyard", "func", "action", "返回庭院"),
    CompletionItem("shutdown", "shutdown", "func", "action", "关闭安卓模拟器（ADB 关机 + MuMu 优雅退出兜底）"),
    CompletionItem("shutdown emulator", "shutdown emulator", "func", "action", "关闭安卓模拟器（等同 shutdown）"),
    CompletionItem("refresh", "refresh ", "func", "action", "主动刷新实时资源状态，如 refresh soul / refresh fire / refresh"),
    CompletionItem("wait", "wait ", "func", "action", "等待时长，如 wait 3s 或 wait 500ms"),
    CompletionItem("log", "log ", "func", "action", "输出日志，如 log f'已耗体力 {stamina_spent}'"),
    CompletionItem("stop", "stop", "keyword", "control", "提前安全结束脚本（可选附带原因文本）"),
)

_TOP_LEVEL_COMPLETIONS: tuple[CompletionItem, ...] = (
    *_HIGH_LEVEL_TOP_COMPLETIONS,
    CompletionItem("if", "if ", "keyword", "branch", "条件分支"),
    CompletionItem("elif", "elif ", "keyword", "branch", "否则如果分支"),
    CompletionItem("else:", "else:", "keyword", "branch", "否则分支"),
    CompletionItem("and", "and ", "keyword", "logic", "逻辑与"),
    CompletionItem("or", "or ", "keyword", "logic", "逻辑或"),
    CompletionItem("not", "not ", "keyword", "logic", "逻辑非"),
    *_STATE_COMPLETIONS,
    CompletionItem("elapsed", "elapsed", "state", "seconds", "高层别名：有效活跃秒数（自动扣除离线/休眠，可与 2h / 90m 比较）"),
    CompletionItem("wall_elapsed", "wall_elapsed", "state", "seconds", "高层别名：真实墙上耗时秒数（含离线与休眠，如 wall_elapsed >= 24h）"),
    CompletionItem("after", "after ", "func", "HH:MM", "时钟谓词：当前时间晚于或等于指定时刻，如 after 23:30"),
    CompletionItem("before", "before ", "func", "HH:MM", "时钟谓词：当前时间早于指定时刻，如 before 08:00"),
    CompletionItem("between", "between ", "func", "HH:MM and HH:MM", "时钟谓词：当前时间处于区间内（支持跨午夜），如 between 23:00 and 07:00"),
    CompletionItem("spent", "spent", "state", "int", "高层别名：累计消耗体力（等同 stamina_spent）"),
    CompletionItem("stamina_low", "stamina_low", "state", "bool", "体力触及 keep 保底线或不足"),
    CompletionItem("realm_raid", "realm_raid", "task", "task", "底层结界突破对象"),
    CompletionItem("soul_zone", "soul_zone", "task", "task", "底层御魂副本对象"),
    CompletionItem("awakening_zone", "awakening_zone", "task", "task", "底层觉醒材料副本对象"),
    CompletionItem("equip_souls", "equip_souls", "task", "task", "底层御魂切换对象"),
    CompletionItem("farm_cycle", "farm_cycle(", "func", "(until, ...)", "底层探索↔突破循环函数"),
    CompletionItem("param", "param(", "func", "(name, default=None)", "读取输入参数"),
    CompletionItem("run_script", "run_script(", "func", "(name, **params)", "调用其他 .oas 脚本"),
    CompletionItem("state", "state", "state", "object", "实时状态对象"),
    CompletionItem("return_courtyard", "return_courtyard()", "func", "()", "返回庭院"),
    CompletionItem("def", "def ", "keyword", "func", "定义函数"),
    CompletionItem("return", "return ", "keyword", "control", "函数返回值"),
    CompletionItem("while", "while ", "keyword", "loop", "条件循环"),
    CompletionItem("for", "for ", "keyword", "loop", "遍历循环"),
    CompletionItem("range", "range(", "func", "(n)", "整数序列"),
    CompletionItem("break", "break", "keyword", "control", "跳出循环"),
    CompletionItem("continue", "continue", "keyword", "control", "继续下一轮循环"),
    CompletionItem("True", "True", "value", "bool", "布尔真"),
    CompletionItem("False", "False", "value", "bool", "布尔假"),
)

_HL_EXPLORE_MODIFIERS: tuple[CompletionItem, ...] = (
    CompletionItem("hard", "hard ", "value", "difficulty", "困难难度（默认）"),
    CompletionItem("normal", "normal ", "value", "difficulty", "普通难度"),
    CompletionItem("(exp, drop)", "(exp, drop) ", "value", "buffs", "优先打经验 + 掉落怪"),
    CompletionItem("(exp)", "(exp) ", "value", "buffs", "只打经验怪"),
    CompletionItem("(drop)", "(drop) ", "value", "buffs", "只打掉落怪"),
    CompletionItem("(coin)", "(coin) ", "value", "buffs", "只打金币怪"),
    CompletionItem("with", "with ", "keyword", "team", "指定 preset_team，如 with \"默认/探索\""),
    CompletionItem("bonus", "bonus ", "keyword", "bonuses", "智能管理加成，如 bonus (exp100, coin100)"),
    CompletionItem("for", "for ", "keyword", "limit", "指定刷取数量，如 for 2 chapters 或 for 10 battles"),
    CompletionItem("until", "until ", "keyword", "cond", "循环直到条件满足，如 until tickets full"),
    CompletionItem("while", "while ", "keyword", "cond", "条件为真时持续刷，如 while has_stamina"),
)

_HL_RAID_MODIFIERS: tuple[CompletionItem, ...] = (
    CompletionItem("with", "with ", "keyword", "team", "指定 preset_team，如 with \"默认/结界突破\""),
    CompletionItem("bonus", "bonus ", "keyword", "bonuses", "智能管理加成（自动回庭院切换），如 bonus coin100"),
    CompletionItem("attempts", "attempts ", "keyword", "retry", "同目标最大尝试次数，如 attempts 2"),
    CompletionItem("leave", "leave ", "keyword", "keep", "保留突破券数量，如 leave 5 tickets"),
    CompletionItem("for", "for ", "keyword", "limit", "指定轮数或场数，如 for 2 rounds / for 9 battles"),
    CompletionItem("until", "until ", "keyword", "cond", "循环直到条件满足，如 until tickets == 0"),
    CompletionItem("while", "while ", "keyword", "cond", "条件为真时持续突破，如 while has_tickets"),
)

_HL_SOUL_MODIFIERS: tuple[CompletionItem, ...] = (
    CompletionItem("with", "with ", "keyword", "team", "指定 preset_team，如 with \"御魂/魂土\""),
    CompletionItem("bonus", "bonus ", "keyword", "bonuses", "智能管理加成，如 bonus soul 或 bonus (soul, coin100)"),
    CompletionItem("for", "for ", "keyword", "limit", "指定刷取场数，如 for 15 battles"),
    CompletionItem("until", "until ", "keyword", "cond", "循环直到条件满足，如 until stamina_low"),
    CompletionItem("while", "while ", "keyword", "cond", "条件为真时持续刷，如 while has_stamina"),
)

_HL_SOUL_STAGE_COMPLETIONS: dict[str, tuple[CompletionItem, ...]] = {
    "orochi": (
        CompletionItem('"悲鸣"', '"悲鸣" ', "value", "魂土", "八岐大蛇·悲鸣（魂土）"),
        CompletionItem('"神罚"', '"神罚" ', "value", "魂王", "八岐大蛇·神罚（魂王）"),
        CompletionItem('"拾层"', '"拾层" ', "value", "魂十", "八岐大蛇·拾层（魂十）"),
    ),
    "himiko": (
        CompletionItem('"日蚀"', '"日蚀" ', "value", "日轮", "日轮之陨·日蚀"),
        CompletionItem('"叁层"', '"叁层" ', "value", "日轮", "日轮之陨·叁层"),
    ),
    "sea": (
        CompletionItem('"肆层"', '"肆层" ', "value", "永生之海", "永生之海·肆层"),
        CompletionItem('"叁层"', '"叁层" ', "value", "永生之海", "永生之海·叁层"),
    ),
    "sougenbi": (
        CompletionItem('"痴之阵"', '"痴之阵" ', "value", "业原火", "业原火·痴之阵"),
        CompletionItem('"嗔之阵"', '"嗔之阵" ', "value", "业原火", "业原火·嗔之阵"),
        CompletionItem('"贪之阵"', '"贪之阵" ', "value", "业原火", "业原火·贪之阵"),
    ),
}

_HL_AWAKEN_MODIFIERS: tuple[CompletionItem, ...] = (
    CompletionItem("fire", "fire ", "value", "业火轮", "火麒麟（业火轮）"),
    CompletionItem("wind", "wind ", "value", "风转符", "风麒麟（风转符）"),
    CompletionItem("water", "water ", "value", "水灵鲤", "水麒麟（水灵鲤）"),
    CompletionItem("thunder", "thunder ", "value", "天雷鼓", "雷麒麟（天雷鼓）"),
    CompletionItem('"拾层"', '"拾层" ', "value", "层数", "觉醒拾层"),
    CompletionItem("with", "with ", "keyword", "team", "指定 preset_team，如 with '觉醒/速刷'"),
    CompletionItem("bonus", "bonus ", "keyword", "bonuses", "智能管理加成，如 bonus awakening"),
    CompletionItem("for", "for ", "keyword", "limit", "指定刷取场数，如 for 10 battles"),
    CompletionItem("until", "until ", "keyword", "cond", "循环直到条件满足，如 until stamina is empty"),
    CompletionItem("while", "while ", "keyword", "cond", "条件为真时持续刷，如 while stamina is not empty"),
)

_HL_SIMPLE_BATTLE_MODIFIERS: tuple[CompletionItem, ...] = (
    CompletionItem("with", "with ", "keyword", "team", "指定 preset_team，如 with '分组/阵容'"),
    CompletionItem("for", "for ", "keyword", "limit", "指定战斗场数，如 for 10 battles"),
)

_HL_CONDITION_COMPLETIONS: tuple[CompletionItem, ...] = (
    CompletionItem("elapsed", "elapsed ", "state", "seconds", "有效活跃时长（扣除离线/休眠，如 elapsed >= 4h）"),
    CompletionItem("wall_elapsed", "wall_elapsed ", "state", "seconds", "真实墙上耗时（含离线/休眠，如 wall_elapsed >= 24h）"),
    CompletionItem("after", "after ", "func", "HH:MM", "时钟谓词：晚于或等于某时刻（如 after 23:30）"),
    CompletionItem("before", "before ", "func", "HH:MM", "时钟谓词：早于某时刻（如 before 08:00）"),
    CompletionItem("between", "between ", "func", "HH:MM and HH:MM", "时钟谓词：时间区间内（支持跨午夜，如 between 23:00 and 07:00）"),
    CompletionItem("clock", "clock ", "state", "HH:MM", "当前 24h 时刻比较（如 clock >= 23:30）"),
    CompletionItem("spent", "spent ", "state", "stamina", "累计消耗体力（如 spent >= 1200 stamina）"),
    CompletionItem("tickets full", "tickets full", "state", "bool", "突破券已满（30/30）"),
    CompletionItem("tickets empty", "tickets empty", "state", "bool", "突破券已清空（== 0）"),
    CompletionItem("tickets is empty", "tickets is empty", "state", "bool", "突破券已清空（== 0）"),
    CompletionItem("tickets is not empty", "tickets is not empty", "state", "bool", "仍有突破券（未知时放行）"),
    CompletionItem("stamina is empty", "stamina is empty", "state", "bool", "体力不足（等同 not has_stamina）"),
    CompletionItem("stamina is not empty", "stamina is not empty", "state", "bool", "仍有足够体力（等同 has_stamina）"),
    CompletionItem("stamina_low", "stamina_low", "state", "bool", "体力触及 keep 保底线或不足"),
    CompletionItem("tickets", "tickets ", "state", "int", "当前突破券数量"),
    CompletionItem("challenge_tickets", "challenge_tickets ", "state", "int", "式神挑战券数量（按需自动跳转探索地图读取）"),
    CompletionItem("orochi_scales", "orochi_scales ", "state", "int", "御魂上限/紫蛇皮数量（按需自动跳转八岐大蛇读取）"),
    CompletionItem("golden_scales", "golden_scales ", "state", "int", "金蛇皮/大蛇的逆鳞数量（按需自动跳转八岐大蛇读取）"),
    CompletionItem("fire_high", "fire_high ", "state", "int", "火麒麟高级材料（按需自动跳转觉醒详情页读取）"),
    CompletionItem("wind_high", "wind_high ", "state", "int", "风麒麟高级材料（按需自动跳转觉醒详情页读取）"),
    CompletionItem("water_high", "water_high ", "state", "int", "水麒麟高级材料（按需自动跳转觉醒详情页读取）"),
    CompletionItem("thunder_high", "thunder_high ", "state", "int", "雷麒麟高级材料（按需自动跳转觉醒详情页读取）"),
    CompletionItem("stamina", "stamina ", "state", "int", "当前剩余体力"),
    CompletionItem("has_stamina", "has_stamina", "state", "bool", "仍有足够体力"),
    CompletionItem("has_tickets", "has_tickets", "state", "bool", "仍有突破券"),
    CompletionItem("battles", "battles ", "state", "int", "累计战斗场数"),
    CompletionItem("wins", "wins ", "state", "int", "累计胜场"),
    CompletionItem("win_rate", "win_rate ", "state", "float", "突破胜率百分比"),
    CompletionItem("and", "and ", "keyword", "logic", "逻辑与"),
    CompletionItem("or", "or ", "keyword", "logic", "逻辑或"),
    CompletionItem("not", "not ", "keyword", "logic", "逻辑非"),
)

_HL_EVENT_COMPLETIONS: tuple[CompletionItem, ...] = (
    CompletionItem("storage_full", "storage_full", "event", "御魂满仓", "御魂上限已满时触发（常用于行内 on storage_full -> ...）"),
    CompletionItem("stamina_low", "stamina_low", "event", "体力触底", "体力触及 keep 保底线或耗尽时触发（常用于顶层 on stamina_low:）"),
    CompletionItem("realm_tickets_full", "realm_tickets_full", "event", "满突破券", "探索时突破券已满停止"),
    CompletionItem("no_tickets", "no_tickets", "event", "无突破券", "突破券不足时触发"),
    CompletionItem("insufficient_stamina", "insufficient_stamina", "event", "体力不足", "体力不足时触发"),
)

_HL_PARAM_VALUE_COMPLETIONS: tuple[CompletionItem, ...] = (
    CompletionItem("1200 stamina", "1200 stamina", "value", "体力", "体力预算单位（自动编译为 1200）"),
    CompletionItem("300 stamina", "300 stamina", "value", "体力", "保底体力单位（自动编译为 300）"),
    CompletionItem("2h", "2h", "value", "时长", "小时时长字面量（自动编译为秒）"),
    CompletionItem("90m", "90m", "value", "时长", "分钟时长字面量（自动编译为秒）"),
    CompletionItem('orochi "悲鸣"', 'orochi "悲鸣"', "value", "御魂", "八岐大蛇·悲鸣（魂土）副本规格"),
    CompletionItem('orochi "神罚"', 'orochi "神罚"', "value", "御魂", "八岐大蛇·神罚（魂王）副本规格"),
    CompletionItem('himiko "日蚀"', 'himiko "日蚀"', "value", "御魂", "日轮之陨·日蚀副本规格"),
    CompletionItem('sea "肆层"', 'sea "肆层"', "value", "御魂", "永生之海·肆层副本规格"),
    CompletionItem('sougenbi "痴之阵"', 'sougenbi "痴之阵"', "value", "御魂", "业原火·痴之阵副本规格"),
)

_HL_CLAUSE_HINTS: dict[str, str] = {
    "params": "语法: params: 下方缩进写 `名称 = 默认值`（支持 1200 stamina / 2h / orochi \"悲鸣\"）",
    "stop when": "语法: stop when <条件>  例: stop when elapsed >= 2h or spent >= budget",
    "keep": "语法: keep <体力值>  例: keep 300 stamina 或 keep reserve",
    "whenever": "语法: whenever <条件>:  例: whenever tickets full:（满足时自动插队执行）",
    "repeat": "语法: repeat: / repeat N: / repeat until <条件>: / repeat while <条件>:",
    "task": "语法: task <名称>:  定义可复用高层子任务，之后用 `run <名称>` 或直接 `<名称>` 调用",
    "on": "语法: 顶层 `on stamina_low:` 或动作缩进下 `on storage_full -> <兜底动作>`",
    "finally": "语法: finally:  脚本结束前始终执行（常放 log / return courtyard）",
    "explore": "语法: explore [hard|normal] [(exp, drop)] [with \"分组/阵容\"] [bonus (exp100, coin100)] <for N chapters|battles | until/while 条件>（必须显式指定终止条件）",
    "raid": "语法: raid [with \"分组/阵容\"] [bonus coin100] [attempts N] [leave N tickets] [for N rounds|battles | until/while 条件]",
    "orochi": "语法: orochi \"悲鸣\" [with \"分组/阵容\"] [bonus soul] [for N battles | until/while 条件]",
    "himiko": "语法: himiko \"日蚀\" [with \"分组/阵容\"] [bonus (soul, coin100)] [for N battles | until/while 条件]",
    "sea": "语法: sea \"肆层\" [with \"分组/阵容\"] [bonus soul] [for N battles | until/while 条件]",
    "sougenbi": "语法: sougenbi \"痴之阵\" [with \"分组/阵容\"] [bonus coin100] [for N battles | until/while 条件]",
    "awaken": "语法: awaken [fire|wind|water|thunder] ['拾层'] [with '分组/阵容'] [bonus awakening] [for N battles | until/while 条件]",
    "awakening": "语法: awakening [fire|wind|water|thunder] ['拾层'] [with '分组/阵容'] [bonus awakening] [for N battles | until/while 条件]",
    "secret": "语法: secret ['层数'] [with '分组/阵容'] [for N battles]",
    "challenge": "语法: challenge ['章节'] ['式神'] [with '分组/阵容'] [for N battles]",
    "wanted": "语法: wanted [with '分组/阵容'] [for N battles]",
    "equip": "语法: equip \"分组/阵容\"  切换御魂预设（当前已是该阵容时自动跳过）",
    "run": "语法: run <soul参数|task名|脚本名> [with \"分组/阵容\"] [bonus ...] [for N battles|chapters|rounds]",
    "schedule": "语法: schedule light | medium | heavy  切换全自动托管模式（也支持 保守/标准/高强）",
    "return courtyard": "语法: return courtyard  导航返回庭院",
    "shutdown": "语法: shutdown / shutdown emulator  关闭安卓模拟器（常写在 finally: 收尾块中）",
    "shutdown emulator": "语法: shutdown emulator  关闭安卓模拟器（等同 shutdown）",
    "refresh": "语法: refresh [all|stamina|tickets|challenge_tickets|soul|fire|wind|water|thunder]  主动刷新实时资源",
    "wait": "语法: wait <时长>  例: wait 3s 或 wait 500ms",
    "log": "语法: log <消息>  例: log f\"完成 {battles} 场, 耗体 {stamina_spent}\"",
}

_CALL_SIGNATURES: dict[str, str] = {
    "explore.run": "explore.run(difficulty='hard', chapters=1, buffs=None, preset_team='', bonuses=None, stop_on_full=True, max_stamina=None)",
    "explore.run_when": "explore.run_when(cond, difficulty='hard', chapters=1, buffs=None, preset_team='', bonuses=None)  # default: not tickets_full and has_stamina",
    "explore.run_until": "explore.run_until(cond, difficulty='hard', chapters=1, buffs=None, preset_team='', bonuses=None)  # default: tickets_full or not has_stamina",
    "explore.run_while": "explore.run_while(cond, difficulty='hard', chapters=1, buffs=None, preset_team='', bonuses=None)  # default: has_stamina and not tickets_full",
    "explore.preset": "explore.preset(difficulty='hard', chapters=1, buffs=None, preset_team='', bonuses=None, ...) -> reusable explore preset",
    "realm_raid.run": "realm_raid.run(rounds=0, max_attempts=2, refresh_on_fail=True, auto_refresh=True, min_tickets=1, preset_team='', bonuses=None)",
    "realm_raid.run_when": "realm_raid.run_when(cond, rounds=0, max_attempts=2, refresh_on_fail=True, preset_team='', bonuses=None)  # default: has_tickets",
    "realm_raid.run_until": "realm_raid.run_until(cond, rounds=1/step, max_attempts=2, refresh_on_fail=True, preset_team='', bonuses=None)  # default: tickets_empty",
    "realm_raid.run_while": "realm_raid.run_while(cond, rounds=1/step, max_attempts=2, refresh_on_fail=True, preset_team='', bonuses=None)  # default: has_tickets",
    "realm_raid.preset": "realm_raid.preset(rounds=0, max_attempts=2, refresh_on_fail=True, preset_team='', bonuses=None, ...) -> reusable realm_raid preset",
    "soul_zone.run": "soul_zone.run(dungeon='orochi', stage='悲鸣', max_battles=1, max_stamina=None, preset_team='', bonuses=None, stop_on_storage_full=True, lock_team=True)",
    "soul_zone.run_when": "soul_zone.run_when(cond, dungeon='orochi', stage='悲鸣', ...)  # default: has_stamina",
    "soul_zone.run_until": "soul_zone.run_until(cond, dungeon='orochi', stage='悲鸣', ...)  # default: not has_stamina",
    "soul_zone.run_while": "soul_zone.run_while(cond, dungeon='orochi', stage='悲鸣', ...)  # default: has_stamina",
    "soul_zone.preset": "soul_zone.preset(dungeon='orochi', stage='悲鸣', ...) -> reusable soul_zone preset",
    "awakening_zone.run": "awakening_zone.run(dungeon='fire', stage='拾层', max_battles=1, max_stamina=None, preset_team='', bonuses=None, lock_team=True)",
    "awakening_zone.run_when": "awakening_zone.run_when(cond, dungeon='fire', stage='拾层', ...)  # default: has_stamina",
    "awakening_zone.run_until": "awakening_zone.run_until(cond, dungeon='fire', stage='拾层', ...)  # default: not has_stamina",
    "awakening_zone.run_while": "awakening_zone.run_while(cond, dungeon='fire', stage='拾层', ...)  # default: has_stamina",
    "awakening_zone.preset": "awakening_zone.preset(dungeon='fire', stage='拾层', ...) -> reusable awakening_zone preset",
    "equip_souls.run": "equip_souls.run(team, group='', return_after=True, skip_if_same=False)",
    "equip_souls.use": "equip_souls.use(team, group='', return_after=True) — Equip preset soul team",
    "equip_souls.ensure": "equip_souls.ensure(team, group='', return_after=True) — Equip only if not already active",
    "equip_souls.run_when": "equip_souls.run_when(cond, team, group='', return_after=True)",
    "equip_souls.preset": "equip_souls.preset(team=..., group='', return_after=True) -> reusable equip_souls preset",
    "farm_cycle": "farm_cycle(until, target_stamina=None, max_minutes=None, max_cycles=0, explore_team=None, raid_team=None, buffs=None)",
    "param": "param(name, default=None) -> value of input parameter or default",
    "run_script": "run_script(name, **params) -> run another built-in or user .oas script",
    "refresh": "refresh(target='all') — 主动跳转至对应场景刷新实时资源状态（如 'soul', 'fire', 'challenge_tickets'）",
    "wait": "wait(seconds=1.0) — Pause execution for N seconds",
    "log": "log(*args) — Log custom text, or current status summary when empty",
    "stop": "stop(reason='') — Cleanly stop script execution early",
    "return_courtyard": "return_courtyard() — Navigate back to Courtyard",
    "shutdown_emulator": "shutdown_emulator() — Shut down Android emulator (ADB + macOS graceful quit fallback)",
    "range": "range(stop) or range(start, stop)",
}

_PARAM_HINTS: dict[str, str] = {
    item.label.rstrip("="): f"{item.label}{item.detail} — {item.doc}"
    for item in (
        *_EXPLORE_PARAMS,
        *_REALM_PARAMS,
        *_SOUL_ZONE_PARAMS,
        *_AWAKENING_ZONE_PARAMS,
        *_EQUIP_SOULS_PARAMS,
        *_FARM_CYCLE_PARAMS,
        _CONDITION_PARAM,
        _MAX_ITER_PARAM,
    )
}

_SYMBOL_HINTS: dict[str, str] = {
    item.label: f"{item.label} ({item.detail}) — {item.doc}"
    for item in _TOP_LEVEL_COMPLETIONS
}

_PARAM_VALUE_COMPLETIONS: dict[str, tuple[CompletionItem, ...]] = {
    "difficulty": (
        CompletionItem("'hard'", "'hard'", "value", "default", "Hard chapter difficulty"),
        CompletionItem("'normal'", "'normal'", "value", "str", "Normal chapter difficulty"),
    ),
    "buffs": (
        CompletionItem("'exp'", "'exp'", "value", "buff", "EXP bonus monster"),
        CompletionItem("'coin'", "'coin'", "value", "buff", "Coin bonus monster"),
        CompletionItem("'drop'", "'drop'", "value", "buff", "Drop bonus monster"),
        CompletionItem("['exp', 'drop']", "['exp', 'drop']", "value", "list", "EXP + Drop buffs"),
    ),
    "bonuses": (
        CompletionItem("'soul'", "'soul'", "value", "bonus", "御魂掉落加成"),
        CompletionItem("'coin_50'", "'coin_50'", "value", "bonus", "金币50%加成"),
        CompletionItem("'coin_100'", "'coin_100'", "value", "bonus", "金币100%加成"),
        CompletionItem("'exp_100'", "'exp_100'", "value", "bonus", "经验100%加成"),
        CompletionItem("'exp_50'", "'exp_50'", "value", "bonus", "经验50%加成"),
        CompletionItem("'awakening'", "'awakening'", "value", "bonus", "觉醒材料加成"),
        CompletionItem("['exp_100', 'coin_100']", "['exp_100', 'coin_100']", "value", "list", "经验100% + 金币100%加成"),
    ),
    "buff_mode": (
        CompletionItem("'any'", "'any'", "value", "default", "Match any selected buff"),
        CompletionItem("'all'", "'all'", "value", "str", "Require all selected buffs"),
    ),
    "stop_on_full": (
        CompletionItem("True", "True", "value", "default", "Stop when tickets are full"),
        CompletionItem("False", "False", "value", "bool", "Keep exploring even when full"),
    ),
    "repeat": (
        CompletionItem("True", "True", "value", "default", "Re-enter chapter automatically"),
        CompletionItem("False", "False", "value", "bool", "Stop after 1 chapter"),
    ),
    "refresh_on_fail": (
        CompletionItem("True", "True", "value", "default", "Refresh page on target failure"),
        CompletionItem("False", "False", "value", "bool", "Do not refresh on failure"),
    ),
    "auto_refresh": (
        CompletionItem("True", "True", "value", "default", "Allow auto-refreshing board"),
        CompletionItem("False", "False", "value", "bool", "Disable auto-refresh"),
    ),
    "return_after": (
        CompletionItem("True", "True", "value", "default", "Return to previous scene after equipping"),
        CompletionItem("False", "False", "value", "bool", "Stay in Shikigami Records"),
    ),
    "skip_if_same": (
        CompletionItem("True", "True", "value", "bool", "Skip if team is already equipped"),
        CompletionItem("False", "False", "value", "default", "Always verify and equip"),
    ),
    "dungeon": (
        CompletionItem("'orochi'", "'orochi'", "value", "default", "八岐大蛇 (魂一~魂十/悲鸣/神罚)"),
        CompletionItem("'sougenbi'", "'sougenbi'", "value", "str", "业原火 (贪/嗔/痴之阵)"),
        CompletionItem("'himiko'", "'himiko'", "value", "str", "日轮之陨 / 卑弥呼 (壹~叁/日蚀)"),
        CompletionItem("'sea'", "'sea'", "value", "str", "永生之海 (壹~肆层)"),
    ),
    "stage": (
        CompletionItem("'悲鸣'", "'悲鸣'", "value", "orochi", "八岐大蛇·悲鸣 (魂土)"),
        CompletionItem("'神罚'", "'神罚'", "value", "orochi", "八岐大蛇·神罚 (魂王)"),
        CompletionItem("'拾层'", "'拾层'", "value", "orochi", "八岐大蛇·拾层 (魂十)"),
        CompletionItem("'痴之阵'", "'痴之阵'", "value", "sougenbi", "业原火·痴之阵"),
        CompletionItem("'日蚀'", "'日蚀'", "value", "himiko", "日轮之陨·日蚀"),
        CompletionItem("'肆层'", "'肆层'", "value", "sea", "永生之海·肆层"),
    ),
    "stop_on_storage_full": (
        CompletionItem("True", "True", "value", "default", "Stop when soul storage is full"),
        CompletionItem("False", "False", "value", "bool", "Keep running even if storage is full"),
    ),
    "lock_team": (
        CompletionItem("True", "True", "value", "default", "Ensure team lock icon is locked"),
        CompletionItem("False", "False", "value", "bool", "Do not touch team lock"),
    ),
    "auto_battle": (
        CompletionItem("True", "True", "value", "default", "Ensure auto battle in combat"),
        CompletionItem("False", "False", "value", "bool", "Keep current battle mode"),
    ),
}

_IDENT_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_ASSIGN_RE = re.compile(r"^\s*([A-Za-z_][A-Za-z0-9_]*)\s*=", re.MULTILINE)
_DEF_RE = re.compile(r"^\s*def\s+([A-Za-z_][A-Za-z0-9_]*)\s*\(", re.MULTILINE)
_TASK_DEF_RE = re.compile(r"^\s*task\s+([A-Za-z_][A-Za-z0-9_]*)\s*:", re.MULTILINE)
_PRESET_RE = re.compile(
    r"^\s*([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(explore|realm_raid|soul_zone|awakening_zone|equip_souls)\.preset\s*\(",
    re.MULTILINE,
)


def _infer_preset_types(code: str) -> dict[str, str]:
    """Infer task type for variables bound via `x = explore.preset(...)`."""
    return {m.group(1): m.group(2) for m in _PRESET_RE.finditer(code)}


def _find_enclosing_call(text_before_cursor: str) -> Optional[tuple[str, str]]:
    """Return `(callee_name, args_text)` if cursor is inside an unclosed call `(...)`."""
    depth = 0
    in_quote: Optional[str] = None
    open_idx = -1
    for idx in range(len(text_before_cursor) - 1, -1, -1):
        ch = text_before_cursor[idx]
        if in_quote is not None:
            if ch == in_quote and (idx == 0 or text_before_cursor[idx - 1] != "\\"):
                in_quote = None
            continue
        if ch in ("'", '"'):
            in_quote = ch
            continue
        if ch == ")":
            depth += 1
        elif ch == "(":
            if depth == 0:
                open_idx = idx
                break
            depth -= 1
    if open_idx < 0:
        return None
    before_paren = text_before_cursor[:open_idx].rstrip()
    m = re.search(r"([A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)?)$", before_paren)
    if not m:
        return None
    return m.group(1), text_before_cursor[open_idx + 1 :]


def _resolve_callee(callee: str, preset_types: dict[str, str]) -> str:
    if "." in callee:
        obj, method = callee.split(".", 1)
        if obj in preset_types:
            return f"{preset_types[obj]}.{method}"
    return callee


def _params_for_callee(callee: str) -> tuple[CompletionItem, ...]:
    if callee in ("explore.run", "explore.preset"):
        return _EXPLORE_PARAMS
    if callee == "explore.run_when":
        return (_CONDITION_PARAM, *_EXPLORE_PARAMS)
    if callee in ("explore.run_until", "explore.run_while"):
        return (_CONDITION_PARAM, *_EXPLORE_PARAMS, _MAX_ITER_PARAM)
    if callee in ("realm_raid.run", "realm_raid.preset"):
        return _REALM_PARAMS
    if callee == "realm_raid.run_when":
        return (_CONDITION_PARAM, *_REALM_PARAMS)
    if callee in ("realm_raid.run_until", "realm_raid.run_while"):
        return (_CONDITION_PARAM, *_REALM_PARAMS, _MAX_ITER_PARAM)
    if callee in ("soul_zone.run", "soul_zone.preset"):
        return _SOUL_ZONE_PARAMS
    if callee == "soul_zone.run_when":
        return (_CONDITION_PARAM, *_SOUL_ZONE_PARAMS)
    if callee in ("soul_zone.run_until", "soul_zone.run_while"):
        return (_CONDITION_PARAM, *_SOUL_ZONE_PARAMS, _MAX_ITER_PARAM)
    if callee in ("awakening_zone.run", "awakening_zone.preset"):
        return _AWAKENING_ZONE_PARAMS
    if callee == "awakening_zone.run_when":
        return (_CONDITION_PARAM, *_AWAKENING_ZONE_PARAMS)
    if callee in ("awakening_zone.run_until", "awakening_zone.run_while"):
        return (_CONDITION_PARAM, *_AWAKENING_ZONE_PARAMS, _MAX_ITER_PARAM)
    if callee in ("equip_souls.run", "equip_souls.use", "equip_souls.ensure", "equip_souls.preset"):
        return _EQUIP_SOULS_PARAMS
    if callee == "equip_souls.run_when":
        return (_CONDITION_PARAM, *_EQUIP_SOULS_PARAMS)
    if callee == "farm_cycle":
        return _FARM_CYCLE_PARAMS
    return ()


def _filter_items(items: list[CompletionItem], prefix: str) -> list[CompletionItem]:
    if not prefix:
        return items
    low = prefix.lower()
    starts = [it for it in items if it.label.lower().startswith(low)]
    contains = [it for it in items if low in it.label.lower() and it not in starts]
    return starts + contains


def _collect_user_symbols(code: str) -> list[CompletionItem]:
    known = {it.label.rstrip(":") for it in _TOP_LEVEL_COMPLETIONS}
    items: list[CompletionItem] = []
    seen: set[str] = set()
    for task_name in dict.fromkeys(_TASK_DEF_RE.findall(code)):
        if task_name not in known and task_name not in seen:
            seen.add(task_name)
            items.append(CompletionItem(task_name, task_name, "task", "task", "脚本内定义的高层子任务"))
    for fn_name in dict.fromkeys(_DEF_RE.findall(code)):
        if fn_name not in known and fn_name not in seen:
            seen.add(fn_name)
            items.append(CompletionItem(fn_name, f"{fn_name}(", "func", "def", "User-defined function"))
    for var_name in dict.fromkeys(_ASSIGN_RE.findall(code)):
        if var_name not in known and var_name not in seen:
            seen.add(var_name)
            items.append(CompletionItem(var_name, var_name, "var", "param/var", "脚本参数或变量"))
    return items


def _is_inside_params_block(lines: list[str], row: int) -> bool:
    """Check whether 0-indexed `row` is indented inside a top-level `params:` block."""
    if row <= 0 or row >= len(lines):
        return False
    cur_line = lines[row]
    if cur_line and cur_line[0] not in (" ", "\t"):
        return False
    for r in range(row - 1, -1, -1):
        raw = lines[r]
        stripped = raw.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if raw[0] not in (" ", "\t"):
            return stripped == "params:"
    return False


def _get_high_level_completions(
    code: str, lines: list[str], row: int, line_before: str, col: int, *, explicit: bool
) -> Optional[tuple[int, list[CompletionItem]]]:
    """Context-aware completions for high-level `.oas` clauses and blocks."""
    stripped = line_before.lstrip()
    if not stripped:
        return None

    # Inside `params:` block after `=`
    if _is_inside_params_block(lines, row):
        eq_match = re.search(r"=\s*([A-Za-z0-9_\"']*)$", line_before)
        if eq_match:
            prefix = eq_match.group(1)
            if prefix or explicit:
                return col - len(prefix), _filter_items(list(_HL_PARAM_VALUE_COMPLETIONS), prefix)
        return None

    user_syms = _collect_user_symbols(code)

    # Active clause after `->` in inline `on <event> -> ...`
    arrow_idx = stripped.find("->")
    if stripped.startswith("on ") and arrow_idx >= 0:
        after_arrow = stripped[arrow_idx + 2 :].lstrip()
        if not after_arrow:
            if explicit or line_before.endswith("-> "):
                actions = [it for it in _HIGH_LEVEL_TOP_COMPLETIONS if it.kind in ("task", "func")]
                return col, actions
            return col, []
        # Delegate the part after `->` to normal high-level action completion
        sub_offset = len(line_before) - len(after_arrow)
        sub_res = _get_high_level_completions(
            code, lines, row, after_arrow, len(after_arrow), explicit=explicit
        )
        if sub_res is not None:
            return sub_offset + sub_res[0], sub_res[1]
        return None

    # `schedule <profile>` completion
    sched_match = re.match(r"^schedule\s+([A-Za-z0-9_]*)$", stripped)
    if sched_match:
        prefix = sched_match.group(1)
        sched_items = [
            CompletionItem("light", "light", "value", "保守", "保守托管：日活跃 4~6h，长草/风控敏感期"),
            CompletionItem("medium", "medium", "value", "标准", "标准托管：日活跃 7~9.5h，24h 无人值守"),
            CompletionItem("heavy", "heavy", "value", "高强", "高强托管：日活跃 10~13h，2~3 天后自动回落标准"),
        ]
        return col - len(prefix), _filter_items(sched_items, prefix)

    # `on <event>` completion
    on_match = re.match(r"^on\s+([A-Za-z0-9_]*)$", stripped)
    if on_match:
        prefix = on_match.group(1)
        return col - len(prefix), _filter_items(list(_HL_EVENT_COMPLETIONS), prefix)

    # Condition contexts: `stop when ...`, `whenever ...`, `repeat until/while ...`, `... until/while ...`
    cond_match = re.search(
        r"(?:^stop\s+when|^whenever|^repeat\s+(?:until|while)|\b(?:until|while))\s+(?:.*\s+)?([A-Za-z0-9_]*)$",
        stripped,
    )
    if cond_match:
        prefix = cond_match.group(1)
        if not prefix and not explicit and not line_before.endswith(" "):
            return None
        pool = list(_HL_CONDITION_COMPLETIONS) + [s for s in user_syms if s.kind == "var"]
        return col - len(prefix), _filter_items(pool, prefix)

    # `keep <value>` completion
    keep_match = re.match(r"^keep\s+([A-Za-z0-9_]*)$", stripped)
    if keep_match:
        prefix = keep_match.group(1)
        keep_pool = [
            CompletionItem("300 stamina", "300 stamina", "value", "保底", "保留 300 体力"),
            CompletionItem("500 stamina", "500 stamina", "value", "保底", "保留 500 体力"),
            *[s for s in user_syms if s.kind == "var"],
        ]
        return col - len(prefix), _filter_items(keep_pool, prefix)

    # Extract head action word when there is at least one space after it
    head_match = re.match(r"^(explore|raid|orochi|himiko|sea|sougenbi|awaken|awakening|secret|challenge|wanted|run)\s+(.*)$", stripped)
    if not head_match:
        return None
    head, rest = head_match.group(1), head_match.group(2)

    # Unit completion right after `for <N> `
    for_unit_match = re.search(r"\bfor\s+\S+\s+([A-Za-z]*)$", rest)
    if for_unit_match:
        prefix = for_unit_match.group(1)
        if head == "explore":
            units = [
                CompletionItem("chapters", "chapters", "unit", "章数", "探索章节轮数"),
                CompletionItem("battles", "battles", "unit", "场数", "探索战斗场数"),
            ]
        elif head == "raid":
            units = [
                CompletionItem("rounds", "rounds", "unit", "轮数", "结界突破页数（每页 9 人）"),
                CompletionItem("battles", "battles", "unit", "场数", "结界突破战斗场数"),
            ]
        else:
            units = [
                CompletionItem("battles", "battles", "unit", "场数", "御魂副本战斗场数"),
            ]
        return col - len(prefix), _filter_items(units, prefix)

    # Unit completion right after `leave <N> `
    if head == "raid":
        leave_unit = re.search(r"\bleave\s+\S+\s+([A-Za-z]*)$", rest)
        if leave_unit:
            prefix = leave_unit.group(1)
            return col - len(prefix), _filter_items(
                [CompletionItem("tickets", "tickets", "unit", "突破券", "保留的突破券数量")], prefix
            )

    # Inside `with "..."` or right after `with ` -> don't pop unrelated keywords
    if re.search(r"\bwith\s+(?:\"[^\"]*|'[^']*)$", rest) or re.search(r"\bwith\s+$", rest):
        return col, []

    # Token prefix being typed at the end of the action clause
    tok_match = re.search(r"([A-Za-z0-9_(\"']*)$", rest)
    prefix = tok_match.group(1) if tok_match else ""
    if not prefix and not explicit and not line_before.endswith(" "):
        return None

    if head == "explore":
        pool = list(_HL_EXPLORE_MODIFIERS)
    elif head == "raid":
        pool = list(_HL_RAID_MODIFIERS)
    elif head in _HL_SOUL_STAGE_COMPLETIONS:
        has_stage = bool(re.search(r'["\']', rest))
        pool = list(_HL_SOUL_MODIFIERS) if has_stage else list(_HL_SOUL_STAGE_COMPLETIONS[head]) + list(_HL_SOUL_MODIFIERS)
    elif head in ("awaken", "awakening"):
        pool = list(_HL_AWAKEN_MODIFIERS)
    elif head in ("secret", "challenge", "wanted"):
        pool = list(_HL_SIMPLE_BATTLE_MODIFIERS)
    elif head == "run":
        if not rest.strip() or (" " not in rest.strip() and not rest.endswith(" ")):
            pool = [s for s in user_syms if s.kind in ("task", "var")] + list(_HL_SOUL_MODIFIERS)
        else:
            pool = list(_HL_SOUL_MODIFIERS)
    else:
        return None

    return col - len(prefix), _filter_items(pool, prefix)


def _get_string_context(line_before: str) -> str:
    """Classify cursor context on a single line: 'code', 'comment', 'plain_string', or 'fstring_expr'."""
    in_quote: Optional[str] = None
    is_fstring = False
    brace_depth = 0
    in_format_spec = False
    i = 0
    n = len(line_before)
    while i < n:
        ch = line_before[i]
        if in_quote is None:
            if ch == "#":
                return "comment"
            if ch in ("'", '"'):
                in_quote = ch
                is_fstring = (
                    i > 0
                    and line_before[i - 1] in ("f", "F")
                    and (i == 1 or not (line_before[i - 2].isalnum() or line_before[i - 2] == "_"))
                )
                brace_depth = 0
                in_format_spec = False
            i += 1
            continue

        if ch == "\\" and brace_depth == 0:
            i += 2
            continue

        if not is_fstring:
            if ch == in_quote:
                in_quote = None
            i += 1
            continue

        if brace_depth == 0:
            if ch == in_quote:
                in_quote = None
                is_fstring = False
                i += 1
                continue
            if ch == "{":
                if i + 1 < n and line_before[i + 1] == "{":
                    i += 2
                    continue
                brace_depth = 1
                in_format_spec = False
                i += 1
                continue
            if ch == "}" and i + 1 < n and line_before[i + 1] == "}":
                i += 2
                continue
            i += 1
            continue

        if ch == "{":
            brace_depth += 1
            i += 1
            continue
        if ch == "}":
            brace_depth -= 1
            if brace_depth == 0:
                in_format_spec = False
            i += 1
            continue
        if ch == ":" and brace_depth == 1:
            in_format_spec = True
            i += 1
            continue
        if ch == in_quote:
            in_quote = None
            is_fstring = False
            brace_depth = 0
            in_format_spec = False
            i += 1
            continue
        i += 1

    if in_quote is None:
        return "code"
    if is_fstring and brace_depth > 0 and not in_format_spec:
        return "fstring_expr"
    return "plain_string"


def get_completions(
    code: str, row: int, col: int, *, explicit: bool = False
) -> tuple[int, list[CompletionItem]]:
    """Return `(replace_start_col, completion_items)` at 0-indexed `(row, col)`."""
    lines = code.splitlines()
    line = lines[row] if 0 <= row < len(lines) else ""
    col = max(0, min(col, len(line)))
    line_before = line[:col]

    str_ctx = _get_string_context(line_before)
    if str_ctx == "comment":
        return col, []

    preset_types = _infer_preset_types(code)

    # Inside `{...}` of an f-string: allow member access and state/user variable completions
    if str_ctx == "fstring_expr":
        member_match = re.search(r"([A-Za-z_][A-Za-z0-9_]*)\.([A-Za-z0-9_]*)$", line_before)
        if member_match:
            obj_name, prefix = member_match.group(1), member_match.group(2)
            resolved_obj = preset_types.get(obj_name, obj_name)
            members = list(_MEMBER_COMPLETIONS.get(resolved_obj, ()))
            return col - len(prefix), _filter_items(members, prefix)
        ident_match = re.search(r"([A-Za-z_][A-Za-z0-9_]*)$", line_before)
        prefix = ident_match.group(1) if ident_match else ""
        if not prefix and not explicit:
            return col, []
        pool = list(_STATE_COMPLETIONS) + _collect_user_symbols(code)
        return col - len(prefix), _filter_items(pool, prefix)

    # Inside a plain string (or f-string literal text outside `{...}`):
    # suppress variable/keyword completions; only allow known enum values for `param='...'`
    if str_ctx == "plain_string":
        text_before = "\n".join(lines[:row] + [line_before])
        call_ctx = _find_enclosing_call(text_before)
        if call_ctx is not None:
            val_match = re.search(
                r"([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(?:\[[^\]]*,\s*|\[)?([A-Za-z0-9_'\"]*)$",
                line_before,
            )
            if val_match:
                param_name, raw_val = val_match.group(1), val_match.group(2)
                if param_name in _PARAM_VALUE_COMPLETIONS:
                    candidates = list(_PARAM_VALUE_COMPLETIONS[param_name])
                    start_col = col - len(raw_val)
                    if raw_val or explicit:
                        return start_col, _filter_items(candidates, raw_val)
                    return start_col, candidates
        return col, []

    # 1. Member access: `explore.` / `realm_raid.` / `equip_souls.` / `state.` / preset var
    member_match = re.search(r"([A-Za-z_][A-Za-z0-9_]*)\.([A-Za-z0-9_]*)$", line_before)
    if member_match:
        obj_name, prefix = member_match.group(1), member_match.group(2)
        resolved_obj = preset_types.get(obj_name, obj_name)
        members = list(_MEMBER_COMPLETIONS.get(resolved_obj, ()))
        start_col = col - len(prefix)
        return start_col, _filter_items(members, prefix)

    text_before = "\n".join(lines[:row] + [line_before])
    call_ctx = _find_enclosing_call(text_before)

    # 2. Value completion right after `param=` (or inside `buffs=[...`)
    if call_ctx is not None:
        raw_callee, args_text = call_ctx
        callee = _resolve_callee(raw_callee, preset_types)
        val_match = re.search(
            r"([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(?:\[[^\]]*,\s*|\[)?([A-Za-z0-9_'\"]*)$",
            line_before,
        )
        if val_match:
            param_name, raw_val = val_match.group(1), val_match.group(2)
            if param_name in _PARAM_VALUE_COMPLETIONS:
                candidates = list(_PARAM_VALUE_COMPLETIONS[param_name])
                start_col = col - len(raw_val)
                if raw_val or explicit:
                    return start_col, _filter_items(candidates, raw_val)
                return start_col, candidates

        # 3. Inside call `(...)`: prioritize condition/state vars on first positional arg of run_when/run_until/run_while
        ident_match = re.search(r"([A-Za-z_][A-Za-z0-9_]*)$", line_before)
        prefix = ident_match.group(1) if ident_match else ""
        if not prefix and not explicit:
            return col, []
        used_params = set(re.findall(r"\b([A-Za-z_][A-Za-z0-9_]*)\s*=", args_text))
        call_params = [
            p for p in _params_for_callee(callee) if p.label.rstrip("=") not in used_params
        ]
        logic_items = [
            it for it in _TOP_LEVEL_COMPLETIONS if it.label in ("and", "or", "not", "True", "False")
        ]
        user_syms = _collect_user_symbols(code)
        is_first_cond_arg = (
            (callee.endswith((".run_when", ".run_until", ".run_while")) or callee == "farm_cycle")
            and "," not in args_text
            and "=" not in args_text
        )
        if is_first_cond_arg:
            pool = list(_STATE_COMPLETIONS) + user_syms + logic_items + call_params
        else:
            pool = call_params + list(_STATE_COMPLETIONS) + user_syms + logic_items
        return col - len(prefix), _filter_items(pool, prefix)

    # 3.5. High-level `.oas` clause context completions
    hl_res = _get_high_level_completions(code, lines, row, line_before, col, explicit=explicit)
    if hl_res is not None:
        return hl_res

    # 4. General / top-level identifier completion
    ident_match = re.search(r"([A-Za-z_][A-Za-z0-9_]*)$", line_before)
    prefix = ident_match.group(1) if ident_match else ""
    if not prefix and not explicit:
        return col, []

    pool = list(_TOP_LEVEL_COMPLETIONS) + _collect_user_symbols(code)
    return col - len(prefix), _filter_items(pool, prefix)


def get_code_hint(code: str, row: int, col: int) -> str:
    """Return a concise live signature/parameter hint for the cursor position."""
    lines = code.splitlines()
    line = lines[row] if 0 <= row < len(lines) else ""
    col = max(0, min(col, len(line)))
    line_before = line[:col]
    text_before = "\n".join(lines[:row] + [line_before])
    preset_types = _infer_preset_types(code)

    # 1. Inside a call: check active keyword parameter first, then full call signature
    call_ctx = _find_enclosing_call(text_before)
    if call_ctx is not None:
        raw_callee, _ = call_ctx
        callee = _resolve_callee(raw_callee, preset_types)
        param_match = re.search(r"([A-Za-z_][A-Za-z0-9_]*)\s*=[^,()]*$", line_before)
        if param_match and param_match.group(1) in _PARAM_HINTS:
            return f"提示: {_PARAM_HINTS[param_match.group(1)]}"
        if callee in _CALL_SIGNATURES:
            return f"签名: {_CALL_SIGNATURES[callee]}"

    # 2. On or right after a known symbol / dotted method
    dotted = re.search(r"([A-Za-z_][A-Za-z0-9_]*\.[A-Za-z_][A-Za-z0-9_]*)$", line_before)
    if dotted:
        resolved = _resolve_callee(dotted.group(1), preset_types)
        if resolved in _CALL_SIGNATURES:
            return f"签名: {_CALL_SIGNATURES[resolved]}"

    # 3. High-level `.oas` clause hint for current line
    stripped = line.lstrip()
    if stripped.startswith("stop when"):
        return _HL_CLAUSE_HINTS["stop when"]
    if stripped.startswith("return courtyard"):
        return _HL_CLAUSE_HINTS["return courtyard"]
    if stripped.startswith("shutdown emulator"):
        return _HL_CLAUSE_HINTS["shutdown emulator"]
    first_word_m = re.match(r"^([A-Za-z_][A-Za-z0-9_]*)", stripped)
    if first_word_m:
        fw = first_word_m.group(1)
        if fw in _HL_CLAUSE_HINTS and not stripped.startswith(f"{fw}."): 
            return _HL_CLAUSE_HINTS[fw]

    # 4. Find word under cursor
    left = col
    while left > 0 and (line[left - 1].isalnum() or line[left - 1] == "_"):
        left -= 1
    right = col
    while right < len(line) and (line[right].isalnum() or line[right] == "_"):
        right += 1
    word = line[left:right]
    if word in _SYMBOL_HINTS:
        return f"提示: {_SYMBOL_HINTS[word]}"
    if word in _PARAM_HINTS:
        return f"提示: {_PARAM_HINTS[word]}"

    return "提示: 输入自动补全 (Tab/Enter 确认, ↑↓ 选择, Ctrl+Space 触发, F1 帮助文档)"


SCRIPT_API_DOCS = """\
# 高层 .oas 脚本语法手册

## 1. 参数与全局护栏（写在脚本顶部）

```text
params:
    budget   = 1200 stamina    # 体力预算（支持 stamina / battles / chapters / rounds / tickets）
    reserve  = 300 stamina     # 保底体力
    duration = 2h              # 时长字面量（支持 2h / 90m / 30s / 500ms）
    soul     = orochi "悲鸣"   # 御魂副本规格（orochi / himiko / sea / sougenbi）

schedule medium                # 可选：托管模式（light 保守 / medium 标准 / heavy 高强）
stop when elapsed >= duration or spent >= budget
keep reserve
```

- `schedule <light|medium|heavy>`：切换后台零配置托管模式（同步更新 TUI 与 24h 耗体速率预估；也支持 `保守`/`标准`/`高强`）。
- `stop when <条件>`：全局停止护栏，条件满足时在每个动作检查点自动收尾；顶层 `or` 分支中的体力上限（如 `spent >= budget`）还会自动换算剩余预算注入 `explore` 与非业原火 `soul_zone` 的 `max_stamina`。
- `keep <体力值>`：自动为所有耗体任务注入保底体力，并维护 `stamina_low` 状态。

## 2. 响应式守护（`whenever`）与循环（`repeat`）

```text
whenever tickets full:
    raid with "默认/结界突破" until tickets == 0

repeat:
    explore hard (exp, drop) with "默认/探索" for 2 chapters
    run soul with "御魂/魂土" for 15 battles
        on storage_full -> explore hard (exp, drop) with "默认/探索" until tickets full
```

- `whenever <条件>:`：每步动作前自动检查，条件满足即刻插队执行（如满 30 突破券自动清券）。
- `repeat:` / `repeat 5:` / `repeat until <条件>:` / `repeat while <条件>:`：循环执行，并在触发 `stop when` 或 `on stamina_low:` 时自动退出。

## 3. 核心玩法动作（自然短语）

- **探索副本**（必须显式写终止条件）：`explore [hard|normal] [(exp, drop)] [with "分组/阵容"] [bonus (exp100, coin100)] <for N chapters|battles | until/while 条件>`
  - Buff 支持 `(exp)`、`(coin)`、`(drop)` 或组合 `(exp, drop)`。
- **结界突破**：`raid [with "分组/阵容"] [bonus coin100] [attempts N] [leave N tickets] [for N rounds|battles | until/while 条件]`
  - `attempts N`：同一目标最多重试 N 次；`leave N tickets`：保留 N 张突破券。
- **御魂副本**：
  - `orochi "悲鸣"` / `orochi "神罚"` / `orochi "拾层"`（八岐大蛇）
  - `himiko "日蚀"` / `himiko "叁层"`（日轮之陨）
  - `sea "肆层"`（永生之海）
  - `sougenbi "痴之阵"`（业原火，不耗体力）
  - 均支持追加 `with "分组/阵容"`、`bonus soul` / `bonus (soul, coin100)`、`for N battles`、`until <条件>`、`while <条件>`。
- **觉醒副本**：`awaken [fire|wind|water|thunder] ["拾层"] [with "分组/阵容"] [bonus awakening] [for N battles | until/while 条件]`（也支持 `awakening` 别名及中文属性 `火`/`风`/`水`/`雷`）。
- **秘闻副本**：`secret ["层数"] [with "分组/阵容"] [for N battles]`。
- **式神挑战**：`challenge ["章节"] ["式神"] [with "分组/阵容"] [for N battles]`。
- **悬赏封印**：`wanted [with "分组/阵容"] [for N battles]`。
- **智能加成管理（`bonus`）**：支持 `awakening` / `soul` / `coin50` / `coin100` / `exp100` / `exp50`；支持弹窗内自动下滑查找，若所选加成当前账号未拥有或已过期会输出警告并继续运行，队列或脚本结束前自动关闭本次开启的所有加成。
- **自然条件表达**：支持 `tickets [is] full`、`tickets [is] empty`、`tickets [is] not empty`、`stamina [is] empty`、`stamina [is] not empty`、`stamina_low`。
- **切换御魂**：`equip "分组/阵容"`（已是该阵容时自动跳过）。
- **调用子任务/脚本**：`run <soul参数 | task名 | 脚本名> [with "分组/阵容"] [for N battles]`。

## 4. 事件处理、子任务与收尾

- **行内兜底**：在动作下方缩进一行 `on <事件> -> <动作>`（如 `on storage_full -> explore ...`）。
- **顶层事件**：`on stamina_low:` 体力触及 `keep` 保底线后自动转入低耗/零耗体收尾（如突破、业原火）。
- **复用子任务**：`task clear_tickets:` 定义子任务，正文中直接写 `clear_tickets` 或 `run clear_tickets`。
- **收尾块**：`finally:` 脚本结束前始终执行，常用 `log ...`、`return courtyard` 与 `shutdown`。
- **辅助指令**：`wait 3s`、`log f"耗体 {stamina_spent}"`、`stop "原因"`、`return courtyard`、`shutdown`（或 `shutdown emulator`，关闭模拟器）。

## 5. 常用实时状态与智能按需探测

- **体力、耗时与时钟**：`stamina`、`tickets`、`ticket_cap`、`tickets full`、`tickets empty`、`has_tickets`、`spent`（累计耗体）、`stamina_low`、`elapsed`（有效活跃秒数，自动扣除离线/休眠/暂停，可直接与 `2h`/`90m` 比较）、`wall_elapsed`（真实墙上总秒数，含离线与休眠）、时钟谓词 `after 23:30` / `before 08:00` / `between 23:00 and 07:00`（支持跨午夜）与 `clock >= 23:30`
- **多场景实时资源**（所有变量在当前场景不可见且尚未缓存时，解释器会自动跳转至对应场景单帧读取并缓存；未被引用的资源不会触发跳转）：
  - 探索地图：`challenge_tickets`（式神挑战券，同屏顺带读取 `stamina` 和 `tickets`）
  - 御魂·八岐大蛇：`orochi_scales`（紫蛇皮/御魂上限当前值）、`orochi_scales_cap`（通常 8000）、`golden_scales`（金蛇皮/大蛇的逆鳞）
  - 觉醒材料（按四麒麟分高/中/低三级）：`fire_high`/`fire_mid`/`fire_low`、`wind_high`/`wind_mid`/`wind_low`、`water_high`/`water_mid`/`water_low`、`thunder_high`/`thunder_mid`/`thunder_low`，以及最近一次觉醒页快捷属性 `awakening_high`/`awakening_mid`/`awakening_low`
  - 均支持 `<状态> is empty` / `<状态> is not empty` 自然表达，以及 `refresh [soul|fire|wind|water|thunder|challenge_tickets|all]` 主动刷新
- **战绩与日志**：`battles`、`wins`、`losses`、`win_rate`、`elapsed_minutes`、`stamina_spent`

## 6. 完整示例

```text
params:
    budget   = 1200 stamina
    reserve  = 300 stamina
    duration = 2h
    soul     = orochi "悲鸣"

stop when elapsed >= duration or spent >= budget
keep reserve

whenever tickets full:
    raid with "默认/结界突破" attempts 2 until tickets == 0

repeat:
    explore hard (exp, drop) with "默认/探索" for 2 chapters
    run soul with "御魂/魂土" for 15 battles
        on storage_full -> explore hard (exp, drop) with "默认/探索" until tickets full

on stamina_low:
    raid with "默认/结界突破" until tickets == 0
    sougenbi "痴之阵" with "御魂/业原火" for 10 battles

finally:
    log f"完成: {battles} 场, 耗体 {stamina_spent}, 耗时 {elapsed_minutes:.1f}m"
    return courtyard
```
"""
