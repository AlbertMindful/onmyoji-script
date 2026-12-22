# 外部 DSL 脚本目录 (`configs/scripts/`)

在此目录中直接创建 `*.oas`（或 `*.dsl`）文件即可使用 Neovim 等外部编辑器编写自动化脚本，TUI 控制台会自动扫描并热重载到配置列表与执行队列中。

- 文件名（不含后缀）即脚本名称，支持子目录分组，例如：
  - `configs/scripts/日常一条龙.oas` → 配置名 `日常一条龙`
  - `configs/scripts/御魂/魂土20s.oas` → 配置名 `御魂/魂土20s`
- 保存后 TUI 会在 2 秒内自动同步（点击「启动运行」前也会强制同步一次最新文件）。
- Neovim 加载 `editor/nvim/onmyoji_dsl.lua` 后，打开 `*.oas` 自动启用 Python 语法高亮、实时诊断、智能补全、签名提示与悬停文档。
