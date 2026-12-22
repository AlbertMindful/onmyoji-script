" Vim / Neovim syntax file for Onmyoji Auto Script DSL (*.oas / *.dsl)
" Language: Onmyoji Auto Script DSL (High-level declarative + Low-level IR)

if exists("b:current_syntax")
  finish
endif

syn case match

" 1. 注释
syn match oasComment "#.*$" contains=@Spell

" 2. 字符串与 f-string
syn region oasFStringInterp matchgroup=oasInterpDelim start="{" end="}" contained contains=oasState,oasNumber,oasOperator
syn region oasFString start=+f"+ skip=+\\"+ end=+"+ contains=oasEscape,oasFStringInterp
syn region oasFString start=+f'+ skip=+\\'+ end=+'+ contains=oasEscape,oasFStringInterp
syn region oasString  start=+"+  skip=+\\"+ end=+"+ contains=oasEscape
syn region oasString  start=+'+  skip=+\\'+ end=+'+ contains=oasEscape
syn match  oasEscape  "\\[nrt'\"\\]" contained

" 3. 高层多词短语（优先匹配）
syn match oasGuard   "\<stop\s\+when\>"
syn match oasAction  "\<return\s\+courtyard\>"
syn match oasState   "\<tickets\s\+full\>"
syn match oasState   "\<tickets\s\+empty\>"

" 4. 高层块与护栏关键字
syn keyword oasGuard     params keep whenever finally task on
syn keyword oasRepeat    repeat while for break continue
syn keyword oasCond      if elif else
syn keyword oasKeyword   def return pass stop

" 5. 玩法动作与子句修饰符
syn keyword oasAction    explore raid orochi himiko sea sougenbi equip run wait log
syn keyword oasModifier  with until attempts leave
syn keyword oasLogic     and or not in is

" 6. 探索难度 / Buff / 事件名
syn keyword oasOption    hard normal exp coin drop
syn keyword oasEvent     storage_full stamina_low realm_tickets_full no_tickets insufficient_stamina

" 7. 实时状态变量
syn keyword oasState     tickets ticket_cap tickets_full tickets_empty has_tickets
syn keyword oasState     stamina stamina_spent has_stamina spent elapsed
syn keyword oasState     elapsed_seconds elapsed_minutes elapsed_hours stamina_per_hour
syn keyword oasState     battles wins losses win_rate current_team current_group last_stop_reason

" 8. 底层 IR 兼容对象与内置函数
syn keyword oasBuiltin   realm_raid soul_zone equip_souls farm_cycle run_script return_courtyard param state
syn keyword oasBool      True False None

" 9. 时长字面量、单位与数字
syn match oasDuration "\<\d\+\(\.\d\+\)\?\(ms\|h\|m\|s\)\>"
syn match oasUnit     "\<\(stamina\|battles\?\|chapters\?\|rounds\?\|tickets\?\)\>"
syn match oasNumber   "\<\d\+\(\.\d\+\)\?\>"

" 10. 箭头与运算符
syn match oasArrow    "->"
syn match oasOperator "\(==\|!=\|<=\|>=\|<\|>\|=\|+\|-\|\*\|//\|/\|%\)"

" 11. 块名与 task 定义高亮
syn match oasTaskName "^\s*task\s\+\zs[A-Za-z_][A-Za-z0-9_]*\ze\s*:"

" 高亮分组链接（兼容主流 Neovim 配色主题）
hi def link oasComment      Comment
hi def link oasString       String
hi def link oasFString      String
hi def link oasEscape       SpecialChar
hi def link oasInterpDelim  Special
hi def link oasGuard        PreProc
hi def link oasRepeat       Repeat
hi def link oasCond         Conditional
hi def link oasKeyword      Keyword
hi def link oasAction       Function
hi def link oasModifier     Keyword
hi def link oasLogic        Operator
hi def link oasOption       Constant
hi def link oasEvent        Type
hi def link oasState        Identifier
hi def link oasBuiltin      Type
hi def link oasBool         Boolean
hi def link oasDuration     Number
hi def link oasUnit         Type
hi def link oasNumber       Number
hi def link oasArrow        Special
hi def link oasOperator     Operator
hi def link oasTaskName     Function

let b:current_syntax = "onmyoji_dsl"
