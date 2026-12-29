# `.oas` 脚本 API 与状态速查手册

本手册用于快速查阅高层 `.oas` 语法、底层 8 大任务对象参数、实时状态变量、辅助函数与编辑器快捷键。从零学习请先阅读 **[`.oas` 脚本编写指南](dsl_guide.md)**。

## 1. 高层 `.oas` 语法速查

### 护栏、循环与控制

| 语法 | 说明 |
| --- | --- |
| `params:` | 声明可被 `run_script(..., k=v)` 覆盖的默认参数，支持 `1200 stamina`、`2h`、`orochi "悲鸣"` |
| `schedule light \| medium \| heavy` | 切换后台托管模式（也支持 `保守` / `标准` / `高强`），实时生效 |
| `stop when <条件>` | 全局停止护栏；顶层 `or` 分支中的体力上限会自动注入 `explore` 与非业原火御魂的 `max_stamina` |
| `keep <体力>` | 全局体力保底线，自动传递给耗体副本并驱动 `stamina_low` |
| `whenever <条件>:` | 响应式守卫，每次动作前命中即插队；**块内动作必须自带局部结束条件** |
| `repeat:` / `repeat N:` / `repeat until\|while <条件>:` | 循环块；命中 `stop when` 或 `on stamina_low:` 时自动退出 |
| `if` / `elif` / `else:` | 条件分支；**块内动作必须自带局部结束条件** |
| `task <名称>:` | 定义可复用子任务，正文中直接 `<名称>` 或 `run <名称>` 调用 |
| `on <事件> -> <动作>` / `on stamina_low:` | 行内降级（如 `on storage_full -> ...`）或顶层体力触底兜底 |
| `finally:` | 脚本结束前始终执行的收尾块（常放 `log`、`return courtyard`、`shutdown`） |

### 玩法动作与常用指令

| 动作 | 语法模板 |
| --- | --- |
| 探索副本 | `explore [hard\|normal] [(exp, drop, coin)] [with "阵容"] [bonus (...)] <for N chapters\|battles \| until/while 条件>` |
| 结界突破 | `raid [with "阵容"] [bonus coin100] [attempts N] [leave N tickets] [for N rounds\|battles \| until/while 条件]` |
| 御魂副本 | `orochi\|himiko\|sea\|sougenbi ["层数"] [with "阵容"] [bonus soul] [for N battles \| until/while 条件]` |
| 觉醒副本 | `awaken [fire\|wind\|water\|thunder] ["拾层"] [with "阵容"] [bonus awakening] [for N battles \| until/while 条件]` |
| 秘闻副本 | `secret ["层数"] [with "阵容"] [for N battles]` |
| 式神挑战 | `challenge ["章节"] ["式神"] [with "阵容"] [for N battles]` |
| 悬赏封印 | `wanted [with "阵容"] [for N battles]` |
| 切换御魂 | `equip "分组/阵容"`（已是该阵容时自动跳过） |
| 复用调用 | `run <soul参数 \| task名 \| 脚本名> [with "阵容"] [bonus ...] [for N ...]` |
| 辅助指令 | `wait 3s`、`log f"..."`、`refresh [soul\|fire\|all]`、`return courtyard`、`shutdown [emulator]`、`stop ["原因"]` |

> **智能加成名称（`bonus` / `bonuses`）**：支持 `awakening`、`soul`、`coin_50`/`coin50`、`coin_100`/`coin100`、`exp_100`/`exp100`、`exp_50`/`exp50` 及对应中文别名。弹窗条目较多时自动翻页；账号未拥有或已过期会输出警告并跳过；任务结束自动关闭本次开启的全部加成。

## 2. 底层任务对象与参数

8 个内置任务对象均支持 `.run(...)` 与 `.preset(...)`；其中 `explore`、`realm_raid`、`soul_zone`、`awakening_zone` 额外支持惰性条件循环方法 `.run_when(cond, ...)`、`.run_until(cond, ..., max_iterations=200)`、`.run_while(cond, ..., max_iterations=200)`。

### `explore`（探索副本）

- 默认条件：`run_when(not tickets_full and has_stamina)`、`run_until(tickets_full or not has_stamina)`、`run_while(has_stamina and not tickets_full)`

| 参数 | 默认值 | 说明 |
| --- | --- | --- |
| `difficulty` | `"hard"` | `"hard"`（困难）或 `"normal"`（普通） |
| `chapters` | `1` | 单次最多刷取章节数（`0` 不限） |
| `buffs` | `None` | 目标怪物 Buff：`"exp"` / `"coin"` / `"drop"` 或列表 |
| `buff_mode` | `"any"` | Buff 匹配模式：`"any"`（任一）或 `"all"`（全部） |
| `preset_team` | `""` | 战斗准备界面预设阵容：`"分组/阵容"` 或 `"阵容"`（留空不切） |
| `bonuses` | `None` | 智能管理加成，如 `["exp_100", "coin_100"]` |
| `stop_on_full` | `True` | 突破券满（如 30/30）时自动停止 |
| `max_battles` | `0` | 单次最大战斗数（`0` 不限） |
| `max_stamina` | `None` | 最大消耗体力上限（`None` 不限） |
| `min_stamina` | `3` | 低于该体力时停止 |
| `repeat` | `True` | 刷完章节后自动重进 |
| `entry` | `(1450, 635)` | 探索大地图章节入口坐标 |
| `exit_no_target` | `True` | 无目标 Buff 怪时退出章节重进 |
| `expected_battle_duration` | `8.0` | 初始单场时长估计（首战自动校准并按难度/阵容锁定） |

### `realm_raid`（结界突破）

- 默认条件：`run_when(has_tickets)`、`run_until(tickets_empty)`、`run_while(has_tickets)`（循环方法未指定 `rounds`/`max_battles` 时默认每步 `rounds=1`）

| 参数 | 默认值 | 说明 |
| --- | --- | --- |
| `rounds` | `0`（循环单步 `1`） | 最多刷取页数（1 页 = 9 格，`0` 表示清光突破券） |
| `max_battles` | `0` | 单次最大战斗数（`0` 不限） |
| `max_attempts` | `2` | 同一目标最多尝试次数 |
| `refresh_on_fail` | `True` | 达到 `max_attempts` 仍失败时自动刷新 |
| `auto_refresh` | `True` | 允许自动刷新突破面板 |
| `skip_failed` | `True` | 跳过已失败目标 |
| `min_tickets` | `1` | 低于该突破券数量时停止 |
| `preset_team` | `""` | 战斗准备界面预设阵容（留空不切） |
| `bonuses` | `None` | 智能管理加成（自动回庭院切换），如 `["coin_100"]` |

### `soul_zone`（御魂副本）

- 默认条件：`run_when(has_stamina)`、`run_until(not has_stamina)`、`run_while(has_stamina)`

| 参数 | 默认值 | 说明 |
| --- | --- | --- |
| `dungeon` | `"orochi"` | `"orochi"`（八岐大蛇）/ `"sougenbi"`（业原火）/ `"himiko"`（日轮之陨）/ `"sea"`（永生之海） |
| `stage` | `""`（按副本默认） | 层数，如 `"悲鸣"` / `"神罚"` / `"拾层"` / `"痴之阵"` / `"日蚀"` / `"肆层"` |
| `max_battles` | `1` | 单次最大战斗数（`0` 不限） |
| `max_stamina` | `None` | 最大消耗体力上限（`None` 不限） |
| `min_stamina` | `12` | 低于该体力时停止 |
| `preset_team` | `""` | 战斗准备界面预设阵容（留空不切） |
| `bonuses` | `None` | 智能管理加成，如 `["soul", "coin_100"]` |
| `stop_on_storage_full` | `True` | 御魂满仓时自动停止 |
| `lock_team` | `True` | 开战前确保锁定阵容 |
| `auto_battle` | `True` | 战斗中自动切换为「自动」 |
| `max_stage_scrolls` | `5` | 层数列表最大滑动次数 |

### `awakening_zone`（觉醒材料副本）

- 默认条件：`run_when(has_stamina)`、`run_until(not has_stamina)`、`run_while(has_stamina)`

| 参数 | 默认值 | 说明 |
| --- | --- | --- |
| `dungeon` | `"fire"` | `"fire"` / `"wind"` / `"water"` / `"thunder"` |
| `stage` | `"拾层"` | 目标层数（`"壹层"` ~ `"拾层"`） |
| `max_battles` | `1` | 单次最大战斗数（`0` 不限） |
| `max_stamina` | `None` | 最大消耗体力上限（`None` 不限） |
| `min_stamina` | `6` | 低于该体力时停止 |
| `preset_team` | `""` | 战斗准备界面预设阵容（留空不切） |
| `bonuses` | `None` | 智能管理加成，如 `["awakening"]` |
| `lock_team` | `True` | 开战前确保锁定阵容 |
| `auto_battle` | `True` | 战斗中自动切换为「自动」 |
| `max_stage_scrolls` | `4` | 层数列表最大滑动次数 |

### `secret_zone`（秘闻副本）

| 参数 | 默认值 | 说明 |
| --- | --- | --- |
| `zone_name` | `""` | 秘闻副本名；留空默认进入每周轮换秘闻（竞速/百战） |
| `stage` | `""` | 目标层数；留空直接打当前已选中层 |
| `max_battles` | `10` | 最大战斗数（`0` 不限） |
| `max_stamina` | `None` | 最大消耗体力上限 |
| `min_stamina` | `3` | 低于该体力时停止 |
| `stop_on_defeat` | `True` | 战斗失败时立即停止 |
| `preset_team` | `""` | 战斗准备界面预设阵容 |

### `shikigami_challenge`（式神挑战）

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

## 3. 实时状态变量（只读）

可直接读取或通过 `state.<属性>` 访问。跨场景资源首次引用且未缓存时，解释器会自动跳转至对应场景单帧读取并缓存；未引用的资源不会触发跳转。

### 体力、突破券与战绩

| 变量 | 类型 | 说明 |
| --- | --- | --- |
| `stamina` / `stamina_spent` | `int \| None` / `int` | 当前体力 / 累计消耗体力（高层简写 `spent`） |
| `has_stamina` / `stamina_low` | `bool` | 体力充足 / 触及 `keep` 保底线或不足 |
| `tickets` / `ticket_cap` | `int \| None` / `int` | 当前突破券 / 上限（通常为 `30`） |
| `tickets_full` / `tickets_empty` / `has_tickets` | `bool` | 满券 / 空券 / 仍有突破券（未知时安全放行） |
| `battles` / `wins` / `losses` / `win_rate` | `int` / `float` | 累计战斗 / 胜利 / 失败 / 胜率百分比（`0~100`） |
| `stamina_per_hour` | `float` | 当前每小时耗体效率 |
| `current_team` / `current_group` | `str` | 最近切换的预设阵容与分组 |
| `schedule_profile` | `str` | 当前托管模式（`light` / `medium` / `heavy`） |
| `last_stop_reason` | `str` | 上一次任务停止原因 |

### 时长与时钟

| 变量 / 谓词 | 类型 | 说明 |
| --- | --- | --- |
| `elapsed_seconds` / `elapsed_minutes` / `elapsed_hours` | `float` | 有效活跃时长（自动扣除离线/休眠/暂停；高层 `elapsed` 对应秒数） |
| `wall_elapsed_seconds` / `wall_elapsed_minutes` / `wall_elapsed_hours` | `float` | 真实墙上总耗时（含离线与休眠；高层 `wall_elapsed` 对应秒数） |
| `clock` | `str` | 当前 24 小时制本地时间（`HH:MM`） |
| `after HH:MM` / `before HH:MM` / `between HH:MM and HH:MM` | 高层谓词 | 时钟判断（`between` 支持跨午夜） |

### 跨场景按需探测资源

| 变量 | 探测场景 | 说明 |
| --- | --- | --- |
| `challenge_tickets` | 探索地图 | 式神挑战券（同屏顺带刷新体力与突破券） |
| `orochi_scales` / `orochi_scales_cap` | 八岐大蛇 | 紫蛇皮 / 御魂上限当前值与上限（通常 `8000`） |
| `golden_scales` | 八岐大蛇 | 金蛇皮（大蛇的逆鳞） |
| `fire_high` / `fire_mid` / `fire_low` | 觉醒·火麒麟 | 火麒麟高/中/低级材料 |
| `wind_high` / `wind_mid` / `wind_low` | 觉醒·风麒麟 | 风麒麟高/中/低级材料 |
| `water_high` / `water_mid` / `water_low` | 觉醒·水麒麟 | 水麒麟高/中/低级材料 |
| `thunder_high` / `thunder_mid` / `thunder_low` | 觉醒·雷麒麟 | 雷麒麟高/中/低级材料 |
| `awakening_high` / `awakening_mid` / `awakening_low` | 最近觉醒页 | 最近一次进入的觉醒页高/中/低级材料快捷属性 |

## 4. 辅助函数与复用接口

| 函数 | 说明 |
| --- | --- |
| `refresh(target="all")` | 主动跳转刷新指定资源分组（`"all"` / `"stamina"` / `"tickets"` / `"challenge_tickets"` / `"soul"` / `"golden_scales"` / `"awakening"` / `"fire"` / `"wind"` / `"water"` / `"thunder"`） |
| `farm_cycle(until=None, target_stamina=None, max_minutes=None, max_cycles=0, explore_team=None, raid_team=None, buffs=None, leave_tickets=0, ...)` | 探索 ↔ 结界突破一键循环 |
| `param(name, default=None)` | 读取传入参数或返回默认值（高层 `params:` 块自动生成） |
| `run_script(name, **params)` | 调用 `configs/scripts/` 或 `src/onmyoji/builtin_scripts/` 中的其他 `.oas` 脚本 |
| `return_courtyard()` | 导航返回庭院 |
| `shutdown_emulator()` | 关闭安卓模拟器（ADB 关机 + macOS MuMu 优雅退出兜底） |
| `wait(seconds=1.0)` | 暂停指定秒数（支持立即打断停止） |
| `log(*args)` | 写入运行日志；不传参数时自动输出战绩、耗体与突破券摘要 |
| `stop(reason="")` | 安全提前结束脚本 |

## 5. 编辑器快捷键与 Vim 模式

- **补全与文档**：`Tab` / `Enter` 确认补全，`↑` / `↓` 切换候选，`Ctrl+Space` 手动触发补全，`F1` 开关帮助文档（Web GUI 点击右上角「帮助文档」）。
- **保存与退出**：`Ctrl+S`（macOS 支持 `Cmd+S`）校验并保存，`F2` 开关 Vim 模式，`Esc` 依次关闭补全 → 退出 `INSERT`/`VISUAL` → 关闭文档。
- **Vim 常用键位**：
  - 进入插入/可视：`i` / `a` / `I` / `A` / `o` / `O` / `s` / `C` / `cc`、`v`；返回 `NORMAL` 用 `Esc` 或 `jj`（插入模式下 `jk` 输出字面量 `j`）
  - 移动：`h` `j` `k` `l`、`w` `b` `e`、`0` `^` `$`、`gg` / `G`
  - 编辑：`x` / `X`、`dd`、`yy`、`p` / `P`、`D`、`J`、`u`（撤销）、`Ctrl+R`（重做）
  - 可视模式：`v` 选中后按 `y` 复制、`d`/`x` 删除、`c` 替换
