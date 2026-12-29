# `.oas` 自动化脚本编写指南

Shiranui 的脚本引擎采用**双层架构**，统一使用 `.oas` 文件：

- **高层声明式 `.oas`（日常首选）**：接近自然语言的规则与动作语法，5 行即可写出完整挂机策略。
- **底层 Python 子集（IR，进阶扩展）**：完整过程式控制流（`def`、`for`、`while`、`.preset()`），覆盖全部 8 个任务对象的细粒度参数。高层语法会在运行前一次性编译为底层 IR，几乎零额外开销。

> 查具体参数或状态变量名，可直接看 **[脚本 API 与状态速查手册](script_api.md)**。

## 学习路线

- **第 1 阶（30 秒上手）**：用「自然语言」直接生成脚本，或把 `.oas` 放进目录热重载。
- **第 2 阶（3 分钟入门）**：用最简 5 行写单任务与顺序串联。
- **第 3 阶（核心编排）**：用 `stop when`、`keep`、`repeat`、`whenever` 写出稳定的循环托管。
- **第 4 阶（高阶策略）**：事件兜底、时钟谓词、跨场景按需资源探测与自动关模拟器。
- **第 5 阶（进阶与集成）**：底层 Python IR、脚本复用、11 个内置模板与 Neovim LSP。

## 第 1 阶：30 秒上手

### 方式 A：自然语言一键生成（推荐）

打开 Web GUI → 左侧「脚本工坊」→ 点击右上角 **「自然语言」**，直接描述你的目标，例如：

> *“刷 45 分钟困难探索只打经验和掉落怪，用默认/探索阵容，突破券满时自动切结界突破清光，结束后回庭院。”*

如果描述中缺少关键信息（如阵容名、停止条件），系统会自动追问 1~2 个选择题补全，然后直接生成可校验、可保存的 `.oas` 脚本。更多写法技巧与常见误区见 **[自然语言生成脚本指南](nl_guide.md)**。

### 方式 B：直接编辑 `.oas` 文件

在 `configs/scripts/` 下新建 `.oas` 文件（支持子目录分组）：

- `configs/scripts/日常刷本.oas` → 列表显示 `日常刷本`
- `configs/scripts/御魂/魂土20s.oas` → 列表显示 `御魂/魂土20s`

保存后 Web GUI 与 TUI 会在 **2 秒内自动热重载**，无需重启。

## 第 2 阶：写第一个 5 行 `.oas` 脚本

高层 `.oas` 的每一行都是“**玩法 + 可选修饰（难度/层数/Buff/阵容/加成）+ 停止条件**”：

```oas
# 1. 用预设阵容开双加成刷 2 章困难探索（优先打经验和掉落怪）
explore hard (exp, drop) with "默认/探索" bonus (exp100, coin100) for 2 chapters

# 2. 清空当前所有结界突破券
raid with "默认/结界突破" until tickets empty

# 3. 开御魂加成打 20 场魂土，结束后回庭院
orochi "悲鸣" with "御魂/魂土" bonus soul for 20 battles
return courtyard
```

### 常用自然单位与简写

| 类别 | 写法示例 | 说明 |
| --- | --- | --- |
| 时长 | `2h`、`90m`、`30s`、`500ms` | 自动换算为秒 |
| 数量 | `1200 stamina`、`15 battles`、`2 chapters`、`1 rounds`、`5 tickets` | 让预算和上限更直观 |
| 状态简写 | `spent`、`elapsed`、`wall_elapsed`、`tickets full`、`tickets empty` | 分别对应 `stamina_spent`、有效活跃秒数、真实墙上总秒数、满券、空券 |
| 智能加成 | `bonus soul`、`bonus (exp100, coin100)`、`bonus awakening` | 自动翻页查找，未拥有则跳过，脚本结束自动关闭本次开启的所有加成 |

### 8 大玩法一句话写法

```oas
explore hard (exp, drop) with "默认/探索" for 2 chapters         # 探索副本
raid with "默认/结界突破" attempts 2 leave 5 tickets until tickets <= 5  # 结界突破
orochi "悲鸣" with "御魂/魂土" bonus soul for 15 battles         # 八岐大蛇（悲鸣/神罚/拾层）
himiko "日蚀" with "御魂/日轮" for 10 battles                    # 日轮之陨（日蚀/叁层）
sea "肆层" with "御魂/永生" for 10 battles                       # 永生之海（肆层/叁层）
sougenbi "痴之阵" with "御魂/业原火" for 10 battles              # 业原火（不耗体力）
awaken fire "拾层" with "觉醒/速刷" bonus awakening for 10 battles  # 觉醒（fire/wind/water/thunder 或 火/风/水/雷）
secret "拾层" with "秘闻/通用" for 5 battles                     # 秘闻副本（省略层数打当前层）
challenge "第十八章" "镰鼬" with "默认/探索" for 3 battles       # 式神挑战
wanted with "默认/探索"                                          # 悬赏封印
equip "御魂/魂土"                                                # 显式通过式神录切换御魂（已是该阵容自动跳过）
```

## 第 3 阶：全局护栏、循环与条件守卫

把零散的动作升级为“限体、限时、满券自动清、保底体力”的循环托管，只需要 4 个关键字：`params:`、`stop when`、`keep`、`whenever` + `repeat:`。

```oas
params:
    budget   = 1200 stamina
    reserve  = 300 stamina
    duration = 2h
    soul     = orochi "悲鸣"

schedule medium                                    # 可选：light(保守) / medium(标准) / heavy(高强)
stop when elapsed >= duration or spent >= budget   # 全局停止护栏
keep reserve                                       # 体力保底线

whenever tickets full:                             # 响应式守卫：满券自动插队
    raid with "默认/结界突破" bonus coin100 until tickets empty

repeat:                                            # 主循环
    explore hard (exp, drop) with "默认/探索" bonus (exp100, coin100) for 2 chapters
    run soul with "御魂/魂土" bonus soul for 15 battles
```

### 三个关键机制

1. **`stop when` 自动预算保护**：除每步动作前检查外，顶层 `or` 分支中出现的体力上限（如 `spent >= budget`）会自动换算剩余预算并注入 `explore` 与非业原火御魂的 `max_stamina`，防止单轮超刷。
2. **`repeat:` 的多种形式**：支持 `repeat:`（无限循环直到触发 `stop when` 或 `on stamina_low:`）、`repeat 5:`、`repeat until <条件>:`、`repeat while <条件>:`。在 `repeat:` 内且已声明全局 `stop when` 时，`explore` 可省略局部终止子句，自动按单章批处理。
3. **条件块内的局部结束条件（重要规则）**：
   写在 `whenever`、`if / elif / else` 或 `on <事件> ->` 条件块里的动作，**必须自带局部结束条件**（如 `for 1 rounds`、`until tickets empty`、`while has_stamina`），不能只依赖顶层 `stop when`。

   ```oas
   # ✅ 正确：条件块内动作明确写出结束条件
   whenever tickets full:
       raid with "默认/结界突破" until tickets empty
   
   # ❌ 报错：语义不清晰，无法判断该局部块何时退出
   whenever tickets full:
       raid with "默认/结界突破"
   ```

## 第 4 阶：高阶策略（兜底、时钟与按需探测）

### 1. 事件兜底、子任务与收尾块

- **行内降级（`on <事件> ->`）**：紧跟在动作下方缩进一行，例如御魂满仓时自动改刷探索。
- **顶层兜底（`on stamina_low:`）**：触及 `keep` 保底线后跳出主循环，转入无体力/低体力收尾。
- **可复用子任务（`task`）**：把重复步骤封装为 `task <名称>:`，正文中直接写 `<名称>` 或 `run <名称>`。
- **收尾块（`finally:`）**：无论正常结束还是触发护栏都会执行，常放 `log`、`return courtyard` 和 `shutdown`（关闭模拟器）。

```oas
params:
    budget  = 800 stamina
    reserve = 200 stamina

stop when spent >= budget or elapsed >= 90m
keep reserve

whenever tickets full:
    raid with "默认/结界突破" until tickets empty

repeat:
    orochi "悲鸣" with "御魂/魂土" bonus soul for 15 battles
        on storage_full -> explore hard (exp, drop) with "默认/探索" until tickets full

on stamina_low:
    raid with "默认/结界突破" until tickets empty
    sougenbi "痴之阵" with "御魂/业原火" for 10 battles

finally:
    log f"今日托管完成：共 {battles} 场，耗体 {stamina_spent}，耗时 {elapsed_minutes:.1f}m"
    return courtyard
    shutdown emulator
```

### 2. 有效活跃时长 vs. 真实时间与时钟谓词

- `elapsed`：有效活跃秒数，**自动扣除**托管离线、夜间休眠与手动暂停时间。
- `wall_elapsed`：真实墙上总耗时（包含休眠与暂停），适合写 `wall_elapsed >= 24h`。
- **时钟谓词**（24 小时制）：
  - `after 23:30` / `before 08:00`
  - `between 23:00 and 07:00`（自动支持跨午夜区间）
  - 也可直接比较 `clock >= 23:30`

### 3. 跨场景资源智能按需探测

蛇皮、式神挑战券、四麒麟觉醒材料分别位于不同界面。解释器采用**顺带缓存 + 用到才跳转**机制：

1. 正常刷本经过对应界面时，零开销自动刷新同屏全部资源。
2. 当条件首次用到尚未缓存的资源（如 `if fire_high < 50:` 或 `while golden_scales < 500:`），解释器自动跳转至最小目标场景单帧读取并缓存；未引用的资源**永远不会**触发多余跳转。
3. 需要强制刷新时，可写 `refresh soul`、`refresh fire`、`refresh challenge_tickets` 或 `refresh`。
4. 所有资源均支持自然空判断，如 `if challenge_tickets is not empty:`。

## 第 5 阶：底层 Python IR 进阶与工具集成

当你需要自定义函数、复杂数据结构、精细控制单步参数（如 `entry=(1450, 635)`、`lock_team=False`）时，可以直接在 `.oas` 中写底层安全 Python 子集（IR）。

### 常用进阶写法

- **`.preset()` 复用参数**：避免在多处重复填写相同阵容与配置。
- **命名条件自动惰性求值**：把布尔表达式赋给变量传入 `while` 或 `.run_until(...)`，每轮自动重新求值。
- **`farm_cycle(...)` 一键探索 ↔ 突破循环**：

```python
exp_hard = explore.preset(difficulty="hard", buffs=["exp", "drop"], preset_team="默认/探索")
raid_fast = realm_raid.preset(max_attempts=2, refresh_on_fail=True, preset_team="结界突破/速攻")

stop_exp = tickets_full or stamina_spent >= 500
while stamina_spent < 500 and elapsed_minutes < 60:
    exp_hard.run_until(stop_exp)
    raid_fast.run_when(tickets >= 9, rounds=1)

return_courtyard()
```

### 复用内置脚本（`param` / `run_script`）

`src/onmyoji/builtin_scripts/` 内置了 **11 个标准 `.oas` 脚本**，可在任意脚本中用 `run_script(name, **params)` 调用（`configs/scripts/` 同名脚本优先级高于内置脚本）：

- **8 个单任务脚本**：`explore`、`realm_raid`、`soul_zone`、`awakening_zone`、`secret_zone`、`shikigami_challenge`、`wanted_quests`、`equip_souls`
- **3 个组合工作流**：`daily_smart_plan`（日常智能托管）、`explore_and_raid`（探索 ↔ 突破循环）、`orochi_farm`（魂土速刷）

```python
target = param("target_stamina", 600)
run_script("explore", difficulty="hard", chapters=2, preset_team="默认/探索")
if has_tickets and stamina_spent < target:
    run_script("realm_raid", rounds=0, preset_team="默认/结界突破")
```

### 安全限制

为避免误操作，脚本沙箱禁止 `import`、文件/网络 I/O、装饰器、`_` 开头私有属性及 `*args`/`**kwargs`；逻辑运算请使用英文 `and` / `or` / `not`（禁止 `&` / `|` / `~`）。保存与编辑时会自动实时诊断。

### Neovim 集成（高亮 + LSP）

在 `~/.config/nvim/init.lua` 中加载项目自带插件即可获得语法高亮、实时诊断、自动补全、参数签名与悬停文档（`K`）：

```lua
dofile("<项目路径>/editor/nvim/onmyoji_dsl.lua")
```

若已开启 `vim.o.exrc = true`，在项目根目录运行 `nvim configs/scripts/xxx.oas` 也会通过 `.nvim.lua` 自动加载。
