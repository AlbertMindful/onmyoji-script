# Onmyoji Custom Script API Reference

内置脚本支持**高层声明式 `.oas` 语法**与**底层安全 Python 子集（IR）**，可在 TUI 中按 `e` 打开编辑器编写并保存为自定义配置，或直接在 `configs/scripts/*.oas` 中编辑（自动热重载）。

## 1. 任务对象与方法

所有 8 个内置任务对象均提供 `.run(...)` 与 `.preset(...)`。其中 `explore`、`realm_raid`、`soul_zone`、`awakening_zone` 额外提供 `.run_when()`、`.run_until()`、`.run_while()`（条件参数均支持**惰性求值**与默认条件）；`equip_souls` 提供 `.use()`、`.ensure()`、`.run_when()`。

### `explore`（探索副本）

- `explore.run(...)`：执行一次探索。
- `explore.run_when(condition=not tickets_full and has_stamina, ...)`：条件为真时执行。
- `explore.run_until(condition=tickets_full or not has_stamina, ..., max_iterations=200)`：循环执行直到条件为真（遇体力不足、满券或零进度自动安全退出）。
- `explore.run_while(condition=has_stamina and not tickets_full, ..., max_iterations=200)`：条件为真时循环执行。

| 参数 | 默认值 | 说明 |
| --- | --- | --- |
| `difficulty` | `"hard"` | 章节难度：`"hard"`（困难）或 `"normal"`（普通） |
| `chapters` | `1` | 单次调用最多刷取章节数（`0` 不限） |
| `buffs` | `None` | 目标怪物 Buff：`"exp"` / `"coin"` / `"drop"` 或列表如 `["exp", "drop"]` |
| `buff_mode` | `"any"` | Buff 匹配模式：`"any"`（任一）或 `"all"`（全部） |
| `preset_team` | `""` | 战斗准备界面预设阵容：`"分组/阵容"` 或 `"阵容"`（留空不切） |
| `bonuses` | `None` | 智能管理加成：如 `["exp_100", "coin_100"]` |
| `stop_on_full` | `True` | 突破券满（如 30/30）时自动停止 |
| `max_battles` | `0` | 单次最大战斗数（`0` 不限） |
| `max_stamina` | `None` | 最大消耗体力上限（`None` 不限） |
| `min_stamina` | `3` | 低于该体力时停止 |
| `repeat` | `True` | 刷完章节后是否自动重进 |
| `entry` | `(1450, 635)` | 探索大地图章节入口坐标 |
| `exit_no_target` | `True` | 无目标 Buff 怪时退出章节重进 |
| `expected_battle_duration` | `8.0` | 初始单场战斗时长估计（首战自动校准并按难度/阵容锁定） |

### `realm_raid`（结界突破）

- `realm_raid.run(...)`：执行结界突破（默认 `rounds=0`，刷光可用突破券）。
- `realm_raid.run_when(condition=has_tickets, ...)` / `run_until(condition=tickets_empty, ...)` / `run_while(condition=has_tickets, ...)`：`run_until` / `run_while` 未指定 `rounds`/`max_battles` 时默认每步 `rounds=1`。

| 参数 | 默认值 | 说明 |
| --- | --- | --- |
| `rounds` | `0`（循环方法单步 `1`） | 最多刷取页数（1 页 = 9 格，`0` 表示刷光突破券） |
| `max_battles` | `0` | 单次最大战斗数（`0` 不限） |
| `max_attempts` | `2` | 同一目标最多尝试次数 |
| `refresh_on_fail` | `True` | 达到 `max_attempts` 仍失败时自动刷新 |
| `auto_refresh` | `True` | 允许自动刷新突破面板 |
| `skip_failed` | `True` | 跳过已失败目标 |
| `min_tickets` | `1` | 低于该突破券数量时停止 |
| `preset_team` | `""` | 战斗准备界面预设阵容（留空不切） |
| `bonuses` | `None` | 智能管理加成（自动回庭院切换）：如 `["coin_100"]` |

### `soul_zone`（御魂副本）

- 支持 `.run()` / `.run_when(condition=has_stamina, ...)` / `.run_until(condition=not has_stamina, ...)` / `.run_while(condition=has_stamina, ...)` / `.preset()`。

| 参数 | 默认值 | 说明 |
| --- | --- | --- |
| `dungeon` | `"orochi"` | 副本：`"orochi"`（八岐大蛇）/ `"sougenbi"`（业原火）/ `"himiko"`（日轮之陨）/ `"sea"`（永生之海） |
| `stage` | `""`（按副本默认） | 层数，如 `"悲鸣"` / `"神罚"` / `"拾层"` / `"痴之阵"` / `"日蚀"` / `"肆层"` |
| `max_battles` | `1` | 单次最大战斗数（`0` 不限） |
| `max_stamina` | `None` | 最大消耗体力上限（`None` 不限） |
| `min_stamina` | `12` | 低于该体力时停止 |
| `preset_team` | `""` | 战斗准备界面预设阵容（留空不切） |
| `bonuses` | `None` | 智能管理加成：如 `["soul", "coin_100"]` |
| `stop_on_storage_full` | `True` | 御魂满仓时自动停止 |
| `lock_team` | `True` | 开战前确保锁定阵容 |
| `auto_battle` | `True` | 战斗中自动切换为「自动」 |
| `max_stage_scrolls` | `5` | 层数列表最大滑动次数 |

### `awakening_zone`（觉醒材料副本）

- 支持 `.run()` / `.run_when(condition=has_stamina, ...)` / `.run_until(condition=not has_stamina, ...)` / `.run_while(condition=has_stamina, ...)` / `.preset()`。

| 参数 | 默认值 | 说明 |
| --- | --- | --- |
| `dungeon` | `"fire"` | 麒麟类型：`"fire"` / `"wind"` / `"water"` / `"thunder"` |
| `stage` | `"拾层"` | 目标层数（`"壹层"` ~ `"拾层"`） |
| `max_battles` | `1` | 单次最大战斗数（`0` 不限） |
| `max_stamina` | `None` | 最大消耗体力上限（`None` 不限） |
| `min_stamina` | `6` | 低于该体力时停止 |
| `preset_team` | `""` | 战斗准备界面预设阵容（留空不切） |
| `bonuses` | `None` | 智能管理加成：如 `["awakening"]` |
| `lock_team` | `True` | 开战前确保锁定阵容 |
| `auto_battle` | `True` | 战斗中自动切换为「自动」 |
| `max_stage_scrolls` | `4` | 层数列表最大滑动次数 |

### `secret_zone`（秘闻副本）

- 支持 `.run(...)` 与 `.preset(...)`。

| 参数 | 默认值 | 说明 |
| --- | --- | --- |
| `zone_name` | `""` | 秘闻副本名；留空默认进入左上每周轮换秘闻（竞速/百战） |
| `stage` | `""` | 目标层数；留空直接打当前已选中层 |
| `max_battles` | `10` | 最大战斗数（`0` 不限） |
| `max_stamina` | `None` | 最大消耗体力上限 |
| `min_stamina` | `3` | 低于该体力时停止 |
| `stop_on_defeat` | `True` | 战斗失败时立即停止 |
| `preset_team` | `""` | 战斗准备界面预设阵容 |

### `shikigami_challenge`（式神挑战）

- 支持 `.run(...)` 与 `.preset(...)`。

| 参数 | 默认值 | 说明 |
| --- | --- | --- |
| `chapter_name` | `""` | 目标探索章节名 |
| `shikigami_name` | `""` | 目标式神名 |
| `max_battles` | `1` | 最大战斗数（`0` 不限） |
| `min_tickets` | `1` | 低于该挑战券数量时停止 |
| `max_tickets` | `None` | 最大消耗挑战券数 |
| `stop_on_defeat` | `True` | 战斗失败时立即停止 |
| `preset_team` | `""` | 战斗准备界面预设阵容 |

### `wanted_quests`（悬赏封印）

- 支持 `.run(...)` 与 `.preset(...)`。

| 参数 | 默认值 | 说明 |
| --- | --- | --- |
| `skip_demon_seal` | `True` | 跳过妖气封印 |
| `allow_challenge_ticket` | `True` | 允许使用挑战券打式神挑战 |
| `max_bounties` | `4` | 最多处理悬赏任务数量 |
| `max_battles` | `0` | 总战斗场数上限（`0` 不限） |
| `preset_team` | `""` | 统一预设阵容 |

### `equip_souls`（式神录装备御魂）

- `equip_souls.run(team, group="", return_after=True, skip_if_same=False, max_group_scrolls=4, max_team_scrolls=6)`（支持 `team="分组/阵容"` 简写）
- `equip_souls.use(team, ...)`：`.run()` 的简写
- `equip_souls.ensure(team, ...)`：当前已是该阵容时自动跳过
- `equip_souls.run_when(condition, team, ...)`：条件为真时切换

## 2. 实时状态变量（只读，支持智能按需探测）

每次读取都会自动同步最新游戏状态（也可通过 `state.<属性>` 访问）。若某个多场景资源尚未缓存且当前画面不可见，解释器会自动跳转至对应场景单帧读取同屏全部资源并缓存（未引用的状态不会触发跳转）：

| 变量 | 类型 | 说明 |
| --- | --- | --- |
| `tickets` / `ticket_cap` | `int \| None` / `int` | 当前突破券与上限（通常为 `30`） |
| `tickets_full` / `tickets_empty` | `bool` | 突破券已满（`>= cap`）/ 已空（`<= 0`） |
| `has_tickets` | `bool` | 仍有突破券（`tickets > 0` 或尚未检测） |
| `challenge_tickets` | `int \| None` | 式神挑战券（未知时自动跳转探索地图读取） |
| `orochi_scales` / `orochi_scales_cap` | `int \| None` / `int` | 紫蛇皮/御魂上限当前值与上限（未知时自动跳转八岐大蛇读取） |
| `golden_scales` | `int \| None` | 金蛇皮/大蛇的逆鳞（未知时自动跳转八岐大蛇读取） |
| `fire_high` / `fire_mid` / `fire_low` | `int \| None` | 火麒麟高/中/低级觉醒材料（按需跳转觉醒页签读取） |
| `wind_high` / `wind_mid` / `wind_low` | `int \| None` | 风麒麟高/中/低级觉醒材料（按需跳转觉醒页签读取） |
| `water_high` / `water_mid` / `water_low` | `int \| None` | 水麒麟高/中/低级觉醒材料（按需跳转觉醒页签读取） |
| `thunder_high` / `thunder_mid` / `thunder_low` | `int \| None` | 雷麒麟高/中/低级觉醒材料（按需跳转觉醒页签读取） |
| `awakening_high` / `awakening_mid` / `awakening_low` | `int \| None` | 最近一次进入的觉醒页高/中/低级材料快捷属性 |
| `stamina` / `stamina_spent` | `int \| None` / `int` | 当前体力 / 累计消耗体力 |
| `has_stamina` | `bool` | 体力充足（`>= 3` 且未触发体力耗尽） |
| `battles` / `wins` / `losses` | `int` | 累计战斗 / 胜利 / 失败场次 |
| `win_rate` | `float` | 胜率百分比（`0 ~ 100`） |
| `elapsed_seconds` / `elapsed_minutes` / `elapsed_hours` | `float` | 脚本已运行时长（秒 / 分钟 / 小时） |
| `stamina_per_hour` | `float` | 当前每小时体力消耗效率 |
| `current_team` / `current_group` | `str` | 最近切换的预设阵容与分组 |
| `last_stop_reason` | `str` | 上一次任务停止原因 |

## 3. 辅助函数与复用接口

- `refresh(target="all")`：主动跳转并刷新指定资源分组（支持 `"all"`、`"stamina"`、`"tickets"`、`"challenge_tickets"`、`"soul"`/`"orochi"`、`"golden_scales"`、`"awakening"`、`"fire"`、`"wind"`、`"water"`、`"thunder"`；高层 `.oas` 可直接写 `refresh soul` / `refresh fire`）。

- `farm_cycle(until=None, target_stamina=None, max_minutes=None, max_cycles=0, explore_team=None, raid_team=None, buffs=None, leave_tickets=0, ...)`：探索 ↔ 结界突破一键循环。
- `param(name, default=None)`：读取传入参数或返回默认值（高层语法中由 `params:` 块自动生成）。
- `run_script(name, **params)`：调用 `configs/scripts/` 或 `src/onmyoji/builtin_scripts/` 中的其他 `.oas` 脚本。
- `return_courtyard()`：导航返回庭院。
- `shutdown_emulator()`：关闭安卓模拟器（ADB 关机 + macOS MuMu 优雅退出兜底）。
- `wait(seconds=1.0)`：暂停指定秒数（支持 TUI 暂停/停止打断）。
- `log(*args)`：写入运行日志；不传参数时自动输出当前战绩、已耗体力与突破券摘要。
- `stop(reason="")`：安全提前结束脚本。

> 智能加成名称（`bonuses` 参数或高层 `bonus` 子句）支持：`"awakening"`、`"soul"`、`"coin_50"`（或 `"coin50"`）、`"coin_100"`（或 `"coin100"`）、`"exp_100"`（或 `"exp100"`）、`"exp_50"`（或 `"exp50"`）及对应中文别名。弹窗条目较多时会自动下滑翻页；若账号未拥有或已过期所选加成，会记录警告并跳过继续运行。

## 4. 语法与运算符

- **高层声明式 `.oas`**：支持 `params:`、`stop when`（自动向探索/御魂注入剩余体力预算）、`keep`、`whenever`、`repeat:` / `repeat N:` / `repeat until/while`、`task`、`on <event>`、`finally:`、`bonus`、`shutdown`，详见 `docs/dsl_guide.md`。
- **底层 IR 运算符**：逻辑运算符仅用 `and`、`or`、`not`（禁止 `&`、`|`、`~`）；支持算术 `+ - * / // %`、比较 `== != < <= > >= in not in is is not`。
- **控制流与表达式**：`while`、`for`、`if / elif / else`、三元表达式、`def / return`、`break`、`continue`、f-string、列表/字典/集合推导式、切片与元组解包。

## 5. 常用示例

```oas
# 高层声明式：限时限体托管 + 满券清突破 + 收尾关模拟器
params:
    budget  = 1000 stamina
    reserve = 200 stamina

stop when elapsed >= 2h or spent >= budget
keep reserve

whenever tickets full:
    raid with "默认/结界突破" until tickets empty

repeat:
    explore hard (exp, drop) with "默认/探索" bonus (exp100, coin100) for 2 chapters
    orochi "悲鸣" with "御魂/魂土" bonus soul for 15 battles
        on storage_full -> explore hard (exp, drop) with "默认/探索" until tickets full

finally:
    log f"完成：{battles} 场，耗体 {stamina_spent}"
    return courtyard
    shutdown emulator
```

```python
# 底层 IR：命名条件（在 run_until / run_when / while 中每轮动态重新求值）
stop_explore = tickets_full or stamina_spent >= 300
can_continue = stamina_spent < 300 and (has_stamina or has_tickets)

while can_continue:
    explore.run_until(stop_explore, difficulty="hard", buffs=["exp", "drop"])
    realm_raid.run_when(tickets >= 9, rounds=1, max_attempts=2)

return_courtyard()
```

## 6. 编辑器快捷键与 Vim 模式

- **代码补全与提示**：
  - `Tab` / `Enter`：确认当前代码补全项
  - `↑` / `↓`：在补全候选中上下选择
  - `Ctrl+Space`：手动触发代码补全
- **面板与保存**：
  - `F1`：打开 / 关闭内置接口帮助文档
  - `F2`：开启 / 关闭 Vim 模式（默认开启）
  - `Ctrl+S`：校验并保存自定义脚本
  - `Esc`：依次关闭补全 → 退出 INSERT/VISUAL 回到 NORMAL → 关闭文档 → 取消编辑
- **Vim 常用键位**：
  - 模式切换：`i` / `a` / `I` / `A` / `o` / `O` / `s` / `C` / `cc` 进入 `INSERT`，`v` 进入 `VISUAL`，`Esc` 或 `jj` 回 `NORMAL`；`INSERT` 模式下 `jk` 输出字面量 `j`
  - 移动：`h` `j` `k` `l`、`w` `b` `e`、`0` `^` `$`、`gg` / `G`
  - 编辑：`x` / `X`、`dd`（删行）、`yy`（复制行）、`p` / `P`（粘贴）、`D`、`J`、`u`（撤销）、`Ctrl+R`（重做）
  - 可视模式：`v` 选中后按 `y` 复制、`d`/`x` 删除、`c` 替换
