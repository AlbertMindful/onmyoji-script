# onmyoji-auto-script

基于 **OpenCV 模板匹配**、**RapidOCR 文字识别**、**ADB / Linux evdev 拟人触控** 与 **Textual TUI** 构建的《阴阳师》自动化脚本与工作流编排框架。

项目支持通过终端控制台编排多任务队列，或使用内置 `.oas` 自动化脚本 DSL 编写组合挂机流程，并内置多层拟人保护、弱网重连、连击熔断与静默故障录屏机制。

---

## 核心特性

- **Textual 终端控制台（TUI）**
  - 可视化编排任务执行队列，支持单任务**简单配置 / 复杂配置**切换、队列持久化（`configs/tui_queue.json`）与实时日志查看。
  - 支持协作式**暂停 / 恢复 / 优雅停止**，状态栏实时展示当前场景、进度、体力余量与消耗、突破券、综合耗体 ETA（`1k / 1w` 体力预计耗时）以及当前拟人注意力状态。
  - 内置 `.oas` 自定义脚本编辑器，支持保存与复用自定义挂机脚本（`configs/custom_scripts.json`）。
- **全流程副本与日常任务**
  - 覆盖**探索、结界突破、御魂副本、觉醒材料、秘闻副本、式神挑战、悬赏封印、装备预设御魂** 8 大任务模块。
  - 支持跨任务**加成差集管理**（自动开启所需加成、关闭多余加成，并在队列结束或关机前自动关闭）与安全界面**自动领取邮件奖励**（含万华牌弹窗跳过与关闭）。
  - 支持多庭院主题兼容、自动切换御魂预设与战斗内阵容锁定检查。
- **内置 `.oas` 脚本 DSL 与编辑器生态**
  - 提供类 Python 风格的领域特定语言，支持变量、条件分支、循环、`param()` 参数化、内置工作流调用（`run_script()`）以及跨场景资源自动探测。
  - 自带 LSP 语言服务（`src/onmyoji/dsl_lsp.py`）与 Neovim 语法高亮/补全配置（`editor/nvim/`）。
- **低延迟拟人触控与抗检测体系**
  - **双触控后端**：默认通过 `EvdevController` 持久化管道直接写入 `/dev/input/eventX` 二进制 `input_event` 结构体，实现 10~15ms 高帧率贝塞尔滑动、横竖屏坐标映射、断线重连与异常自动补发 UP 防卡按；不可用时自动无缝降级为 `ADBController`。
  - **宏观拟人节律（`HumanBehaviorGuard`）**：内置 `FOCUSED`（专注）/ `DISTRACTED`（摸鱼）/ `FATIGUED`（倦怠）三态注意力状态机、对数正态操作延迟与长尾走神停顿、短/中/深三尺度自动休整、Session Bias 点击重心漂移、250~500ms 首次视觉反应延迟、战斗等待动态轮询退避，以及可选的每日运行时长上限与作息黑名单。
  - **独立结算不耐烦连点（Rage Click / Multi-Tap）**：仅在结算安全区白名单内生效，联动注意力状态机（摸鱼态强制为 `0`），按权重随机 `+1/+2/+3` 次补点（总计 `2~4` 连点），采用 35~65ms 短按压、前快后慢开环间隔（绕过常规 `scale_delay` 与视觉反应延迟）、以首点实际落点为圆心的 2~6px 小团簇漂移与严格边界 Clamp，且整套连点在熔断器中仅计为 1 次逻辑点击。
- **高可用与可观测性**
  - **同点连击熔断（`ClickCircuitBreaker`）**：15 次滑动窗口检测连续同点/同元素空点，默认 8 次触发 1 次通用恢复（重连触控通道 + 重检场景），仍卡死则安全停机。
  - **弱网与战败兜底**：自动检测网络波动重连提示并等待恢复；战斗失败界面自动安全退场并避开弹窗按钮区。
  - **静默黑匣子录屏（`DebugFlightRecorder`）**：发生导航失败、连击熔断、异常停止或卡死时，自动导出最近帧截图、点击轨迹、日志与状态快照至 `logs/incidents/` 便于排查。

---

## 环境要求

- **Python**：`>= 3.12`
- **ADB**：系统 `PATH` 中可用（或位于标准 Android SDK / 模拟器目录，`src/onmyoji/device.py` 会自动探测）
- **模拟器分辨率**：推荐使用横屏 **`1600 × 900`**（默认触控节点 `/dev/input/event1`，默认旋转角 `90°`）
- **核心依赖**：`numpy`、`opencv-python`、`adbutils`、`rapidocr-onnxruntime`、`textual`（开发测试依赖 `pytest`）

---

## 快速开始

### 1. 安装依赖

```bash
git clone <your-repo-url>
cd onmyoji-script

python3.12 -m venv .venv
.venv/bin/pip install -e ".[dev]"
```

### 2. 启动模拟器并确认 ADB 连接

确保模拟器已启动且开启 ADB 调试：

```bash
adb devices
```

若同时运行多个模拟器或需要指定远程 ADB 地址，可通过环境变量固定目标设备：

```bash
export ONMYOJI_ADB_ADDR="127.0.0.1:5555"
```

### 3. 启动 TUI 控制台

```bash
.venv/bin/python scripts/tui.py
```

在 TUI 中可以：
1. 添加探索、御魂、结界突破、觉醒、秘闻、式神挑战、悬赏封印、装备御魂或自定义脚本到执行队列；
2. 调整任务顺序与参数（支持简单/复杂配置模式）；
3. 启动队列并随时暂停、恢复或优雅停止。

---

## 支持的任务模块

| 任务类型 | 对应模块 | 主要能力与配置项 |
| --- | --- | --- |
| **探索** | `tasks/exploration.py` | 困难/普通难度、指定章节入口、经验/金币/掉落 Buff 过滤（`any`/`all`）、体力消耗上限、突破券满自动停止、阵容预设与加成 |
| **结界突破** | `tasks/realm_raid.py` | 满页刷新轮数/场次上限、单目标重试上限、失败自动刷新、最低留券数、战前庭院加成差集同步 |
| **御魂副本** | `tasks/soul_zone.py` | 支持八岐大蛇、业原火、日轮之陨、永生之海；层数自动滚动选择、满仓停止、锁阵容与自动战斗检查 |
| **觉醒材料** | `tasks/awakening_zone.py` | 风/火/水/雷麒麟副本、层数选择、体力上限、锁阵容与加成同步 |
| **秘闻副本** | `tasks/secret_zone.py` | 指定秘闻或每周百战/竞速、层数与战败停止控制 |
| **式神挑战** | `tasks/shikigami_challenge.py` | 指定章节/式神名称、挑战券留存与消耗上限控制 |
| **悬赏封印** | `tasks/wanted_quests.py` | 自动识别悬赏任务、筛选单人最优出处（探索/御魂/觉醒/秘闻/式神挑战）、跳过妖气封印、自动领奖 |
| **装备御魂** | `tasks/equip_souls.py` | 自动前往式神录队伍预设、按分组与阵容名一键装备御魂并可选返回 |
| **辅助系统** | `tasks/mail.py`、`tasks/bonus.py`、`tasks/resource_probe.py` | 邮箱自动领奖（含万华牌处理）、加成差集同步与清理、跨场景资源状态自动探测 |

---

## 自动化脚本（`.oas` DSL）

除内置表单任务外，你可以直接编写或复用 `.oas` 工作流脚本。项目在 `src/onmyoji/builtin_scripts/` 下预置了 11 个常用脚本（如 `explore_and_raid.oas`、`daily_smart_plan.oas`、`orochi_farm.oas` 等）。

### 示例：探索 ↔ 结界突破循环（`explore_and_raid.oas`）

```python
target_stamina = param("target_stamina", None)
max_minutes = param("max_minutes", None)
difficulty = param("difficulty", "hard")
buffs = param("buffs", ["exp", "drop"])
explore_team = param("explore_team", None)
raid_team = param("raid_team", None)
leave_tickets = param("leave_tickets", 0)

farm_cycle(
    target_stamina=target_stamina,
    max_minutes=max_minutes,
    difficulty=difficulty,
    buffs=buffs,
    explore_team=explore_team,
    raid_team=raid_team,
    leave_tickets=leave_tickets,
)

log(f"循环结束：战斗 {battles} 场，消耗体力 {stamina_spent}，用时 {elapsed_minutes:.1f}m")
return_courtyard()
```

### 相关文档与 Neovim 支持

- DSL 完整语法与工作流教程：[`docs/dsl_guide.md`](docs/dsl_guide.md)
- 脚本内置函数与状态 API 手册：[`docs/script_api.md`](docs/script_api.md)
- Neovim 语法高亮与 LSP 语言服务：参考 `editor/nvim/onmyoji_dsl.lua` 与 `src/onmyoji/dsl_lsp.py`（项目根目录 `.nvim.lua` 已提供本地加载示例）。

---

## 环境变量与配置说明

### 环境变量

| 环境变量 | 默认值 | 说明 |
| --- | --- | --- |
| `ONMYOJI_ADB_ADDR` | 自动探测 | 指定 ADB 设备序列号或 `host:port`（如 `127.0.0.1:5555`） |
| `ONMYOJI_TOUCH_BACKEND` | `evdev` | 触控后端，可选 `evdev`（低延迟底层事件）或 `adb`（`adb shell input swipe`） |
| `ONMYOJI_TOUCH_NODE` | `/dev/input/event1` | `evdev` 写入的 Linux 输入设备节点路径 |
| `ONMYOJI_TOUCH_ROTATION` | `90` | 触控坐标映射旋转角度，支持 `0`、`90`、`270` |

### 拟人保护配置（`HumanizerConfig`）

所有拟人节律、休整、作息、熔断与结算连点参数均集中收口在 `src/onmyoji/humanizer.py` 的 `HumanizerConfig` 中：

- **默认开启**：注意力状态机、短/中/深三尺度休整、Session Bias 重心漂移、250~500ms 视觉反应延迟、战斗动态轮询退避、15 次窗口 / 8 次连击熔断。
- **默认关闭（按需开启）**：
  - `daily_limit_enabled`（每日累计运行时长上限，默认 8~10h）
  - `quiet_hours_enabled`（夜间作息黑名单，默认 02:00~08:00）
  - `imperfect_habits_enabled`（安全误触与结算不耐烦连点 Rage Click）
  - `daily_task_order_perturbation_enabled`（独立任务轻量顺序微扰）

### 本地配置文件（不建议提交至远端）

- `configs/tui_queue.json`：TUI 任务队列本地持久化配置
- `configs/custom_scripts.json`：用户自定义的 `.oas` 脚本库

---

## 目录结构

```text
onmyoji-script/
├── configs/                    # 本地 TUI 队列与自定义脚本配置
├── docs/                       # DSL 指南与脚本 API 文档
│   ├── dsl_guide.md
│   └── script_api.md
├── editor/nvim/                # Neovim 语法高亮与 LSP 插件配置
├── logs/incidents/             # 故障黑匣子自动导出的现场快照（运行时生成）
├── scripts/                    # 启动与开发辅助脚本
│   ├── tui.py                  # TUI 控制台启动入口
│   ├── demo_daily_routine.py   # 代码化日常组合示例
│   ├── snap.py                 # 快速截取模拟器画面工具
│   └── init_assets.py          # 模板图像资源初始化/裁剪脚本
├── src/onmyoji/
│   ├── assets/                 # 场景与按钮图像模板资源
│   ├── builtin_scripts/        # 预置 .oas 自动化工作流脚本
│   ├── tasks/                  # 各类副本、日常、邮件、加成与资源探测模块
│   ├── tui/                    # Textual TUI 界面、队列存储与执行引擎
│   ├── types/                  # 场景枚举、坐标/尺寸等核心类型定义
│   ├── bot.py                  # 场景识别、图导航、断线重连与通用点击封装
│   ├── capturer.py             # ADB 截屏采集器
│   ├── controller.py           # EvdevController / ADBController 触控实现
│   ├── debug_recorder.py       # 静默故障录屏黑匣子
│   ├── device.py               # ADB 自动发现与设备连接/关机管理
│   ├── dsl.py                  # .oas 解释器与运行时环境
│   ├── dsl_frontend.py         # .oas 词法/语法解析与静态分析前端
│   ├── dsl_lsp.py              # .oas Language Server Protocol 服务
│   ├── humanizer.py            # 宏观拟人节律、状态机、Rage Click 与熔断器
│   ├── mapping.py              # 场景图边关系与元素模板映射表
│   ├── ocr_engine.py           # RapidOCR 封装与文本/数字提取
│   └── trajectory.py           # 3-sigma 点击采样与贝塞尔滑动轨迹生成
└── tests/                      # 全模块单元测试与假时钟拟人测试
```

---

## 开发与测试

### 运行单元测试

项目测试全部基于离线 Mock 与假时钟设计，无需连接真实模拟器即可运行：

```bash
.venv/bin/python -m pytest -q
```

按模块单独运行示例：

```bash
# 拟人节律、不耐烦连点与熔断保护
.venv/bin/python -m pytest -q tests/test_humanizer_upgrade.py tests/test_humanizer_and_defeat.py

# 触控轨迹与 evdev 管道
.venv/bin/python -m pytest -q tests/test_trajectory_and_evdev.py

# TUI 编排引擎与 DSL 解析/LSP
.venv/bin/python -m pytest -q tests/test_tui.py tests/test_dsl.py tests/test_dsl_frontend.py tests/test_dsl_lsp.py
```

### 常用开发工具

- **截取当前模拟器画面**：`.venv/bin/python scripts/snap.py`（默认保存至 `captures/`）
- **排查线上异常**：运行期若触发导航失败、连击熔断或异常停止，可前往 `logs/incidents/` 查看对应时间戳目录下的关键帧截图、点击事件序列与运行快照。

---

## 开源协议与免责声明

- 本项目采用 **GPL** 开源协议发布，详见 [`LICENSE`](LICENSE)。
- 本项目仅供图像识别、终端界面交互与自动化框架技术学习研究使用，请遵守相关游戏服务条款并自行承担使用风险。
