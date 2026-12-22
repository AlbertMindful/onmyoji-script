-- Project-local Neovim entry (used automatically when `vim.o.exrc = true`)
local root = vim.fn.fnamemodify(debug.getinfo(1, "S").source:sub(2), ":p:h")
dofile(root .. "/editor/nvim/onmyoji_dsl.lua")
