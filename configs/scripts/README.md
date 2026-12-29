# 外部 `.oas` 脚本目录 (`configs/scripts/`)

把自定义 `.oas`（或 `.dsl`）脚本放在这里，既可以在 Web GUI「脚本工坊」中直接编辑，也可以用 Neovim、VS Code 等外部编辑器维护。

- **命名即配置名**：文件名（不含后缀）会直接显示在任务列表中，支持子目录分组：
  - `configs/scripts/日常一条龙.oas` → `日常一条龙`
  - `configs/scripts/御魂/魂土20s.oas` → `御魂/魂土20s`
- **自动热重载**：保存文件后，Web GUI 与 TUI 会在 2 秒内自动同步（点击「启动运行」前也会再强制刷新一次），无需重启服务。
- **Neovim 支持**：加载 `editor/nvim/onmyoji_dsl.lua` 后，打开 `*.oas` 自动获得语法高亮、实时诊断、代码补全、参数签名与悬停文档（`K`）。

需要学习语法或查阅参数，请参阅 [`docs/dsl_guide.md`](../../docs/dsl_guide.md) 与 [`docs/script_api.md`](../../docs/script_api.md)。
