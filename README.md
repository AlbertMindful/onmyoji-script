# onmyoji-auto-script

基于 OpenCV、RapidOCR、ADB/evdev 拟人触控与 Textual TUI 的《阴阳师》自动化脚本与 `.oas` 工作流编排框架。

## 核心能力

- **全平台控制台（Rust 桌面端 / Web PWA / Textual TUI）**：
  - **Rust 桌面客户端（Tauri v2，`desktop/`）**：原生窗口承载现代 GUI，自动托管本地 Python 后端与生命周期。
  - **Web / PWA 控制台（`scripts/gui.py`）**：与 TUI 100% 参数与功能对齐，包含完整 `.oas` 语法高亮、代码补全、实时校验、内置文档抽屉与手机远程遥控。
  - **Textual TUI（`scripts/tui.py`）**：保持原有终端布局不变，新增 `r` 快捷键一键开启/关闭手机远程遥控（局域网 / Tailscale 实时同步队列与日志）。
- **全流程日常与副本**：支持探索、结界突破、御魂（八岐大蛇/业原火/日轮/永生之海）、觉醒、秘闻、式神挑战、悬赏封印、装备预设御魂，以及自动领邮件（含万华牌）与跨任务加成自动开关。
- **零配置全自动托管**：按所选节奏档位自动分配每日活跃预算、多段上线与夜间弹性睡眠；离线/休眠期自动关闭加成与游戏进程并在下个活跃窗口自动拉起续跑，支持高强度次日回血、后期疲劳衰减与重度档连跑防忘关降级。
- **`.oas` 自动化 DSL**：支持参数化、循环、`schedule <light|medium|heavy>` 档位切换、跨场景资源探测与内置工作流复用，附带 LSP 语言服务与 Neovim 语法支持。
- **拟人触控与防卡死**：默认 Linux `evdev` 贝塞尔触控（自动降级 ADB）；内置三态注意力状态机、多尺度休整、Session Bias、独立结算不耐烦连点（Rage Click）、同点连击熔断、弱网重连与故障黑匣子录屏（`logs/incidents/`）。

## 快速开始

**环境要求**：Python `>= 3.12`、可用 `adb`、模拟器推使用横屏 `1600 × 900`。

```bash
python3.12 -m venv .venv
.venv/bin/pip install -e ".[dev]"

# 启动现代 GUI 控制台（自动打开浏览器）
.venv/bin/python scripts/gui.py

# 开启局域网 / Tailscale 手机远程遥控（支持 PWA 添加到主屏幕）
.venv/bin/python scripts/gui.py --remote

# 启动终端 TUI 控制台（在 TUI 中按 r 可直接开关手机远程遥控）
.venv/bin/python scripts/tui.py
```

### Rust 原生桌面客户端（Tauri v2）

需安装 Rust 工具链（`rustup`）与 `pnpm` / `npm`：

```bash
cd desktop
pnpm install
pnpm tauri dev    # 开发运行
pnpm tauri build  # 打包为 macOS .app / Windows .exe / Linux AppImage
```

> 启动桌面端时设置 `ONMYOJI_REMOTE=1` 可同时开启手机远程遥控；未在仓库目录运行时可通过 `ONMYOJI_ROOT` 指定项目路径。

多设备时可通过环境变量指定目标 ADB 地址：

```bash
export ONMYOJI_ADB_ADDR="127.0.0.1:5555"
```

## 自动化脚本（`.oas`）

`src/onmyoji/builtin_scripts/` 内置了 11 个常用工作流脚本（如 `explore_and_raid.oas`、`daily_smart_plan.oas`、`orochi_farm.oas`）：

```python
farm_cycle(target_stamina=500, difficulty="hard", buffs=["exp", "drop"])
return_courtyard()
```

- 语法与工作流指南：[`docs/dsl_guide.md`](docs/dsl_guide.md)
- 脚本 API 手册：[`docs/script_api.md`](docs/script_api.md)
- Neovim 高亮与 LSP：`editor/nvim/onmyoji_dsl.lua` + `src/onmyoji/dsl_lsp.py`

## 常用环境变量

| 变量 | 默认值 | 说明 |
| --- | --- | --- |
| `ONMYOJI_ADB_ADDR` | 自动探测 | 指定 ADB 设备序列号或 `host:port` |
| `ONMYOJI_GAME_PACKAGE` | 自动探测 | 指定游戏包名（用于离线自动关/拉游戏） |
| `ONMYOJI_TOUCH_BACKEND` | `evdev` | 触控后端：`evdev` / `adb` |
| `ONMYOJI_TOUCH_NODE` | `/dev/input/event1` | `evdev` 输入设备节点 |
| `ONMYOJI_TOUCH_ROTATION` | `90` | 触控坐标旋转角度：`0` / `90` / `270` |

> 托管节律预设收口于 `src/onmyoji/scheduler.py`（默认中度，UI 仅暴露轻度/中度/重度三档），底层微观拟人参数收口于 `src/onmyoji/humanizer.py` 的 `HumanizerConfig`。

## 目录结构

```text
├── configs/              # 本地 TUI 队列与自定义脚本（忽略提交）
├── docs/                 # DSL 语法与 API 文档
├── editor/nvim/          # Neovim 语法高亮与 LSP 配置
├── scripts/              # tui.py 启动入口、snap.py 截屏等工具
├── src/onmyoji/
│   ├── tasks/            # 探索/突破/御魂/觉醒/秘闻/悬赏/邮件/加成等模块
│   ├── tui/              # Textual TUI 界面、队列持久化与执行引擎
│   ├── builtin_scripts/  # 预置 .oas 工作流脚本
│   ├── bot.py            # 场景识别、图导航与断线重连
│   ├── controller.py     # EvdevController / ADBController 触控实现
│   ├── dsl*.py           # .oas 前端解析、解释器与 LSP
│   ├── humanizer.py      # 注意力状态机、休整、Rage Click 与连击熔断
│   ├── scheduler.py      # 零配置全自动托管节律与跨天状态持久化
│   └── debug_recorder.py # 静默故障录屏黑匣子（输出至 logs/incidents/）
└── tests/                # 离线单元测试与假时钟拟人测试
```

## 测试

```bash
.venv/bin/python -m pytest -q
```

## 协议

基于 **GPL** 协议开源（见 [`LICENSE`](LICENSE)），仅供技术学习研究使用。
