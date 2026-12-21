# Onmyoji Custom Script API Reference

内置脚本采用纯英文、自然可读的安全 Python 子集，可在 TUI 中按 `e` 打开编辑器编写并保存为自定义配置（与内置任务一样可直接加入执行顺序）。

## 1. 任务对象与方法

所有任务均提供 3 个方法，其中 `run_when` 与 `run_until` 的条件参数均支持**惰性求值**（运行前及每轮结束后实时读取最新状态）和**默认条件**。

### `explore`（探索副本）

- `explore.run(...)`：执行一次探索。
- `explore.run_when(condition=not tickets_full and has_stamina, ...)`：条件为真时执行。
- `explore.run_until(condition=tickets_full or not has_stamina, ..., max_iterations=200)`：循环执行直到条件为真（遇体力不足、满券或零进度自动安全退出）。

| 参数 | 默认值 | 说明 |
| --- | --- | --- |
| `difficulty` | `"hard"` | 章节难度：`"hard"`（困难）或 `"normal"`（普通） |
| `chapters` | `1` | 单次调用最多刷取章节数（`0` 不限） |
| `buffs` | `None` | 目标怪物 Buff：`"exp"` / `"coin"` / `"drop"` 或列表如 `["exp", "drop"]` |
| `buff_mode` | `"any"` | Buff 匹配模式：`"any"`（任一）或 `"all"`（全部） |
| `stop_on_full` | `True` | 突破券满（如 30/30）时自动停止 |
| `max_battles` | `0` | 单次最大战斗数（`0` 不限） |
| `max_stamina` | `None` | 最大消耗体力上限（`None` 不限） |
| `min_stamina` | `3` | 低于该体力时停止 |
| `repeat` | `True` | 刷完章节后是否自动重进 |
| `entry` | `(1450, 680)` | 探索大地图章节入口坐标 |

### `realm_raid`（结界突破）

- `realm_raid.run(...)`：执行结界突破（默认 `rounds=0`，刷光所有突破券）。
- `realm_raid.run_when(condition=has_tickets, ...)`：条件为真时执行。
- `realm_raid.run_until(condition=tickets_empty, ..., max_iterations=200)`：循环执行直到条件为真（未指定 `rounds`/`max_battles` 时默认每步 `rounds=1` 便于逐轮重新判断条件）。

| 参数 | 默认值 | 说明 |
| --- | --- | --- |
| `rounds` | `0`（`run_until` 下单步 `1`） | 最多刷取页数（1 页 = 9 格满页自动刷新，`0` 表示刷光突破券） |
| `max_attempts` | `2` | 同一玩家最多尝试次数 |
| `refresh_on_fail` | `True` | 达到 `max_attempts` 仍失败时自动刷新 |
| `auto_refresh` | `True` | 允许自动刷新突破面板 |
| `min_tickets` | `1` | 低于该突破券数量时停止 |
| `max_battles` | `0` | 单次最大战斗数（`0` 不限） |

## 2. 实时状态变量（只读）

每次读取都会自动同步最新游戏状态：

| 变量 | 类型 | 说明 |
| --- | --- | --- |
| `tickets` / `ticket_cap` | `int \| None` / `int` | 当前突破券与上限（通常为 `30`） |
| `tickets_full` | `bool` | 突破券已满（`tickets >= ticket_cap`） |
| `tickets_empty` | `bool` | 突破券为 0（`tickets <= 0`） |
| `has_tickets` | `bool` | 仍有突破券（`tickets > 0` 或尚未检测） |
| `stamina` / `stamina_spent` | `int \| None` / `int` | 当前体力 / 累计消耗体力 |
| `has_stamina` | `bool` | 体力充足（`>= 3` 且未触发体力耗尽） |
| `battles` / `wins` / `losses` | `int` | 累计战斗 / 胜利 / 失败场次 |
| `last_stop_reason` | `str` | 上一次任务停止原因 |

## 3. 辅助函数

- `return_courtyard()`：导航返回庭院。
- `wait(seconds=1.0)`：暂停指定秒数（默认 `1.0` 秒，支持 TUI 暂停/停止打断）。
- `log(*args)`：写入运行日志；不传参数时自动输出当前战绩、已耗体力与突破券摘要。

## 4. 语法与运算符

- **逻辑运算符**：仅使用英文 `and`、`or`、`not`（不支持位运算符 `&`、`|`、`~`）。
- **数学与比较运算符**：`+` `-` `*` `/` `//` `%` 与 `==` `!=` `<` `<=` `>` `>=` `in` `not in`。
- **控制流**：`while`、`for ... in range(...)`、`if / elif / else`、`break`、`continue`、局部变量赋值与 `+=` / `-=`。

## 5. 常用示例

```python
# 直接传入条件表达式，读起来接近自然英文
while has_stamina or has_tickets:
    explore.run_until(tickets_full or not has_stamina, buffs=["exp", "drop"])
    realm_raid.run_until(tickets_empty)

log()
return_courtyard()
```

```python
# 先为条件命名（命名条件会在 run_until / run_when / while 中每轮动态重新求值）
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
