# Shiranui (`onmyoji-auto-script`)

基于 OpenCV、RapidOCR、ADB/evdev 拟人触控与现代控制台的《阴阳师》自动化托管框架与 `.oas` 工作流引擎。

## 快速开始

**环境要求**：Python `>= 3.12`、可用 `adb`，模拟器建议使用横屏 **`1600 × 900`**。

```bash
python3.12 -m venv .venv
.venv/bin/pip install -e ".[dev]"

# 1. 启动 Web / PWA 控制台（推荐，自动打开浏览器）
.venv/bin/python scripts/gui.py

# 开启局域网 / Tailscale 手机远程遥控（支持添加到主屏幕）
.venv/bin/python scripts/gui.py --remote

# 2. 或启动终端 TUI 控制台（在 TUI 中按 r 可一键开关手机远程遥控）
.venv/bin/python scripts/tui.py
```

<details>
<summary>Rust 原生桌面客户端（Tauri v2，可选）</summary>

需安装 Rust 工具链（`rustup`）与 `pnpm` / `npm`：

```bash
cd desktop
pnpm install
pnpm tauri dev    # 开发运行
pnpm tauri build  # 打包为 macOS .app / Windows .exe / Linux AppImage
```

启动时设置 `ONMYOJI_REMOTE=1` 可同步开启手机远程遥控；未在仓库目录运行时可用 `ONMYOJI_ROOT` 指定项目路径。

</details>

## 三种使用方式

1. **零门槛托管（概览与编排）**：勾选探索、结界突破、御魂、觉醒、秘闻、式神挑战、悬赏封印等日常任务，在右上角选择 **`保守` / `标准` / `高强`** 托管模式即可启动；运行中切换模式会立即生效。
2. **自然语言生成脚本（脚本工坊）**：在 Web GUI 的「脚本工坊」点击「自然语言」，直接输入你的想法（例如 *“刷 30 分钟困难探索，满券自动清结界突破，结束后关闭模拟器”*），系统会自动追问补全关键细节并生成可直接运行的 `.oas` 脚本。
3. **自由编写 `.oas` 工作流**：在内置编辑器或外部 Neovim 中编写 `.oas` 脚本，支持实时语法检查、代码补全、悬停提示与热重载：

```oas
stop when elapsed >= 2h or spent >= 1000 stamina
keep 200 stamina

whenever tickets full:
    raid with "默认/结界突破" until tickets empty

repeat:
    explore hard (exp, drop) with "默认/探索" bonus (exp100, coin100) for 2 chapters
    orochi "悲鸣" with "御魂/魂土" bonus soul for 15 battles
        on storage_full -> explore hard (exp, drop) with "默认/探索" until tickets full

finally:
    return courtyard
```

## 核心能力

- **多端控制台与手机遥控**：提供 Web/PWA 控制台、Tauri v2 原生桌面端与 Textual TUI，三端配置与状态 100% 同步。
- **全流程副本与智能加成**：覆盖 8 大常规玩法与自动领邮件（含万华牌）；跨任务切换时按差集自动开关御魂/觉醒/经验/金币加成，结束时自动关闭本次开启的所有加成。
- **零配置全自动托管**：按 `保守` / `标准` / `高强` 三档自动分配每日活跃时长、多段上线与夜间休眠；离线期间自动关加成、退出游戏并在下个活跃窗口重新拉起续跑（自动适配 macOS MuMu 启动弹窗）。
- **双层 `.oas` DSL 引擎**：高层声明式规则 + 底层安全 Python 子集（IR），内置 11 个常用工作流模板，支持跨场景资源按需探测（蛇皮、挑战券、四麒麟觉醒材料）。
- **拟人触控与防卡死**：默认 `evdev` 贝塞尔轨迹触控（自动降级 ADB）；内置三态注意力状态机、多尺度休整、结算连点（Rage Click）、同点连击熔断、弱网重连与故障黑匣子录屏（`logs/incidents/`）。

## 文档导航

建议按以下顺序阅读：

1. **[自然语言生成脚本指南](docs/nl_guide.md)** — 一句话写好脚本的公式与 5 个常见误区避坑
2. **[`.oas` 脚本编写指南](docs/dsl_guide.md)** — 从自然语言生成、5 行入门脚本到高阶编排的 5 阶渐进教程
3. **[脚本 API 与状态速查手册](docs/script_api.md)** — 高层语法、8 大任务对象参数、实时状态与快捷键完整参考
4. **[外部脚本目录说明](configs/scripts/README.md)** — 本地 `.oas` 文件命名、分组热重载与 Neovim LSP 配置

## 常用环境变量

| 变量 | 默认值 | 说明 |
| --- | --- | --- |
| `ONMYOJI_ADB_ADDR` | 自动探测 | 指定 ADB 设备序列号或 `host:port`（多设备时使用） |
| `ONMYOJI_GAME_PACKAGE` | 自动探测 | 指定游戏包名（用于离线自动关闭/拉起游戏） |
| `ONMYOJI_TOUCH_BACKEND` | `evdev` | 触控后端：`evdev` / `adb` |
| `ONMYOJI_TOUCH_NODE` | `/dev/input/event1` | `evdev` 输入设备节点 |
| `ONMYOJI_TOUCH_ROTATION` | `90` | 触控坐标旋转角度：`0` / `90` / `270` |

> 托管节律预设位于 `src/onmyoji/scheduler.py`（默认标准档），微观拟人参数位于 `src/onmyoji/humanizer.py` 的 `HumanizerConfig`。

## 项目结构

```text
├── configs/                  # 本地队列与自定义 .oas 脚本
├── desktop/                  # Tauri v2 原生桌面客户端
├── docs/                     # DSL 教程与 API 速查文档
├── editor/nvim/              # Neovim 语法高亮与 LSP 配置
├── scripts/                  # gui.py / tui.py / build_installers.py / snap.py 等入口
├── src/onmyoji/
│   ├── builtin_scripts/      # 11 个预置 .oas 任务与组合工作流
│   ├── dsl_nl/               # 自然语言解析与 .oas 脚本生成引擎
│   ├── dsl_runtime/          # DSL 解释器、实时状态、任务代理、代码补全与内置文档
│   ├── gui_server/           # Web/PWA 后端 API 与模块化前端静态资源
│   ├── tasks/                # 探索/突破/御魂/觉醒/秘闻/悬赏/邮件/加成等玩法模块
│   ├── tui/                  # Textual TUI 界面、队列持久化与执行引擎
│   ├── bot.py / device.py    # 场景识别、图导航、断线重连与模拟器生命周期管理
│   ├── controller.py         # EvdevController / ADBController 触控实现
│   ├── dsl_frontend.py       # .oas 高层语法前端解析与降级编译器
│   ├── dsl_lsp.py            # .oas 语言服务器
│   ├── humanizer.py          # 注意力状态机、休整、Rage Click 与连击熔断
│   ├── scheduler.py          # 全自动托管节律与跨天状态持久化
│   └── debug_recorder.py     # 静默故障录屏黑匣子（输出至 logs/incidents/）
└── tests/                    # 离线单元测试与假时钟拟人测试
```

## 测试

```bash
.venv/bin/python -m pytest -q
```

## 协议

基于 **GPL** 协议开源（见 [`LICENSE`](LICENSE)），仅供技术学习与研究使用。
