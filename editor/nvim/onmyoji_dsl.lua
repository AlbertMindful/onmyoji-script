-- Onmyoji Auto Script DSL support for Neovim (0.10 / 0.11+)
-- 功能：
--   1. 将 *.oas / *.dsl 注册为 filetype = onmyoji_dsl（避免 pyright/ruff 误报未定义全局对象）
--   2. 复用 Python Tree-sitter 高亮（无 treesitter 时自动回退到 syntax=python）与注释/缩进设置
--   3. 自动启动本项目内置的 LSP：`.venv/bin/python -m onmyoji.dsl_lsp`
--      提供实时语法/参数诊断、智能补全、函数签名提示、悬停文档
--
-- 使用方式（二选一）：
--   A. 在你的 ~/.config/nvim/init.lua 中加入一行：
--        dofile("/Users/will/Code/onmyoji-auto-script_/editor/nvim/onmyoji_dsl.lua")
--   B. 开启 Neovim 项目级配置 `vim.o.exrc = true` 后，直接在项目根目录启动 nvim 即可自动生效。

if vim.g.onmyoji_dsl_loaded then
  return
end
vim.g.onmyoji_dsl_loaded = true

-- 1. 注册文件类型：*.oas / *.dsl -> onmyoji_dsl
vim.filetype.add({
  extension = {
    oas = "onmyoji_dsl",
    dsl = "onmyoji_dsl",
  },
})

-- 2. 将 onmyoji_dsl 映射到 Python Tree-sitter 语法高亮
pcall(function()
  if vim.treesitter and vim.treesitter.language and vim.treesitter.language.register then
    vim.treesitter.language.register("python", "onmyoji_dsl")
  end
end)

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

-- 3. 打开 onmyoji_dsl 文件时设置缩进/注释并自动挂载 LSP
local group = vim.api.nvim_create_augroup("OnmyojiDSLLsp", { clear = true })

vim.api.nvim_create_autocmd("FileType", {
  group = group,
  pattern = "onmyoji_dsl",
  callback = function(args)
    local bufnr = args.buf

    -- 基础编辑器体验（Python 风格注释与 4 空格缩进）
    vim.bo[bufnr].commentstring = "# %s"
    vim.bo[bufnr].expandtab = true
    vim.bo[bufnr].shiftwidth = 4
    vim.bo[bufnr].tabstop = 4
    vim.bo[bufnr].softtabstop = 4

    -- 如果当前环境未启用 treesitter python parser，自动回退到传统 python 语法高亮
    local ts_ok = pcall(vim.treesitter.start, bufnr, "python")
    if not ts_ok then
      vim.bo[bufnr].syntax = "python"
    end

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
