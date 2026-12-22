-- Onmyoji Auto Script DSL support for Neovim (0.10 / 0.11+)
-- 功能：
--   1. 将 *.oas / *.dsl 注册为 filetype = onmyoji_dsl（避免 pyright/ruff 误报）
--   2. 使用专属 `syntax/onmyoji_dsl.vim` 语法高亮（零误报支持高层 .oas 与底层 IR）
--   3. 智能缩进（以 `:` 结尾的块首行自动缩进 4 空格）与 `# %s` 注释设置
--   4. 自动启动内置 LSP：`.venv/bin/python -m onmyoji.dsl_lsp`
--      提供实时语法诊断、高层上下文智能补全、悬停文档（K）、签名提示
--   5. 提供 `:OasPreviewIR` 命令，在右侧分屏实时预览高层 `.oas` 编译后的底层 IR
--
-- 使用方式（二选一）：
--   A. 在你的 ~/.config/nvim/init.lua 中加入一行：
--        dofile("/Users/will/Code/onmyoji-auto-script_/editor/nvim/onmyoji_dsl.lua")
--   B. 开启 Neovim 项目级配置 `vim.o.exrc = true` 后，直接在项目根目录启动 nvim 即可自动生效。

if vim.g.onmyoji_dsl_loaded then
  return
end
vim.g.onmyoji_dsl_loaded = true

local script_dir = vim.fn.fnamemodify(debug.getinfo(1, "S").source:sub(2), ":p:h")
local syntax_file = script_dir .. "/syntax/onmyoji_dsl.vim"

-- 1. 注册文件类型：*.oas / *.dsl -> onmyoji_dsl
vim.filetype.add({
  extension = {
    oas = "onmyoji_dsl",
    dsl = "onmyoji_dsl",
  },
})

local function find_project_root(bufnr)
  local fname = vim.api.nvim_buf_get_name(bufnr)
  if fname == "" then
    return vim.fn.getcwd()
  end
  local found = vim.fs.find({ "pyproject.toml", ".git" }, {
    path = vim.fs.dirname(fname),
    upward = true,
  })
  if #found > 0 then
    return vim.fs.dirname(found[1])
  end
  return vim.fn.getcwd()
end

local function resolve_python(root_dir)
  local venv_py = root_dir .. "/.venv/bin/python"
  if vim.fn.executable(venv_py) == 1 then
    return venv_py
  end
  return vim.fn.exepath("python3") ~= "" and vim.fn.exepath("python3") or "python3"
end

-- 2. 基于冒号块的简洁自动缩进函数
function _G.onmyoji_dsl_indent(lnum)
  local prev = vim.fn.prevnonblank(lnum - 1)
  if prev == 0 then
    return 0
  end
  local prev_line = vim.fn.getline(prev)
  local prev_indent = vim.fn.indent(prev)
  local stripped = prev_line:gsub("#.*$", ""):gsub("%s+$", "")
  if stripped:sub(-1) == ":" then
    return prev_indent + vim.fn.shiftwidth()
  end
  return prev_indent
end

-- 3. 预览高层 .oas 编译后的底层 IR
local function preview_compiled_ir(bufnr)
  local root_dir = find_project_root(bufnr)
  local python_bin = resolve_python(root_dir)
  local lines = vim.api.nvim_buf_get_lines(bufnr, 0, -1, false)
  local code = table.concat(lines, "\n")

  local py_snippet = [[
import sys
from onmyoji.dsl_frontend import compile_high_level_dsl, is_high_level_dsl
src = sys.stdin.read()
if not is_high_level_dsl(src):
    print("# 当前缓冲区已经是底层 IR（无需编译）\n" + src)
else:
    print(compile_high_level_dsl(src), end="")
]]

  local res = vim.system({ python_bin, "-c", py_snippet }, { stdin = code, text = true }):wait()
  if res.code ~= 0 then
    vim.notify("OAS 编译失败:\n" .. (res.stderr or ""), vim.log.levels.ERROR)
    return
  end

  vim.cmd("vnew")
  local ir_buf = vim.api.nvim_get_current_buf()
  vim.bo[ir_buf].buftype = "nofile"
  vim.bo[ir_buf].bufhidden = "wipe"
  vim.bo[ir_buf].swapfile = false
  vim.bo[ir_buf].filetype = "python"
  local out_lines = vim.split(res.stdout or "", "\n", { plain = true })
  vim.api.nvim_buf_set_lines(ir_buf, 0, -1, false, out_lines)
  vim.bo[ir_buf].modifiable = false
  pcall(vim.api.nvim_buf_set_name, ir_buf, "[OAS Compiled IR]")
end

-- 4. 打开 onmyoji_dsl 文件时设置专属高亮、缩进、命令与 LSP
local group = vim.api.nvim_create_augroup("OnmyojiDSLLsp", { clear = true })

vim.api.nvim_create_autocmd("FileType", {
  group = group,
  pattern = "onmyoji_dsl",
  callback = function(args)
    local bufnr = args.buf

    -- 停止可能误挂载的 Python Tree-sitter（避免对高层 .oas 标红报错）
    pcall(vim.treesitter.stop, bufnr)

    -- 加载专属高层 + 底层双模语法高亮
    if vim.fn.filereadable(syntax_file) == 1 then
      vim.api.nvim_buf_call(bufnr, function()
        vim.cmd("silent! syntax clear")
        vim.b.current_syntax = nil
        vim.cmd("source " .. vim.fn.fnameescape(syntax_file))
      end)
    end

    -- 基础编辑器体验：注释、4 空格缩进、冒号自动缩进
    vim.bo[bufnr].commentstring = "# %s"
    vim.bo[bufnr].expandtab = true
    vim.bo[bufnr].shiftwidth = 4
    vim.bo[bufnr].tabstop = 4
    vim.bo[bufnr].softtabstop = 4
    vim.bo[bufnr].autoindent = true
    vim.bo[bufnr].indentexpr = "v:lua.onmyoji_dsl_indent(v:lnum)"

    -- 缓冲本地命令：:OasPreviewIR
    vim.api.nvim_buf_create_user_command(bufnr, "OasPreviewIR", function()
      preview_compiled_ir(bufnr)
    end, { desc = "预览当前高层 .oas 脚本编译后的底层 IR" })

    local root_dir = find_project_root(bufnr)
    local python_bin = resolve_python(root_dir)

    -- 兼容 nvim-cmp / blink.cmp / 原生 LSP 能力协商
    local capabilities = vim.lsp.protocol.make_client_capabilities()
    local ok_cmp, cmp_nvim_lsp = pcall(require, "cmp_nvim_lsp")
    if ok_cmp and cmp_nvim_lsp.default_capabilities then
      capabilities = cmp_nvim_lsp.default_capabilities(capabilities)
    end
    local ok_blink, blink = pcall(require, "blink.cmp")
    if ok_blink and blink.get_lsp_capabilities then
      capabilities = blink.get_lsp_capabilities(capabilities)
    end

    vim.lsp.start({
      name = "onmyoji_dsl_lsp",
      cmd = { python_bin, "-m", "onmyoji.dsl_lsp" },
      root_dir = root_dir,
      capabilities = capabilities,
    }, { bufnr = bufnr })
  end,
})
