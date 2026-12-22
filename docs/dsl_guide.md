# Onmyoji Auto Script DSL 编写指南

Onmyoji Auto Script 采用**双层 DSL 架构**，统一使用 `.oas` 文件：

1. **高层声明式 / 响应式 DSL（推荐用于日常编排）**：更贴近自然表达，直接写 `params:`、`stop when`、`keep`、`whenever`、`repeat:`、`on <event>`、`finally:` 以及自然单位（`2h`、`1200 stamina`、`15 battles`、`tickets full`）。
2. **底层类 Python IR（精确控制与扩展）**：保留完整的过程式控制流（`def`、`for`、`while`、推导式、`.preset()`），高层 DSL 会通过 LRU 缓存一次性编译（降级）为底层 IR，由同一个 `ScriptInterpreter` 执行，**几乎零额外运行开销**。

---

## 0. 高层声明式语法速览（推荐）

把「预算、保底体力、满券清结界、满仓降级、低体切无体力玩法、收尾回庭院」自然地写成声明与规则：

```oas
params:
    budget   = 1200 stamina
    reserve  = 300 stamina
    duration = 2h
    soul     = orochi "悲鸣"

stop when elapsed >= duration or spent >= budget
keep reserve

whenever tickets full:
    raid with "默认/结界突破" until tickets empty

repeat:
    explore hard (exp, drop) with "默认/探索" for 2 chapters
    run soul with "御魂/魂土" for 15 battles
        on storage_full -> explore hard (exp, drop) with "默认/探索" until tickets full

on stamina_low:
    raid with "默认/结界突破" until tickets empty
    sougenbi "痴之阵" with "御魂/业原火" for 10 battles

finally:
    return courtyard
```

### 高层语法要素

- **参数块 `params:`**：声明可被 `run_script(..., budget=800)` 覆盖的参数；支持御魂规格字面量（如 `soul = orochi "悲鸣"`）。
- **自然单位与别名**：
  - 时间：`2h`、`90m`、`30s`、`500ms`（编译为秒数）
  - 计数：`1200 stamina`、`15 battles`、`2 chapters`、`3 rounds`、`30 tickets`
  - 状态简写：`spent`（`stamina_spent`）、`elapsed`（`elapsed_seconds`）、`tickets full`（`tickets_full`）、`tickets empty`（`tickets_empty`）
- **全局约束与守卫**：
  - `stop when <条件>`：全局停止条件，会在循环与每个动作前动态检查
  - `keep <体力>`：保留体力底线，自动传递给 `explore` / `soul_zone` 的 `min_stamina` 并驱动 `stamina_low`
  - `whenever <条件>:`：响应式守卫，每次动作前自动检查并在命中时插入执行
- **领域动作**：
  - `explore [hard|normal] [(exp, drop, coin)] [with "阵容"] [for N chapters|battles | until <条件> | while <条件>]`
  - `raid [with "阵容"] [attempts N] [leave N tickets] [for N rounds|battles | until <条件> | while <条件>]`
  - `orochi | himiko | sea | sougenbi ["层数"] [with "阵容"] [for N battles | until <条件> | while <条件>]`
  - `equip "阵容"`、`run <目标>`（御魂参数 / 本地 `task` / 其他 `.oas` 脚本）、`wait 2s`、`log "..."`、`return courtyard`、`stop`
- **异常降级与收尾**：
  - 行内降级：缩进在动作下方写 `on <stop_reason> -> <动作>`（例如 `on storage_full -> ...`）
  - 顶层兜底：`on stamina_low:` 或 `on <stop_reason>:`
  - 子任务复用：`task <name>:` 定义可复用步骤，直接用 `<name>` 或 `run <name>` 调用
  - 收尾块：`finally:` 统一清理与回庭院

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
   explore.run(difficulty="hard", chapters=2, preset_team="默认/探索")
   realm_raid.run(rounds=0, preset_team="结界突破/速攻")
   soul_zone.run(dungeon="orochi", stage="悲鸣", max_battles=20, preset_team="御魂/魂土20s")
   ```

3. TUI 控制台会在 **2 秒内自动热重载**（点击「启动运行」前也会再强制同步一次），不需要重启程序。

### 用 Neovim 编写（推荐）

在 `~/.config/nvim/init.lua` 中加入一行即可获得 `.oas` 语法高亮、实时诊断、自动补全、参数签名和悬停文档（`K`）：

```lua
dofile("/Users/will/Code/onmyoji-auto-script_/editor/nvim/onmyoji_dsl.lua")
```

如果开启了 `vim.o.exrc = true`，在项目根目录直接打开 `nvim configs/scripts/xxx.oas` 也会通过 `.nvim.lua` 自动加载。

## 2. 核心内置对象

内置 4 个任务对象，每个都支持 `.run(...)` 直接运行，以及 `.preset(...)` 封装常用参数。

### `explore`（探索副本）

```python
explore.run(
    difficulty="hard",       # "hard"（困难）或 "normal"（普通）
    chapters=1,              # 最多打几章，0 表示不限
    buffs=["exp", "drop"],   # 优先打的怪物 buff："exp" / "coin" / "drop"
    buff_mode="any",         # "any"（命中任一）或 "all"（全部命中）
    preset_team="",          # 战斗内预设阵容："分组/阵容" 或 "阵容"，留空不切
    stop_on_full=True,       # 突破券满时自动停止
    max_battles=0,           # 最多打几场，0 表示不限
    max_stamina=None,        # 最多消耗体力，None 表示不限
    min_stamina=3,           # 体力低于该值时停止
    repeat=True,             # 结束后自动重进章节
)
```

> 说明：探索场景的预设弹窗没有底部「出战」栏，填写 `preset_team` 后会自动点击对应阵容右侧的**切换御魂图标**并确认弹窗。

### `realm_raid`（结界突破）

```python
realm_raid.run(
    rounds=0,                # 最多刷几轮（每轮 9 个目标），0 表示清完可用突破券
    max_battles=0,           # 最多打几场，0 表示不限
    max_attempts=2,          # 同一目标最多重试几次
    refresh_on_fail=True,    # 达到重试上限后自动刷新
    auto_refresh=True,       # 允许自动刷新结界列表
    min_tickets=1,           # 至少保留多少张突破券
    preset_team="",          # 战斗内预设阵容："分组/阵容" 或 "阵容"，留空不切
)
```

### `soul_zone`（御魂副本）

```python
soul_zone.run(
    dungeon="orochi",        # "orochi"（八岐大蛇）/ "sougenbi"（业原火）/ "himiko"（日轮之陨）/ "sea"（永生之海）
    stage="悲鸣",             # 层数，如 "悲鸣" / "神罚" / "拾层" / "痴之阵" / "日蚀" / "肆层"
    max_battles=1,           # 最多打几场，0 表示不限
    max_stamina=None,        # 最多消耗体力，None 表示不限
    min_stamina=12,          # 体力低于该值时停止
    preset_team="",          # 战斗内预设阵容："分组/阵容" 或 "阵容"，留空不切
    stop_on_storage_full=True,  # 御魂满仓时停止
    lock_team=True,          # 开战前确保锁定阵容
    auto_battle=True,        # 战斗中自动切换为「自动」
)
```

### `equip_souls`（通过式神录装备御魂）

当你需要显式通过式神录更换预设御魂（而不是用战斗场景内「队伍预设」按钮）时使用：

```python
equip_souls.run(team="魂土20s", group="御魂", return_after=True, skip_if_same=False)
equip_souls.use("魂土20s", group="御魂")     # .run() 的简写
equip_souls.ensure("魂土20s", group="御魂")  # 仅在当前阵容不同时切换，适合放循环里
```

## 3. 条件执行与循环方法

`explore`、`realm_raid`、`soul_zone` 都支持以下三个条件方法，且条件表达式会在每轮执行前**动态重新求值**：

- `.run_when(cond, ...)`：条件为真时执行一次。
- `.run_until(cond, ..., max_iterations=200)`：持续循环，**直到**条件为真。
- `.run_while(cond, ..., max_iterations=200)`：条件为真时**持续**循环。

```python
# 只要有体力且突破券未满，就一直刷探索
explore.run_while(has_stamina and not tickets_full, difficulty="hard", buffs=["exp"])

# 突破券还有就清结界
realm_raid.run_when(has_tickets, rounds=1, preset_team="结界突破/速攻")
```

## 4. 常用辅助函数与高层循环

### 辅助函数

- `log("提示信息", tickets)`：输出一条日志到 TUI 日志区。
- `wait(seconds=1.0)`：暂停指定秒数。
- `return_courtyard()`：返回庭院。
- `stop(reason="")`：立即安全停止当前脚本。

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

## 5. 实时状态变量

在 `if`、`while`、`run_when` / `run_until` / `run_while` 或 `log()` 中都可以直接使用：

- **突破券**：`tickets`、`ticket_cap`、`tickets_full`、`tickets_empty`、`has_tickets`
- **体力**：`stamina`、`stamina_spent`、`has_stamina`
- **战绩**：`battles`、`wins`、`losses`、`win_rate`（百分比）
- **时长与效率**：`elapsed_seconds`、`elapsed_minutes`、`elapsed_hours`、`stamina_per_hour`
- **预设状态**：`current_team`、`current_group`、`last_stop_reason`

## 6. 语法与复用技巧

- 支持基础 Python 语法：变量、`if / elif / else`、`while`、`for`、`break`、`continue`、`def / return`、f-string、列表与比较运算。
- **使用英文逻辑运算符**：请用 `and` / `or` / `not`，不要用 `&` / `|` / `~`。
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

### 模板 A：日常清体 + 突破

```python
explore_task = explore.preset(difficulty="hard", buffs=["exp"], preset_team="默认/探索")
raid_task = realm_raid.preset(rounds=0, preset_team="结界突破/速攻")

while has_stamina and stamina_spent < 600:
    explore_task.run_until(tickets_full or not has_stamina, chapters=1)
    if tickets_full:
        raid_task.run()

return_courtyard()
```

### 模板 B：纯御魂速刷

```python
soul_zone.run(
    dungeon="orochi",
    stage="悲鸣",
    max_battles=50,
    preset_team="御魂/魂土20s",
    stop_on_storage_full=True,
    lock_team=True,
    auto_battle=True,
)
log(f"御魂完成，共 {battles} 场，胜率 {win_rate:.1f}%")
```

---

## 9. 内置 DSL 目录与脚本复用（`param` / `run_script`）

系统所有内置任务配置都以标准 `.oas` 源码存放在独立目录 `src/onmyoji/builtin_scripts/` 中，系统内部（TUI 表单与队列）和外部用户脚本统一走同一套 DSL 解释器：

- `explore.oas` / `realm_raid.oas` / `soul_zone.oas` / `equip_souls.oas`：四大核心内置任务
- `explore_and_raid.oas` / `orochi_farm.oas`：内置组合工作流

你可以在自己的脚本中直接复用任意内置或自定义脚本，并支持参数声明、列表/字典/集合推导式与 `is` / `is not`：

```python
# 声明可覆盖的脚本参数
target = param("target_stamina", 600)
buffs = [b for b in ["exp", "coin", "drop"] if b != "coin"]

# 调用内置或自定义脚本（configs/scripts/ 优先于 builtin_scripts/）
run_script("explore", difficulty="hard", chapters=2, buffs=buffs, preset_team="默认/探索")
if tickets is not None and tickets >= 10:
    run_script("realm_raid", rounds=0, preset_team="默认/突破")
```
