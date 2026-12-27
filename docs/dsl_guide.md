# Onmyoji Auto Script DSL 编写指南

Onmyoji Auto Script 采用**双层 DSL 架构**，统一使用 `.oas` 文件：

1. **高层声明式 / 响应式 DSL（推荐用于日常编排）**：更贴近自然表达，直接写 `params:`、`stop when`、`keep`、`whenever`、`repeat:`、`on <event>`、`finally:`、智能加成 `bonus` 以及自然单位（`2h`、`1200 stamina`、`15 battles`、`tickets full`）。
2. **底层类 Python IR（精确控制与扩展）**：保留完整的过程式控制流（`def`、`for`、`while`、推导式、`.preset()`），覆盖全部 8 个内置任务对象。高层 DSL 会通过 LRU 缓存一次性编译（降级）为底层 IR，由同一个 `ScriptInterpreter` 执行，**几乎零额外运行开销**。

---

## 0. 高层声明式语法速览（推荐）

把「预算、保底体力、满券清结界、智能加成、满仓降级、低体切无体力玩法、收尾回庭院/关模拟器」自然地写成声明与规则：

```oas
params:
    budget   = 1200 stamina
    reserve  = 300 stamina
    duration = 2h
    soul     = orochi "悲鸣"

stop when elapsed >= duration or spent >= budget
keep reserve

whenever tickets full:
    raid with "默认/结界突破" bonus coin100 until tickets empty

repeat:
    explore hard (exp, drop) with "默认/探索" bonus (exp100, coin100) for 2 chapters
    run soul with "御魂/魂土" bonus soul for 15 battles
        on storage_full -> explore hard (exp, drop) with "默认/探索" until tickets full

on stamina_low:
    raid with "默认/结界突破" until tickets empty
    sougenbi "痴之阵" with "御魂/业原火" for 10 battles

finally:
    log f"日常完成：共 {battles} 场，耗体 {stamina_spent}，耗时 {elapsed_minutes:.1f}m"
    return courtyard
```

### 高层语法要素

- **参数块 `params:`**：声明可被 `run_script(..., budget=800)` 覆盖的参数；支持御魂规格字面量（如 `soul = orochi "悲鸣"`）。
- **自然单位与别名**：
  - 时间：`2h`、`90m`、`30s`、`500ms`（自动编译为秒数）
  - 计数：`1200 stamina`、`15 battles`、`2 chapters`、`3 rounds`、`30 tickets`
  - 状态简写：`spent`（`stamina_spent`）、`elapsed`（`elapsed_seconds`）、`tickets full`（`tickets_full`）、`tickets empty`（`tickets_empty`）
- **全局约束与守卫**：
  - `stop when <条件>`：全局停止条件，会在循环与每个动作前动态检查。顶层 `or` 分支中出现的无条件体力上限（如 `spent >= budget` 或 `stamina_spent >= 1000`）还会自动换算剩余预算并注入到 `explore` 与非业原火 `soul_zone` 的 `max_stamina` 参数中，避免单次副本超刷。
  - `keep <体力>`：保留体力底线，自动传递给 `explore` / 非业原火 `soul_zone` 的 `min_stamina` 并驱动 `stamina_low`。
  - `whenever <条件>:`：响应式守卫，每次动作前自动检查并在命中时插队执行。
- **循环与分支**：
  - `repeat:` / `repeat N:` / `repeat until <条件>:` / `repeat while <条件>:`（触发 `stop when` 或定义了 `on stamina_low:` 且体力触底时自动跳出）
  - 支持 `if <条件>:` / `elif <条件>:` / `else:` 条件分支
- **领域动作**：
  - `explore [hard|normal] [(exp, drop, coin)] [with "阵容"] [bonus (exp100, coin100)] [for N chapters|battles | until <条件> | while <条件>]`
  - `raid [with "阵容"] [bonus coin100] [attempts N] [leave N tickets] [for N rounds|battles | until <条件> | while <条件>]`
  - `orochi | himiko | sea | sougenbi ["层数"] [with "阵容"] [bonus soul] [for N battles | until <条件> | while <条件>]`
  - `awaken [fire|wind|water|thunder] ["拾层"] [with "阵容"] [bonus awakening] [for N battles | until <条件> | while <条件>]`（也支持 `awakening` 别名及中文 `火`/`风`/`水`/`雷`）
  - `secret ["层数"] [with "阵容"] [for N battles]`（秘闻副本）
  - `challenge ["章节"] ["式神"] [with "阵容"] [for N battles]`（式神挑战）
  - `wanted [with "阵容"] [for N battles]`（悬赏封印）
  - `equip "阵容"`（切换御魂预设，已是该阵容时自动跳过）
  - `run <目标> [with "阵容"] [bonus ...] [for N battles|chapters|rounds]`（调用 `soul` 参数、本地 `task`、内置脚本或其他 `.oas` 脚本）
  - `wait 2s`、`log "..."`、`return courtyard`、`shutdown`（或 `shutdown emulator`，通过 ADB 关机 + macOS MuMu 优雅退出兜底）、`stop ["原因"]`
- **自然条件表达**：
  - 支持 `tickets [is] full`、`tickets [is] empty`、`tickets [is] not empty`（编译为 `has_tickets`，未读到时安全放行）、`stamina [is] empty`（编译为 `not has_stamina`）、`stamina [is] not empty`（编译为 `has_stamina`）、`stamina_low`、`elapsed >= 2h`、`spent >= 1200 stamina`。
  - 底层 IR 保留标准 Python `None`（代表“尚未读取/未知”，区别于已耗尽的 `0`），推荐在底层 IR 直接使用 `has_tickets`、`tickets_empty`、`has_stamina`。
- **智能加成管理（`bonus`）**：
  - 支持 `awakening`（觉醒）、`soul`（御魂）、`coin50` / `coin_50`（金币 50%）、`coin100` / `coin_100`（金币 100%）、`exp100` / `exp_100`（经验 100%）、`exp50` / `exp_50`（经验 50%），多个加成用括号包裹如 `bonus (soul, coin100)`，单个可省略括号如 `bonus soul`。
  - 弹窗条目较多时会自动下滑翻页查找；若所选加成当前账号未拥有或已过期，将输出警告并跳过该项继续运行，不会中断任务。
  - 跨任务切换时按**差集**复用已开启加成，并在整个队列或脚本结束前自动关闭本次开启的所有加成。
- **异常降级与收尾**：
  - 行内降级：缩进在动作下方写 `on <stop_reason> -> <动作>`（例如 `on storage_full -> ...`）
  - 顶层兜底：`on stamina_low:` 或 `on <stop_reason>:`
  - 子任务复用：`task <name>:` 定义可复用步骤，直接用 `<name>` 或 `run <name>` 调用
  - 收尾块：`finally:` 脚本结束前统一清理、输出日志、回庭院或关闭模拟器

---

## 1. 快速开始（底层 IR 与目录结构）

1. 在项目的 **`configs/scripts/`** 目录下新建一个 **`.oas`** 文件（也支持 `.dsl`），例如：
   ```text
   configs/scripts/日常刷本.oas
   ```
   支持用子目录分类，文件名（不含后缀）就是 TUI 里显示的配置名：
   - `configs/scripts/日常刷本.oas` → `📜 日常刷本`
   - `configs/scripts/御魂/魂土20s.oas` → `📜 御魂/魂土20s`

2. 写入第一段脚本并保存：
   ```python
   # 先切探索阵容刷 2 章困难探索，再去清完结界突破，最后打 20 把悲鸣
   explore.run(difficulty="hard", chapters=2, preset_team="默认/探索", bonuses=["exp_100", "coin_100"])
   realm_raid.run(rounds=0, preset_team="结界突破/速攻")
   soul_zone.run(dungeon="orochi", stage="悲鸣", max_battles=20, preset_team="御魂/魂土20s", bonuses=["soul"])
   ```

3. TUI 控制台会在 **2 秒内自动热重载**（点击「启动运行」前也会再强制同步一次），不需要重启程序。

### 用 Neovim 编写（推荐）

在 `~/.config/nvim/init.lua` 中加入一行即可获得 `.oas` 语法高亮、实时诊断、自动补全、参数签名和悬停文档（`K`）：

```lua
dofile("/Users/will/Code/onmyoji-script/editor/nvim/onmyoji_dsl.lua")
```

如果开启了 `vim.o.exrc = true`，在项目根目录直接打开 `nvim configs/scripts/xxx.oas` 也会通过 `.nvim.lua` 自动加载。

## 2. 核心内置对象

内置 **8 个任务对象**，全部支持 `.run(...)` 直接运行以及 `.preset(...)` 封装常用参数。

### `explore`（探索副本）

```python
explore.run(
    difficulty="hard",             # "hard"（困难）或 "normal"（普通）
    chapters=1,                    # 最多打几章，0 表示不限
    buffs=["exp", "drop"],         # 优先打的怪物 buff："exp" / "coin" / "drop"
    buff_mode="any",               # "any"（命中任一）或 "all"（全部命中）
    preset_team="",                # 战斗准备界面预设阵容："分组/阵容" 或 "阵容"，留空不切
    bonuses=None,                  # 智能加成，如 ["exp_100", "coin_100"]
    stop_on_full=True,             # 突破券满时自动停止
    max_battles=0,                 # 最多打几场，0 表示不限
    max_stamina=None,              # 最多消耗体力，None 表示不限
    min_stamina=3,                 # 体力低于该值时停止
    repeat=True,                   # 结束后自动重进章节
    entry=(1450, 635),             # 探索大地图章节入口坐标
    exit_no_target=True,           # 无目标 buff 怪时自动退出章节重进
    expected_battle_duration=8.0,  # 初始战斗时长估计（首战自动校准并按难度/阵容锁定复用）
)
```

> 说明：填写 `preset_team` 后，探索/御魂/突破/觉醒等任务会统一在战斗准备界面完成预设切换；若当前已是同一阵容（`current_team` 命中）会自动跳过。

### `realm_raid`（结界突破）

```python
realm_raid.run(
    rounds=0,                # 最多刷几轮（每轮 9 个目标），0 表示清完可用突破券
    max_battles=0,           # 最多打几场，0 表示不限
    max_attempts=2,          # 同一目标最多重试几次
    refresh_on_fail=True,    # 达到重试上限后自动刷新
    auto_refresh=True,       # 允许自动刷新结界列表
    skip_failed=True,        # 跳过已失败目标
    min_tickets=1,           # 至少保留多少张突破券
    preset_team="",          # 战斗内预设阵容："分组/阵容" 或 "阵容"，留空不切
    bonuses=None,            # 智能加成（自动回庭院切换），如 ["coin_100"]
)
```

### `soul_zone`（御魂副本）

```python
soul_zone.run(
    dungeon="orochi",           # "orochi"（八岐大蛇）/ "sougenbi"（业原火）/ "himiko"（日轮之陨）/ "sea"（永生之海）
    stage="悲鸣",                # 层数，如 "悲鸣" / "神罚" / "拾层" / "痴之阵" / "日蚀" / "肆层"
    max_battles=1,              # 最多打几场，0 表示不限
    max_stamina=None,           # 最多消耗体力，None 表示不限
    min_stamina=12,             # 体力低于该值时停止
    preset_team="",             # 战斗内预设阵容："分组/阵容" 或 "阵容"，留空不切
    bonuses=None,               # 智能加成，如 ["soul", "coin_100"]
    stop_on_storage_full=True,  # 御魂满仓时停止
    lock_team=True,             # 开战前确保锁定阵容
    auto_battle=True,           # 战斗中自动切换为「自动」
    max_stage_scrolls=5,        # 层数列表最大滑动次数
)
```

### `awakening_zone`（觉醒材料副本）

```python
awakening_zone.run(
    dungeon="fire",          # "fire"（火麒麟）/ "wind"（风麒麟）/ "water"（水麒麟）/ "thunder"（雷麒麟）
    stage="拾层",             # 目标层数："壹层" ~ "拾层"
    max_battles=1,           # 最多打几场，0 表示不限
    max_stamina=None,        # 最多消耗体力，None 表示不限
    min_stamina=6,           # 体力低于该值时停止
    preset_team="",          # 战斗内预设阵容："分组/阵容" 或 "阵容"，留空不切
    bonuses=None,            # 智能加成，如 ["awakening"]
    lock_team=True,          # 开战前确保锁定阵容
    auto_battle=True,        # 战斗中自动切换为「自动」
    max_stage_scrolls=4,     # 层数列表最大滑动次数
)
```

### `secret_zone`（秘闻副本）

```python
secret_zone.run(
    zone_name="",            # 秘闻副本名称；留空默认进入左上每周轮换秘闻（竞速/百战）
    stage="",                # 目标层数；留空直接打当前已选中层
    max_battles=10,          # 最多打几场，0 表示不限
    max_stamina=None,        # 最多消耗体力，None 表示不限
    min_stamina=3,           # 体力低于该值时停止
    stop_on_defeat=True,     # 战斗失败时立即停止
    preset_team="",          # 战斗内预设阵容，留空不切
)
```

### `shikigami_challenge`（式神挑战 / 式神碎片）

```python
shikigami_challenge.run(
    chapter_name="",         # 探索章节名（如 "第十八章"）
    shikigami_name="",       # 目标式神名称
    max_battles=1,           # 最多打几场，0 表示不限
    min_tickets=1,           # 挑战券低于该值时停止
    max_tickets=None,        # 最多消耗挑战券数量，None 表示不限
    stop_on_defeat=True,     # 战斗失败时立即停止
    preset_team="",          # 战斗内预设阵容，留空不切
)
```

### `wanted_quests`（悬赏封印）

```python
wanted_quests.run(
    skip_demon_seal=True,         # 跳过妖气封印（仅选单人可刷出处）
    allow_challenge_ticket=True,  # 允许消耗挑战券跳转式神挑战
    max_bounties=4,               # 最多处理几个悬赏任务
    max_battles=0,                # 总战斗场数上限，0 表示不限
    preset_team="",               # 统一预设阵容，留空不切
)
```

### `equip_souls`（通过式神录装备御魂）

当你需要显式通过式神录更换预设御魂（而不是用战斗场景内「队伍预设」按钮）时使用，支持 `"分组/阵容"` 简写：

```python
equip_souls.run(team="魂土20s", group="御魂", return_after=True, skip_if_same=False)
equip_souls.use("御魂/魂土20s")     # .run() 的简写
equip_souls.ensure("御魂/魂土20s")  # 仅在当前阵容不同时切换，适合放循环里
```

## 3. 条件执行与循环方法

- `explore`、`realm_raid`、`soul_zone`、`awakening_zone` 均支持以下三个条件方法，且条件表达式会在每轮执行前**动态重新求值**：
  - `.run_when(cond, ...)`：条件为真时执行一次。
  - `.run_until(cond, ..., max_iterations=200)`：持续循环，**直到**条件为真。
  - `.run_while(cond, ..., max_iterations=200)`：条件为真时**持续**循环。
- `equip_souls` 支持 `.run_when(cond, team, ...)`。
- `secret_zone`、`shikigami_challenge`、`wanted_quests` 支持 `.run(...)` 与 `.preset(...)`。

```python
# 只要有体力且突破券未满，就一直刷探索
explore.run_while(has_stamina and not tickets_full, difficulty="hard", buffs=["exp"])

# 突破券还有就清结界
realm_raid.run_when(has_tickets, rounds=1, preset_team="结界突破/速攻")
```

## 4. 常用辅助函数与高层循环

### 辅助函数

- `log(*args)`：输出一条日志到 TUI 日志区；不传参数时自动输出战绩、耗体与突破券摘要。
- `wait(seconds=1.0)`：暂停指定秒数（支持 TUI 暂停/停止打断）。
- `return_courtyard()`：导航返回庭院。
- `shutdown_emulator()`：关闭安卓模拟器（优先通过 ADB 关机，失败时在 macOS 上优雅退出 MuMu 模拟器）。
- `stop(reason="")`：立即安全停止当前脚本。
- **内置纯函数**：`range`、`len`、`min`、`max`、`abs`、`round`、`sum`、`any`、`all`、`enumerate`、`zip`、`sorted`、`int`、`float`、`str`、`bool`。

### 一键循环：`farm_cycle(...)`

把最常见的「探索攒券 → 满券清结界 → 自动换御魂 → 定时/定体力停止」封装成一行：

```python
farm_cycle(
    target_stamina=1000,         # 累计消耗 1000 体力后停止
    max_minutes=120,             # 最多运行 120 分钟
    buffs=["exp", "drop"],
    explore_team="默认/探索",
    raid_team="结界突破/速攻",
    leave_tickets=0,             # 突破保留券数
)
```

也可以传入自定义停止条件：

```python
farm_cycle(elapsed_hours >= 2 or stamina_spent >= 1000, buffs=["exp"])
```

## 5. 实时状态变量与智能按需探测

在 `if`、`while`、`run_when` / `run_until` / `run_while` 或 `log()` 中都可以直接使用（也可通过 `state.<属性>` 访问）：

- **突破券**：`tickets`、`ticket_cap`、`tickets_full`、`tickets_empty`、`has_tickets`
- **体力**：`stamina`、`stamina_spent`、`has_stamina`
- **探索地图资源**：`challenge_tickets`（式神挑战券）
- **御魂蛇皮与上限**：`orochi_scales`（紫蛇皮/御魂上限当前值）、`orochi_scales_cap`（通常 8000）、`golden_scales`（金蛇皮/大蛇的逆鳞）
- **觉醒材料（四麒麟高/中/低三级）**：
  - 火麒麟：`fire_high`、`fire_mid`、`fire_low`
  - 风麒麟：`wind_high`、`wind_mid`、`wind_low`
  - 水麒麟：`water_high`、`water_mid`、`water_low`
  - 雷麒麟：`thunder_high`、`thunder_mid`、`thunder_low`
  - 最近一次进入的觉醒页快捷属性：`awakening_high`、`awakening_mid`、`awakening_low`
- **战绩**：`battles`、`wins`、`losses`、`win_rate`（百分比）
- **时长与效率**：`elapsed_seconds`、`elapsed_minutes`、`elapsed_hours`、`stamina_per_hour`
- **预设与停止状态**：`current_team`、`current_group`、`last_stop_reason`

### 智能按需跳转探测与 `refresh`

由于蛇皮、觉醒材料、挑战券等状态仅在对应副本界面可见，解释器采用**被动顺带缓存 + 惰性按需探测**机制：

1. **零开销顺带缓存**：当脚本正常在探索地图、八岐大蛇详情页或觉醒详情页刷本时，会自动读取并刷新该界面可见的全部资源状态。
2. **用到才自动跳转**：当脚本首次求值某个尚未缓存的状态（例如 `if fire_high < 50:` 或 `while golden_scales < 500:`），解释器会先检查当前画面是否可见；若不可见，则自动导航至最小目标场景（必要时切换麒麟/八岐大蛇页签），**单帧一次性读取同屏全部资源**并写入缓存。脚本未引用的状态永远不会触发额外跳转。
3. **主动刷新**：高层 `.oas` 可写 `refresh` / `refresh soul` / `refresh fire` / `refresh challenge_tickets`，底层 IR 可调用 `refresh("soul")` 强制重新探测最新数值。
4. **自然空判断**：所有新增资源变量均支持高层 `<状态> is empty` / `<状态> is not empty` 表达（如 `if challenge_tickets is not empty:`）。

## 6. 语法与复用技巧

- 支持基础 Python 语法：变量、元组解包、`if / elif / else`、三元表达式、`while`、`for`、`break`、`continue`、`def / return`、f-string、列表/集合/字典推导式、切片与 `is` / `is not`。
- **使用英文逻辑运算符**：请用 `and` / `or` / `not`，不要用 `&` / `|` / `~`。
- **命名条件自动惰性求值**：赋值给变量的布尔条件（如 `stop_exp = tickets_full or stamina_spent >= 300`）传入 `while` 或 `.run_until(stop_exp)` 时，每轮都会动态重新求值。
- **用 `.preset()` 复用参数**：

  ```python
  exp_hard = explore.preset(difficulty="hard", buffs=["exp", "drop"], preset_team="默认/探索")
  raid_fast = realm_raid.preset(max_attempts=2, refresh_on_fail=True, preset_team="结界突破/速攻")

  def one_round(chapters=1):
      exp_hard.run(chapters=chapters)
      if tickets_full:
          raid_fast.run(rounds=0)

  while stamina_spent < 500 and elapsed_minutes < 60:
      one_round(chapters=2)
      log(f"已消耗体力 {stamina_spent}，当前突破券 {tickets}/{ticket_cap}")

  return_courtyard()
  ```
- **安全限制**：禁止 `import`、文件/网络操作、装饰器、私有属性（`_` 开头）与 `*args` / `**kwargs`，脚本保存和 LSP 诊断时都会自动检查。

## 7. 实用模板

### 模板 A：日常清体 + 悬赏 + 关模拟器（高层 DSL）

```oas
params:
    budget  = 800 stamina
    reserve = 200 stamina

stop when spent >= budget or elapsed >= 90m
keep reserve

whenever tickets full:
    raid with "默认/结界突破" until tickets empty

run wanted_quests
repeat:
    orochi "悲鸣" with "御魂/魂土" bonus soul for 15 battles
        on storage_full -> explore hard (exp, drop) with "默认/探索" until tickets full

finally:
    log f"今日托管完成：共 {battles} 场，耗体 {stamina_spent}"
    return courtyard
    shutdown emulator
```

### 模板 B：纯御魂 / 觉醒速刷（底层 IR）

```python
soul_zone.run(
    dungeon="orochi",
    stage="悲鸣",
    max_battles=50,
    preset_team="御魂/魂土20s",
    bonuses=["soul"],
    stop_on_storage_full=True,
    lock_team=True,
    auto_battle=True,
)
awakening_zone.run(dungeon="fire", stage="拾层", max_battles=10, bonuses=["awakening"])
log(f"完成，共 {battles} 场，耗体 {stamina_spent}")
```

---

## 8. 内置 DSL 目录与脚本复用（`param` / `run_script`）

系统所有内置任务配置都以标准 `.oas` 源码存放在 `src/onmyoji/builtin_scripts/` 中，系统内部（TUI 表单与队列）和外部用户脚本统一走同一套 DSL 解释器：

- **8 个单任务内置脚本**：
  - `explore.oas`（探索副本）
  - `realm_raid.oas`（结界突破）
  - `soul_zone.oas`（御魂副本）
  - `awakening_zone.oas`（觉醒材料副本）
  - `secret_zone.oas`（秘闻副本）
  - `shikigami_challenge.oas`（式神挑战）
  - `wanted_quests.oas`（悬赏封印）
  - `equip_souls.oas`（式神录装备御魂）
- **3 个内置组合工作流**：
  - `daily_smart_plan.oas`（高层声明式日常托管：探索 + 满券突破 + 魂土 + 满仓降级 + 低体业原火）
  - `explore_and_raid.oas`（探索 ↔ 结界突破自动循环）
  - `orochi_farm.oas`（魂土速刷模板）

你可以在自己的脚本中直接复用任意内置或自定义脚本，并支持 `param()` 参数声明与覆盖（`configs/scripts/` 优先于 `builtin_scripts/`）：

```python
# 声明可覆盖的脚本参数
target = param("target_stamina", 600)
buffs = [b for b in ["exp", "coin", "drop"] if b != "coin"]

# 调用内置或自定义脚本
run_script("explore", difficulty="hard", chapters=2, buffs=buffs, preset_team="默认/探索")
if tickets is not None and tickets >= 10:
    run_script("realm_raid", rounds=0, preset_team="默认/突破")
```
